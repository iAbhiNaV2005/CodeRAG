"""
Unit tests for the GitHub fetcher.

Tests URL parsing and file filtering logic (deterministic, no API calls).
"""

from unittest.mock import MagicMock, patch

import pytest

from src.config import Settings
from src.fetcher import parse_github_url, generate_repo_id, _should_skip_path, _get_language, fetch_repo


class TestParseGithubUrl:
    """Tests for GitHub URL parsing."""

    def test_standard_https(self):
        owner, repo = parse_github_url("https://github.com/torvalds/linux")
        assert owner == "torvalds"
        assert repo == "linux"

    def test_with_dot_git(self):
        owner, repo = parse_github_url("https://github.com/torvalds/linux.git")
        assert owner == "torvalds"
        assert repo == "linux"

    def test_trailing_slash(self):
        owner, repo = parse_github_url("https://github.com/owner/repo/")
        assert owner == "owner"
        assert repo == "repo"

    def test_without_protocol(self):
        owner, repo = parse_github_url("github.com/owner/repo")
        assert owner == "owner"
        assert repo == "repo"

    def test_invalid_url_raises(self):
        with pytest.raises(ValueError, match="Invalid GitHub URL"):
            parse_github_url("https://gitlab.com/owner/repo")

    def test_empty_url_raises(self):
        with pytest.raises(ValueError):
            parse_github_url("")


class TestGenerateRepoId:
    """Tests for deterministic repo ID generation."""

    def test_basic(self):
        rid = generate_repo_id("torvalds", "linux", "abc123def456789")
        assert rid == "github_torvalds_linux_abc123def456"

    def test_deterministic(self):
        rid1 = generate_repo_id("a", "b", "hash12345678")
        rid2 = generate_repo_id("a", "b", "hash12345678")
        assert rid1 == rid2


class TestShouldSkipPath:
    """Tests for directory/file filtering."""

    def test_skip_node_modules(self):
        assert _should_skip_path("node_modules/package/index.js") is True

    def test_skip_git(self):
        assert _should_skip_path(".git/config") is True

    def test_skip_pycache(self):
        assert _should_skip_path("src/__pycache__/module.cpython-311.pyc") is True

    def test_allow_normal_path(self):
        assert _should_skip_path("src/utils/parser.py") is False

    def test_skip_venv(self):
        assert _should_skip_path("venv/lib/python3.11/site.py") is True


class TestGetLanguage:
    """Tests for file extension → language mapping."""

    def test_python(self):
        assert _get_language("src/app.py") == "python"

    def test_javascript(self):
        assert _get_language("lib/index.js") == "javascript"

    def test_typescript(self):
        assert _get_language("src/app.tsx") == "typescript"

    def test_unknown_extension(self):
        assert _get_language("data.csv") is None

    def test_no_extension(self):
        assert _get_language("Makefile") is None

    def test_java(self):
        assert _get_language("com/example/App.java") == "java"


class TestFetchRepoGuardrails:
    """Tests for repository size, file-count, and byte caps."""

    def test_rejects_oversized_repo(self):
        mock_repo = MagicMock()
        mock_repo.size = 300_000
        mock_gh = MagicMock()
        mock_gh.get_repo.return_value = mock_repo

        with patch("src.fetcher.get_settings", return_value=Settings(max_repo_size_kb=150_000)), \
             patch("src.fetcher.Github", return_value=mock_gh):
            with pytest.raises(ValueError, match="exceeds the"):
                fetch_repo("https://github.com/owner/huge-repo", upload_to_s3=False)

    def test_truncates_at_max_files(self):
        def make_file(idx):
            f = MagicMock()
            f.type = "file"
            f.path = f"src/file_{idx}.py"
            f.size = 20
            f.decoded_content = f"x = {idx}\n".encode("utf-8")
            return f

        mock_branch = MagicMock()
        mock_branch.commit.sha = "abc123def456789"
        mock_repo = MagicMock()
        mock_repo.size = 500
        mock_repo.default_branch = "main"
        mock_repo.get_branch.return_value = mock_branch
        mock_repo.get_contents.return_value = [make_file(i) for i in range(5)]

        mock_gh = MagicMock()
        mock_gh.get_repo.return_value = mock_repo

        with patch("src.fetcher.get_settings", return_value=Settings(max_repo_files=2)), \
             patch("src.fetcher.Github", return_value=mock_gh):
            result = fetch_repo("https://github.com/owner/demo", upload_to_s3=False)

        assert len(result.files) == 2
        assert result.truncated is True
