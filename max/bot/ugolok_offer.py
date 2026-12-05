"""Public copy and callback for the Ugolok Otkrytok subscription bonus."""

from .keyboards import keyboard


UGOLOK_CHANNEL_NAME = 'Уголок Открыток'
UGOLOK_CHANNEL_URL = 'https://max.ru/join/qgsu2R-YJK263Jt-rNKNUfuAg4M751_T7XOmBz-t5W8'
UGOLOK_OFFER_TEXT = (
    '**🎁 Получите +1 бесплатную генерацию!**\n\n'
    f'Подпишитесь на канал [{UGOLOK_CHANNEL_NAME}]({UGOLOK_CHANNEL_URL}) '
    'и нажмите «✅ Проверить подписку».\n\n'
    'Бонус начисляется **один раз** только тем, кто **раньше не состоял** '
    'в этом канале. После подтверждения подписки генерация появится на вашем балансе 👇'
)


def ugolok_offer_keyboard() -> list[dict]:
    return keyboard([
        [{'type': 'link', 'text': '📣 Подписаться на канал', 'url': UGOLOK_CHANNEL_URL}],
        [{'type': 'callback', 'text': '✅ Проверить подписку', 'payload': 'ugolok:check'}],
    ])
