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

SUBSCRIPTION_REWARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_subscription_rewards (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    channel_id INTEGER NOT NULL,
    credited_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, channel_id)
);
"""


def music_bonus_buttons():
    return keyboard([
        [{"type": "link", "text": "📣 Подписаться", "url": MUSIC_CHANNEL_URL}],
        [{"type": "callback", "text": "✅ Проверить подписку", "payload": MUSIC_BONUS_CALLBACK}],
        [{"type": "callback", "text": "🎨 Создать", "payload": MUSIC_BONUS_CREATE_CALLBACK}],
    ])


class SubscriptionRewardDatabaseMixin:
    async def subscription_reward_claimed(self, user_id: int, channel_id: int) -> bool:
        return await (await self._db().execute(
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


async def check_music_channel_subscription(service, user_id: int) -> None:
    buttons = music_bonus_buttons()
    if await service.db.subscription_reward_claimed(user_id, MUSIC_CHANNEL_ID):
        await service.max.send_message(
            user_id, "🎁 +1 генерация за подписку на этот канал уже начислена.", buttons,
        )
        return
    try:
        members = await service.max.channel_members(MUSIC_CHANNEL_ID, [user_id])
    except Exception:
        log.exception("Music channel subscription check failed")
        await service.max.send_message(
            user_id, "Не удалось проверить подписку. Попробуйте ещё раз чуть позже.", buttons,
        )
        return
    if user_id not in members:
        await service.max.send_message(
            user_id,
            f"Подписка на канал [{MUSIC_CHANNEL_NAME}]({MUSIC_CHANNEL_URL}) пока не найдена. "
            "Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.", buttons,
        )
        return
    result, balance = await service.db.claim_subscription_reward(user_id, MUSIC_CHANNEL_ID)
    if result == "credited":
        text = "🎉 **Подписка подтверждена!**\n\nВам начислена **+1 генерация**. " + f"Ваш баланс: **{balance}**."
    elif result == "already":
        text = "🎁 +1 генерация за подписку на этот канал уже начислена."
    else:
        text = "Не удалось найти ваш профиль. Откройте главное меню и попробуйте снова."
    await service.max.send_message(user_id, text, buttons)
