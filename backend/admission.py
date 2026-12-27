"""Bounded ingress admission and retry-storm guard for synthetic Chaos execution."""
from __future__ import annotations

import math
import os
import random
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}.")
    return value


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    value = float(raw)
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be finite and >= {minimum}.")
    return value


@dataclass(frozen=True)
class RetryDecision:
    allowed: bool
    attempts: int
    retry_after_seconds: int
    backoff_seconds: float


class AdmissionController:
    """Enforce a hard WIP cap and bounded per-fingerprint retry budget.

    Never buffers excess requests in an unbounded queue; overload fails fast
    with a jittered Retry-After hint.
    """

    def __init__(
        self,
        *,
        max_in_flight: int = 32,
        max_retries_per_fingerprint: int = 8,
        base_backoff_seconds: float = 0.25,
        max_backoff_seconds: float = 5.0,
        retry_window_seconds: float = 60.0,
        max_tracked_fingerprints: int = 1024,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be >= 1.")
        if max_retries_per_fingerprint < 0:
            raise ValueError("max_retries_per_fingerprint must be >= 0.")
        if max_tracked_fingerprints < 1:
            raise ValueError("max_tracked_fingerprints must be >= 1.")
        if retry_window_seconds <= 0:
            raise ValueError("retry_window_seconds must be > 0.")
        if base_backoff_seconds < 0 or max_backoff_seconds < base_backoff_seconds:
            raise ValueError("Invalid backoff bounds.")

        self.max_in_flight = max_in_flight
        self.max_retries_per_fingerprint = max_retries_per_fingerprint
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.retry_window_seconds = retry_window_seconds
        self.max_tracked_fingerprints = max_tracked_fingerprints
        self._clock = clock
        self._rng = rng if rng is not None else random.Random()
        self._lock = threading.Lock()
        self._in_flight = 0
        self._shed_total = 0
        self._retry_limited_total = 0
        # fingerprint -> (window_started_at, duplicate_retry_count)
        self._retries: OrderedDict[str, tuple[float, int]] = OrderedDict()

    @classmethod
    def from_env(cls) -> "AdmissionController":
        return cls(
            max_in_flight=_env_int("KALKI_MAX_IN_FLIGHT", 32, minimum=1),
            max_retries_per_fingerprint=_env_int("KALKI_MAX_RETRIES_PER_KEY", 8, minimum=0),
            base_backoff_seconds=_env_float("KALKI_RETRY_BACKOFF_BASE_SECONDS", 0.25, minimum=0.0),
            max_backoff_seconds=_env_float("KALKI_RETRY_BACKOFF_MAX_SECONDS", 5.0, minimum=0.0),
            retry_window_seconds=_env_float("KALKI_RETRY_WINDOW_SECONDS", 60.0, minimum=0.001),
            max_tracked_fingerprints=_env_int("KALKI_MAX_TRACKED_FINGERPRINTS", 1024, minimum=1),
        )

    @property
    def in_flight(self) -> int:
        with self._lock:
            return self._in_flight

    @property
    def shed_total(self) -> int:
        with self._lock:
            return self._shed_total

    @property
    def retry_limited_total(self) -> int:
        with self._lock:
            return self._retry_limited_total

    @property
    def tracked_fingerprints(self) -> int:
        with self._lock:
            return len(self._retries)

    def full_jitter_backoff(self, attempt: int) -> float:
        """AWS-style full jitter: uniform(0, min(cap, base * 2^(attempt - 1)))."""
        exponent = max(0, attempt - 1)
        ceiling = min(self.max_backoff_seconds, self.base_backoff_seconds * (2 ** exponent))
        if ceiling <= 0:
            return 0.0
        return self._rng.uniform(0.0, ceiling)

    def try_acquire(self) -> tuple[bool, int]:
        """Acquire one WIP slot immediately without queueing."""
        with self._lock:
            if self._in_flight >= self.max_in_flight:
                self._shed_total += 1
                backoff = self.full_jitter_backoff(1)
                return False, max(1, math.ceil(backoff))
            self._in_flight += 1
            return True, 0

    def release(self) -> None:
        with self._lock:
            if self._in_flight > 0:
                self._in_flight -= 1

    def record_duplicate_retry(self, fingerprint: str) -> RetryDecision:
        """Record a duplicate retry for a fingerprint and enforce retry budget."""
        now = self._clock()
        with self._lock:
            self._prune_expired(now)
            existing = self._retries.get(fingerprint)
            if existing is None or now - existing[0] >= self.retry_window_seconds:
                count = 1
                started_at = now
            else:
                started_at, prev_count = existing
                count = prev_count + 1
            self._retries[fingerprint] = (started_at, count)
            self._retries.move_to_end(fingerprint)
            while len(self._retries) > self.max_tracked_fingerprints:
                self._retries.popitem(last=False)

            backoff = self.full_jitter_backoff(count)
            retry_after = max(1, math.ceil(backoff))
            allowed = count <= self.max_retries_per_fingerprint
            if not allowed:
                self._retry_limited_total += 1
            return RetryDecision(
                allowed=allowed,
                attempts=count,
                retry_after_seconds=retry_after,
                backoff_seconds=backoff,
            )

    def _prune_expired(self, now: float) -> None:
        stale_keys = [
            fp
            for fp, (started_at, _) in self._retries.items()
            if now - started_at >= self.retry_window_seconds
        ]
        for fp in stale_keys:
            self._retries.pop(fp, None)
