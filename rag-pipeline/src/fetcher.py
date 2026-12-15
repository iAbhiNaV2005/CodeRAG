"""
GitHub repository fetcher.

Accepts a GitHub URL, walks the file tree, filters to code files,
downloads raw content, and optionally uploads to S3.
"""

import base64
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from urllib.parse import quote

import boto3
import httpx
from github import Github, GithubException

from src.config import get_settings

logger = logging.getLogger(__name__)

# ── File extension → language mapping ──────────────────────────────
EXTENSION_MAP: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".jsx": "javascript",
    ".java": "java",
    ".go": "go",
    ".cpp": "cpp",
    ".c": "c",
    ".h": "c",
    ".hpp": "cpp",
    ".rs": "rust",
    ".rb": "ruby",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".swift": "swift",
    ".cs": "csharp",
    ".php": "php",
    ".lua": "lua",
    ".r": "r",
    ".R": "r",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".sql": "sql",
    ".html": "html",
    ".css": "css",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".xml": "xml",
    ".md": "markdown",
    ".toml": "toml",
}

# Directories to always skip
SKIP_DIRS: set[str] = {
    "node_modules",
    ".git",
    "__pycache__",
    "venv",
    ".venv",
    "env",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",          # Java/Rust build output
    ".gradle",
    ".idea",
    ".vscode",
    "vendor",          # Go vendor
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    "coverage",
    ".nyc_output",
    "eggs",
    "*.egg-info",
}

# Max file size to download (100 KB)
MAX_FILE_SIZE_BYTES = 100_000


@dataclass
class RawFile:
    """A single fetched file from a GitHub repository."""

    path: str
    language: str
    content: str
    size: int = 0


@dataclass
class FetchResult:
    """Result of fetching an entire repository."""

    repo_id: str
    repo_url: str
    commit_hash: str
    files: list[RawFile] = field(default_factory=list)
    skipped_count: int = 0
    truncated: bool = False


def parse_github_url(url: str) -> tuple[str, str]:
    """
    Extract owner and repo name from a GitHub URL.

    Supports:
      - https://github.com/owner/repo
      - https://github.com/owner/repo.git
      - github.com/owner/repo
    """
    # Normalize
    url = url.strip().rstrip("/")
    if url.endswith(".git"):
        url = url[:-4]

    pattern = r"(?:https?://)?github\.com/([^/]+)/([^/]+)"
    match = re.match(pattern, url)
    if not match:
        raise ValueError(
            f"Invalid GitHub URL: {url}. "
            "Expected format: https://github.com/owner/repo"
        )
    return match.group(1), match.group(2)


def generate_repo_id(owner: str, repo_name: str, commit_hash: str) -> str:
    """Generate a deterministic repo_id from owner, repo, and commit hash."""
    short_hash = commit_hash[:12]
    return f"github_{owner}_{repo_name}_{short_hash}"


def _should_skip_path(file_path: str) -> bool:
    """Check if a file path should be skipped based on directory filters."""
    parts = PurePosixPath(file_path).parts
    for part in parts:
        if part in SKIP_DIRS:
            return True
        # Handle wildcard patterns like *.egg-info
        for skip_pattern in SKIP_DIRS:
            if "*" in skip_pattern:
                suffix = skip_pattern.replace("*", "")
                if part.endswith(suffix):
                    return True
    return False


def _get_language(file_path: str) -> str | None:
    """Get the language from a file extension. Returns None if not a code file."""
    suffix = PurePosixPath(file_path).suffix.lower()
    return EXTENSION_MAP.get(suffix)


def fetch_repo(repo_url: str, upload_to_s3: bool = True) -> FetchResult:
    """
    Fetch all code files from a GitHub repository.

    Args:
        repo_url: Full GitHub URL (e.g. https://github.com/owner/repo)
        upload_to_s3: Whether to upload raw files to S3

    Returns:
        FetchResult with all downloaded files and metadata
    """
    settings = get_settings()

    owner, repo_name = parse_github_url(repo_url)
    logger.info("Fetching repo: %s/%s", owner, repo_name)

    # Authenticate with GitHub
    gh = Github(settings.github_token) if settings.github_token else Github()

    try:
        repo = gh.get_repo(f"{owner}/{repo_name}")
    except GithubException as e:
        raise ValueError(f"Could not access repo {owner}/{repo_name}: {e}") from e

    if getattr(repo, "size", 0) and repo.size > settings.max_repo_size_kb:
        raise ValueError(
            f"Repository {owner}/{repo_name} ({repo.size // 1024} MB) exceeds the "
            f"{settings.max_repo_size_kb // 1024} MB demo limit. Try a smaller repository."
        )

    # Get the latest commit hash from the default branch
    default_branch = repo.default_branch
    commit_hash = repo.get_branch(default_branch).commit.sha
    repo_id = generate_repo_id(owner, repo_name, commit_hash)

    logger.info(
        "Repo: %s/%s, branch: %s, commit: %s, repo_id: %s",
        owner, repo_name, default_branch, commit_hash[:12], repo_id,
    )

    # Set up S3 client if uploading
    s3_client = None
    if upload_to_s3:
        s3_kwargs = {"region_name": settings.aws_region}
        if settings.aws_endpoint_url:
            s3_kwargs["endpoint_url"] = settings.aws_endpoint_url
            s3_kwargs["aws_access_key_id"] = settings.aws_access_key_id
            s3_kwargs["aws_secret_access_key"] = settings.aws_secret_access_key
        s3_client = boto3.client("s3", **s3_kwargs)

    # Walk the file tree in 1 API call via Git Trees API and fetch blobs concurrently
    files: list[RawFile] = []
    skipped = 0
    total_bytes = 0
    truncated = False

    try:
        git_tree = repo.get_git_tree(commit_hash, recursive=True)
    except GithubException as e:
        raise RuntimeError(f"Failed to read repository tree: {e}") from e

    if getattr(git_tree, "truncated", False):
        truncated = True

    candidate_blobs = []
    for element in git_tree.tree:
        if element.type != "blob":
            continue

        if _should_skip_path(element.path):
            skipped += 1
            continue

        language = _get_language(element.path)
        if language is None:
            skipped += 1
            continue

        if element.size and element.size > MAX_FILE_SIZE_BYTES:
            logger.debug("Skipping large file (%d bytes): %s", element.size, element.path)
            skipped += 1
            continue

        if len(candidate_blobs) >= settings.max_repo_files:
            truncated = True
            break

        candidate_blobs.append((element, language))

    headers = {"User-Agent": "CodeRAG/1.0"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"

    def _download_and_archive(client: httpx.Client, element, language: str) -> RawFile | None:
        raw_url = (
            f"https://raw.githubusercontent.com/{owner}/{repo_name}/{commit_hash}/"
            f"{quote(element.path, safe='/')}"
        )
        decoded: str | None = None
        try:
            resp = client.get(raw_url, headers=headers)
            if resp.status_code == 200:
                decoded = resp.content.decode("utf-8", errors="replace")
        except Exception:
            decoded = None

        if decoded is None:
            try:
                blob = repo.get_git_blob(element.sha)
                decoded = base64.b64decode(blob.content).decode("utf-8", errors="replace")
            except Exception:
                logger.warning("Could not fetch file: %s", element.path)
                return None

        if not decoded.strip():
            return None

        if s3_client:
            s3_key = f"repos/{repo_id}/{element.path}"
            try:
                s3_client.put_object(
                    Bucket=settings.s3_bucket,
                    Key=s3_key,
                    Body=decoded.encode("utf-8"),
                    ContentType="text/plain",
                )
            except Exception as e:
                logger.warning("Failed to upload %s to S3: %s", s3_key, e)

        return RawFile(
            path=element.path,
            language=language,
            content=decoded,
            size=element.size or len(decoded.encode("utf-8")),
        )

    ordered_results: dict[str, RawFile] = {}
    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {
                pool.submit(_download_and_archive, client, el, lang): el.path
                for el, lang in candidate_blobs
            }
            for fut in as_completed(futures):
                path = futures[fut]
                try:
                    rf = fut.result()
                except Exception:
                    rf = None
                if rf is None:
                    skipped += 1
                else:
                    ordered_results[path] = rf

    for el, _ in candidate_blobs:
        rf = ordered_results.get(el.path)
        if rf is None:
            continue
        decoded_size = len(rf.content.encode("utf-8"))
        if total_bytes + decoded_size > settings.max_repo_total_bytes:
            truncated = True
            break
        files.append(rf)
        total_bytes += decoded_size

    if truncated:
        logger.warning(
            "Repo %s truncated at %d files / %d bytes (demo cap)",
            repo_id, len(files), total_bytes,
        )

    logger.info(
        "Fetched %d files, skipped %d, total_bytes=%d (repo: %s)",
        len(files), skipped, total_bytes, repo_id,
    )

    return FetchResult(
        repo_id=repo_id,
        repo_url=repo_url,
        commit_hash=commit_hash,
        files=files,
        skipped_count=skipped,
        truncated=truncated,
    )
