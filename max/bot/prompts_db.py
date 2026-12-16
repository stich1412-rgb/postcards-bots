"""Durable delivery, eligibility and reward ledger for the prompts offer."""

import time


PROMPTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS prompts_offer_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prompts_offer_recipients (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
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

CREATE INDEX IF NOT EXISTS idx_prompts_offer_delivery
ON prompts_offer_recipients(delivery_status, user_id);
"""


class PromptsDatabaseMixin:
    async def prompts_snapshot_candidates(self):
        return await (await self._report_db().execute(
            "SELECT user_id FROM users ORDER BY user_id"
        )).fetchall()

    async def prompts_snapshot_complete(self) -> bool:
        row = await (await self._read_db().execute(
            "SELECT value FROM prompts_offer_meta WHERE key='snapshot_completed_at'"
        )).fetchone()
        return row is not None

    async def prompts_create_snapshot(
        self, candidates, baseline_members: set[int]
    ) -> bool:
        """Freeze eligibility; existing members never enter the send queue."""
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                existing = await (await db.execute(
                    "SELECT value FROM prompts_offer_meta "
                    "WHERE key='snapshot_completed_at'"
                )).fetchone()
                if existing is not None:
                    await db.rollback()
                    return False
                partial = await (await db.execute(
                    "SELECT 1 FROM prompts_offer_recipients LIMIT 1"
                )).fetchone()
                if partial is not None:
                    raise RuntimeError("Incomplete prompts offer snapshot")
                now = int(time.time())
                eligible = [
                    int(row["user_id"])
                    for row in candidates
                    if int(row["user_id"]) not in baseline_members
                ]
                await db.executemany(
                    """INSERT INTO prompts_offer_recipients(user_id,snapshot_at)
                       VALUES (?,?)""",
                    [(user_id, now) for user_id in eligible],
                )
                await db.executemany(
                    "INSERT INTO prompts_offer_meta(key,value) VALUES (?,?)",
                    [
                        ("snapshot_completed_at", str(now)),
                        ("baseline_members", str(len(baseline_members))),
                        ("snapshot_users", str(len(candidates))),
                    ],
                )
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def prompts_recipient(self, user_id: int):
        return await (await self._read_db().execute(
            "SELECT * FROM prompts_offer_recipients WHERE user_id=?", (user_id,)
        )).fetchone()

    async def prompts_confirm_received(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE prompts_offer_recipients
                   SET delivery_status='sent',delivered_at=COALESCE(delivered_at,?)
                   WHERE user_id=? AND delivery_status='uncertain'""",
                (int(time.time()), user_id),
            )
            await self._db().commit()

    async def prompts_pending_ids(self) -> list[int]:
        rows = await (await self._read_db().execute(
            """SELECT user_id FROM prompts_offer_recipients
               WHERE delivery_status='pending' ORDER BY user_id"""
        )).fetchall()
        return [int(row["user_id"]) for row in rows]

    async def prompts_mark_unconfirmed_sends(self) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE prompts_offer_recipients SET delivery_status='uncertain'
                   WHERE delivery_status='sending'"""
            )
            await self._db().commit()

    async def prompts_mark_sending(self, user_id: int) -> bool:
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE prompts_offer_recipients
                   SET delivery_status='sending',delivery_attempts=delivery_attempts+1
                   WHERE user_id=? AND delivery_status='pending'""",
                (user_id,),
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def prompts_mark_delivery(
        self,
        user_id: int,
        status: str,
        *,
        http_status: int | None = None,
        error_code: str | None = None,
        message_id: str | None = None,
    ) -> None:
        if status not in {"pending", "sent", "failed", "uncertain"}:
            raise ValueError("Unexpected prompts delivery status")
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE prompts_offer_recipients
                   SET delivery_status=?,delivery_http_status=?,delivery_error_code=?,
                       message_id=?,delivered_at=CASE WHEN ?='sent' THEN ? ELSE delivered_at END
                   WHERE user_id=? AND delivery_status='sending'""",
                (
                    status,
                    http_status,
                    error_code,
                    message_id,
                    status,
                    int(time.time()),
                    user_id,
                ),
            )
            if cursor.rowcount != 1:
                await self._db().rollback()
                raise RuntimeError("Prompts delivery state changed unexpectedly")
            await self._db().commit()

    async def prompts_claim(self, user_id: int) -> tuple[str, int]:
        """Credit two generations exactly once after verified membership."""
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                row = await (await db.execute(
                    "SELECT * FROM prompts_offer_recipients WHERE user_id=?",
                    (user_id,),
                )).fetchone()
                if row is None or row["delivery_status"] != "sent":
                    result = "not_delivered"
                elif row["credited_at"] is not None:
                    result = "already"
                else:
                    now = int(time.time())
                    await db.execute(
                        """UPDATE prompts_offer_recipients
                           SET joined_at=COALESCE(joined_at,?),credited_at=?,
                               last_member=1,last_checked_at=? WHERE user_id=?""",
                        (now, now, now, user_id),
                    )
                    await db.execute(
                        """UPDATE users
                           SET balance=balance+2,free_bonus_balance=free_bonus_balance+2,
                               updated_at=? WHERE user_id=?""",
                        (now, user_id),
                    )
                    result = "credited"
                balance_row = await (await db.execute(
                    "SELECT balance FROM users WHERE user_id=?", (user_id,)
                )).fetchone()
                await db.commit()
                return result, int(balance_row["balance"]) if balance_row else 0
            except BaseException:
                await db.rollback()
                raise

    async def prompts_refresh_ids(self) -> list[int]:
        rows = await (await self._read_db().execute(
            """SELECT user_id FROM prompts_offer_recipients
               WHERE delivery_status='sent' ORDER BY user_id"""
        )).fetchall()
        return [int(row["user_id"]) for row in rows]

    async def prompts_record_membership_refresh(
        self, user_ids: list[int], members: set[int]
    ) -> None:
        now = int(time.time())
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.executemany(
                    """UPDATE prompts_offer_recipients
                       SET joined_at=CASE WHEN ?=1 THEN COALESCE(joined_at,?) ELSE joined_at END,
                           last_member=?,last_checked_at=?
                       WHERE user_id=? AND delivery_status='sent'""",
                    [
                        (
                            int(user_id in members),
                            now,
                            int(user_id in members),
                            now,
                            user_id,
                        )
                        for user_id in user_ids
                    ],
                )
                await db.execute(
                    """INSERT INTO prompts_offer_meta(key,value)
                       VALUES ('last_refresh_at',?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                    (str(now),),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def prompts_stats(self) -> dict[str, int]:
        row = await (await self._report_db().execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN delivery_status='sent' THEN 1 ELSE 0 END) AS sent,
                      SUM(CASE WHEN delivery_status='failed' THEN 1 ELSE 0 END) AS failed,
                      SUM(CASE WHEN delivery_status='pending' THEN 1 ELSE 0 END) AS pending,
                      SUM(CASE WHEN delivery_status='sending' THEN 1 ELSE 0 END) AS sending,
                      SUM(CASE WHEN delivery_status='uncertain' THEN 1 ELSE 0 END) AS uncertain,
                      SUM(CASE WHEN joined_at IS NOT NULL THEN 1 ELSE 0 END) AS joined,
                      SUM(CASE WHEN credited_at IS NOT NULL THEN 1 ELSE 0 END) AS credited,
                      SUM(CASE WHEN joined_at IS NOT NULL AND last_member=1 THEN 1 ELSE 0 END) AS remaining,
                      SUM(CASE WHEN joined_at IS NOT NULL AND last_member=0 THEN 1 ELSE 0 END) AS left
               FROM prompts_offer_recipients"""
        )).fetchone()
        stats = {key: int(row[key] or 0) for key in row.keys()}
        meta_rows = await (await self._report_db().execute(
            "SELECT key,value FROM prompts_offer_meta"
        )).fetchall()
        meta = {str(item["key"]): int(item["value"]) for item in meta_rows}
        stats["last_refresh_at"] = meta.get("last_refresh_at", 0)
        stats["baseline_members"] = meta.get("baseline_members", 0)
        stats["snapshot_users"] = meta.get("snapshot_users", 0)
        return stats
