from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str
    direct_database_url: str | None = None
    prod_db_host: str | None = None
    allow_dev_reset: bool = False
    use_null_pool: bool = True
    sim_speed: float = 5.0

    llm_primary_provider: str = "gemini"
    llm_fallback_provider: str = "groq"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_reasoning_effort: str | None = "low"
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"
    mcp_base_url: str | None = None
    use_inprocess_mcp: bool = True
    # Bonus: live city weather context via free Open-Meteo API
    enable_weather_context: bool = True
    # Reads .env locally; on Vercel, real environment variables take precedence.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()