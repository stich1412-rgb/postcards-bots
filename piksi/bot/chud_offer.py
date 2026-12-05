"""Public copy and callback for the Chudesnye Otkrytki subscription bonus."""

from .keyboards import keyboard


CHUD_CHANNEL_NAME = 'Чудесные открытки'
CHUD_CHANNEL_URL = 'https://max.ru/join/MM6NwbOCG4TfNKAMtXTABDm3N3kuU_AfsRAY0sHwQco'
CHUD_OFFER_TEXT = (
    '**🎁 Получите +1 бесплатную генерацию!**\n\n'
    f'Подпишитесь на канал [{CHUD_CHANNEL_NAME}]({CHUD_CHANNEL_URL}) '
    'и нажмите «✅ Проверить подписку».\n\n'
    'Бонус начисляется **один раз** тем, кто **раньше не состоял** в этом канале. '
    'После подтверждения подписки генерация появится на вашем балансе 👇'
)


def chud_offer_keyboard() -> list[dict]:
    return keyboard([
        [{'type': 'link', 'text': '📣 Подписаться на канал', 'url': CHUD_CHANNEL_URL}],
        [{'type': 'callback', 'text': '✅ Проверить подписку', 'payload': 'chud:check'}],
    ])
