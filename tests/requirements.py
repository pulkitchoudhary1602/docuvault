"""For tests that need a program which may not be there, like Postgres."""

import os
from typing import NoReturn

import pytest


def skip_or_fail(reason: str) -> NoReturn:
    """Skip the test. But in CI (GitHub sets CI=true), everything has to be there."""
    if os.environ.get("CI"):
        pytest.fail(f"{reason}. In CI, this test may not be skipped.", pytrace=False)
    pytest.skip(reason)
