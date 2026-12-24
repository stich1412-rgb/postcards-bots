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
MUSICAL_CARDS_CHANNEL_ID = -80539729031388
MUSICAL_CARDS_CHANNEL_NAME = "Музыкальные открытки"
MUSICAL_CARDS_CHANNEL_URL = "https://max.ru/join/OdrjnoWwlXtNwVzViCJheDQb2GSgB6D4WvdRh5xv3ow"
MUSICAL_CARDS_BONUS_CALLBACK = "music_bonus:check:20261222"
# 22 December 2026, 12:50 Moscow time: only people who joined after this get the reward.
MUSICAL_CARDS_NEW_SINCE = 1797933000

# Only registered campaigns may select a channel for a reward.
# callback -> (channel id, channel name, join link, subscribe label, create label,
#              unix time since which a subscription counts as new, or None for anyone)
BONUS_CHANNELS = {
    MUSIC_BONUS_CALLBACK: (
        MUSIC_CHANNEL_ID, MUSIC_CHANNEL_NAME, MUSIC_CHANNEL_URL, "📣 Подписаться", "🎨 Создать", None,
    ),
    MUSICAL_CARDS_BONUS_CALLBACK: (
        MUSICAL_CARDS_CHANNEL_ID, MUSICAL_CARDS_CHANNEL_NAME, MUSICAL_CARDS_CHANNEL_URL,
        "📣 Подписаться на канал", "🎨 Создать открытку", MUSICAL_CARDS_NEW_SINCE,
    ),
}

SUBSCRIPTION_REWARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_subscription_rewards (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    channel_id INTEGER NOT NULL,
    credited_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, channel_id)
);
CREATE TABLE IF NOT EXISTS channel_subscription_baseline (
    user_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    recorded_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, channel_id)
);
"""


def music_bonus_buttons(callback: str = MUSIC_BONUS_CALLBACK):
    _, _, url, subscribe, create, _ = BONUS_CHANNELS[callback]
    return keyboard([
        [{"type": "link", "text": subscribe, "url": url}],
        [{"type": "callback", "text": "✅ Проверить подписку", "payload": callback}],
        [{"type": "callback", "text": create, "payload": MUSIC_BONUS_CREATE_CALLBACK}],
    ])


class SubscriptionRewardDatabaseMixin:
    async def subscription_reward_claimed(self, user_id: int, channel_id: int) -> bool:
        return await (await self._db().execute(
            "SELECT 1 FROM channel_subscription_rewards WHERE user_id=? AND channel_id=?",
            (user_id, channel_id),
        )).fetchone() is not None

    async def subscription_baseline_member(self, user_id: int, channel_id: int) -> bool:
        """True when the user was already in the channel before the campaign started."""
        return await (await self._db().execute(
            "SELECT 1 FROM channel_subscription_baseline WHERE user_id=? AND channel_id=?",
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


async def check_music_channel_subscription(service, user_id: int,
                                           callback: str = MUSIC_BONUS_CALLBACK) -> None:
    channel_id, channel_name, channel_url, _, _, new_since = BONUS_CHANNELS[callback]
    buttons = music_bonus_buttons(callback)
    if await service.db.subscription_reward_claimed(user_id, channel_id):
        await service.max.send_message(
            user_id, "🎁 +1 генерация за подписку на этот канал уже начислена.", buttons,
        )
        return
    old_subscriber = (
        f"Вы уже были подписаны на канал [{channel_name}]({channel_url}) до начала акции, "
        "а бонус начисляется только новым подписчикам. "
        "Создать открытку можно прямо сейчас 👇"
    )
    if await service.db.subscription_baseline_member(user_id, channel_id):
        await service.max.send_message(user_id, old_subscriber, buttons)
        return
    try:
        joined_at = await service.max.channel_member_join_time(channel_id, user_id)
    except Exception:
        log.exception("Channel subscription check failed channel=%s", channel_id)
        await service.max.send_message(
            user_id, "Не удалось проверить подписку. Попробуйте ещё раз чуть позже.", buttons,
        )
        return
    if joined_at is None:
        await service.max.send_message(
            user_id,
            f"Подписка на канал [{channel_name}]({channel_url}) пока не найдена. "
            "Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.", buttons,
        )
        return
    # A missing join time (0) is treated as new: never deny a reward on absent data.
    if new_since is not None and 0 < joined_at < new_since:
        await service.max.send_message(user_id, old_subscriber, buttons)
        return
    result, balance = await service.db.claim_subscription_reward(user_id, channel_id)
    if result == "credited":
        text = "🎉 **Подписка подтверждена!**\n\nВам начислена **+1 генерация**. " + f"Ваш баланс: **{balance}**."
    elif result == "already":
        text = "🎁 +1 генерация за подписку на этот канал уже начислена."
    else:
        text = "Не удалось найти ваш профиль. Откройте главное меню и попробуйте снова."
    await service.max.send_message(user_id, text, buttons)
