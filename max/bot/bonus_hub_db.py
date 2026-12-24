"""One-claim-per-channel ledger for bonuses opened from the referral menu."""

import time

from .music_channel_bonus import SONGS_WITH_SOUL_CHANNEL_ID


BONUS_HUB_CHANNELS = ("ugolok", "chud", "kras", "ideas", "songs")
# Channels that never were part of the old mandatory subscription.
BONUS_HUB_STANDALONE = ("ideas", "songs")
BONUS_TEST_ADMIN_ID = 5486300

BONUS_HUB_SCHEMA = """
CREATE TABLE IF NOT EXISTS bonus_hub_offers (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    channel_code TEXT NOT NULL CHECK(channel_code IN ('ugolok','chud','kras','ideas','songs')),
    status TEXT NOT NULL CHECK(status IN ('eligible','ineligible','claimed')),
    offered_at INTEGER NOT NULL,
    claimed_at INTEGER,
    PRIMARY KEY(user_id, channel_code)
);
CREATE INDEX IF NOT EXISTS idx_bonus_hub_claimed
ON bonus_hub_offers(channel_code, claimed_at);
"""


class BonusHubDatabaseMixin:
    async def _bonus_hub_old_status(self, user_id: int, channel_code: str) -> bool:
        db = self._db()
        user = await (await db.execute(
            "SELECT subscription_bonus_claimed, subscribed_at FROM users WHERE user_id=?",
            (user_id,),
        )).fetchone()
        if user is None:
            return True
        if channel_code == "ideas":
            # Already in the channel before its broadcast, or already rewarded through it.
            return await (await db.execute(
                """SELECT 1 FROM ideas_bonus_recipients WHERE user_id=?
                   AND (baseline_member=1 OR credited_at IS NOT NULL)""", (user_id,),
            )).fetchone() is not None
        if channel_code == "songs":
            return await (await db.execute(
                "SELECT 1 FROM channel_subscription_rewards WHERE user_id=? AND channel_id=?",
                (user_id, SONGS_WITH_SOUL_CHANNEL_ID),
            )).fetchone() is not None
        if user["subscription_bonus_claimed"] or user["subscribed_at"] is not None:
            return True
        if channel_code == "ugolok":
            query = """SELECT 1 FROM ugolok_offer_recipients WHERE user_id=?
                       AND (historical_member=1 OR baseline_member=1 OR credited_at IS NOT NULL)"""
        elif channel_code == "chud":
            query = """SELECT 1 FROM chud_offer_recipients WHERE user_id=?
                       AND (historical_member=1 OR baseline_member=1 OR credited_at IS NOT NULL)"""
        elif channel_code == "kras":
            query = """SELECT 1 FROM kras_offer_recipients WHERE user_id=?
                       AND (historical_member=1 OR baseline_member=1 OR credited_at IS NOT NULL)"""
            if await (await db.execute(query, (user_id,))).fetchone():
                return True
            query = """SELECT 1 FROM kras_20261005_recipients WHERE user_id=?
                       AND (baseline_member=1 OR previously_credited=1 OR credited_at IS NOT NULL)"""
        else:
            raise ValueError("Unknown bonus channel")
        return await (await db.execute(query, (user_id,))).fetchone() is not None

    async def bonus_hub_status(
        self, user_id: int, channel_code: str, *, allow_existing: bool = False,
    ) -> str:
        if channel_code not in BONUS_HUB_CHANNELS:
            raise ValueError("Unknown bonus channel")
        row = await (await self._read_db().execute(
            "SELECT status FROM bonus_hub_offers WHERE user_id=? AND channel_code=?",
            (user_id, channel_code),
        )).fetchone()
        if row is not None:
            status = str(row["status"])
            if status == "ineligible" and allow_existing:
                return "new"
            if (status == "eligible" and not allow_existing
                    and await self._bonus_hub_old_status(user_id, channel_code)):
                return "ineligible"
            return status
        if allow_existing:
            return "new"
        return "ineligible" if await self._bonus_hub_old_status(user_id, channel_code) else "new"

    async def bonus_hub_record_first_check(
        self, user_id: int, channel_code: str, *, already_member: bool,
        allow_existing: bool = False,
    ) -> str:
        """Freeze eligibility on the first offer; joining later cannot change it."""
        if channel_code not in BONUS_HUB_CHANNELS:
            raise ValueError("Unknown bonus channel")
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                old = await (await db.execute(
                    "SELECT status FROM bonus_hub_offers WHERE user_id=? AND channel_code=?",
                    (user_id, channel_code),
                )).fetchone()
                if old is not None:
                    status = str(old["status"])
                    if status == "ineligible" and allow_existing:
                        status = "eligible"
                        await db.execute(
                            """UPDATE bonus_hub_offers SET status='eligible'
                               WHERE user_id=? AND channel_code=?""",
                            (user_id, channel_code),
                        )
                else:
                    prior = (not allow_existing and
                             await self._bonus_hub_old_status(user_id, channel_code))
                    status = "ineligible" if (prior or already_member) else "eligible"
                    await db.execute(
                        """INSERT INTO bonus_hub_offers
                           (user_id, channel_code, status, offered_at) VALUES (?,?,?,?)""",
                        (user_id, channel_code, status, int(time.time())),
                    )
                await db.commit()
                return status
            except BaseException:
                await db.rollback()
                raise

    async def bonus_hub_claim(
        self, user_id: int, channel_code: str, *, allow_existing: bool = False,
    ) -> tuple[str, int]:
        if channel_code not in BONUS_HUB_CHANNELS:
            raise ValueError("Unknown bonus channel")
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                row = await (await db.execute(
                    "SELECT status FROM bonus_hub_offers WHERE user_id=? AND channel_code=?",
                    (user_id, channel_code),
                )).fetchone()
                status = str(row["status"]) if row is not None else "not_offered"
                if status == "eligible":
                    if not allow_existing and await self._bonus_hub_old_status(user_id, channel_code):
                        status = "ineligible"
                        await db.execute(
                            """UPDATE bonus_hub_offers SET status='ineligible'
                               WHERE user_id=? AND channel_code=?""",
                            (user_id, channel_code),
                        )
                    else:
                        now = int(time.time())
                        await db.execute(
                            """UPDATE users SET balance=balance+1,
                               free_bonus_balance=free_bonus_balance+1,updated_at=?
                               WHERE user_id=?""",
                            (now, user_id),
                        )
                        await db.execute(
                            """UPDATE bonus_hub_offers SET status='claimed',claimed_at=?
                               WHERE user_id=? AND channel_code=?""",
                            (now, user_id, channel_code),
                        )
                        # One reward per channel: close the same channel's broadcast offer too.
                        if channel_code == "songs":
                            await db.execute(
                                """INSERT OR IGNORE INTO channel_subscription_rewards
                                   (user_id,channel_id,credited_at) VALUES (?,?,?)""",
                                (user_id, SONGS_WITH_SOUL_CHANNEL_ID, now),
                            )
                        elif channel_code == "ideas":
                            await db.execute(
                                """UPDATE ideas_bonus_recipients SET credited_at=?
                                   WHERE user_id=? AND credited_at IS NULL""",
                                (now, user_id),
                            )
                        status = "credited"
                balance_row = await (await db.execute(
                    "SELECT balance FROM users WHERE user_id=?", (user_id,),
                )).fetchone()
                if balance_row is None:
                    raise RuntimeError("Bonus user disappeared")
                await db.commit()
                return status, int(balance_row["balance"])
            except BaseException:
                await db.rollback()
                raise

    async def bonus_hub_stats(self) -> dict:
        row = await (await self._report_db().execute(
            """SELECT COUNT(DISTINCT user_id) AS users,
                      COUNT(*) AS generations,
                      SUM(CASE WHEN channel_code='ugolok' THEN 1 ELSE 0 END) AS ugolok,
                      SUM(CASE WHEN channel_code='chud' THEN 1 ELSE 0 END) AS chud,
                      SUM(CASE WHEN channel_code='kras' THEN 1 ELSE 0 END) AS kras,
                      SUM(CASE WHEN channel_code='ideas' THEN 1 ELSE 0 END) AS ideas,
                      SUM(CASE WHEN channel_code='songs' THEN 1 ELSE 0 END) AS songs
               FROM bonus_hub_offers WHERE status='claimed'"""
        )).fetchone()
        return {key: int(row[key] or 0) for key in
                ("users", "generations", "ugolok", "chud", "kras", "ideas", "songs")}
