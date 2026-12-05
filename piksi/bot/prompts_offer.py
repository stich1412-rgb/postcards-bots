"""Subscription bonus campaign for the AI photo prompts channel."""

from .keyboards import keyboard


PROMPTS_CHANNEL_ID = -79114120032476
PROMPTS_CHANNEL_NAME = "Готовые промпты ИИ фотосессий"
PROMPTS_CHANNEL_URL = (
    "https://max.ru/join/IV91G1W4qZj3wizhxzxkhpX1T0mfIIPZWrxm9SRKSc8"
)
PROMPTS_OFFER_TEXT = (
    "**🎁 Получите +2 бесплатные генерации!**\n\n"
    f"Подпишитесь на канал [{PROMPTS_CHANNEL_NAME}]({PROMPTS_CHANNEL_URL}) "
    "и нажмите «✅ Проверить подписку».\n\n"
    "В канале вы найдёте готовые промпты для создания красивых ИИ-фотосессий.\n\n"
    "Бонус начисляется **один раз** пользователям, которые не были подписаны "
    "на канал на момент начала акции. После подтверждения подписки "
    "**2 генерации** появятся на вашем балансе 👇"
)


def prompts_offer_keyboard() -> list[dict]:
    return keyboard([
        [{
            "type": "link",
            "text": "📣 Подписаться на канал",
            "url": PROMPTS_CHANNEL_URL,
        }],
        [{
            "type": "callback",
            "text": "✅ Проверить подписку",
            "payload": "prompts:check",
        }],
    ])
