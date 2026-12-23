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


settings = Settings()