from functools import lru_cache
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"
# Explicitly empty means environment-only configuration (CI / secret manager).
_config_file = os.environ.get("FORGE_CONFIG_FILE")
ENV_FILE = DEFAULT_ENV_FILE if _config_file is None else (Path(_config_file) if _config_file else None)
DEFAULT_UPLOAD_BYTES = 48 * 1024 * 1024
# Absolute parser/resource ceiling. Operators may raise the configured budget
# above the historical 48 MiB default for legitimate large statements; ZIP
# member, depth, and expansion bounds remain in scanner intake.
MAX_UPLOAD_BYTES = 256 * 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_prefix="FORGE_",
        extra="ignore",
        case_sensitive=False,
    )

    instance_id: str = ""
    env: str = "development"
    database_url: str
    allowed_origins: str = "http://127.0.0.1:5173,http://localhost:5173"
    timezone: str = "America/New_York"
    request_rate_limit_per_minute: int = 120
    max_upload_bytes: int = DEFAULT_UPLOAD_BYTES
    audit_retention_days: int = 365
    auth_backend: str = "crm"
    background_tasks_enabled: bool = True
    aurora_email_autosync_enabled: bool = False
    aurora_email_campaigns_enabled: bool = False
    storage_backend: str = "local"
    storage_local_root: str = "./data/documents"
    storage_bucket: str = ""
    supabase_url: str = ""
    supabase_service_key: str = ""
    phone_engine_timeout_seconds: float = 30.0
    wa_engine_timeout_seconds: float = 30.0
    whatsapp_sweep_batch_size: int = 5
    whatsapp_profile_recheck_hours: int = 168
    public_base_url: str = ""
    secret_key: str
    session_ttl_hours: int = 12
    session_cookie_secure: bool = True

    @field_validator("env")
    @classmethod
    def validate_environment(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"development", "test", "production"}:
            raise ValueError("FORGE_ENV must be development, test, or production")
        return normalized

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized.startswith("postgresql+asyncpg://"):
            raise ValueError("FORGE_DATABASE_URL must use the postgresql+asyncpg:// prefix")
        parsed = urlparse(normalized.replace("postgresql+asyncpg://", "postgresql://", 1))
        if not parsed.hostname or not parsed.path.strip("/"):
            raise ValueError("FORGE_DATABASE_URL must include a database host and database name")
        return normalized



    @field_validator("request_rate_limit_per_minute")
    @classmethod
    def validate_rate_limit(cls, value: int) -> int:
        if value < 1:
            raise ValueError("FORGE_REQUEST_RATE_LIMIT_PER_MINUTE must be at least 1")
        return value

    @field_validator("max_upload_bytes")
    @classmethod
    def validate_upload_limit(cls, value: int) -> int:
        if not 1 <= value <= MAX_UPLOAD_BYTES:
            raise ValueError(f"FORGE_MAX_UPLOAD_BYTES cannot exceed {MAX_UPLOAD_BYTES} bytes")
        return value


    @field_validator("auth_backend")
    @classmethod
    def validate_auth_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized != "crm":
            raise ValueError("FORGE_AUTH_BACKEND must be crm (alternate login modes have been retired)")
        return normalized

    @field_validator("storage_backend")
    @classmethod
    def validate_storage_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"local", "supabase"}:
            raise ValueError("FORGE_STORAGE_BACKEND must be local or supabase")
        return normalized


    @field_validator("phone_engine_timeout_seconds")
    @classmethod
    def validate_phone_engine_timeout(cls, value: float) -> float:
        if not 1 <= value <= 120:
            raise ValueError("FORGE_PHONE_ENGINE_TIMEOUT_SECONDS must be between 1 and 120")
        return value

    @field_validator("wa_engine_timeout_seconds")
    @classmethod
    def validate_wa_engine_timeout(cls, value: float) -> float:
        if not 1 <= value <= 120:
            raise ValueError("FORGE_WA_ENGINE_TIMEOUT_SECONDS must be between 1 and 120")
        return value

    @field_validator("secret_key")
    @classmethod
    def validate_secret_key(cls, value: str) -> str:
        if len(value.strip()) < 32:
            raise ValueError("FORGE_SECRET_KEY must be at least 32 characters â€” generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\"")
        return value

    @field_validator("session_ttl_hours")
    @classmethod
    def validate_session_ttl(cls, value: int) -> int:
        if not 1 <= value <= 24 * 365:
            raise ValueError("FORGE_SESSION_TTL_HOURS must be between 1 and 8760")
        return value

    @model_validator(mode="after")
    def validate_cross_field_requirements(self) -> "Settings":
        if self.instance_id:
            parsed = urlparse(self.database_url)
            if (not re.fullmatch(r"[a-f0-9]{24}", self.instance_id)
                    or self.env != "development"
                    or self.storage_backend != "local" or parsed.hostname not in {"127.0.0.1", "localhost"}
                    or parsed.path != f"/iphonelink_{self.instance_id}_test"
                    or parsed.username != f"crm_{self.instance_id}" or parsed.query or parsed.fragment):
                raise ValueError("Invalid isolated installation configuration")
        if not self.origin_list:
            raise ValueError("FORGE_ALLOWED_ORIGINS must contain at least one exact origin")
        if any("*" in origin for origin in self.origin_list):
            raise ValueError("FORGE_ALLOWED_ORIGINS cannot contain a wildcard")
        for origin in self.origin_list:
            try:
                parsed = urlparse(origin)
                valid = (parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                         and parsed.username is None and parsed.password is None
                         and not (parsed.path or parsed.params or parsed.query or parsed.fragment)
                         and (parsed.port is None or 1 <= parsed.port <= 65535)
                         and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in origin)
                         and origin == f"{parsed.scheme}://{parsed.netloc}")
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("FORGE_ALLOWED_ORIGINS must contain only exact HTTP(S) origins")
        if self.storage_backend == "supabase":
            if not self.storage_bucket.strip():
                raise ValueError("FORGE_STORAGE_BUCKET is required for Supabase storage")
            if not self.supabase_url.startswith("https://"):
                raise ValueError("FORGE_SUPABASE_URL must be an https URL")
            if len(self.supabase_service_key.strip()) < 20:
                raise ValueError("FORGE_SUPABASE_SERVICE_KEY is required for Supabase storage")
        elif not self.storage_local_root.strip():
            raise ValueError("FORGE_STORAGE_LOCAL_ROOT is required for local storage")
        if self.env == "production" and self.public_base_url and not self.public_base_url.startswith("https://"):
            raise ValueError("FORGE_PUBLIC_BASE_URL must use https when configured")
        if self.env == "production" and not self.session_cookie_secure:
            raise ValueError("Production requires secure session cookies")
        return self

    @property
    def session_cookie_name(self) -> str:
        return f"forge_session_{self.instance_id}" if self.instance_id else "forge_session"

    @property
    def origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
