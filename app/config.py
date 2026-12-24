from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite+aiosqlite:///./dev.db"
    redis_url: str = "memory://"
    jwt_secret: str = "dev-secret-change-me"
    jwt_expire_minutes: int = 60 * 24
    webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval: bool = False
    admin_email: str | None = None
    admin_password: str | None = None
    # AI support (optional). Without a key, /api/support/ask answers from rules over the same real data.
    anthropic_api_key: str | None = None
    llm_model: str = "claude-haiku-5-5"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, url: str) -> str:
        """Accept the URLs that hosting providers hand out (postgres://..., ?sslmode=require)
        and turn them into what SQLAlchemy + asyncpg expect."""
        parts = urlsplit(url)
        if parts.scheme in ("postgres", "postgresql"):
            query = dict(parse_qsl(parts.query))
            if "sslmode" in query:  # asyncpg calls this parameter "ssl"
                query["ssl"] = query.pop("sslmode")
            query.pop("channel_binding", None)  # not understood by asyncpg
            parts = parts._replace(scheme="postgresql+asyncpg", query=urlencode(query))
            return urlunsplit(parts)
        return url


settings = Settings()