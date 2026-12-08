from typing import Annotated

from pydantic import AfterValidator


def check_text(value: str) -> str:
    """Refuse what Postgres can't store."""
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ValueError("must be valid Unicode") from None
    return value


# For all text from clients
SafeText = Annotated[str, AfterValidator(check_text)]
