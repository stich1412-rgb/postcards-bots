"""Small, deliberately narrow admission guard for repeated MAX menu callbacks.

Payments, messages, photos and callbacks which can start work are never gated here.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Callable


NAVIGATION = frozenset({"create_card", "referral", "balance", "support", "main_menu"})
SUBSCRIPTION_CHECKS = frozenset({
    "check_subscription", "chud:check", "kras:check", "kras2:check",
    "oct08:check", "ideas:check", "ugolok:check", "prompts:check",
})


def guarded_kind(update: dict[str, Any]) -> str | None:
    callback = update.get("callback")
    if not isinstance(callback, dict):
        return None
    payload = callback.get("payload")
    if not isinstance(payload, str):
        return None
    if payload in NAVIGATION:
        return "navigation"
    if payload in SUBSCRIPTION_CHECKS or payload.startswith("bonus:check:"):
        return "subscription"
    return None


class WebhookAdmissionGuard:
    """Reserve safe callbacks before the first await in the HTTP handler."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._inflight: dict[tuple[int, str, str], str] = {}
        self._by_event: dict[str, tuple[tuple[int, str, str], str]] = {}
        self._recent: dict[tuple[int, str, str], float] = {}
        self._arrivals: dict[int, deque[float]] = {}
        self._last_cleanup = 0.0

    def admit(self, update: dict[str, Any], user_id: int, event_key: str) -> str:
        """Return admitted, unguarded, duplicate, or flood."""
        kind = guarded_kind(update)
        if kind is None or user_id <= 0:
            return "unguarded"
        now = self.clock()
        if now - self._last_cleanup > 60:
            self._cleanup(now)
        arrivals = self._arrivals.setdefault(user_id, deque())
        arrivals.append(now)
        while arrivals and now - arrivals[0] >= 60:
            arrivals.popleft()
        if len(arrivals) > 120:
            return "flood"

        callback = update["callback"]
        message = update.get("message") or {}
        body = message.get("body") if isinstance(message, dict) else None
        mid = body.get("mid") if isinstance(body, dict) else None
        if not isinstance(mid, str) or not mid or len(mid) > 512:
            return "unguarded"
        key = (user_id, mid, callback["payload"])
        if key in self._inflight:
            return "duplicate"
        if kind == "navigation" and now - self._recent.get(key, -100.0) < 5:
            return "duplicate"
        self._inflight[key] = event_key
        self._by_event[event_key] = (key, kind)
        return "admitted"

    def release(self, event_key: str, *, completed: bool) -> None:
        entry = self._by_event.pop(event_key, None)
        if entry is None:
            return
        key, kind = entry
        if self._inflight.get(key) == event_key:
            self._inflight.pop(key, None)
        if completed and kind == "navigation":
            self._recent[key] = self.clock()

    def _cleanup(self, now: float) -> None:
        self._last_cleanup = now
        self._recent = {
            key: timestamp for key, timestamp in self._recent.items()
            if now - timestamp < 5
        }
        for user_id, arrivals in list(self._arrivals.items()):
            while arrivals and now - arrivals[0] >= 60:
                arrivals.popleft()
            if not arrivals:
                del self._arrivals[user_id]
