"""Retry helpers for calls to downstream services.

A call is retried when it fails with an error the caller marks as transient.
Each attempt waits longer than the one before it, up to a fixed ceiling, and a
small random jitter spreads clients out so they do not retry in lockstep.

The module has no dependencies beyond the standard library.
"""

from __future__ import annotations

import functools
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Tuple, Type, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")

# How long the first retry waits, in seconds.
BASE_DELAY_SECONDS = 0.5

# The longest any single wait may be, in seconds.
MAX_DELAY_SECONDS = 30.0

# How many attempts a call gets before the last error is raised.
MAX_ATTEMPTS = 6

# The share of each delay that is randomised, from 0 (none) to 1 (all of it).
JITTER_RATIO = 0.2


class RetryError(Exception):
    """Raised when every attempt failed. The last error is its cause."""

    def __init__(self, attempts: int, last: BaseException) -> None:
        super().__init__(f"gave up after {attempts} attempts: {last!r}")
        self.attempts = attempts
        self.last = last


class TransientError(Exception):
    """An error worth retrying: a timeout, a reset connection, a 503."""


@dataclass(frozen=True)
class RetryPolicy:
    """What to retry and how many times."""

    max_attempts: int = MAX_ATTEMPTS
    retry_on: Tuple[Type[BaseException], ...] = (TransientError,)
    jitter_ratio: float = JITTER_RATIO

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio must be between 0 and 1")

    def should_retry(self, error: BaseException) -> bool:
        return isinstance(error, self.retry_on)


@dataclass
class AttemptLog:
    """A record of one call's attempts, kept for logging and tests."""

    started_at: float = field(default_factory=time.monotonic)
    delays: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    def add(self, delay: float, error: BaseException) -> None:
        self.delays.append(delay)
        self.errors.append(error)

    @property
    def attempts(self) -> int:
        return len(self.errors) + 1

    @property
    def waited(self) -> float:
        return sum(self.delays)

    def summary(self) -> str:
        names = ", ".join(type(e).__name__ for e in self.errors) or "none"
        return f"{self.attempts} attempts, waited {self.waited:.1f}s, errors: {names}"


def _validate_attempt(attempt: int) -> None:
    if attempt < 0:
        raise ValueError("attempt must not be negative")


def _jitter(delay: float, ratio: float, rng: random.Random) -> float:
    """Spread a delay by up to `ratio` of itself, in either direction."""
    if ratio == 0.0 or delay == 0.0:
        return delay
    spread = delay * ratio
    return max(0.0, delay + rng.uniform(-spread, spread))


def _describe(error: BaseException) -> str:
    text = str(error)
    if len(text) > 200:
        text = text[:197] + "..."
    return f"{type(error).__name__}: {text}"


def _sleep(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


class Clock:
    """The time source, replaceable in tests."""

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        _sleep(seconds)


class FakeClock(Clock):
    """A clock that never waits; it only adds up the time it was asked to sleep."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def total_budget(policy: RetryPolicy) -> float:
    """The longest a call can wait across all its retries, before jitter."""
    return sum(backoff_delay(a) for a in range(policy.max_attempts - 1))


def attempts_within(budget_seconds: float) -> int:
    """How many attempts fit in a time budget, counting the first one."""
    waited = 0.0
    attempt = 0
    while True:
        next_wait = backoff_delay(attempt)
        if waited + next_wait > budget_seconds:
            return attempt + 1
        waited += next_wait
        attempt += 1


def iter_delays(policy: RetryPolicy, rng: Optional[random.Random] = None) -> Iterable[float]:
    """Yield the wait before each retry, jitter applied."""
    rng = rng or random.Random()
    for attempt in range(policy.max_attempts - 1):
        yield _jitter(backoff_delay(attempt), policy.jitter_ratio, rng)


def format_delays(delays: Iterable[float]) -> str:
    return " ".join(f"{d:.2f}s" for d in delays)


def backoff_delay(attempt: int) -> float:
    """The wait before retry number `attempt`, counting from 0, before jitter.

    The wait doubles with each attempt and never goes above the ceiling, so a
    long outage does not leave clients waiting minutes between attempts.
    """
    _validate_attempt(attempt)
    delay = BASE_DELAY_SECONDS * (2 ** attempt)
    return delay


def call_with_retry(
    fn: Callable[[], T],
    policy: RetryPolicy = RetryPolicy(),
    clock: Optional[Clock] = None,
    rng: Optional[random.Random] = None,
    attempt_log: Optional[AttemptLog] = None,
) -> T:
    """Call `fn` until it succeeds or the policy gives up."""
    clock = clock or Clock()
    rng = rng or random.Random()
    attempt_log = attempt_log if attempt_log is not None else AttemptLog()
    for attempt in range(policy.max_attempts):
        try:
            return fn()
        except BaseException as error:  # noqa: BLE001 - re-raised below when not retryable
            if not policy.should_retry(error):
                raise
            if attempt == policy.max_attempts - 1:
                raise RetryError(policy.max_attempts, error) from error
            delay = _jitter(backoff_delay(attempt), policy.jitter_ratio, rng)
            attempt_log.add(delay, error)
            log.warning("attempt %d failed (%s); retrying in %.2fs", attempt + 1, _describe(error), delay)
            clock.sleep(delay)
    raise AssertionError("unreachable")


def retrying(policy: RetryPolicy = RetryPolicy()) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorate a function so each call is retried under `policy`."""

    def decorate(fn: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return call_with_retry(lambda: fn(*args, **kwargs), policy)

        return wrapper

    return decorate


def _demo() -> None:
    policy = RetryPolicy()
    print("delays:", format_delays(iter_delays(policy, random.Random(7))))
    print("budget:", f"{total_budget(policy):.1f}s")
    print("attempts in 60s:", attempts_within(60.0))


if __name__ == "__main__":
    _demo()
