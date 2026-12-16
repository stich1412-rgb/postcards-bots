"""Durable reminder click and checkout attribution, shared by both DB backends."""
from __future__ import annotations

import time
import uuid

REMINDER_ATTRIBUTION_TTL = 86400
SCHEMA = """
CREATE TABLE IF NOT EXISTS analytics_milestones (
    name TEXT PRIMARY KEY,
    started_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS free_result_reminder_terminal_keys (
    user_id INTEGER PRIMARY KEY,
    was_sent INTEGER NOT NULL CHECK(was_sent IN (0,1))
);
CREATE TABLE IF NOT EXISTS free_result_reminders_daily (
    reminder_day TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sent','skipped','unavailable','failed')),
    total INTEGER NOT NULL,
    tracked_sent INTEGER NOT NULL,
    PRIMARY KEY(reminder_day,status)
);
CREATE TABLE IF NOT EXISTS reminder_clicks (
    click_id TEXT PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reminder_clicks_user ON reminder_clicks(user_id,created_at);
CREATE TABLE IF NOT EXISTS reminder_checkout_sessions (
    user_id INTEGER PRIMARY KEY REFERENCES purchase_sessions(user_id),
    click_id TEXT NOT NULL REFERENCES reminder_clicks(click_id)
);
CREATE TABLE IF NOT EXISTS reminder_order_attribution (
    order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    click_id TEXT NOT NULL REFERENCES reminder_clicks(click_id)
);
CREATE INDEX IF NOT EXISTS idx_reminder_order_click ON reminder_order_attribution(click_id);
"""


class ReminderTrackingMixin:
    async def _initialize_analytics_milestones(self) -> None:
        now = int(time.time())
        for name in ('reminder_click_tracking', 'startup_one_bonus', 'marketing_opt_out'):
            await self._db().execute(
                'INSERT OR IGNORE INTO analytics_milestones(name,started_at) VALUES (?,?)',
                (name, now),
            )
        await self._db().commit()

    async def analytics_milestone(self, name: str) -> int:
        row = await (await self._read_db().execute(
            'SELECT started_at FROM analytics_milestones WHERE name=?', (name,),
        )).fetchone()
        return int(row['started_at'])

    async def record_reminder_click(self, user_id: int, event_key: str) -> str | None:
        # The source callback is distinct from the ordinary package menu. A real
        # reminder must exist; a click can arrive just before send bookkeeping.
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                reminder = await (await db.execute(
                    """SELECT 1 FROM free_result_reminders WHERE user_id=? AND status IN ('sent','sending')
                       UNION ALL SELECT 1 FROM free_result_reminder_terminal_keys WHERE user_id=? AND was_sent=1
                       LIMIT 1""",
                    (user_id,user_id),
                )).fetchone()
                if reminder is None:
                    await db.rollback()
                    return None
                await db.execute(
                    'INSERT OR IGNORE INTO reminder_clicks(click_id,event_key,user_id,created_at) VALUES (?,?,?,?)',
                    (uuid.uuid4().hex, event_key, user_id, int(time.time())),
                )
                row = await (await db.execute(
                    'SELECT click_id,user_id FROM reminder_clicks WHERE event_key=?', (event_key,),
                )).fetchone()
                await db.commit()
                return str(row['click_id']) if row and row['user_id'] == user_id else None
            except BaseException:
                await db.rollback()
                raise

    async def valid_reminder_click(self, user_id: int, click_id: str) -> bool:
        row = await (await self._db().execute(
            'SELECT 1 FROM reminder_clicks WHERE click_id=? AND user_id=? AND created_at>?',
            (click_id, user_id, int(time.time()) - REMINDER_ATTRIBUTION_TTL),
        )).fetchone()
        return row is not None

    async def reminder_click_stats(self) -> dict[str, int]:
        started_at = await self.analytics_milestone('reminder_click_tracking')
        row = await (await self._report_db().execute(
            """SELECT
                (SELECT COUNT(*) FROM free_result_reminders WHERE sent_at>=?) +
                (SELECT COALESCE(SUM(tracked_sent),0) FROM free_result_reminders_daily) AS sent,
                (SELECT COUNT(*) FROM reminder_clicks) AS clicks,
                (SELECT COUNT(DISTINCT user_id) FROM reminder_clicks) AS clicked_users,
                (SELECT COUNT(*) FROM reminder_order_attribution) AS checkout_orders,
                COUNT(p.order_id) AS paid_orders,
                COUNT(DISTINCT p.user_id) AS buyers,
                COALESCE(SUM(p.amount_kopecks),0) AS revenue_kopecks
            FROM reminder_order_attribution a JOIN payments p ON p.order_id=a.order_id
            WHERE p.credited_at IS NOT NULL""", (started_at,),
        )).fetchone()
        return {'started_at': started_at, **{key: int(row[key] or 0) for key in row.keys()}}
