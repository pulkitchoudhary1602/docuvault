from urllib.parse import quote

from pydantic import Field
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

    S3_ACCESS_KEY: str  # no default, like SECRET_KEY
    S3_SECRET_KEY: str
    S3_ENDPOINT_URL: str = "http://localhost:9010"
    S3_BUCKET: str = "docuvault"
    S3_REGION: str = "us-east-1"
    MAX_UPLOAD_MB: int = 20

    REDIS_URL: str = "redis://localhost:6380/0"
    MAX_EXTRACTED_PAGES: int = Field(default=2000, gt=0)
    TXT_PAGE_CHARS: int = Field(default=3000, gt=0)

    REDIS_CACHE_URL: str = "redis://localhost:6380/1"  # database 0 is the task queue
    SEARCH_CACHE_TTL_SECONDS: int = Field(default=60, gt=0)

    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    # Requests allowed per window
    UPLOAD_RATE_LIMIT: int = Field(default=10, gt=0)
    SEARCH_RATE_LIMIT: int = Field(default=30, gt=0)
    AUTH_RATE_LIMIT: int = Field(default=10, gt=0)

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
