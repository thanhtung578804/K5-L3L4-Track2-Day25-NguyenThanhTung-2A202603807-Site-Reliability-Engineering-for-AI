"""Gateway reliability policy — THIS is the file you edit (Parts B and C).

The frozen gateway (vlab/gateway.py) imports this module and calls the hooks
below on every request. The starter version runs, but it is naive on purpose:
no retry, no circuit breaker, no per-tenant limit, no load shedding. Measure
it first (`make baseline`, `make chaos`), then improve one hook at a time and
measure again. Keep every change you can justify with a number.

Rules: standard library only; do not import from vlab/; keep hook signatures.
"""
from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",  # smaller/faster fallback model on outage
    "max_attempts": 3,               # total tries per model (1 = no retry)
    "request_timeout_s": 10.0,       # per provider call
    "max_inflight": 12,              # gateway concurrency cap (C): 6 slots + 6 queue
    "tenant_rate_per_s": 9.5,        # token-bucket refill per tenant, requests/s (C)
    "tenant_burst": 14,              # token-bucket capacity per tenant (C)
    "breaker_failure_threshold": 5,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 2.0,          # how long the breaker stays open (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})


def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Seconds to wait before retry number `attempt` (1 = first retry).

    Exponential backoff with full jitter: U(0, min(cap, base * 2^(attempt-1))).
    Honours provider `retry-after` on 429 (with small jitter and a safety cap)
    so we do not hammer a rate-limited bucket, while keeping normal 5xx retries
    bounded so they fit within the 800 ms TTFT SLO.
    """
    if retry_after_s is not None and retry_after_s > 0:
        return min(float(retry_after_s), 1.5) + rng.uniform(0.0, 0.05)
    base = 0.05
    cap = 0.40
    ceiling = min(cap, base * (2 ** max(0, attempt - 1)))
    return rng.uniform(0.0, ceiling)


def is_retryable(status: int) -> bool:
    """Retry only transient server/rate-limit errors; never retry 4xx client errors."""
    return status in RETRYABLE_STATUSES


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """Thread-safe 3-state circuit breaker:
    closed -> open after `failure_threshold` consecutive failures
    -> half-open after `reset_s` (allow a single probe)
    -> closed on probe success, or back to open on probe failure.
    """

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = max(1, int(failure_threshold))
        self.reset_s = float(reset_s)
        self.state = "closed"
        self.failures = 0
        self.opened_at = 0.0
        self.probe_in_flight = False
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if self.state == "closed":
                return True
            if self.state == "open":
                if now() - self.opened_at >= self.reset_s:
                    self.state = "half-open"
                    self.probe_in_flight = True
                    return True
                return False
            # half-open: let only one probe through at a time
            if not self.probe_in_flight:
                self.probe_in_flight = True
                return True
            return False

    def record(self, success: bool) -> None:
        with self.lock:
            if success:
                self.state = "closed"
                self.failures = 0
                self.probe_in_flight = False
            else:
                if self.state == "half-open":
                    self.state = "open"
                    self.opened_at = now()
                    self.probe_in_flight = False
                else:
                    self.failures += 1
                    if self.failures >= self.failure_threshold:
                        self.state = "open"
                        self.opened_at = now()
                        self.probe_in_flight = False


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Thread-safe requests-per-second token bucket for one tenant.
    Refills `rate_per_s` tokens/s up to `burst`; takes 1 token per request.
    """

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = float(rate_per_s)
        self.burst = float(burst)
        self.tokens = float(burst)
        self.last_refill = now()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            t = now()
            elapsed = max(0.0, t - self.last_refill)
            self.tokens = min(self.burst, self.tokens + elapsed * self.rate_per_s)
            self.last_refill = t
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            return False


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Fail-fast with 503 when queueing would breach the 800 ms TTFT SLO."""
    if inflight >= int(CONFIG["max_inflight"]):
        return True
    if recent_p95_ttft_ms is not None and recent_p95_ttft_ms > 650.0 and inflight >= 7:
        return True
    return False


def now() -> float:
    return time.monotonic()
