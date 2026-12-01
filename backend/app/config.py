from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_db_url: str = "sqlite:///./data/querypilot.db"
    encryption_key: str | None = None
    statement_timeout_ms: int = 30000
    cors_origins: list[str] = ["http://localhost:5173"]
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"  # highest free-tier daily quota
    max_result_rows: int = 1000
    max_sql_attempts: int = 3  # first try + 2 error-correction retries
    context_ttl_seconds: int = 600
    # Sample text values (e.g. a few country names) help the model write correct filters,
    # but they are sent to Google. Turn off for sensitive data.
    send_sample_values: bool = True


settings = Settings()
