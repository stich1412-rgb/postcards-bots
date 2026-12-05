from __future__ import annotations

import logging
from urllib.parse import urlencode

from .texts import THEMES, ACTIVE_THEMES

log = logging.getLogger(__name__)

MANAGER_URL = (
    "https://max.ru/u/f9LHodD0cOJKYWdH6MGCxUqlxqgnx2rVsN0O1eDbeevsUm9SgFVAZTgJDrU"
    "?clckid=b13cce33"
)
SUPPORT_URL = "https://max.ru/se14274224_2_bot?start=support_piksi"


def keyboard(rows: list[list[dict]]) -> list[dict]:
    return [{"type": "inline_keyboard", "payload": {"buttons": rows}}]


def free_result_reminder_keyboard() -> list[dict]:
    from .payment_catalog import STARTER_PACKAGE
    return keyboard([
        [{'type': 'callback', 'text': f'🛒 Получить {STARTER_PACKAGE.label}',
          'payload': f'buy_package:{STARTER_PACKAGE.generations}'}],
        [{'type': 'callback', 'text': '📸 Создать ещё', 'payload': 'create_card'}],
    ])


def subscription_keyboard() -> list[dict]:
    return keyboard(
        [[{"type": "callback", "text": "✅ Проверить подписку", "payload": "check_subscription"}]]
    )


def begin_keyboard() -> list[dict]:
    return keyboard(
        [[{"type": "callback", "text": "📸 Создать", "payload": "create_card"}]]
    )


def main_menu_keyboard(*, can_create_post: bool = False, can_use_partner: bool = False) -> list[dict]:
    rows = [
            [{"type": "callback", "text": "📸 Создать", "payload": "create_card"}],
            [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
            [
                {"type": "callback", "text": "🎁 Бесплатные", "payload": "referral"},
            ],
    ]
    if can_use_partner:
        rows.append([{"type": "callback", "text": "🤝 Партнёрская программа", "payload": "partner"}])
    rows.append([{"type": "callback", "text": "🆘 Поддержка", "payload": "support"}])
    if can_create_post:
        rows.append([{"type": "callback", "text": "📝 Создать пост", "payload": "post:create"}])
    return keyboard(rows)


async def main_menu_for_user(db, user_id: int, *, can_create_post: bool = False) -> list[dict]:
    try:
        can_use_partner = await db.has_partner_access(user_id)
    except Exception:
        # Menu lookup failures must not interrupt delivery of a paid result.
        log.warning('Could not check partner menu access; hiding partner button')
        can_use_partner = False
    return main_menu_keyboard(can_create_post=can_create_post, can_use_partner=can_use_partner)


def channel_post_photo_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🎨 Сгенерировать без фото", "payload": "post:without_photo"}],
        [{"type": "callback", "text": "🏠 Вернуться в главное меню", "payload": "main_menu"}],
    ])


def channel_post_preview_keyboard(code: str) -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "✅ Опубликовать пост", "payload": f"post:publish:{code}"}],
        [{"type": "callback", "text": "🔄 Другой вариант", "payload": f"post:retry:{code}"}],
        [{"type": "callback", "text": "🏠 Вернуться в главное меню", "payload": "main_menu"}],
    ])


def theme_keyboard() -> list[dict]:
    def theme_button(key: str) -> dict:
        return {"type": "callback", "text": THEMES[key][0], "payload": f"theme:{key}"}

    layout = (
        ('photosession',),
        ('studio', 'business'),
        ('fashion', 'cinema'),
    )
    assert tuple(key for row in layout for key in row) == ACTIVE_THEMES
    rows = [[theme_button(key) for key in row] for row in layout]
    rows.append([{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}])
    return keyboard(rows)


def creation_back_keyboard() -> list[dict]:
    return keyboard(
        [[{"type": "callback", "text": "↩️ Назад", "payload": "creation_back"}]]
    )


def return_to_main_menu_keyboard() -> list[dict]:
    return keyboard(
        [[{
            "type": "callback",
            "text": "🏠 Вернуться в главное меню",
            "payload": "main_menu",
        }]]
    )


def group_photo_progress_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": "✅ Готово, создать фото", "payload": "group_photo:done"}],
            [{"type": "callback", "text": "↩️ Назад", "payload": "creation_back"}],
        ]
    )


def group_photo_redirect_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": "📸 Создать", "payload": "create_card"}],
            [{"type": "callback", "text": "🏠 Вернуться в главное меню", "payload": "main_menu"}],
        ]
    )


def paid_group_photo_keyboard(retry_payload: str | None = None) -> list[dict]:
    retry = (
        [[{"type": "callback", "text": "🔄 Продолжить создание", "payload": retry_payload}]]
        if retry_payload else []
    )
    return keyboard(
        [
            [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
            *retry,
            [{"type": "callback", "text": "↩️ К созданию", "payload": "create_card"}],
        ]
    )


def section_back_keyboard() -> list[dict]:
    return keyboard(
        [[{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}]]
    )


def support_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "💳 Как оплатить?", "payload": "support:how_pay"}],
        [{"type": "callback", "text": "💸 Списали деньги за подписку", "payload": "support:subscription_charge"}],
        [{"type": "callback", "text": "Платные генерации выше по качеству?", "payload": "support:paid_quality"}],
        [{"type": "callback", "text": "Почему не начислили за друга?", "payload": "support:referral_bonus"}],
        [{"type": "callback", "text": "✍️ Как правильно подавать запрос?", "payload": "support:how_prompt"}],
        [{"type": "callback", "text": "🖼 Не понравилось фото", "payload": "support:dislike_photo"}],
        [{"type": "link", "text": "Написать в поддержку", "url": SUPPORT_URL}],
        [{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}],
    ])


def photosession_photos_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🏠 Главное меню", "payload": "main_menu"}],
    ])


def photosession_retry_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🔄 Попробовать снова", "payload": "photosession:retry"}],
        [{"type": "callback", "text": "🏠 Главное меню", "payload": "main_menu"}],
    ])


def payment_help_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
    ])


def prompt_help_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🎨 Создать фото", "payload": "create_card"}],
    ])


def age_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": THEMES[key][0], "payload": f"theme:{key}"}]
            for key in ("age_young", "age_future", "age_couple_future")
        ]
        + [[{"type": "callback", "text": "↩️ Назад", "payload": "create_card"}]]
    )


def past_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": THEMES[key][0], "payload": f"theme:{key}"}]
            for key in (
                "past_1970s",
                "past_1980s",
                "past_1990s",
                "past_imperial",
                "past_birth_guess",
            )
        ]
        + [[{"type": "callback", "text": "↩️ Назад", "payload": "create_card"}]]
    )


def ussr_keyboard() -> list[dict]:
    return keyboard(
        [[{"type": "callback", "text": "🎲 Случайная роль", "payload": "theme:ussr_random"}]]
        + [
            [{"type": "callback", "text": THEMES[key][0], "payload": f"theme:{key}"}]
            for key in (
                "ussr_teacher",
                "ussr_engineer",
                "ussr_cosmonaut",
                "ussr_director",
                "ussr_artist",
                "ussr_conductor",
            )
        ]
        + [[{"type": "callback", "text": "↩️ Назад", "payload": "create_card"}]]
    )


def no_balance_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
            [{"type": "callback", "text": "🎁 Получить генерации", "payload": "referral"}],
        ]
    )


def balance_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
            [{"type": "callback", "text": "🎁 Бесплатные", "payload": "referral"}],
            [{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}],
        ]
    )


def referral_keyboard(referral_link: str) -> list[dict]:
    share_text = (
        "✨ Пикси — AI фотосессии по вашему фото в MAX!\n" + referral_link
    )
    share_url = "https://max.ru/:share?" + urlencode({"text": share_text})
    return keyboard(
        [
            [{"type": "link", "text": "📤 Поделиться ссылкой", "url": share_url}],
            [{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}],
        ]
    )


def bonus_offer_keyboard(channel_url: str, channel_code: str) -> list[dict]:
    return keyboard([
        [{"type": "link", "text": "📣 Подписаться на канал", "url": channel_url}],
        [{"type": "callback", "text": "✅ Проверить подписку", "payload": f"bonus:check:{channel_code}"}],
        [{"type": "callback", "text": "🎨 Создать фото", "payload": "create_card"}],
    ])


def bonus_success_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🎨 Создать фото", "payload": "create_card"}],
        [{"type": "callback", "text": "🎁 Получить ещё одну генерацию", "payload": "bonus:next"}],
    ])
