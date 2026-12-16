"""Durable, single-claim ledger for the October 8 channel bonus."""

import time


OCT08_SCHEMA = """
CREATE TABLE IF NOT EXISTS oct08_subscription_bonus_claims (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    credited_at INTEGER NOT NULL
);
"""


class Oct08DatabaseMixin:
    async def oct08_bonus_claimed(self, user_id: int) -> bool:
        row = await (await self._read_db().execute(
            "SELECT 1 FROM oct08_subscription_bonus_claims WHERE user_id=?",
            (user_id,),
        )).fetchone()
        return row is not None

    async def oct08_claim_bonus(self, user_id: int) -> tuple[str, int]:
        """Credit at most once, even when callbacks arrive concurrently."""
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                now = int(time.time())
                cursor = await db.execute(
                    """INSERT OR IGNORE INTO oct08_subscription_bonus_claims
                       (user_id,credited_at) VALUES (?,?)""",
                    (user_id, now),
                )
                credited = cursor.rowcount == 1
                if credited:
                    await db.execute(
                        """UPDATE users SET balance=balance+1,
                           free_bonus_balance=free_bonus_balance+1,updated_at=?
                           WHERE user_id=?""",
                        (now, user_id),
                    )
                row = await (await db.execute(
                    "SELECT balance FROM users WHERE user_id=?", (user_id,)
                )).fetchone()
                if row is None:
                    raise RuntimeError("Subscription bonus user disappeared")
                await db.commit()
                return ("credited" if credited else "already"), int(row["balance"])
            except BaseException:
                await db.rollback()
                raise
