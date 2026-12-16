"""One-time subscription reward for the Ideas for Photoshoots channel."""

import time


IDEAS_BONUS_SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas_bonus_recipients (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    baseline_member INTEGER CHECK(baseline_member IN (0,1)),
    snapshot_at INTEGER NOT NULL,
    credited_at INTEGER
);
CREATE TABLE IF NOT EXISTS ideas_bonus_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ideas_bonus_credited
ON ideas_bonus_recipients(credited_at);
"""


class IdeasBonusDatabaseMixin:
    async def ideas_bonus_recipient(self, user_id: int):
        return await (await self._read_db().execute(
            "SELECT baseline_member,credited_at FROM ideas_bonus_recipients WHERE user_id=?",
            (user_id,),
        )).fetchone()

    async def ideas_bonus_claim(self, user_id: int) -> tuple[str, int]:
        """Credit at most once, only if absent from the pre-send membership snapshot."""
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                row = await (await db.execute(
                    "SELECT baseline_member,credited_at FROM ideas_bonus_recipients WHERE user_id=?",
                    (user_id,),
                )).fetchone()
                if row is None:
                    result = "not_offered"
                elif row["baseline_member"]:
                    result = "existing_member"
                elif row["credited_at"] is not None:
                    result = "already"
                else:
                    now = int(time.time())
                    cursor = await db.execute(
                        "UPDATE ideas_bonus_recipients SET credited_at=? "
                        "WHERE user_id=? AND baseline_member=0 AND credited_at IS NULL",
                        (now, user_id),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError("Ideas bonus claim raced unexpectedly")
                    await db.execute(
                        "UPDATE users SET balance=balance+1,free_bonus_balance=free_bonus_balance+1,"
                        "updated_at=? WHERE user_id=?",
                        (now, user_id),
                    )
                    result = "credited"
                balance_row = await (await db.execute(
                    "SELECT balance FROM users WHERE user_id=?", (user_id,),
                )).fetchone()
                await db.commit()
                return result, int(balance_row["balance"]) if balance_row else 0
            except BaseException:
                await db.rollback()
                raise
