"""One-time generation bonus for the Otkrytki | Pozdravleniya channel."""

from .keyboards import keyboard


OCT08_CHANNEL_ID = -78827975570105
OCT08_CHANNEL_NAME = "Открытки | Поздравления"
OCT08_CHANNEL_URL = "https://max.ru/join/MgXmdprNu41ZpYIAGcrRxWoky4svbYbpNtH1aYnbsrM"


def oct08_offer_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "link", "text": "📣 Перейти в канал", "url": OCT08_CHANNEL_URL}],
        [{"type": "callback", "text": "✅ Проверить подписку", "payload": "oct08:check"}],
        [{"type": "callback", "text": "🎨 Создать открытку", "payload": "oct08:create_card"}],
    ])
