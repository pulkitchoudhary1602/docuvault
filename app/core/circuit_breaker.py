"""Stops calling a service that keeps failing, so that nobody waits for its timeouts."""

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Literal

from app.core import metrics

logger = logging.getLogger(__name__)

State = Literal["closed", "open", "half_open"]


STATE_NUMBERS = {"closed": 0, "half_open": 1, "open": 2}  # for the metric


class CircuitOpenError(Exception):
    """The call was rejected without trying it."""


class CircuitBreaker:
    """
    closed:    calls go through. Too many failures in a row open the circuit.
    open:      calls are rejected, until open_seconds have passed.
    half_open: one call at a time is tried. Success closes the circuit, failure reopens it.

    Only exceptions in failure_types count as failures. Any others say nothing about
    whether the service works.
    """

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int,
        open_seconds: float,
        failure_types: tuple[type[Exception], ...] = (Exception,),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.open_seconds = open_seconds
        self.failure_types = failure_types
        self.clock = clock
        self._lock = threading.Lock()
        self._state: State = "closed"
        self._generation = 0  # goes up with each state change
        self._failures_in_a_row = 0
        self._opened_at = 0.0
        self._trial_running = False
        # Counters, since the start
        self.calls = 0  # includes the rejected ones
        self.failures = 0
        self.short_circuited = 0  # rejected calls
        self._report_state()

    @property
    def state(self) -> State:
        # After open_seconds, this stays "open" until the next call.
        return self._state

    def call(self, function: Callable[..., Any], *args, **kwargs) -> Any:
        with self.attempt():
            return function(*args, **kwargs)

    @contextmanager
    def attempt(self) -> Iterator[None]:
        """Like call(), for a block of code. The block may contain `await`."""
        generation = self._start()
        try:
            yield
        except self.failure_types:
            self._finish(generation, "failure")
            raise
        except BaseException:
            self._finish(generation, "unknown")
            raise
        else:
            self._finish(generation, "success")

    def _start(self) -> int:
        with self._lock:
            self.calls += 1
            if (
                self._state == "open"
                and self.clock() - self._opened_at >= self.open_seconds
            ):
                self._change_state("half_open")
            if self._state == "open" or self._trial_running:
                self.short_circuited += 1
                raise CircuitOpenError(f"The {self.name} circuit is {self._state}")
            self._trial_running = self._state == "half_open"
            return self._generation

    def _finish(
        self, generation: int, result: Literal["success", "failure", "unknown"]
    ) -> None:
        with self._lock:
            if result == "failure":
                self.failures += 1
            # A slow call from before a state change must not affect the new state.
            if generation != self._generation:
                return
            self._trial_running = False
            if result == "success":
                self._failures_in_a_row = 0
                if self._state == "half_open":
                    self._change_state("closed")
            elif result == "failure":
                self._failures_in_a_row += 1
                if (
                    self._state == "half_open"
                    or self._failures_in_a_row >= self.failure_threshold
                ):
                    self._opened_at = self.clock()
                    self._change_state("open")

    def _change_state(self, new_state: State) -> None:
        logger.warning(
            "Circuit %s: %s -> %s (failures in a row: %s)",
            self.name, self._state, new_state, self._failures_in_a_row,
        )
        self._state = new_state
        self._generation += 1
        self._trial_running = False
        metrics.inc(metrics.BREAKER_TRANSITIONS, breaker=self.name, to=new_state)
        self._report_state()

    def _report_state(self) -> None:
        metrics.set_gauge(
            metrics.BREAKER_STATE, STATE_NUMBERS[self._state], breaker=self.name
        )
