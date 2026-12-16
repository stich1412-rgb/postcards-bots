"""One generation per user for membership in the music channel."""

import logging
import time

from .keyboards import keyboard


log = logging.getLogger(__name__)
MUSIC_CHANNEL_ID = -79412238184668
MUSIC_CHANNEL_NAME = "МояПесня | Создать песню"
MUSIC_CHANNEL_URL = "https://max.ru/join/fxmrSyTLkOQE8U-AkjnUPGOOofHO75P_-ItfrJ7ZOfQ"
MUSIC_BONUS_CALLBACK = "music_bonus:check"
MUSIC_BONUS_CREATE_CALLBACK = "music_bonus:create"
GOOD_CARDS_CHANNEL_ID = -77803228781133
GOOD_CARDS_CHANNEL_NAME = "ДОБРЫЕ ОТКРЫТКИ"
GOOD_CARDS_CHANNEL_URL = "https://max.ru/join/cLgwwJ50E8i78TOLYGW7_7IHB5mnlW9zaIrgBQLVTXY"
GOOD_CARDS_BONUS_CALLBACK = "music_bonus:check:20261019"
BEST_CARDS_CHANNEL_ID = -71952301978297
BEST_CARDS_CHANNEL_NAME = "ЛУЧШИЕ ОТКРЫТКИ 💌"
BEST_CARDS_CHANNEL_URL = "https://max.ru/join/Q5_b4Kw-WSADZmQmdYCosdbHueeb0Ox0u_Hzuj9PnXw"
BEST_CARDS_BONUS_CALLBACK = "music_bonus:check:20261021"
MUSICAL_CARDS_CHANNEL_ID = -80539729031388
MUSICAL_CARDS_CHANNEL_NAME = "Музыкальные открытки"
MUSICAL_CARDS_CHANNEL_URL = "https://max.ru/join/gY_W4asIFatt02Wv_bIshM-l6xa7ujmRWGVcF0Yf7pk"
MUSICAL_CARDS_BONUS_CALLBACK = "music_bonus:check:20261031"

ALL_CARDS_CHANNEL_ID = -71253145053773
ALL_CARDS_CHANNEL_NAME = "ВСЕ ОТКРЫТКИ ЗДЕСЬ"
ALL_CARDS_CHANNEL_URL = "https://max.ru/join/bGIO5ZZgAKechDH22L68qop9LCvkCDx7B2GRv3Aq2b0"
ALL_CARDS_BONUS_CALLBACK = "music_bonus:check:20261103"

BOUQUET_CHANNEL_ID = -80099395091162
BOUQUET_CHANNEL_NAME = "Букет открыток"
BOUQUET_CHANNEL_URL = "https://max.ru/join/PAjnEfRvhdQ156DHVg1FoGcSQpiAZMU1XZDnaUgU5pY"
BOUQUET_BONUS_CALLBACK = "music_bonus:check:20261107"

SONGS_WITH_SOUL_CHANNEL_ID = -81603747934428
SONGS_WITH_SOUL_CHANNEL_NAME = "Песни с душой"
SONGS_WITH_SOUL_CHANNEL_URL = "https://max.ru/join/Pw-YZGh0SAEcvsvWEZatbtcmhHtxzBVSKZFikxj7Ql4"
SONGS_WITH_SOUL_BONUS_CALLBACK = "music_bonus:check:20261210"

# Only registered campaigns may select a channel for a reward.
BONUS_CHANNELS = {
    SONGS_WITH_SOUL_BONUS_CALLBACK: (
        SONGS_WITH_SOUL_CHANNEL_ID, SONGS_WITH_SOUL_CHANNEL_NAME, SONGS_WITH_SOUL_CHANNEL_URL,
    ),
    BOUQUET_BONUS_CALLBACK: (BOUQUET_CHANNEL_ID, BOUQUET_CHANNEL_NAME, BOUQUET_CHANNEL_URL),
    MUSIC_BONUS_CALLBACK: (MUSIC_CHANNEL_ID, MUSIC_CHANNEL_NAME, MUSIC_CHANNEL_URL),
    GOOD_CARDS_BONUS_CALLBACK: (
        GOOD_CARDS_CHANNEL_ID, GOOD_CARDS_CHANNEL_NAME, GOOD_CARDS_CHANNEL_URL,
    ),
    BEST_CARDS_BONUS_CALLBACK: (
        BEST_CARDS_CHANNEL_ID, BEST_CARDS_CHANNEL_NAME, BEST_CARDS_CHANNEL_URL,
    ),
    MUSICAL_CARDS_BONUS_CALLBACK: (
        MUSICAL_CARDS_CHANNEL_ID, MUSICAL_CARDS_CHANNEL_NAME, MUSICAL_CARDS_CHANNEL_URL,
    ),
    ALL_CARDS_BONUS_CALLBACK: (
        ALL_CARDS_CHANNEL_ID, ALL_CARDS_CHANNEL_NAME, ALL_CARDS_CHANNEL_URL,
    ),
}

SUBSCRIPTION_REWARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_subscription_rewards (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    channel_id INTEGER NOT NULL,
    credited_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, channel_id)
);
"""


def music_bonus_buttons(callback: str = MUSIC_BONUS_CALLBACK):
    _, _, channel_url = BONUS_CHANNELS[callback]
    return keyboard([
        [{"type": "link", "text": "📣 Подписаться", "url": channel_url}],
        [{"type": "callback", "text": "✅ Проверить подписку", "payload": callback}],
        [{"type": "callback", "text": "🎨 Создать", "payload": MUSIC_BONUS_CREATE_CALLBACK}],
    ])


class SubscriptionRewardDatabaseMixin:
    async def subscription_reward_claimed(self, user_id: int, channel_id: int) -> bool:
        return await (await self._read_db().execute(
            "SELECT 1 FROM channel_subscription_rewards WHERE user_id=? AND channel_id=?",
            (user_id, channel_id),
        )).fetchone() is not None

    async def claim_subscription_reward(self, user_id: int, channel_id: int) -> tuple[str, int]:
        """The unique receipt and balance increment commit in one transaction."""
        async with self._lock:
            db = self._db()
            await db.execute("BEGIN IMMEDIATE")
            try:
                row = await (await db.execute(
                    "SELECT balance FROM users WHERE user_id=?", (user_id,),
                )).fetchone()
                if row is None:
                    await db.rollback()
                    return "missing_user", 0
                now = int(time.time())
                receipt = await db.execute(
                    "INSERT OR IGNORE INTO channel_subscription_rewards(user_id,channel_id,credited_at) "
                    "VALUES (?,?,?)", (user_id, channel_id, now),
                )
                result = "already"
                if receipt.rowcount == 1:
                    await db.execute(
                        "UPDATE users SET balance=balance+1,free_bonus_balance=free_bonus_balance+1,"
                        "updated_at=? WHERE user_id=?", (now, user_id),
                    )
                    result = "credited"
                row = await (await db.execute(
                    "SELECT balance FROM users WHERE user_id=?", (user_id,),
                )).fetchone()
                await db.commit()
                return result, int(row["balance"])
            except BaseException:
                await db.rollback()
                raise


async def check_music_channel_subscription(
    service, user_id: int, payload: str = MUSIC_BONUS_CALLBACK,
) -> None:
    campaign = BONUS_CHANNELS.get(payload)
    if campaign is None:
        await service.max.send_message(user_id, "Предложение не найдено. Откройте сообщение с акцией ещё раз.")
        return
    channel_id, channel_name, channel_url = campaign
    buttons = music_bonus_buttons(payload)
    if await service.db.subscription_reward_claimed(user_id, channel_id):
        await service.max.send_message(
            user_id, "🎁 +1 генерация за подписку на этот канал уже начислена.", buttons,
        )
        return
    try:
        members = await service.max.channel_members(channel_id, [user_id])
    except Exception:
        log.exception("Campaign channel subscription check failed")
        await service.max.send_message(
            user_id, "Не удалось проверить подписку. Попробуйте ещё раз чуть позже.", buttons,
        )
        return
    if user_id not in members:
        await service.max.send_message(
            user_id,
            f"Подписка на канал [{channel_name}]({channel_url}) пока не найдена. "
            "Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.", buttons,
        )
        return
    result, balance = await service.db.claim_subscription_reward(user_id, channel_id)
    if result == "credited":
        text = "🎉 **Подписка подтверждена!**\n\nВам начислена **+1 генерация**. " + f"Ваш баланс: **{balance}**."
    elif result == "already":
        text = "🎁 +1 генерация за подписку на этот канал уже начислена."
    else:
        text = "Не удалось найти ваш профиль. Откройте главное меню и попробуйте снова."
    await service.max.send_message(user_id, text, buttons)
