"""Durable recipient and reward ledger for the Ugolok Otkrytok offer."""

import time


UGOLOK_SCHEMA = """
CREATE TABLE IF NOT EXISTS ugolok_offer_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ugolok_offer_recipients (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    historical_member INTEGER NOT NULL CHECK(historical_member IN (0,1)),
    baseline_member INTEGER NOT NULL CHECK(baseline_member IN (0,1)),
    snapshot_at INTEGER NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'pending'
        CHECK(delivery_status IN ('pending','sending','sent','failed','uncertain')),
    delivery_attempts INTEGER NOT NULL DEFAULT 0,
    delivery_http_status INTEGER,
    delivery_error_code TEXT,
    message_id TEXT,
    delivered_at INTEGER,
    joined_at INTEGER,
    credited_at INTEGER,
    last_member INTEGER CHECK(last_member IN (0,1)),
    last_checked_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_ugolok_offer_delivery
ON ugolok_offer_recipients(delivery_status, user_id);
"""


class UgolokDatabaseMixin:
    async def ugolok_snapshot_candidates(self):
        return await (await self._report_db().execute(
            """SELECT user_id, CASE WHEN subscribed_at IS NOT NULL
                      OR subscription_bonus_claimed=1 THEN 1 ELSE 0 END AS historical_member
               FROM users
               WHERE NOT (
                   EXISTS (
                       SELECT 1
                       FROM partner_visit_report v
                       JOIN partner_links
                         ON partner_links.code=v.link_code
                       WHERE partner_links.owner_id=users.user_id
                   )
                   AND (
                       SELECT COUNT(DISTINCT partner_users.user_id)
                       FROM partner_users
                       JOIN partner_links
                         ON partner_links.code=partner_users.link_code
                       WHERE partner_links.owner_id=users.user_id
                   ) > 10
               )
               ORDER BY user_id"""
        )).fetchall()

    async def ugolok_snapshot_complete(self) -> bool:
        row = await (await self._read_db().execute(
            "SELECT value FROM ugolok_offer_meta WHERE key='snapshot_completed_at'"
        )).fetchone()
        return row is not None

    async def ugolok_create_snapshot(self, candidates, baseline_members: set[int]) -> bool:
        """Persist a complete pre-broadcast membership snapshot atomically."""
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                existing = await (await db.execute(
                    "SELECT value FROM ugolok_offer_meta WHERE key='snapshot_completed_at'"
                )).fetchone()
                if existing is not None:
                    await db.rollback()
                    return False
                partial = await (await db.execute(
                    'SELECT 1 FROM ugolok_offer_recipients LIMIT 1'
                )).fetchone()
                if partial is not None:
                    raise RuntimeError('Incomplete Ugolok offer snapshot')
                now = int(time.time())
                await db.executemany(
                    """INSERT INTO ugolok_offer_recipients
                       (user_id,historical_member,baseline_member,snapshot_at)
                       VALUES (?,?,?,?)""",
                    [(int(row['user_id']), int(row['historical_member']),
                      int(int(row['user_id']) in baseline_members), now)
                     for row in candidates],
                )
                await db.execute(
                    "INSERT INTO ugolok_offer_meta(key,value) VALUES ('snapshot_completed_at',?)",
                    (str(now),),
                )
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def ugolok_recipient(self, user_id: int):
        return await (await self._read_db().execute(
            'SELECT * FROM ugolok_offer_recipients WHERE user_id=?', (user_id,)
        )).fetchone()

    async def ugolok_confirm_received(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE ugolok_offer_recipients
                   SET delivery_status='sent',delivered_at=COALESCE(delivered_at,?)
                   WHERE user_id=? AND delivery_status='uncertain'""",
                (int(time.time()), user_id),
            )
            await self._db().commit()

    async def ugolok_pending_ids(self) -> list[int]:
        rows = await (await self._read_db().execute(
            "SELECT user_id FROM ugolok_offer_recipients WHERE delivery_status='pending' ORDER BY user_id"
        )).fetchall()
        return [int(row['user_id']) for row in rows]

    async def ugolok_mark_unconfirmed_sends(self) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE ugolok_offer_recipients SET delivery_status='uncertain'
                   WHERE delivery_status='sending'"""
            )
            await self._db().commit()

    async def ugolok_mark_sending(self, user_id: int) -> bool:
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE ugolok_offer_recipients
                   SET delivery_status='sending',delivery_attempts=delivery_attempts+1
                   WHERE user_id=? AND delivery_status='pending'""", (user_id,)
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def ugolok_mark_delivery(self, user_id: int, status: str, *,
                                 http_status: int | None = None,
                                 error_code: str | None = None,
                                 message_id: str | None = None) -> None:
        if status not in {'pending', 'sent', 'failed', 'uncertain'}:
            raise ValueError('Unexpected Ugolok delivery status')
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE ugolok_offer_recipients
                   SET delivery_status=?,delivery_http_status=?,delivery_error_code=?,
                       message_id=?,delivered_at=CASE WHEN ?='sent' THEN ? ELSE delivered_at END
                   WHERE user_id=? AND delivery_status='sending'""",
                (status, http_status, error_code, message_id, status,
                 int(time.time()), user_id),
            )
            if cursor.rowcount != 1:
                await self._db().rollback()
                raise RuntimeError('Ugolok delivery state changed unexpectedly')
            await self._db().commit()

    async def ugolok_claim(self, user_id: int) -> tuple[str, int]:
        """Credit once after caller independently verified current membership."""
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                row = await (await db.execute(
                    'SELECT * FROM ugolok_offer_recipients WHERE user_id=?', (user_id,)
                )).fetchone()
                hub_claim = await (await db.execute(
                    """SELECT 1 FROM bonus_hub_offers WHERE user_id=?
                       AND channel_code='ugolok' AND status='claimed'""", (user_id,)
                )).fetchone()
                if row is None or row['delivery_status'] != 'sent':
                    result = 'not_delivered'
                elif row['historical_member'] or row['baseline_member'] or hub_claim:
                    result = 'ineligible'
                elif row['credited_at'] is not None:
                    result = 'already'
                else:
                    now = int(time.time())
                    await db.execute(
                        """UPDATE ugolok_offer_recipients
                           SET joined_at=COALESCE(joined_at,?),credited_at=?,
                               last_member=1,last_checked_at=? WHERE user_id=?""",
                        (now, now, now, user_id),
                    )
                    await db.execute(
                        """UPDATE users SET balance=balance+1,free_bonus_balance=free_bonus_balance+1,
                           updated_at=? WHERE user_id=?""", (now, user_id),
                    )
                    result = 'credited'
                balance_row = await (await db.execute(
                    'SELECT balance FROM users WHERE user_id=?', (user_id,)
                )).fetchone()
                await db.commit()
                return result, int(balance_row['balance']) if balance_row else 0
            except BaseException:
                await db.rollback()
                raise

    async def ugolok_refresh_ids(self) -> list[int]:
        rows = await (await self._read_db().execute(
            """SELECT user_id FROM ugolok_offer_recipients
               WHERE delivery_status='sent' AND historical_member=0 AND baseline_member=0
               ORDER BY user_id"""
        )).fetchall()
        return [int(row['user_id']) for row in rows]

    async def ugolok_record_membership_refresh(self, user_ids: list[int], members: set[int]) -> None:
        now = int(time.time())
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                await db.executemany(
                    """UPDATE ugolok_offer_recipients
                       SET joined_at=CASE WHEN ?=1 THEN COALESCE(joined_at,?) ELSE joined_at END,
                           last_member=?,last_checked_at=?
                       WHERE user_id=? AND delivery_status='sent'
                         AND historical_member=0 AND baseline_member=0""",
                    [(int(user_id in members), now, int(user_id in members), now, user_id)
                     for user_id in user_ids],
                )
                await db.execute(
                    """INSERT INTO ugolok_offer_meta(key,value) VALUES ('last_refresh_at',?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                    (str(now),),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def ugolok_stats(self) -> dict[str, int]:
        row = await (await self._report_db().execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN delivery_status='sent' THEN 1 ELSE 0 END) AS sent,
                      SUM(CASE WHEN delivery_status='failed' THEN 1 ELSE 0 END) AS failed,
                      SUM(CASE WHEN delivery_status='pending' THEN 1 ELSE 0 END) AS pending,
                      SUM(CASE WHEN delivery_status='sending' THEN 1 ELSE 0 END) AS sending,
                      SUM(CASE WHEN delivery_status='uncertain' THEN 1 ELSE 0 END) AS uncertain,
                      SUM(CASE WHEN delivery_status='sent' AND
                          (historical_member=1 OR baseline_member=1) THEN 1 ELSE 0 END) AS excluded,
                      SUM(CASE WHEN joined_at IS NOT NULL THEN 1 ELSE 0 END) AS joined,
                      SUM(CASE WHEN credited_at IS NOT NULL THEN 1 ELSE 0 END) AS credited,
                      SUM(CASE WHEN joined_at IS NOT NULL AND last_member=1 THEN 1 ELSE 0 END) AS remaining,
                      SUM(CASE WHEN joined_at IS NOT NULL AND last_member=0 THEN 1 ELSE 0 END) AS left
               FROM ugolok_offer_recipients"""
        )).fetchone()
        stats = {key: int(row[key] or 0) for key in row.keys()}
        refreshed = await (await self._report_db().execute(
            "SELECT value FROM ugolok_offer_meta WHERE key='last_refresh_at'"
        )).fetchone()
        stats['last_refresh_at'] = int(refreshed['value']) if refreshed else 0
        return stats
