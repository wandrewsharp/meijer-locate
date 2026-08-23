"""Shared provider plumbing: failure modes and request pacing."""

from __future__ import annotations

import random
import threading
import time

__all__ = ["ProviderError", "ProviderUnavailable", "Blocked", "RateLimiter"]


class ProviderError(Exception):
    """A provider could not answer; the caller may try the next one."""


class ProviderUnavailable(ProviderError):
    """This provider isn't usable right now (no recipe, shape changed, ...)."""


class Blocked(ProviderError):
    """Meijer refused the request -- bot wall, 403 or 429."""


class RateLimiter:
    """Keep one polite request per interval across every provider and thread."""

    def __init__(self, min_interval_seconds: float, max_requests: int) -> None:
        self.min_interval = max(0.0, min_interval_seconds)
        self.max_requests = max_requests
        self.count = 0
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            if self.max_requests and self.count >= self.max_requests:
                raise ProviderError(
                    f"request budget of {self.max_requests} reached "
                    f"(raise max_requests in config.toml if this was intentional)"
                )
            gap = time.monotonic() - self._last
            if self._last and gap < self.min_interval:
                time.sleep(self.min_interval - gap + random.uniform(0, 0.25))
            self._last = time.monotonic()
            self.count += 1
