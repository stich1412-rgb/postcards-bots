"""Independent, durable ledger for the October Krasivye Otkrytki offer."""

import time


KRAS_20261005_SCHEMA = """
CREATE TABLE IF NOT EXISTS kras_20261005_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kras_20261005_recipients (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    baseline_member INTEGER NOT NULL CHECK(baseline_member IN (0,1)),
    previously_credited INTEGER NOT NULL CHECK(previously_credited IN (0,1)),
    snapshot_at INTEGER NOT NULL,
    delivery_status TEXT NOT NULL
        CHECK(delivery_status IN ('excluded','pending','sending','sent','failed','uncertain')),
    delivery_attempts INTEGER NOT NULL DEFAULT 0,
    delivery_http_status INTEGER,
    delivery_error_code TEXT,
    message_id TEXT,
    delivered_at INTEGER,
    credited_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_kras_20261005_delivery
ON kras_20261005_recipients(delivery_status,user_id);
"""


class Kras20261005DatabaseMixin:
    async def kras20261005_snapshot_complete(self) -> bool:
        row = await (await self._read_db().execute(
            "SELECT 1 FROM kras_20261005_meta WHERE key='snapshot_completed_at'"
        )).fetchone()
        return row is not None

    async def kras20261005_candidates(self):
        return await (await self._report_db().execute(
            """SELECT u.user_id, CASE WHEN old.credited_at IS NOT NULL THEN 1 ELSE 0 END
                      AS previously_credited
               FROM users u LEFT JOIN kras_offer_recipients old ON old.user_id=u.user_id
               ORDER BY u.user_id"""
        )).fetchall()

    async def kras20261005_create_snapshot(
        self, candidates, baseline_members: set[int], admin_ids: set[int]
    ) -> bool:
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                if await (await db.execute(
                    "SELECT 1 FROM kras_20261005_meta WHERE key='snapshot_completed_at'"
                )).fetchone():
                    await db.rollback()
                    return False
                if await (await db.execute(
                    'SELECT 1 FROM kras_20261005_recipients LIMIT 1'
                )).fetchone():
                    raise RuntimeError('Incomplete October Kras snapshot')
                now = int(time.time())
                rows = []
                for row in candidates:
                    user_id = int(row['user_id'])
                    if user_id in admin_ids:
                        continue
                    baseline = int(user_id in baseline_members)
                    previous = int(row['previously_credited'])
                    status = 'excluded' if baseline or previous else 'pending'
                    rows.append((user_id, baseline, previous, now, status))
                await db.executemany(
                    """INSERT INTO kras_20261005_recipients
                       (user_id,baseline_member,previously_credited,snapshot_at,delivery_status)
                       VALUES (?,?,?,?,?)""", rows,
                )
                await db.execute(
                    "INSERT INTO kras_20261005_meta(key,value) VALUES ('snapshot_completed_at',?)",
                    (str(now),),
                )
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def kras20261005_recipient(self, user_id: int):
        return await (await self._read_db().execute(
            'SELECT * FROM kras_20261005_recipients WHERE user_id=?', (user_id,)
        )).fetchone()

    async def kras20261005_confirm_received(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE kras_20261005_recipients
                   SET delivery_status='sent',delivered_at=COALESCE(delivered_at,?)
                   WHERE user_id=? AND delivery_status='uncertain'""",
                (int(time.time()), user_id),
            )
            await self._db().commit()

    async def kras20261005_pending_ids(self) -> list[int]:
        rows = await (await self._read_db().execute(
            "SELECT user_id FROM kras_20261005_recipients WHERE delivery_status='pending' ORDER BY user_id"
        )).fetchall()
        return [int(row['user_id']) for row in rows]

    async def kras20261005_mark_unconfirmed_sends(self) -> None:
        async with self._lock:
            await self._db().execute(
                "UPDATE kras_20261005_recipients SET delivery_status='uncertain' "
                "WHERE delivery_status='sending'"
            )
            await self._db().commit()

    async def kras20261005_mark_sending(self, user_id: int) -> bool:
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE kras_20261005_recipients
                   SET delivery_status='sending',delivery_attempts=delivery_attempts+1
                   WHERE user_id=? AND delivery_status='pending'""", (user_id,)
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def kras20261005_mark_delivery(
        self, user_id: int, status: str, *, http_status: int | None = None,
        error_code: str | None = None, message_id: str | None = None,
    ) -> None:
        if status not in {'pending', 'sent', 'failed', 'uncertain'}:
            raise ValueError('Unexpected delivery status')
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE kras_20261005_recipients
                   SET delivery_status=?,delivery_http_status=?,delivery_error_code=?,
                       message_id=?,delivered_at=CASE WHEN ?='sent' THEN ? ELSE delivered_at END
                   WHERE user_id=? AND delivery_status='sending'""",
                (status, http_status, error_code, message_id, status,
                 int(time.time()), user_id),
            )
            if cursor.rowcount != 1:
                await self._db().rollback()
                raise RuntimeError('October Kras delivery state changed unexpectedly')
            await self._db().commit()

    async def kras20261005_claim(self, user_id: int) -> tuple[str, int]:
        """Credit at most once, even across old and new campaign callbacks."""
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                row = await (await db.execute(
                    'SELECT * FROM kras_20261005_recipients WHERE user_id=?', (user_id,)
                )).fetchone()
                old_claim = await (await db.execute(
                    'SELECT 1 FROM kras_offer_recipients WHERE user_id=? AND credited_at IS NOT NULL',
                    (user_id,),
                )).fetchone()
                hub_claim = await (await db.execute(
                    """SELECT 1 FROM bonus_hub_offers WHERE user_id=?
                       AND channel_code='kras' AND status='claimed'""", (user_id,)
                )).fetchone()
                if row is None or row['delivery_status'] != 'sent':
                    result = 'not_delivered'
                elif row['baseline_member'] or row['previously_credited'] or old_claim or hub_claim:
                    result = 'ineligible'
                elif row['credited_at'] is not None:
                    result = 'already'
                else:
                    now = int(time.time())
                    await db.execute(
                        'UPDATE kras_20261005_recipients SET credited_at=? WHERE user_id=?',
                        (now, user_id),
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

    async def kras20261005_stats(self) -> dict[str, int]:
        row = await (await self._report_db().execute(
            """SELECT COUNT(*) total,
                      SUM(CASE WHEN delivery_status='excluded' THEN 1 ELSE 0 END) excluded,
                      SUM(CASE WHEN delivery_status='pending' THEN 1 ELSE 0 END) pending,
                      SUM(CASE WHEN delivery_status='sending' THEN 1 ELSE 0 END) sending,
                      SUM(CASE WHEN delivery_status='sent' THEN 1 ELSE 0 END) sent,
                      SUM(CASE WHEN delivery_status='failed' THEN 1 ELSE 0 END) failed,
                      SUM(CASE WHEN delivery_status='uncertain' THEN 1 ELSE 0 END) uncertain,
                      SUM(CASE WHEN credited_at IS NOT NULL THEN 1 ELSE 0 END) credited
               FROM kras_20261005_recipients"""
        )).fetchone()
        return {key: int(row[key] or 0) for key in row.keys()}
