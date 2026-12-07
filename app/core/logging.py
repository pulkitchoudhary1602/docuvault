"""Log output, for both the API and the worker. Call configure_logging() at startup."""

import json
import logging
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from app.core.config import settings

# --- Context: request_id and user_id, added to every log line ---

# It holds a dict because dependencies run in other threads, with a copy of the context.
# A new value set there would be lost, but a change to the same dict is visible everywhere.
_context: ContextVar[dict[str, str] | None] = ContextVar("log_context", default=None)


@contextmanager
def log_context(request_id: str) -> Iterator[None]:
    """Inside this block, log lines have this request_id."""
    token = _context.set({"request_id": request_id})
    try:
        yield
    finally:
        _context.reset(token)


def start_log_context(request_id: str | None) -> None:
    """Like log_context, where `with` isn't possible. None ends it."""
    _context.set({"request_id": request_id} if request_id else None)


def get_request_id() -> str | None:
    return (_context.get() or {}).get("request_id")


def set_user_id(user_id: object) -> None:
    context = _context.get()
    if context is not None:
        context["user_id"] = str(user_id)


# --- Redaction: keeping secrets out of the logs ---

REDACTED = "[REDACTED]"

_SENSITIVE = r"password|token|secret|authorization|access_key|signature|credential"
_SENSITIVE_KEY = re.compile(_SENSITIVE, re.IGNORECASE)

_PATTERNS = [
    # The query string of a full URL: presigned URLs give access to a file.
    (re.compile(r"(\w+://[^\s?'\"<>]+)\?[^\s'\"<>]+"), rf"\1?{REDACTED}"),
    # The password in a URL: redis://user:password@host
    (re.compile(r"(\w+://)[^\s/@'\"]+@"), rf"\1{REDACTED}@"),
    (re.compile(r"(\b(?:Bearer|Basic)\s+)[\w.~+/=-]+", re.IGNORECASE), rf"\1{REDACTED}"),
    (re.compile(r"whsec_[\w-]+"), REDACTED),
    # The tokens of public links. The {token} in the route itself may stay.
    (re.compile(r"(/public/links/)[^\s/?'\"{]+"), rf"\1{REDACTED}"),
    (re.compile(r"(?<![\w-])[\w-]{22}\.[\w-]{43}(?![\w-])"), REDACTED),
    # JSON Web Tokens, like our access tokens
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*"), REDACTED),
    # token=abc
    (
        re.compile(rf"([\w-]*(?:{_SENSITIVE})[\w-]*=)[^\s&'\",;)]+", re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
    # "token": "abc"
    (
        re.compile(
            rf"""(['"][\w-]*(?:{_SENSITIVE})[\w-]*['"]\s*:\s*)(?:'[^']*'|"[^"]*")""",
            re.IGNORECASE,
        ),
        rf'\1"{REDACTED}"',
    ),
]


def redact_text(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any, key: str = "") -> Any:
    """Return a copy of the value without secrets."""
    if _SENSITIVE_KEY.search(key):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact(v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(str(value))


# What every log record has. Anything else was passed as `extra`.
_STANDARD_FIELDS = {
    *vars(logging.LogRecord("", 0, "", 0, "", (), None)),
    "message",
    "asctime",
    "taskName",
    "color_message",  # added by uvicorn: the message again, with colors
}


def get_extra(record: logging.LogRecord) -> dict[str, Any]:
    extra = {k: v for k, v in vars(record).items() if k not in _STANDARD_FIELDS}
    if record.name.startswith("celery"):
        extra.pop("data", None)  # the message again, and the task's arguments
    return extra


class ContextFilter(logging.Filter):
    """Adds request_id and user_id."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in (_context.get() or {}).items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


class RedactionFilter(logging.Filter):
    """Removes secrets from the message, the extra fields and the traceback."""

    _formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # the arguments don't fit the message
            message = str(record.msg)
        record.msg, record.args = redact_text(message), None
        for key, value in get_extra(record).items():
            setattr(record, key, redact(value, key))
        if record.exc_info and record.exc_info[0] is not None and not record.exc_text:
            record.exc_text = self._formatter.formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


# --- Output ---


class JsonFormatter(logging.Formatter):
    """One JSON object per line, for log collection systems."""

    def format(self, record: logging.LogRecord) -> str:
        created = datetime.fromtimestamp(record.created, timezone.utc)
        entry = {
            **get_extra(record),
            "timestamp": created.isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_text:
            entry["exception"] = record.exc_text
        elif record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


class ConsoleFormatter(logging.Formatter):
    """For people."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-8s %(name)s: %(message)s")

    def formatMessage(self, record: logging.LogRecord) -> str:
        line = super().formatMessage(record)
        extra = " ".join(f"{k}={v}" for k, v in get_extra(record).items())
        return f"{line}  [{extra}]" if extra else line


class AppHandler(logging.StreamHandler):
    """Writes to standard output. The class identifies our own handler."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)
        self.addFilter(ContextFilter())
        self.addFilter(RedactionFilter())
        self.setFormatter(
            JsonFormatter() if settings.LOG_FORMAT == "json" else ConsoleFormatter()
        )

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout  # it may have been replaced since
        super().emit(record)


def configure_logging() -> None:
    """Can be called more than once."""
    root = logging.getLogger()
    for handler in root.handlers[:]:
        if isinstance(handler, AppHandler):
            root.removeHandler(handler)
    root.addHandler(AppHandler())
    root.setLevel(settings.LOG_LEVEL)

    # Let uvicorn's messages go through our handler instead of its own.
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    # We have our own access log. uvicorn's has full URLs, which may contain secrets.
    logging.getLogger("uvicorn.access").disabled = True
    # These log the URL of every request, including users' webhook URLs.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
