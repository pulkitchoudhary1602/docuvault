"""Runs things that may hang, without hanging."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

Result = TypeVar("Result")

_executors: dict[str, ThreadPoolExecutor] = {}


async def run_with_deadline(
    name: str, function: Callable[[], Result], seconds: float
) -> Result:
    """Run the function in a thread. Raises TimeoutError if it takes too long.

    It can't be stopped, so it may keep its thread busy for longer. That's why each name has a
    thread of its own: whatever hangs can't hold up the others, or the requests. Until it ends,
    further calls with the same name time out too.
    """
    if name not in _executors:
        _executors[name] = ThreadPoolExecutor(1, thread_name_prefix=name)
    async with asyncio.timeout(seconds):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executors[name], function)
