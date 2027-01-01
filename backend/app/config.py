"""Application settings, loaded from environment variables (12-factor style)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    # backend/.env, found from this file rather than the working directory, so it also
    # loads when an agent (e.g. Claude Desktop) starts the MCP server from elsewhere.
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore")

    # Database for request logging (/stats, /history). Defaults to a local SQLite file
    # so it works with zero setup; set DATABASE_URL to a Postgres URL
    # (postgresql+psycopg://...) for Docker/production.
    database_url: str = "sqlite:///./guardrail.db"

    # Bearer token for the admin-only /history endpoint, which returns raw prompts.
    # Unset (the default) switches /history off, so a public demo never exposes what
    # other visitors typed. Aggregate numbers are always available from /stats.
    admin_token: str | None = None
    # Data minimisation: logged checks (prompt text included) are deleted after this
    # many days. 0 keeps them forever.
    log_retention_days: int = 30

    # Rate limits for POST /classify, /rag/ask and /mcp (requests per minute; 0 turns
    # a limit off): per client IP, and a global ceiling that protects the LLM quota.
    rate_limit_per_minute: int = 20
    rate_limit_global_per_minute: int = 60
    # How many reverse proxies in front of the app append to X-Forwarded-For (the
    # client IP is read that many entries from the right). 0 ignores the header.
    trusted_proxy_hops: int = 0

    # Hosted LLM (the judge layer, and answers in the RAG demo). Two wire formats:
    #   "anthropic": the Anthropic Messages API (the default)
    #   "openai":    the OpenAI-style chat completions API, which Groq, Google Gemini,
    #                OpenAI and most other providers speak
    # Point base_url / model at any compatible endpoint. With no key, the service runs
    # heuristics-only and says so in every response.
    llm_provider: Literal["anthropic", "openai"] = "anthropic"
    llm_api_key: str | None = None
    llm_base_url: str | None = None     # None = the provider's official endpoint
    llm_model: str = "claude-haiku-5-5"
    llm_timeout_seconds: float = 8.0
    # A rate-limited (429) call is retried once if the provider asks to wait at most
    # this long; 0 disables the retry.
    llm_retry_max_wait_seconds: float = 5.0
    # Optional hint for reasoning models (e.g. "low" for Claude, or for gpt-oss on Groq),
    # so they answer quickly instead of thinking at length about a one-line verdict.
    llm_reasoning_effort: str | None = None
    # Sampling temperature for every model call. None keeps the provider's default
    # (OpenAI recommends 1.0 for gpt-oss, and current Claude models reject any other
    # value); the benchmark's --repeat option measures how stable verdicts are.
    llm_temperature: float | None = None
    # Ask for schema-constrained JSON from the judge (both wire formats support it).
    # Turn off for a provider or model that rejects it.
    llm_structured_output: bool = True

    # What the guardrail does when the judge is needed but cannot be reached (outage,
    # timeout, rate limit): "open" allows the text and flags the decision as degraded
    # (the public demo), "closed" blocks it (what a production system should use).
    # A judge reply that fails its integrity checks is always treated as UNSAFE.
    judge_failure_mode: Literal["open", "closed"] = "open"
    # How many recent judge verdicts to remember by exact text (0 turns the cache off).
    judge_cache_size: int = 1000

    # RAG demo: the local embedding model (downloaded once, then cached) and how
    # many chunks to retrieve per question.
    rag_embedding_model: str = "BAAI/bge-small-en-v1.5"
    rag_model_cache_dir: str | None = None   # None = fastembed's default cache folder
    rag_top_k: int = 4
    # Where chunk embeddings live: "memory" (NumPy), "pgvector" (Postgres), or "auto",
    # which uses pgvector whenever DATABASE_URL points at Postgres.
    rag_vector_store: Literal["auto", "memory", "pgvector"] = "auto"

    # Host headers the MCP endpoint (/mcp) accepts, comma-separated; ":*" means any
    # port. Add the public host name when deploying (DNS-rebinding protection).
    mcp_allowed_hosts: str = "localhost:*,127.0.0.1:*"

    # CORS origins allowed to call the API (comma-separated in the env var).
    cors_origins: str = "http://localhost:5173"

    @property
    def llm_endpoint(self) -> str:
        """The base URL to call: the configured one, or the provider's official API."""
        if self.llm_base_url:
            return self.llm_base_url.rstrip("/")
        if self.llm_provider == "openai":
            return "https://api.openai.com/v1"
        return "https://api.anthropic.com"

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        """Split the comma-separated CORS origins env var into a clean list."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
