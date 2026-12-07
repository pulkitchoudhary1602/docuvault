from urllib.parse import quote

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """App settings. Real environment variables win over .env, which wins over these defaults."""

    # extra="ignore": don't fail if .env contains variables not listed below.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_NAME: str = "DocuVault"
    DEBUG: bool = False

    POSTGRES_USER: str = "docuvault"
    POSTGRES_PASSWORD: str = "changeme"
    POSTGRES_DB: str = "docuvault"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5433

    SECRET_KEY: str  # no default: the app refuses to start without it
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30

    @property
    def DATABASE_URL(self) -> str:
        # quote() escapes characters like @ or / that would break the URL.
        user = quote(self.POSTGRES_USER, safe="")
        password = quote(self.POSTGRES_PASSWORD, safe="")
        return (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


settings = Settings()
