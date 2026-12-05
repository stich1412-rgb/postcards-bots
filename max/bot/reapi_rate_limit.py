"""One request budget for image and video calls in this bot process."""
from __future__ import annotations

import asyncio
from collections import deque
import math
import time


class ReAPIRequestLimiter:
    """Limit request starts in a rolling second; never hold a network call."""

    def __init__(self, requests_per_second: int = 15):
        if (isinstance(requests_per_second, bool)
                or not isinstance(requests_per_second, int)
                or requests_per_second < 1):
            raise ValueError("reAPI request limit must be a positive integer")
        self.limit = requests_per_second
        self._starts: deque[float] = deque()
        self._lock = asyncio.Lock()
        self._blocked_until = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._starts and self._starts[0] <= now - 1.0:
                    self._starts.popleft()
                delay = max(0.0, self._blocked_until - now)
                if len(self._starts) >= self.limit:
                    delay = max(delay, self._starts[0] + 1.0 - now)
                if delay <= 0:
                    self._starts.append(now)
                    return
                await asyncio.sleep(delay)

    def defer(self, delay: float) -> None:
        """Share a provider's Retry-After with all callers, without I/O."""
        if math.isfinite(delay) and delay > 0:
            self._blocked_until = max(self._blocked_until, time.monotonic() + delay)
