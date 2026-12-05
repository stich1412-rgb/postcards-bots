"""Public copy and callback for the Krasivye Otkrytki subscription bonus."""

from .keyboards import keyboard


KRAS_CHANNEL_NAME = 'Красивые открытки'
KRAS_CHANNEL_URL = 'https://max.ru/join/ovlxQHYG3AikzW7BH1hsm4cudyjkvvFoSQlYK0lpkJs'
KRAS_OFFER_TEXT = (
    '**🎁 Получите +1 бесплатную генерацию!**\n\n'
    f'Подпишитесь на канал [{KRAS_CHANNEL_NAME}]({KRAS_CHANNEL_URL}) '
    'и нажмите «✅ Проверить подписку».\n\n'
    'Бонус начисляется **один раз** только тем, кто **раньше не состоял** '
    'в этом канале. После подтверждения подписки генерация появится на вашем балансе 👇'
)


def kras_offer_keyboard() -> list[dict]:
    return keyboard([
        [{'type': 'link', 'text': '📣 Подписаться на канал', 'url': KRAS_CHANNEL_URL}],
        [{'type': 'callback', 'text': '✅ Проверить подписку', 'payload': 'kras:check'}],
    ])
