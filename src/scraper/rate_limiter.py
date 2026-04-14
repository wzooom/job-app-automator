"""Per-domain rate limiter with exponential backoff and circuit breaker."""

from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from urllib.parse import urlparse


class RateLimiter:
    """Token-bucket rate limiter with per-domain tracking."""

    def __init__(self, delay_min: float = 2.0, delay_max: float = 5.0, max_consecutive_failures: int = 5):
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.max_consecutive_failures = max_consecutive_failures
        self._last_request: dict[str, float] = defaultdict(float)
        self._consecutive_failures: dict[str, int] = defaultdict(int)
        self._circuit_open: set[str] = set()

    def _get_domain(self, url: str) -> str:
        return urlparse(url).netloc

    async def wait(self, url: str):
        """Wait appropriate time before making a request to this domain."""
        domain = self._get_domain(url)

        if domain in self._circuit_open:
            raise CircuitBreakerOpen(f"Circuit breaker open for {domain} — too many consecutive failures")

        now = time.time()
        elapsed = now - self._last_request[domain]
        delay = random.uniform(self.delay_min, self.delay_max)

        if elapsed < delay:
            await asyncio.sleep(delay - elapsed)

        self._last_request[domain] = time.time()

    def record_success(self, url: str):
        """Record a successful request — reset failure counter."""
        domain = self._get_domain(url)
        self._consecutive_failures[domain] = 0

    def record_failure(self, url: str):
        """Record a failed request — increment counter, possibly trip circuit breaker."""
        domain = self._get_domain(url)
        self._consecutive_failures[domain] += 1
        if self._consecutive_failures[domain] >= self.max_consecutive_failures:
            self._circuit_open.add(domain)

    def is_blocked(self, url: str) -> bool:
        """Check if a domain's circuit breaker is open."""
        return self._get_domain(url) in self._circuit_open

    async def wait_with_backoff(self, url: str, attempt: int):
        """Wait with exponential backoff for retries."""
        base_delay = random.uniform(self.delay_min, self.delay_max)
        backoff_delay = base_delay * (2 ** attempt)
        capped = min(backoff_delay, 60.0)
        await asyncio.sleep(capped)


class CircuitBreakerOpen(Exception):
    """Raised when too many consecutive requests to a domain have failed."""
