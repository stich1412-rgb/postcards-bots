from __future__ import annotations

from urllib.parse import urlencode

from .texts import THEMES, ACTIVE_THEMES, ANIMATE_PHOTO_ENABLED, TOAST_BUTTON


MANAGER_URL = (
    "https://max.ru/u/f9LHodD0cOJKYWdH6MGCxUqlxqgnx2rVsN0O1eDbeevsUm9SgFVAZTgJDrU"
    "?clckid=b13cce33"
)
SUPPORT_URL = "https://max.ru/se14274224_2_bot"


def animate_photo_rows() -> list[list[dict]]:
    """The "Animate photo" button row; nothing while the section is switched off."""
    if not ANIMATE_PHOTO_ENABLED:
        return []
    return [[{"type": "callback", "text": "🎬 Оживить фото", "payload": "theme:animate_photo"}]]


def keyboard(rows: list[list[dict]]) -> list[dict]:
    return [{"type": "inline_keyboard", "payload": {"buttons": rows}}]


def subscription_keyboard() -> list[dict]:
    return keyboard(
        [[{"type": "callback", "text": "✅ Проверить подписку", "payload": "check_subscription"}]]
    )


def begin_keyboard() -> list[dict]:
    return main_menu_keyboard()


def main_menu_keyboard(
    *, can_create_post: bool = False, can_manage_scheduled_posts: bool = False
) -> list[dict]:
    rows = [
            [{"type": "callback", "text": "🎨 Создать", "payload": "create_card"}],
            *animate_photo_rows(),
            [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
            [
                {"type": "callback", "text": "🎁 Пригласить", "payload": "referral"},
                {"type": "callback", "text": "🆘 Поддержка", "payload": "support"},
            ],
            [{"type": "callback", "text": "🤝 Партнёрская программа", "payload": "partner"}],
    ]
    if can_create_post:
        rows.append([{"type": "callback", "text": "📝 Создать пост", "payload": "post:create"}])
    if can_manage_scheduled_posts:
        rows.append([{"type": "callback", "text": "🗓 Запланированные посты", "payload": "post:planned:0"}])
    return keyboard(rows)


def video_result_keyboard(*, low_balance: bool = False) -> list[dict]:
    attachments = balance_keyboard() if low_balance else main_menu_keyboard()
    for attachment in attachments:
        payload = attachment.get('payload', {})
        rows = payload.get('buttons', [])
        payload['buttons'] = [kept for row in rows
                              if (kept := [b for b in row if b.get('payload') not in {'referral', 'support', 'partner'}])]
    return attachments


def image_result_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🎨 Создать", "payload": "create_card"}],
        [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
        [{"type": "callback", "text": "🏠 Главное меню", "payload": "result:main_menu"}],
    ])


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
        ('custom',),
        ('new_year',),
        ('birthday',),
        ('morning', 'night'),
        ('anniversary', 'group_photo'),
        ('reference_photo', 'cleanup'),
    )
    # The free toasts are not a generation theme; "Приглашения" follows them.
    tail = ('invitation',)
    assert tuple(key for row in layout for key in row) + tail == ("custom",) + tuple(key for key in ACTIVE_THEMES if key not in {"animate_photo", "photosession", "custom"})
    rows = [[theme_button(key) for key in row] for row in layout]
    rows.extend(animate_photo_rows())
    rows.append([{"type": "callback", "text": TOAST_BUTTON, "payload": "toast:start"}])
    rows.extend([theme_button(key)] for key in tail)
    rows.append([{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}])
    return keyboard(rows)


def invitation_choice_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": "📸 С фото человека", "payload": "invitation:photo"}],
            [{"type": "callback", "text": "🖋 Без фото", "payload": "invitation:text"}],
            [{"type": "callback", "text": "↩️ Назад", "payload": "creation_back"}],
        ]
    )


def toast_keyboard() -> list[dict]:
    return keyboard(
        [[{"type": "callback", "text": "↩️ К категориям", "payload": "create_card"}]]
    )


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
            [{"type": "callback", "text": "👥 Совместное", "payload": "theme:group_photo"}],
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
            [{"type": "callback", "text": "↩️ К категориям", "payload": "create_card"}],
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


def payment_help_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
    ])


def prompt_help_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🎨 Создать открытку", "payload": "create_card"}],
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
            [{"type": "callback", "text": "🏠 Главное меню", "payload": "result:main_menu"}],
        ]
    )


def balance_keyboard() -> list[dict]:
    return keyboard(
        [
            [{"type": "callback", "text": "🛒 Пополнить", "payload": "buy_generations"}],
            [{"type": "callback", "text": "🎨 Создать", "payload": "create_card"}],
            [{"type": "callback", "text": "🎁 Пригласить", "payload": "referral"}],
            [{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}],
        ]
    )


def free_result_reminder_keyboard() -> list[dict]:
    return keyboard(
        [
            [
                {
                    "type": "callback",
                    "text": "🛒 Получить 3 генерации — 90 ₽",
                    "payload": "reminder_buy:3",
                }
            ],
            [
                {
                    "type": "callback",
                    "text": "🎨 Выбрать другую категорию",
                    "payload": "create_card",
                }
            ],
            [
                {
                    "type": "callback",
                    "text": "Отказаться от рассылки",
                    "payload": "marketing:unsubscribe",
                }
            ],
        ]
    )


def referral_keyboard(referral_link: str) -> list[dict]:
    share_text = (
        "🎨 Создайте бесплатную авторскую открытку по фото в MAX!\n" + referral_link
    )
    share_url = "https://max.ru/:share?" + urlencode({"text": share_text})
    return keyboard(
        [
            [{"type": "link", "text": "📤 Поделиться ссылкой", "url": share_url}],
            [{"type": "callback", "text": "🎁 Получить бесплатные генерации", "payload": "bonus:next"}],
            [
                {"type": "callback", "text": "🎨 Создать", "payload": "create_card"},
            ],
            [{"type": "callback", "text": "↩️ Назад", "payload": "main_menu"}],
        ]
    )


def bonus_offer_keyboard(channel_url: str, channel_code: str) -> list[dict]:
    return keyboard([
        [{"type": "link", "text": "📣 Подписаться на канал", "url": channel_url}],
        [{"type": "callback", "text": "✅ Проверить подписку", "payload": f"bonus:check:{channel_code}"}],
        [{"type": "callback", "text": "🎨 Создать открытку", "payload": "create_card"}],
    ])


def bonus_success_keyboard() -> list[dict]:
    return keyboard([
        [{"type": "callback", "text": "🎨 Создать открытку", "payload": "create_card"}],
        [{"type": "callback", "text": "🎁 Получить ещё одну генерацию", "payload": "bonus:next"}],
    ])
