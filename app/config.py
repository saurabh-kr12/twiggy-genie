from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str
    direct_database_url: str | None = None
    prod_db_host: str | None = None
    allow_dev_reset: bool = False
    use_null_pool: bool = True
    sim_speed: float = 5.0

    # Reads .env locally; on Vercel, real environment variables take precedence.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()