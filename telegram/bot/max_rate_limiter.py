"""Private cross-process MAX request scheduler; never receives API credentials."""
from __future__ import annotations

import asyncio
import os
import re
from collections import Counter, deque
from contextlib import suppress

from aiohttp import web


class Bucket:
    def __init__(self, rate: float = 28.0, background_rate: float = 5.0):
        if not 0 < background_rate <= rate <= 30:
            raise ValueError("Expected 0 < background rate <= total rate <= 30")
        self.interval = 1 / rate
        self.background_interval = 1 / background_rate
        self.queues = {"interactive": deque(), "background": deque()}
        self.wake = asyncio.Event()
        self.next_at = 0.0
        self.background_next_at = 0.0
        self.cooldown_until = 0.0
        self.history = deque()
        self.worker = asyncio.create_task(self.run())

    def enqueue(self, priority: str) -> asyncio.Future:
        if sum(len(q) for q in self.queues.values()) >= 2048:
            raise web.HTTPServiceUnavailable(text="Scheduler queue full")
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.queues[priority].append((future, loop.time()))
        self.wake.set()
        return future

    def cooldown(self, seconds: float) -> None:
        self.cooldown_until = max(self.cooldown_until, asyncio.get_running_loop().time() + seconds)
        self.wake.set()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            self.wake.clear()
            for queue in self.queues.values():
                while queue and queue[0][0].done():
                    queue.popleft()
            priority = ("interactive" if self.queues["interactive"] else
                        "background" if self.queues["background"] else None)
            if priority is None:
                await self.wake.wait()
                continue
            due = max(self.next_at, self.cooldown_until)
            if priority == "background":
                due = max(due, self.background_next_at)
            delay = due - loop.time()
            if delay > 0:
                # New interactive work wakes and supersedes a sleeping broadcast.
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), timeout=delay)
                continue
            future, queued_at = self.queues[priority].popleft()
            if future.done():
                continue
            now = loop.time()
            self.next_at = now + self.interval
            if priority == "background":
                self.background_next_at = now + self.background_interval
            self.history.append((now, priority, now - queued_at))
            while self.history and now - self.history[0][0] > 60:
                self.history.popleft()
            future.set_result(None)

    def snapshot(self) -> dict:
        now = asyncio.get_running_loop().time()
        recent = [entry for entry in self.history if now - entry[0] <= 60]
        counts = Counter(entry[1] for entry in recent)
        waits = sorted(entry[2] for entry in recent if entry[1] == "interactive")
        return {
            "total_rps_limit": 1 / self.interval,
            "background_rps_limit": 1 / self.background_interval,
            "grants_60s": dict(counts),
            "waiting": {name: sum(not item[0].done() for item in queue)
                        for name, queue in self.queues.items()},
            "interactive_wait_p95_ms": round(waits[int((len(waits) - 1) * .95)] * 1000, 1) if waits else 0,
            "cooldown_remaining_s": round(max(0, self.cooldown_until - now), 2),
        }

    async def close(self) -> None:
        self.worker.cancel()
        with suppress(asyncio.CancelledError):
            await self.worker
        for queue in self.queues.values():
            for future, _ in queue:
                future.cancel()


def create_app(rate: float = 28.0, background_rate: float = 5.0) -> web.Application:
    app = web.Application(client_max_size=1024)
    buckets = {}

    async def payload_bucket(request):
        try:
            payload = await request.json()
            key = payload["bucket"]
            if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest() from None
        if key not in buckets:
            if len(buckets) >= 16:
                raise web.HTTPServiceUnavailable()
            buckets[key] = Bucket(rate, background_rate)
        return payload, buckets[key]

    async def acquire(request):
        payload, bucket = await payload_bucket(request)
        priority = payload.get("priority", "interactive")
        if not isinstance(priority, str) or priority not in bucket.queues:
            raise web.HTTPBadRequest()
        future = bucket.enqueue(priority)
        try:
            while not future.done():
                if request.transport is None or request.transport.is_closing():
                    raise web.HTTPServiceUnavailable()
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(future), timeout=.25)
            await future
            return web.json_response({"ok": True})
        finally:
            if not future.done():
                future.cancel()
                bucket.wake.set()

    async def cooldown(request):
        payload, bucket = await payload_bucket(request)
        try:
            seconds = float(payload["seconds"])
            if not 0 <= seconds <= 300:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest() from None
        bucket.cooldown(seconds)
        return web.json_response({"ok": True})

    async def health(request):
        return web.json_response({"status": "ok", "buckets": [b.snapshot() for b in buckets.values()]})

    async def cleanup(application):
        await asyncio.gather(*(b.close() for b in buckets.values()))

    app.router.add_post("/acquire", acquire)
    app.router.add_post("/cooldown", cooldown)
    app.router.add_get("/health", health)
    app.on_cleanup.append(cleanup)
    return app


if __name__ == "__main__":
    web.run_app(create_app(float(os.getenv("MAX_TOTAL_RPS", "28")),
                           float(os.getenv("MAX_BACKGROUND_RPS", "5"))),
                host="0.0.0.0", port=8090, access_log=None)
