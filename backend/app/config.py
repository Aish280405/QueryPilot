from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_db_url: str = "sqlite:///./data/querypilot.db"
    encryption_key: str | None = None
    statement_timeout_ms: int = 30000
    cors_origins: list[str] = ["http://localhost:5173"]
    gemini_api_key: str | None = None


settings = Settings()
