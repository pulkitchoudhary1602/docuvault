from typing import Annotated, Literal, Self
from urllib.parse import quote, urlsplit

from pydantic import BeforeValidator, Field, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def split_commas(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


def to_upper(value: object) -> object:
    return value.upper() if isinstance(value, str) else value


def strip(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


def empty_to_none(value: object) -> object:
    return None if value == "" else value


class Settings(BaseSettings):
    """App settings. Real environment variables win over .env, which wins over these defaults."""

    # extra="ignore": don't fail if .env contains variables not listed below.
    # hide_input_in_errors: error messages would otherwise contain the secrets below.
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    APP_NAME: str = "DocuVault"
    APP_ENV: Literal["development", "production"] = "development"
    DEBUG: bool = False
    LOG_LEVEL: Annotated[
        Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        BeforeValidator(to_upper),
    ] = "INFO"
    LOG_FORMAT: Literal["console", "json"] = "console"
    # Websites that may call the API from a browser, separated by commas.
    # NoDecode: otherwise pydantic would expect JSON.
    CORS_ORIGINS: Annotated[list[str], NoDecode, BeforeValidator(split_commas)] = []
    # /docs, /redoc, /openapi.json and /demo. None: only in development
    ENABLE_DOCS: Annotated[bool | None, BeforeValidator(empty_to_none)] = None
    READINESS_CACHE_SECONDS: float = Field(default=3, ge=0)
    MAX_REQUEST_BODY_BYTES: int = Field(default=1024 * 1024, gt=0)  # except uploads
    # Requests at the same time, and how long the others wait. See request_slots.py.
    MAX_CONCURRENT_REQUESTS: int = Field(default=30, gt=0, le=35)
    REQUEST_QUEUE_TIMEOUT_SECONDS: float = Field(default=3, gt=0)
    SHUTDOWN_GRACE_SECONDS: float = Field(default=10, gt=0)

    POSTGRES_USER: str = "docuvault"
    POSTGRES_PASSWORD: str = "changeme"
    POSTGRES_DB: str = "docuvault"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5433
    DB_POOL_SIZE: int = Field(default=5, gt=0)  # connections to keep open
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0)  # extra ones when it's busy
    DB_POOL_TIMEOUT_SECONDS: float = Field(default=3, gt=0)  # waiting for one
    DB_CONNECT_TIMEOUT_SECONDS: int = Field(default=3, ge=2)  # 2 is Postgres' minimum
    # Before a connection is used, Postgres must show that it's still there
    DB_PING_TIMEOUT_SECONDS: float = Field(default=2, gt=0)
    # How long a query may take
    DB_STATEMENT_TIMEOUT_MS: int = Field(default=15000, gt=0)
    DB_WORKER_STATEMENT_TIMEOUT_MS: int = Field(default=60000, gt=0)
    DB_POOL_RECYCLE_SECONDS: int = Field(default=1800, gt=0)  # replace older ones

    SECRET_KEY: str  # no default: the app refuses to start without it
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30

    # If set, only people who know it can register.
    REGISTRATION_INVITE_CODE: Annotated[str, BeforeValidator(strip)] = ""

    S3_ACCESS_KEY: str  # no default, like SECRET_KEY
    S3_SECRET_KEY: str
    S3_ENDPOINT_URL: str = "http://localhost:9010"
    # How browsers reach storage, if that's different. Used for download URLs.
    S3_PUBLIC_ENDPOINT_URL: Annotated[str | None, BeforeValidator(empty_to_none)] = None
    S3_BUCKET: str = "docuvault"
    S3_REGION: str = "us-east-1"
    S3_CONNECT_TIMEOUT_SECONDS: float = Field(default=3, gt=0)
    S3_READ_TIMEOUT_SECONDS: float = Field(default=10, gt=0)  # waiting for more data
    S3_MAX_ATTEMPTS: int = Field(default=2, gt=0)
    MAX_UPLOAD_MB: int = 20
    # All documents of a user together. 0 means no limit.
    USER_STORAGE_QUOTA_MB: int = Field(default=0, ge=0)

    # For all Redis URLs that don't contain a password. Use redis_url and redis_cache_url!
    REDIS_PASSWORD: str = ""
    REDIS_URL: str = "redis://localhost:6380/0"
    # For connecting to the task queue, and for each answer. Workers wait 1 second for tasks.
    CELERY_BROKER_TIMEOUT_SECONDS: float = Field(default=2, gt=1)
    CELERY_TASK_SOFT_TIME_LIMIT: int = Field(default=120, gt=0)  # seconds
    CELERY_TASK_TIME_LIMIT: int = Field(default=150, gt=0)
    MAX_EXTRACTED_PAGES: int = Field(default=2000, gt=0)
    TXT_PAGE_CHARS: int = Field(default=3000, gt=0)
    EXTRACTION_TIMEOUT_SECONDS: float = Field(default=90, gt=0)  # without OCR
    # DOCX files are zip files. These limits are for what they unpack to.
    DOCX_MAX_ENTRIES: int = Field(default=1000, gt=0)
    DOCX_MAX_UNCOMPRESSED_BYTES: int = Field(default=100 * 1024 * 1024, gt=0)
    DOCX_MAX_PART_BYTES: int = Field(default=50 * 1024 * 1024, gt=0)
    DOCX_MAX_COMPRESSION_RATIO: float = Field(default=100, gt=0)

    # OCR: reading the text of scanned PDFs, with Tesseract
    OCR_ENABLED: bool = True
    TESSERACT_CMD: str = Field(default="tesseract", min_length=1)
    # The pattern makes sure that Tesseract can't mistake it for an option.
    OCR_LANGUAGES: str = Field(default="eng", pattern=r"^\w+(\+\w+)*$")
    OCR_DPI: int = Field(default=200, ge=50, le=600)
    OCR_MAX_PAGES: int = Field(default=30, gt=0)
    OCR_PAGE_TIMEOUT_SECONDS: float = Field(default=60, gt=0)
    OCR_TOTAL_TIMEOUT_SECONDS: int = Field(default=240, gt=0)
    # A page with fewer characters is treated as an image
    OCR_MIN_PAGE_CHARS: int = Field(default=20, ge=0)
    # Clean up photos and bad scans, and try several ways to read them
    OCR_PREPROCESS: bool = True
    OCR_TARGET_DPI: int = Field(default=300, ge=100, le=600)
    OCR_MIN_CONFIDENCE: float = Field(default=40, ge=0, le=100)  # of a word
    # However many: all together, they have OCR_TOTAL_TIMEOUT_SECONDS.
    OCR_MAX_ATTEMPTS_PER_PAGE: int = Field(default=3, ge=1, le=4)

    REDIS_CACHE_URL: str = "redis://localhost:6380/1"  # database 0 is the task queue
    # For connecting and for each answer. Not for the task queue.
    REDIS_SOCKET_TIMEOUT_SECONDS: float = Field(default=0.5, gt=0)
    # After this many failures in a row, don't try Redis for a while
    REDIS_BREAKER_FAILURE_THRESHOLD: int = Field(default=5, gt=0)
    REDIS_BREAKER_OPEN_SECONDS: float = Field(default=30, gt=0)
    SEARCH_CACHE_TTL_SECONDS: int = Field(default=60, gt=0)

    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    # Requests allowed per window
    UPLOAD_RATE_LIMIT: int = Field(default=10, gt=0)
    SEARCH_RATE_LIMIT: int = Field(default=30, gt=0)
    AUTH_RATE_LIMIT: int = Field(default=10, gt=0)
    REPROCESS_RATE_LIMIT: int = Field(default=10, gt=0)
    SHARE_RATE_LIMIT: int = Field(default=30, gt=0)
    WEBHOOK_RATE_LIMIT: int = Field(default=10, gt=0)
    WEBHOOK_SEND_RATE_LIMIT: int = Field(default=10, gt=0)  # test and redeliver
    ACTIVITY_RATE_LIMIT: int = Field(default=60, gt=0)
    PUBLIC_LINK_RATE_LIMIT: int = Field(default=60, gt=0)
    PUBLIC_LINK_FAILURE_LIMIT: int = Field(default=10, gt=0)  # wrong links

    # Failed logins per account, whatever the IP address. This has its own window.
    LOGIN_ACCOUNT_MAX_FAILURES: int = Field(default=10, gt=0)
    LOGIN_ACCOUNT_WINDOW_SECONDS: int = Field(default=900, gt=0)

    WEBHOOK_CONNECT_TIMEOUT_SECONDS: float = Field(default=3, gt=0)
    WEBHOOK_TIMEOUT_SECONDS: float = Field(default=5, gt=0)  # waiting for more data
    # For the whole attempt. Well below CLAIM_SECONDS in app/tasks/webhooks.py.
    WEBHOOK_TOTAL_TIMEOUT_SECONDS: float = Field(default=10, gt=0, le=45)
    WEBHOOK_MAX_ATTEMPTS: int = Field(default=6, gt=0, le=20)
    # Wait this long after the 1st, 2nd, 3rd... failed attempt
    WEBHOOK_RETRY_DELAYS_SECONDS: list[int] = Field(
        default=[30, 120, 600, 3600, 21600], min_length=1
    )
    WEBHOOK_DISABLE_AFTER_FAILURES: int = Field(default=10, gt=0)
    WEBHOOK_MAX_ENDPOINTS_PER_USER: int = Field(default=5, gt=0)
    # Only for development: lets webhooks reach localhost, also without https
    WEBHOOK_ALLOW_PRIVATE_NETWORKS: bool = False
    WEBHOOK_DELIVERY_RETENTION_DAYS: int = Field(default=30, ge=0, le=36500)  # 0: forever
    WEBHOOK_SIGNATURE_TOLERANCE_SECONDS: int = Field(default=300, gt=0)

    # Sweepers: periodic jobs that pick up lost work
    SWEEPER_INTERVAL_SECONDS: int = Field(default=60, gt=0)
    SWEEPER_BATCH_SIZE: int = Field(default=100, gt=0)
    # A new delivery counts as lost after this time
    WEBHOOK_PENDING_GRACE_SECONDS: int = Field(default=120, gt=0)
    # How long a claimed delivery is reserved, and how late a retry counts as lost
    WEBHOOK_LEASE_SECONDS: int = Field(default=300, gt=0)
    # Counted from when a worker started on the document
    DOCUMENT_STUCK_SECONDS: int = Field(default=900, gt=0)
    # After waiting this long for a worker, the task counts as lost
    DOCUMENT_QUEUE_WAIT_SECONDS: int = Field(default=1800, gt=0)
    DOCUMENT_MAX_REQUEUES: int = Field(default=3, ge=0)
    DOCUMENT_FAIL_AFTER_SECONDS: int = Field(default=3600, gt=0)
    METRICS_ENABLED: bool = True
    METRICS_TOKEN: str | None = None  # if set, /metrics requires it
    METRICS_WORKER_HOST: str = "127.0.0.1"
    METRICS_WORKER_PORT: int = Field(default=9101, gt=0, le=65535)
    # 0 means forever
    AUDIT_RETENTION_DAYS: int = Field(default=365, ge=0, le=36500)

    @model_validator(mode="after")
    def check_timeouts(self) -> Self:
        problem = find_timeout_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    @property
    def docs_enabled(self) -> bool:
        if self.ENABLE_DOCS is None:
            return self.APP_ENV != "production"
        return self.ENABLE_DOCS

    @property
    def redis_url(self) -> str:
        return add_redis_password(self.REDIS_URL, self.REDIS_PASSWORD)

    @property
    def redis_cache_url(self) -> str:
        return add_redis_password(self.REDIS_CACHE_URL, self.REDIS_PASSWORD)

    @property
    def DATABASE_URL(self) -> str:
        # quote() escapes characters like @ or / that would break the URL.
        user = quote(self.POSTGRES_USER, safe="")
        password = quote(self.POSTGRES_PASSWORD, safe="")
        return (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


def add_redis_password(url: str, password: str) -> str:
    parts = urlsplit(url)
    if not password or parts.password:
        return url
    user, _, host = parts.netloc.rpartition("@")
    user = user.removesuffix(":")
    netloc = f"{user}:{quote(password, safe='')}@{host}"
    return parts._replace(netloc=netloc).geturl()


def find_timeout_problem(settings: Settings) -> str | None:
    """Processing must end long before the sweeper takes the document for stuck.

    The rest of the time is for the download and saving.
    """
    if (
        settings.OCR_ENABLED
        and 2 * settings.OCR_TOTAL_TIMEOUT_SECONDS > settings.DOCUMENT_STUCK_SECONDS
    ):
        return "OCR_TOTAL_TIMEOUT_SECONDS must be at most half of DOCUMENT_STUCK_SECONDS"
    seconds = settings.EXTRACTION_TIMEOUT_SECONDS
    if settings.OCR_ENABLED:
        seconds += settings.OCR_TOTAL_TIMEOUT_SECONDS
    if seconds > 0.75 * settings.DOCUMENT_STUCK_SECONDS:
        return (
            "EXTRACTION_TIMEOUT_SECONDS plus OCR_TOTAL_TIMEOUT_SECONDS must be at most "
            "three quarters of DOCUMENT_STUCK_SECONDS"
        )
    # When Celery kills the task. See app/tasks/documents.py.
    seconds = settings.CELERY_TASK_TIME_LIMIT
    if settings.OCR_ENABLED:
        seconds += settings.OCR_TOTAL_TIMEOUT_SECONDS
    if seconds >= settings.DOCUMENT_STUCK_SECONDS:
        return (
            "CELERY_TASK_TIME_LIMIT plus OCR_TOTAL_TIMEOUT_SECONDS must be less than "
            "DOCUMENT_STUCK_SECONDS"
        )
    return None


MAX_WAIT_SECONDS = 30


def find_wait_problem(settings: Settings) -> str | None:
    """When the database hangs, requests must fail before clients and proxies give up."""
    names = (
        "REQUEST_QUEUE_TIMEOUT_SECONDS",
        "DB_POOL_TIMEOUT_SECONDS",
        "DB_PING_TIMEOUT_SECONDS",
        "DB_CONNECT_TIMEOUT_SECONDS",
    )
    if sum(getattr(settings, name) for name in names) > MAX_WAIT_SECONDS:
        return f"{' plus '.join(names)} must be at most {MAX_WAIT_SECONDS}"
    return None


class InsecureSettingsError(Exception):
    """The settings are not safe for production."""


# A secret must not contain any of these, in upper or lower case.
PLACEHOLDERS = (
    "changeme", "change-me", "change_me", "replace-me", "replace_me", "replaceme",
    "password", "secret", "example", "placeholder", "your-", "your_", "<", "todo",
    "minioadmin", "rustfsadmin",
)

MIN_SECRET_LENGTHS = {
    "SECRET_KEY": 32,
    "POSTGRES_PASSWORD": 12,
    "REDIS_PASSWORD": 16,
    "S3_ACCESS_KEY": 8,
    "S3_SECRET_KEY": 12,
    "METRICS_TOKEN": 24,
}

MIN_INVITE_CODE_LENGTH = 8

ALLOWED_ALGORITHMS = ("HS256", "HS384", "HS512")


def find_secret_problem(name: str, value: str) -> str | None:
    minimum = MIN_SECRET_LENGTHS[name]
    if len(value.strip()) < minimum:
        return f"{name} must have at least {minimum} characters"
    if any(word in value.lower() for word in PLACEHOLDERS):
        return f"{name} looks like a placeholder"
    return None


def validate_production_settings(settings: Settings) -> None:
    """In production, raise InsecureSettingsError if any setting is unsafe.

    The message names the settings, but never contains their values.
    """
    if settings.APP_ENV != "production":
        return
    problems = []
    for name in MIN_SECRET_LENGTHS:
        if name == "METRICS_TOKEN" and not settings.METRICS_ENABLED:
            continue
        problem = find_secret_problem(name, getattr(settings, name) or "")
        if problem:
            problems.append(problem)
    if 0 < len(settings.REGISTRATION_INVITE_CODE) < MIN_INVITE_CODE_LENGTH:
        problems.append(
            f"REGISTRATION_INVITE_CODE must have at least {MIN_INVITE_CODE_LENGTH} characters"
        )
    if settings.ALGORITHM not in ALLOWED_ALGORITHMS:
        problems.append("ALGORITHM must be " + " or ".join(ALLOWED_ALGORITHMS))
    if settings.DEBUG:
        problems.append("DEBUG must be false")
    if settings.WEBHOOK_ALLOW_PRIVATE_NETWORKS:
        problems.append("WEBHOOK_ALLOW_PRIVATE_NETWORKS must be false")
    if not settings.RATE_LIMIT_ENABLED:
        problems.append("RATE_LIMIT_ENABLED must be true")
    timeout_problem = find_timeout_problem(settings)
    if timeout_problem:
        problems.append(timeout_problem)
    wait_problem = find_wait_problem(settings)
    if wait_problem:
        problems.append(wait_problem)
    if problems:
        raise InsecureSettingsError(
            "Not safe for APP_ENV=production: " + "; ".join(problems)
        )


settings = Settings()
