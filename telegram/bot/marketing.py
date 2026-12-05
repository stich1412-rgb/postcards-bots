"""Persistent marketing opt-outs and a guarded client for every bulk sender."""
from __future__ import annotations

import time



OPT_OUT_CALLBACK = 'marketing:unsubscribe'
SCHEMA = """
CREATE TABLE IF NOT EXISTS marketing_opt_outs (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    opted_out_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS marketing_opt_out_clicks (
    event_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_marketing_opt_out_clicks_user
ON marketing_opt_out_clicks(user_id,created_at);
"""


class MarketingPreferencesMixin:
    async def opt_out_marketing(self, user_id: int, event_key: str) -> None:
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                now = int(time.time())
                await db.execute(
                    'INSERT OR IGNORE INTO marketing_opt_out_clicks(event_key,user_id,created_at) VALUES (?,?,?)',
                    (event_key, user_id, now),
                )
                await db.execute(
                    'INSERT OR IGNORE INTO marketing_opt_outs(user_id,opted_out_at) VALUES (?,?)',
                    (user_id, now),
                )
                await db.execute(
                    """UPDATE free_result_reminders SET status='skipped',claimed_at=NULL
                       WHERE user_id=? AND status IN ('pending','sending')""", (user_id,),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def marketing_allowed(self, user_id: int) -> bool:
        row = await (await self._db().execute(
            'SELECT 1 FROM marketing_opt_outs WHERE user_id=?', (user_id,),
        )).fetchone()
        return row is None

    async def marketing_opt_out_stats(self) -> dict[str, int]:
        row = await (await self._report_db().execute(
            'SELECT COUNT(*) AS clicks, COUNT(DISTINCT user_id) AS users FROM marketing_opt_out_clicks',
        )).fetchone()
        return {'started_at': await self.analytics_milestone('marketing_opt_out'),
                'clicks': int(row['clicks']), 'users': int(row['users'])}


from contextlib import contextmanager
from contextvars import ContextVar

_delivery_guard = ContextVar('telegram_marketing_guard', default=None)


class MarketingSuppressedError(RuntimeError):
    pass


@contextmanager
def marketing_delivery(allowed):
    token = _delivery_guard.set(allowed)
    try:
        yield
    finally:
        _delivery_guard.reset(token)


async def check_marketing_delivery(user_id):
    allowed = _delivery_guard.get()
    if allowed is not None and not await allowed(int(user_id)):
        raise MarketingSuppressedError('Marketing disabled by recipient')
