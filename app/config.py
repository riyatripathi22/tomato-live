from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite+aiosqlite:///./dev.db"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: str = "dev-secret-change-me"
    jwt_expire_minutes: int = 60 * 24
    webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval: bool = False

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()