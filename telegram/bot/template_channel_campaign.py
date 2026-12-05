"""Approved-preview assets for the Telegram template channel announcement."""
from pathlib import Path

from .keyboards import template_channel_bonus_keyboard


IMAGE = Path(__file__).parent / 'assets/campaigns/template-channel-20261019.png'
TEXT = (
    '✨ **Ваш новый образ — уже в нашем канале!**\n\n'
    'Красивые фотосессии, праздничные образы и необычные идеи — '
    'выбирайте готовый шаблон и повторяйте его со своим фото.\n\n'
    '🎁 **За подписку на канал — +1 генерация в подарок!**\n\n'
    'Подпишитесь, затем нажмите **«Получить +1 генерацию»** ниже.'
)


def buttons(channel_url: str):
    return template_channel_bonus_keyboard(channel_url)
