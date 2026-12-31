"""Application configuration loaded from environment variables."""

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DEV_JWT_PLACEHOLDER = "dev-example-only-set-your-own-private-signing-key"
_REPO_ROOT = Path(__file__).resolve().parents[3]
_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class Settings(BaseSettings):
    """Typed application settings validated via Pydantic."""

    model_config = SettingsConfigDict(
        env_file=(_REPO_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Integration Automation Platform"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_version: str = "0.1.0"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )

    # PostgreSQL connections (runtime uses restricted app_db_user; Alembic uses migrator role)
    app_db_user: str = "iap_app"
    database_url: str = "postgresql+psycopg://iap_app:example_app_pw_replace@127.0.0.1:5432/iap_db"
    migration_database_url: str = (
        "postgresql+psycopg://iap_migrator:example_migrator_replace@127.0.0.1:5432/iap_db"
    )
    test_database_url: str = (
        "postgresql+psycopg://iap_app:example_app_pw_replace@127.0.0.1:5432/iap_test_db"
    )
    test_migration_database_url: str = (
        "postgresql+psycopg://iap_migrator:example_migrator_replace@127.0.0.1:5432/iap_test_db"
    )
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=50)
    db_echo: bool = False

    # Authentication & Security (used starting in Milestone 1.4)
    jwt_secret_key: str = _DEV_JWT_PLACEHOLDER
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_expire_minutes: int = Field(default=60, ge=5, le=1440)

    storage_root: Path = Path("./storage")
    allowed_repo_root: Path = Path("./samples")
    max_doc_upload_bytes: int = Field(default=5_242_880, ge=1024, le=52_428_800)
    max_pdf_upload_bytes: int = Field(default=15_728_640, ge=1024, le=104_857_600)
    max_pdf_pages: int = Field(default=250, ge=1, le=2000)
    max_pdf_page_chars: int = Field(default=50_000, ge=500, le=500_000)
    max_pdf_total_chars: int = Field(default=1_000_000, ge=1_000, le=10_000_000)
    pdf_parse_timeout_seconds: float = Field(default=30.0, ge=0.5, le=300.0)
    pdf_scanned_min_chars_per_page: int = Field(default=30, ge=1, le=500)
    max_postman_folder_depth: int = Field(default=16, ge=2, le=64)
    max_postman_items: int = Field(default=2000, ge=1, le=20000)
    max_markdown_chars: int = Field(default=1_000_000, ge=1_000, le=10_000_000)
    max_html_chars: int = Field(default=2_000_000, ge=1_000, le=20_000_000)
    url_fetch_connect_timeout_seconds: float = Field(default=5.0, ge=0.5, le=30.0)
    url_fetch_read_timeout_seconds: float = Field(default=15.0, ge=0.5, le=120.0)
    url_fetch_max_bytes: int = Field(default=5_242_880, ge=1024, le=52_428_800)
    url_fetch_max_redirects: int = Field(default=3, ge=0, le=5)
    doc_parser_version: str = "docs-1.10"
    max_repo_upload_bytes: int = Field(default=26_214_400, ge=1024, le=104_857_600)
    max_repo_archive_entries: int = Field(default=10_000, ge=5, le=50_000)
    max_repo_extracted_files: int = Field(default=6_000, ge=1, le=20_000)
    max_repo_single_file_bytes: int = Field(default=2_097_152, ge=256, le=20_971_520)
    max_repo_total_uncompressed_bytes: int = Field(default=52_428_800, ge=1024, le=262_144_000)
    max_repo_dir_depth: int = Field(default=16, ge=2, le=64)
    repo_parser_version: str = "php-repo-1.26"
    php_ast_image: str = "iap-php-ast-parser:1.4.1"
    php_validation_timeout_seconds: float = Field(default=60.0, ge=1.0, le=120.0)
    repo_parse_timeout_seconds: float = Field(default=60.0, ge=1.0, le=600.0)
    max_ast_output_bytes: int = Field(default=10_485_760, ge=1024, le=52_428_800)
    max_ast_stderr_bytes: int = Field(default=65_536, ge=512, le=1_048_576)
    max_ast_records_per_file: int = Field(default=2_000, ge=50, le=20_000)
    max_ast_records_total: int = Field(default=50_000, ge=100, le=500_000)
    gap_engine_version: str = "gap-engine-1.3"
    gap_rules_version: str = "gap-rules-1.26"
    ai_provider: Literal["mock", "httpx_openai_compatible", "gemini", "anthropic"] = "mock"
    ai_model: str = "mock-planner-v1"
    ai_endpoint_url: str | None = None
    ai_allowed_endpoint_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    ai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    ai_request_timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    ai_connect_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    ai_max_context_chars: int = Field(default=32_000, ge=2_000, le=200_000)
    ai_max_input_tokens: int = Field(default=8_000, ge=500, le=128_000)
    ai_max_output_tokens: int = Field(default=4_096, ge=256, le=32_000)
    ai_max_response_bytes: int = Field(default=524_288, ge=4_096, le=4_194_304)
    ai_max_validation_attempts: int = Field(default=2, ge=1, le=2)
    ai_review_max_calls: int = Field(default=6, ge=1, le=6)
    ai_review_token_budget: int = Field(default=320_000, ge=1, le=2_000_000)
    ai_input_cost_per_1m_tokens_usd: float | None = Field(default=None, ge=0.0)
    ai_output_cost_per_1m_tokens_usd: float | None = Field(default=None, ge=0.0)

    # Execution Worker settings (Milestone 1.6)
    worker_id: str | None = None
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.05, le=60.0)
    execution_workspace_retention_seconds: int = Field(
        default=72 * 60 * 60, ge=60, le=365 * 24 * 60 * 60
    )
    worker_max_jobs_per_cycle: int = Field(default=5, ge=1, le=50)
    worker_lease_duration_seconds: int = Field(default=30, ge=5, le=3600)
    worker_heartbeat_interval_seconds: float = Field(default=10.0, ge=0.1, le=600.0)
    worker_shutdown_timeout_seconds: float = Field(default=15.0, ge=0.5, le=300.0)
    worker_recovery_batch_size: int = Field(default=10, ge=1, le=100)
    worker_db_pool_size: int = Field(default=2, ge=1, le=20)
    worker_db_max_overflow: int = Field(default=2, ge=0, le=20)

    @field_validator("cors_origins", "ai_allowed_endpoint_hosts", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: Any) -> list[str]:
        """Accept either a JSON array or a comma-separated string list."""
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("JSON list setting must decode to a list.")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        raise ValueError("Setting must be a list or comma-separated string.")

    @field_validator("app_db_user")
    @classmethod
    def validate_app_db_user(cls, value: str) -> str:
        """Ensure PostgreSQL role name is a safe lowercase identifier."""
        if not _PG_IDENT_RE.match(value):
            raise ValueError("APP_DB_USER must match ^[a-z_][a-z0-9_]{0,62}$.")
        return value

    @model_validator(mode="after")
    def validate_security_settings(self) -> "Settings":
        """Reject placeholder or short JWT secrets outside development and test environments."""
        if self.app_env in {"staging", "production"}:
            if self.jwt_secret_key == _DEV_JWT_PLACEHOLDER or len(self.jwt_secret_key) < 32:
                raise ValueError(
                    "JWT_SECRET_KEY must be a strong, non-default secret (>= 32 chars) "
                    "in staging or production."
                )
            if self.debug:
                raise ValueError("DEBUG must be false in staging or production.")
        if self.worker_heartbeat_interval_seconds >= self.worker_lease_duration_seconds:
            raise ValueError(
                "WORKER_HEARTBEAT_INTERVAL_SECONDS must be smaller than "
                "WORKER_LEASE_DURATION_SECONDS."
            )
        if self.ai_connect_timeout_seconds > self.ai_request_timeout_seconds:
            raise ValueError(
                "AI_CONNECT_TIMEOUT_SECONDS must not exceed AI_REQUEST_TIMEOUT_SECONDS."
            )
        if not self.ai_model or not self.ai_model.strip():
            raise ValueError("AI_MODEL must not be empty.")
        if self.ai_provider in {"gemini", "anthropic"}:
            key = self.gemini_api_key if self.ai_provider == "gemini" else self.anthropic_api_key
            if not key or not re.fullmatch(r"[!-~]+", key.get_secret_value()):
                raise ValueError(f"Set a valid {self.ai_provider.upper()}_API_KEY.")
            if (
                not re.fullmatch(
                    ("claude" if self.ai_provider == "anthropic" else "gemini")
                    + r"-[A-Za-z0-9][A-Za-z0-9._-]{0,110}",
                    self.ai_model,
                )
                or key.get_secret_value() in self.ai_model
            ):
                raise ValueError("Set AI_MODEL to a native model ID for the selected provider.")
            if self.ai_endpoint_url:
                raise ValueError("Unset AI_ENDPOINT_URL for native providers.")
        if self.ai_provider == "httpx_openai_compatible":
            if not self.ai_endpoint_url or not self.ai_endpoint_url.strip():
                raise ValueError("AI_ENDPOINT_URL is required when AI_PROVIDER is not 'mock'.")
            from urllib.parse import urlsplit

            parts = urlsplit(self.ai_endpoint_url.strip())
            hostname = (parts.hostname or "").strip().lower().rstrip(".")
            if parts.scheme.lower() != "https" or not hostname:
                raise ValueError("AI_ENDPOINT_URL must be a valid HTTPS URL.")
            if parts.username is not None or parts.password is not None:
                raise ValueError("Credentials inside AI_ENDPOINT_URL are not permitted.")
            if hostname in {
                "localhost",
                "ip6-localhost",
                "ip6-loopback",
                "localhost.localdomain",
                "metadata",
                "metadata.google.internal",
            } or hostname.endswith((".localhost", ".local", ".internal", ".localdomain")):
                raise ValueError("AI_ENDPOINT_URL cannot target localhost or internal hostnames.")
            allowed_hosts = {h.strip().lower().rstrip(".") for h in self.ai_allowed_endpoint_hosts}
            if allowed_hosts and hostname not in allowed_hosts:
                raise ValueError(
                    "AI_ENDPOINT_URL host is not present in AI_ALLOWED_ENDPOINT_HOSTS."
                )
            api_secret = (
                self.ai_api_key.get_secret_value().strip() if self.ai_api_key is not None else ""
            )
            if not api_secret:
                raise ValueError("AI_API_KEY is required when AI_PROVIDER is not 'mock'.")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
