"""Persistent marketing opt-outs and a guarded client for every bulk sender."""
from __future__ import annotations

import os
import time

import psycopg
from psycopg.conninfo import conninfo_to_dict

from .max_client import MaxClient, marketing_delivery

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
        row = await (await self._read_db().execute(
            'SELECT 1 FROM marketing_opt_outs WHERE user_id=?', (user_id,),
        )).fetchone()
        return row is None

    async def marketing_opt_out_stats(self) -> dict[str, int]:
        row = await (await self._report_db().execute(
            'SELECT COUNT(*) AS clicks, COUNT(DISTINCT user_id) AS users FROM marketing_opt_out_clicks',
        )).fetchone()
        return {'started_at': await self.analytics_milestone('marketing_opt_out'),
                'clicks': int(row['clicks']), 'users': int(row['users'])}


class MarketingMaxClient(MaxClient):
    """Bulk-only client; never use for results, receipts or interactive replies.

    Refusal is checked after scheduler waits, including each 429 retry. A fresh,
    short read-only connection avoids stale consent in long-running campaigns.
    Missing configuration/schema or DB failure stops delivery rather than sends.
    """
    async def _marketing_allowed(self, user_id: int) -> bool:
        dsn = os.getenv('DATABASE_URL', '').strip()
        if not dsn:
            raise RuntimeError('Marketing delivery requires the consent database')
        options = conninfo_to_dict(dsn).get('options', '')
        async with await psycopg.AsyncConnection.connect(
            dsn, autocommit=True, connect_timeout=5,
            options=options + ' -c default_transaction_read_only=on -c statement_timeout=5000',
        ) as connection:
            row = await (await connection.execute(
                'SELECT 1 FROM marketing_opt_outs WHERE user_id=%s', (user_id,),
            )).fetchone()
            return row is None

    async def _request(self, method, path, **kwargs):
        with marketing_delivery(self._marketing_allowed):
            return await super()._request(method, path, **kwargs)
