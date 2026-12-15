"""
Centralized configuration via Pydantic BaseSettings.
Reads from .env file and environment variables.
"""

from pydantic_settings import BaseSettings
from pydantic import Field
from functools import lru_cache


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    # --- PostgreSQL ---
    postgres_url: str = Field(
        default="postgresql://coderag:coderag_dev@localhost:5432/coderag",
        description="PostgreSQL connection URL (must have pgvector extension)",
    )

    # --- AWS General ---
    aws_region: str = Field(default="us-east-1")
    aws_access_key_id: str = Field(default="test")
    aws_secret_access_key: str = Field(default="test")
    aws_endpoint_url: str | None = Field(
        default="http://localhost:4566",
        description="LocalStack endpoint for local dev. Set to None for real AWS.",
    )

    # --- S3 ---
    s3_bucket: str = Field(default="code-rag-repos")

    # --- DynamoDB table names ---
    dynamodb_repos_table: str = Field(default="repos")
    dynamodb_sessions_table: str = Field(default="sessions")
    dynamodb_rate_limits_table: str = Field(default="rate_limits")

    # --- GitHub ---
    github_token: str | None = Field(
        default=None,
        description="GitHub Personal Access Token for private repo access",
    )

    # --- Google AI (Gemini) ---
    google_api_key: str = Field(
        default="",
        description="Google AI API key for Gemini",
    )
    llm_model: str = Field(
        default="gemini-3.5-flash-lite",
        description="Primary LLM model name for the chat/query LangChain integration",
    )
    llm_fallback_models: str = Field(
        default="gemini-3.1-flash-lite,gemini-2.5-flash",
        description="Comma-separated fallback LLM models used automatically on 429/quota errors",
    )
    llm_thinking_level: str = Field(
        default="minimal",
        description="Thinking level passed to Gemini Flash models to keep responses fast",
    )
    llm_temperature: float = Field(
        default=0.1,
        description="LLM temperature (low for factual code answers)",
    )
    llm_max_output_tokens: int = Field(
        default=2048,
        description="Maximum output tokens for LLM responses",
    )

    # --- Embedding ---
    embedding_model: str = Field(
        default="sentence-transformers/all-MiniLM-L6-v2",
        description="HuggingFace model name for code embeddings",
    )
    embedding_dimension: int = Field(default=384)
    embedding_batch_size: int = Field(default=64)

    # --- Chunking ---
    chunk_size: int = Field(default=1000, description="Characters per chunk")
    chunk_overlap: int = Field(default=200, description="Overlap between chunks")

    # --- Retrieval ---
    retrieval_top_k: int = Field(
        default=5, description="Number of chunks to retrieve per query"
    )

    # --- Ingestion Guardrails (protects small EC2 & GitHub/LLM quota) ---
    max_repo_size_kb: int = Field(
        default=150_000,
        description="Maximum GitHub repo size (KB) allowed for demo ingestion",
    )
    max_repo_files: int = Field(
        default=300,
        description="Maximum number of code files fetched per repository",
    )
    max_repo_total_bytes: int = Field(
        default=3_000_000,
        description="Maximum total decoded source bytes fetched per repository",
    )

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": False,
    }


@lru_cache()
def get_settings() -> Settings:
    """Cached singleton — call this everywhere instead of instantiating Settings directly."""
    return Settings()


# ── Cached LLM instances ─────────────────────────────────────────
_llm_cache: dict[str, object] = {}


def get_llm_candidates() -> list[str]:
    """Return ordered, deduplicated list of primary + fallback LLM model names."""
    settings = get_settings()
    candidates = [settings.llm_model.strip()]
    for name in settings.llm_fallback_models.split(","):
        cleaned = name.strip()
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)
    return [c for c in candidates if c]


def is_quota_error(exc: Exception) -> bool:
    """Return True when an exception indicates a 429 / quota / rate-limit failure."""
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(
        marker in msg
        for marker in ("429", "resource_exhausted", "quota", "rate limit", "ratelimit")
    )


def get_llm(model_name: str | None = None):
    """
    Get or create a cached LangChain ChatGoogleGenerativeAI instance for the model.

    Uses max_retries=1 so 429 quota errors fail fast and allow immediate fallback.
    """
    settings = get_settings()
    target_model = (model_name or settings.llm_model).strip()

    if target_model not in _llm_cache:
        from langchain_google_genai import ChatGoogleGenerativeAI

        _llm_cache[target_model] = ChatGoogleGenerativeAI(
            model=target_model,
            google_api_key=settings.google_api_key,
            temperature=settings.llm_temperature,
            max_output_tokens=settings.llm_max_output_tokens,
            max_retries=1,
            thinking_level=settings.llm_thinking_level,
        )
    return _llm_cache[target_model]
