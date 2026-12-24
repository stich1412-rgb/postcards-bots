from __future__ import annotations

from .openai_image_fallback import IMAGE_REQUEST, ImageRequest, ImageFallbackUncertain

from .animation_gift_db import ANIMATION_GIFT_ENABLED
from .animation_gift import (AnimationGiftPipeline, GIFT_MENU_TEXT, GiftRetryLater,
                             GiftSubmissionUncertain, GiftGenerationFailed)

from .marketing import OPT_OUT_CALLBACK
from .webhook_backlog import (cosmetic_requests_deferred, skip_navigation_reply,
                              handling_inbox_update, inbox_received_at_ms)
from .photo_input import (photo_input, photos_ready, photo_input_context,
                          note_photo_input, DuplicatePhotoAdmission, is_photo_attachment,
                          document_image_counts)
from .max_client import marketing_delivery

from .music_channel_bonus import (
    MUSIC_BONUS_CALLBACK, MUSIC_BONUS_CREATE_CALLBACK, SONGS_WITH_SOUL_CHANNEL_ID,
    SONGS_WITH_SOUL_CHANNEL_NAME, SONGS_WITH_SOUL_CHANNEL_URL, check_music_channel_subscription,
)
from .hour_subscription_offer import HourSubscriptionOffer
from .queue_wakeup import wait_for_queue_change

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import time
import zipfile
from dataclasses import asdict, dataclass, replace
from collections.abc import Awaitable, Callable
from functools import partial
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .channel_posts_excel import create_channel_posts_workbook
from .image_review import OUTPUT_IMAGE_POLICY_VERSION
from .content_safety import ContentSafetyClient, ContentSafetyError
from .video_output_review import VideoOutputRejected, VideoOutputReviewer, VideoReviewUnavailable
from .country_restrictions import (
    RESTRICTED_COUNTRY_CATEGORY,
    RESTRICTED_POLITICIAN_CATEGORY,
    restriction_message,
)
from .keyboards import image_result_keyboard, video_result_keyboard
from .keyboards import animate_photo_rows
from .keyboards import invitation_choice_keyboard, toast_keyboard
from .texts import (
    INVITATION_CHOICE, INVITATION_DETAILS, INVITATION_DETAILS_ACCEPTED_PHOTO,
    TOAST_FAILED, TOAST_INTRO, TOAST_LIMIT_REACHED, TOAST_UNAVAILABLE,
)
from .toasts import TOAST_DAILY_LIMIT, ToastError
from .openai_images import build_invitation_prompt
from .texts import ANIMATE_PHOTO_ENABLED
from .db import Database
from .generation_recovery import (
    persist_failure_intent,
    apply_video_submission,
    failure_intent_exists,
    persist_video_submission,
    refund_failed_generation,
    replay_generation_recovery,
    saved_video_submission,
)
from .reference_scene import describe_reference_scene, reference_aspect_ratio
from .delivery_receipts import (
    begin_result_delivery,
    begin_image_message,
    confirm_image_message,
    reset_rejected_image_message,
    prepare_separate_image_delivery,
    persist_ready_result,
    ready_results,
    ready_video_review,
    save_ready_video_review,
    load_ready_image,
    load_ready_images,
    persist_ready_images,
    receipt_io,
    clear_completed_delivery_receipt,
    clear_rejected_ready_result,
    defer_ready_result,
    clear_result_delivery_intent,
    delivery_receipt_exists,
    finalize_delivery_receipt,
    persist_delivery_receipt,
    persist_uncertain_delivery_receipt,
    replay_delivery_receipts,
)
from .bonus_hub_db import BONUS_HUB_CHANNELS, BONUS_TEST_ADMIN_ID
from .daily_styles import PER_GENERATION_THEMES, moscow_date
from .keyboards import (
    MANAGER_URL,
    SUPPORT_URL,
    balance_keyboard,
    bonus_offer_keyboard,
    bonus_success_keyboard,
    channel_post_photo_keyboard,
    channel_post_preview_keyboard,
    creation_back_keyboard,
    free_result_reminder_keyboard,
    group_photo_progress_keyboard,
    group_photo_redirect_keyboard,
    main_menu_keyboard,
    keyboard,
    no_balance_keyboard,
    paid_group_photo_keyboard,
    payment_help_keyboard,
    prompt_help_keyboard,
    referral_keyboard,
    return_to_main_menu_keyboard,
    section_back_keyboard,
    support_keyboard,
    subscription_keyboard,
    theme_keyboard,
)
from .max_client import MaxAPIError, MaxClient, MaxDeliveryUncertainError, message_id_from_response
from .openai_images import (
    OpenAIImagesClient, build_channel_post_recreation_prompt,
    build_reference_photo_prompt, build_prompt,
)
from .reapi_video import ReAPIVideoClient
from .payment_catalog import PACKAGES
from .texts import (
    CHOOSE_THEME,
    CUSTOM_DESCRIPTION,
    SEND_PHOTO,
    SEND_COUPLE_PHOTO,
    SUBSCRIPTION_AFTER_PHOTO,
    SUBSCRIPTION_CONFIRMED_GENERATION,
    THEMES,
    WELCOME,
    ACTIVE_THEMES,
    PHOTOSESSION_DESCRIPTION,
    SEND_PHOTOSESSION_PHOTO,
    GROUP_PHOTO_DESCRIPTION,
    GROUP_PHOTO_UPLOAD,
    CLEANUP_DESCRIPTION,
    SEND_CLEANUP_PHOTO,
    REFERENCE_PHOTO_UPLOAD,
    REFERENCE_DESCRIPTION,
    REFERENCE_PERSON_PHOTO,
)
from .yandex_metrica import YandexMetricaClient
from . import vk_ads
from .yookassa import PaymentService
from .theme_examples import ThemeExamples
from .partners import (
    PartnerProgram,
    PARTNER_PROGRAM_PAYLOAD,
    partner_code,
    partner_recruit_code,
    safe as markdown_safe,
)
from .chud_offer import CHUD_CHANNEL_NAME, CHUD_CHANNEL_URL, chud_offer_keyboard
from .kras_offer import KRAS_CHANNEL_NAME, KRAS_CHANNEL_URL, kras_offer_keyboard
from .oct08_offer import (
    OCT08_CHANNEL_ID,
    OCT08_CHANNEL_NAME,
    OCT08_CHANNEL_URL,
    oct08_offer_keyboard,
)
from .ugolok_offer import (
    UGOLOK_CHANNEL_NAME,
    UGOLOK_CHANNEL_URL,
    ugolok_offer_keyboard,
)
from .prompts_offer import (
    PROMPTS_CHANNEL_ID,
    PROMPTS_CHANNEL_NAME,
    PROMPTS_CHANNEL_URL,
    prompts_offer_keyboard,
)


log = logging.getLogger(__name__)
# Seconds before an image generation with an unknown outcome is refunded; 0 disables.
UNCERTAIN_IMAGE_REFUND_AFTER = int(os.getenv('UNCERTAIN_IMAGE_REFUND_AFTER', '600'))
BONUS_HUB_DETAILS = {
    'ugolok': (UGOLOK_CHANNEL_NAME, UGOLOK_CHANNEL_URL),
    'chud': (CHUD_CHANNEL_NAME, CHUD_CHANNEL_URL),
    'kras': (KRAS_CHANNEL_NAME, KRAS_CHANNEL_URL),
    'ideas': ('Идеи для фотосессий', PROMPTS_CHANNEL_URL),
    'songs': (SONGS_WITH_SOUL_CHANNEL_NAME, SONGS_WITH_SOUL_CHANNEL_URL),
}
# Channels outside the configured main channels carry their own chat id.
BONUS_HUB_CHAT_IDS = {'ideas': PROMPTS_CHANNEL_ID, 'songs': SONGS_WITH_SOUL_CHANNEL_ID}
# A start by the public partner link within this time of signing up is a newcomer's start.
NEWCOMER_START_SECONDS = 60
REFERRAL_RE = re.compile(r"^ref_(\d+)$")
DIRECT_RE = re.compile(r"^(?:yd|direct)_(\d{1,32})$", re.IGNORECASE)
SITE_RE = re.compile(r"^site_(\d{1,32})$", re.IGNORECASE)
CAMPAIGN_RE = re.compile(r"^ad_([a-f0-9]{16})$", re.IGNORECASE)
CHANNEL_POST_RE = re.compile(r"^post_([a-f0-9]{16})$", re.IGNORECASE)
CHANNEL_POST_CODE_RE = re.compile(r"^[a-f0-9]{16}$")
CHANNEL_POST_STAFF_ID = 224109567
CHANNEL_POST_OWNER_ID = 5486300
CHANNEL_POST_PROMPT_MAX_LENGTH = 1000
CHANNEL_POST_STAFF_PROMPT_MAX_LENGTH = 4000
CHANNEL_POST_CHAT_ID = -79114120032476
CHANNEL_POST_IMAGE_DIR = Path('data/channel_posts')
CHANNEL_POST_TIMEZONE = ZoneInfo('Europe/Moscow')
CHANNEL_POST_SCHEDULE_STATE = 'awaiting_channel_post_schedule'
ADD_GENERATIONS_OPERATOR_IDS = frozenset({131335867})
# A published ad link accidentally omitted its final character. Keep this exact
# legacy payload mapped to the existing campaign; do not accept arbitrary short IDs.
CAMPAIGN_CODE_ALIASES = {
    "acf3d20c6b3f2ba": "acf3d20c6b3f2ba2",
    "29514a21cbc3f32": "29514a21cbc3f320",  # vk_ads_12october
}
CAMPAIGN_NAME_RE = re.compile(r"^[\w .-]{1,80}$", re.UNICODE)
RETENTION_CACHE_SECONDS = 600
MEMBERSHIP_BATCH_SIZE = 100
RETENTION_REQUESTS_PER_WAVE = 15
PARTNER_DAILY_BONUS_AMOUNT = 5
PARTNER_DAILY_BONUS_THRESHOLD = 100
PARTNER_DAILY_BONUS_WINDOW_SECONDS = 7 * 24 * 60 * 60
PARTNER_DAILY_BONUS_CHECK_INTERVAL_SECONDS = 60 * 60
PARTNER_CREATIVE_STATE = 'awaiting_partner_creative'
PARTNER_CREATIVE_CAPTION = '**В MAX появился бот**, в котором обычные селфи превращаются в крутые фотосессии ✨'
PARTNER_CREATIVE_DESCRIPTION_LIMIT = 1000

FREE_RESULT_REMINDERS_ENABLED = False
FREE_RESULT_REMINDER_DELAY_SECONDS = 30 * 60
FREE_RESULT_REMINDER_CHECK_INTERVAL_SECONDS = 30
FREE_RESULT_REMINDER_RETRY_SECONDS = 10 * 60
FREE_RESULT_REMINDER_MAX_ATTEMPTS = 3
INPUT_PHOTO_BLOCKING_CATEGORIES = frozenset(
    {
        "unsafe:adult_sexual",
        "unsafe:sexual_minors",
        "unsafe:graphic_violence",
        "unsafe:self_harm",
        RESTRICTED_COUNTRY_CATEGORY,
    }
)
OUTPUT_UNSAFE_BLOCKING_CATEGORIES = (
    INPUT_PHOTO_BLOCKING_CATEGORIES - {RESTRICTED_COUNTRY_CATEGORY}
)
MILITARY_REQUEST_RE = re.compile(
    r"(?iu)\b(?:военн\w*|воин\w*|войн\w*|солдат\w*|армей\w*|армия|армии|"
    r"камуфляж\w*|спецназ\w*|пехот\w*|десант\w*|танк\w*|оружи\w*|"
    r"пулем[её]т\w*|автоматчик\w*|генерал\w*|полковник\w*|"
    r"military|soldier\w*|army|armed\s+forces|camouflage|combat|"
    r"battlefield|warfare)\b|\bна\s+фронте\b"
)


def requires_military_output_review(theme: str, description: str | None) -> bool:
    """Review the result only when the user's request has military context."""
    return MILITARY_REQUEST_RE.search(f"{theme} {description or ''}") is not None


VIDEO_DURATION = 6
VIDEO_RESOLUTION = "720p"
VIDEO_GENERATION_COST = 2
# Stored in place of a photo address for an invitation that is drawn from text alone.
TEXT_ONLY_SOURCE = 'text-only:invitation'
# Jobs reserved under the previous tariff are still processed and refunded as booked.
PREVIOUS_VIDEO_TARIFFS = frozenset({(6, "480p", 1)})
# Historical reservations retain their original debits/refunds and accepted tasks.
LEGACY_VIDEO_COSTS = {(6, "480p"): 4, (10, "480p"): 8,
                      (6, "720p"): 6, (10, "720p"): 12}
VIDEO_DESCRIPTION_MAX_LENGTH = 300
QUEUE_MAIN_MENU_HINT = (
    "\n\nПока можете вернуться в главное меню и начать "
    "следующую генерацию."
)
VIDEO_DESCRIPTION_TEXT = """✍️ **Опишите, что должно происходить в видео**

Напишите одно простое действие:"""
UNSAFE_TEXT_MESSAGE = (
    "**⛔ Такое описание нельзя использовать.**\n\n"
    "Отправьте другой вариант без материалов 18+, жестокости, опасных или "
    "незаконных действий."
)
UNSAFE_IMAGE_MESSAGE = (
    "**⛔ Фотография не прошла проверку безопасности и была удалена.**\n\n"
    "Пришлите другое фото без материалов 18+, жестокости и другого "
    "неприемлемого содержимого."
)
MODERATION_UNAVAILABLE_MESSAGE = (
    "Не удалось проверить содержимое прямо сейчас. Генерация не списана — "
    "попробуйте отправить материал ещё раз немного позже."
)


def video_cost(duration: int, resolution: str) -> int:
    if (duration, resolution) != (VIDEO_DURATION, VIDEO_RESOLUTION):
        raise ValueError("New videos must be 6 seconds at 720p")
    return VIDEO_GENERATION_COST


def valid_reserved_video_cost(duration: int, resolution: str, cost: int) -> bool:
    return (
        (duration, resolution, cost) == (VIDEO_DURATION, VIDEO_RESOLUTION, VIDEO_GENERATION_COST)
        or (duration, resolution, cost) in PREVIOUS_VIDEO_TARIFFS
        or LEGACY_VIDEO_COSTS.get((duration, resolution)) == cost
    )


TARIFF_CHANGE_CUTOFF_AT = 1_790_456_400  # 2026-09-27 00:00:00 Europe/Moscow
# Fixed signup-cohort boundary; never advance it on restart or report requests.
NEW_USER_CONVERSION_STARTED_AT = 1_792_790_313  # 2026-10-24 00:18:33 Europe/Moscow
WELCOME_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "welcome.png"
VIDEO_QUEUED_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "video_queued_magic_20261117.png"
PHOTO_QUEUED_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "photo_queued_20261104.png"
NO_BALANCE_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "create_more_20261111.png"
MAIN_MENU_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "main_menu.png"
BALANCE_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "balance.png"
REFERRAL_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "referral.png"
SUPPORT_IMAGE_PATH = Path("/app/data/support_intro_v3_20261009.png")
ANIMATE_PHOTO_PREVIEW_PATH = (
    Path(__file__).resolve().parent / "assets" / "animate_photo_preview.png"
)
PAYMENT_HELP_VIDEO_PATH = Path("/app/data/payment_help_20261008.mp4")
PROMPT_HELP_VIDEO_PATH = Path("/app/data/prompt_help_20261009.mp4")
PAYMENT_HELP_TEXT = (
    "**💳 Как купить генерации**\n\n"
    "1. В главном меню нажмите **«🛒 Купить генерации»**.\n"
    "2. Выберите подходящий пакет.\n"
    "3. Нажмите **«✅ Согласен, продолжить»**.\n"
    "4. Если бот попросит, отправьте email для чека.\n"
    "5. Перейдите по кнопке **«💳 Оплатить в ЮKassa»** и завершите оплату.\n"
    "6. Генерации начислятся автоматически. Если баланс не обновился, "
    "нажмите **«✅ Проверить оплату»** под ссылкой на оплату.\n\n"
    "В видео показан весь путь 👆"
)
PROMPT_HELP_TEXT = (
    "**✍️ Как правильно описать будущую открытку**\n\n"
    "1. Нажмите **«🎨 Создать» → «По своему описанию»**.\n"
    "2. Напишите, **где находится человек и что происходит**: место, "
    "одежда, поза, настроение, освещение и желаемый стиль.\n"
    "3. Уточните важные детали: например, **«сохранить лицо человека "
    "с фото»**, **«без надписей»** или укажите точный текст надписи.\n"
    "4. Пришлите **одну чёткую фотографию** с хорошо видимым лицом.\n\n"
    "**Пример:** «Сохранить лицо женщины с фото. Она сидит в уютном кафе "
    "у окна, в синем платье, улыбается. Мягкий дневной свет, "
    "реалистичная фотография. Без надписей».\n\n"
    "Чем конкретнее описание, тем легче получить задуманный результат. "
    "В видео показано, как это сделать 👆"
)
SUBSCRIPTION_CHARGE_HELP_TEXT = (
    "💸 **Списали деньги за подписку**\n\n"
    "**У нас нет подписок и автоматических списаний**. "
    "Генерации оплачиваются только после того, как вы сами открыли ссылку "
    "на оплату и подтвердили платёж через банк.\n\n"
    "Проверьте чек и название продавца: возможно, списание относится "
    "к другому сервису. Если вы уверены, что оплачивали в нашем сервисе, "
    "пришлите чек в поддержку: https://clck.ru/3QRsyy"
)
SUPPORT_INTRO_TEXT = "🆘 **Поддержка**\n\nВыберите тему, с которой нужна помощь:"
PAID_QUALITY_HELP_TEXT = (
    "✨ **Платные генерации выше по качеству?**\n\n"
    "За одно создание вы получаете **одно изображение**. "
    "Для бесплатных и платных генераций используется одинаковый режим качества. "
    "Изображения создаются в квадратном формате."
)
REFERRAL_BONUS_HELP_TEXT = (
    "🎁 **Почему не начислили за друга?**\n\n"
    "Друг должен **впервые открыть бота по вашей ссылке** и успешно "
    "использовать свою **первую бесплатную генерацию**. После получения "
    "им результата бонус начислится автоматически. Если друг уже раньше "
    "открывал бота, бонус за него не начисляется."
)
ANIMATE_PHOTO_MENU_TEXT = (
    "🎬 Оживление фото\n\n"
    f"Стоимость — {VIDEO_GENERATION_COST} генерации.\n\n"
    "📸 Отправьте одну фотографию:"
)
ADMIN_COMMANDS_TEXT = """**🛠 Команды администратора**

**Основные команды**
`/start` — приветствие и главное меню
`/menu` — выбор категории
`/balance` — баланс генераций
`/ref` — реферальная программа
`/partner` — партнёрская программа
`/id` — показать ваш MAX ID
`/id ID` — кликабельная ссылка на пользователя (только администратор)

**Статистика**
`/stats` — общая статистика пользователей, генераций и оплат
`/day` — статистика по дням за последние 3 дня
`/allclients` — уникальные покупатели и повторные продажи
`/orders_all` — покупки каждого тарифа за всё время
`/stat_tariffs` — конверсия тарифов и новых пользователей в первую покупку
`/stat_documents` — PNG/JPG, отправленные документом
`/stat_reminders` — нажатия и оплаты из напоминания
`/top` — пользователи с наибольшей суммой покупок
`/ostatok` — остаток платных и бесплатных генераций
`/categories` — популярность категорий
`/partners` — общая статистика партнёров
`/partners ID` — статистика определённого партнёра
`/chud` — статистика акции «Чудесные открытки»
`/kras` — статистика акции «Красивые открытки»
`/ugol` — статистика акции «Уголок Открыток»
`/prompts` — статистика акции «Готовые промпты»
`/promt` — Excel-статистика опубликованных шаблонов
`/bonus` — пользователи и генерации из кнопки бесплатных бонусов

**Управление**
`/add ID количество` — начислить генерации пользователю
`/cash ID сумма` — учесть выплату партнёру
`/open ID` — открыть пользователю партнёрскую программу
`/link Название` — создать или проверить рекламную ссылку
`/base` — скачать резервную копию базы

Отправьте `/`, `/admin` или `/commands`, чтобы снова увидеть этот список."""
USSR_ROLE_DESCRIPTIONS = {
    "ussr_teacher": (
        "Школьный педагог",
        "По одному взгляду становилось ясно: дневник лучше было принести сразу.",
    ),
    "ussr_engineer": (
        "Инженер",
        "Могли починить всё — от радиоприёмника до пятилетнего плана.",
    ),
    "ussr_cosmonaut": (
        "Космонавт",
        "К звёздам отправились бы первыми, но сначала — обязательная фотография для стенгазеты.",
    ),
    "ussr_director": (
        "Директор завода",
        "План выполнялся досрочно уже от одного вашего появления в цехе.",
    ),
    "ussr_artist": (
        "Звезда сцены",
        "После вашего номера аплодировали бы даже строгие члены худсовета.",
    ),
    "ussr_conductor": (
        "Проводник поезда",
        "Чай был самым вкусным, а разговоры в вагоне — самыми душевными.",
    ),
}


@dataclass(frozen=True, slots=True)
class GenerationJob:
    user_id: int
    generation_id: str
    photo_url: str
    theme: str
    custom_description: str | None
    photo_urls: tuple[str, ...] = ()
    variation_index: int | None = None
    post_template_code: str | None = None


@dataclass(frozen=True, slots=True)
class VideoGenerationJob:
    video_id: str
    user_id: int
    photo_url: str
    duration: int
    audio: bool
    cost: int
    resolution: str = "480p"
    prompt: str = ""
    provider_task_id: str | None = None
    is_animation_gift: bool = False
    created_at: int = 0


class UncertainVideoSubmissionError(RuntimeError):
    """A previous submission may be billable and must never be replayed."""


class BotService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        max_client: MaxClient,
        image_client: OpenAIImagesClient,
        metrica_client: YandexMetricaClient | None = None,
        payment_service: PaymentService | None = None,
        video_client: ReAPIVideoClient | None = None,
        content_safety_client: ContentSafetyClient | None = None,
    ):
        self.settings = settings
        self.db = db
        self.max = max_client
        self.images = image_client
        self.metrica = metrica_client
        self.partners = PartnerProgram(db, max_client)
        self.payments = payment_service
        self.video = video_client
        self.content_safety = content_safety_client
        self.video_output_reviewer = (
            VideoOutputReviewer(content_safety_client.api_key, content_safety_client.session)
            if content_safety_client is not None else None
        )
        self.animation_gift = AnimationGiftPipeline(db,image_client,getattr(video_client,'legacy',None) or video_client,max_client,content_safety_client)
        self.examples = ThemeExamples(db, max_client)
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._partner_creative_tasks: dict[int, asyncio.Task[Any]] = {}
        self._partner_creative_generation_slots = asyncio.Semaphore(2)
        self._generation_concurrency = max(
            1, int(getattr(settings, "generation_concurrency", 3))
        )
        self._generation_queue: asyncio.Queue[GenerationJob] = asyncio.Queue(
            maxsize=max(1, int(getattr(settings, "generation_queue_size", 1000)))
        )
        self._generation_workers: list[asyncio.Task[None]] = []
        self._active_generations = 0
        self._ready_result_owners: set[tuple[str, str]] = set()
        self._delivered_generation_ids: set[str] = set()
        self._uncertain_generation_ids: set[str] = set()
        self._accepting_generations = False
        # Requests whose outcome cannot be recovered if the process stops midway.
        self._shutdown_critical_sections = 0
        self.toasts = None  # set by main when a PlusVibe key is available
        self._video_generation_concurrency = max(
            1, int(getattr(settings, "video_generation_concurrency", 10))
        )
        self._video_generation_queue: asyncio.Queue[VideoGenerationJob] = asyncio.Queue(
            maxsize=max(1, int(getattr(settings, "video_generation_queue_size", 3000)))
        )
        self._video_generation_workers: list[asyncio.Task[None]] = []
        self._queued_video_ids: set[str] = set()
        self._delivered_video_ids: set[str] = set()
        self._active_video_generations = 0
        self._video_dispatch_lock = asyncio.Lock()
        self._referral_notification_lock = asyncio.Lock()
        self._retention_cache: tuple[float, dict[str, Any]] | None = None
        self._retention_lock = asyncio.Lock()
        self._base_export_lock = asyncio.Lock()
        self._pending_generation_lock = asyncio.Lock()
        self._welcome_image_lock = asyncio.Lock()
        self._welcome_image_token: str | None = None
        self._video_queued_image_lock = asyncio.Lock()
        self._video_queued_image_token: str | None = None
        self._photo_queued_image_lock = asyncio.Lock()
        self._photo_queued_image_token: str | None = None
        self._main_menu_image_lock = asyncio.Lock()
        self._main_menu_image_token: str | None = None
        self._balance_image_lock = asyncio.Lock()
        self._balance_image_token: str | None = None
        self._no_balance_image_lock = asyncio.Lock()
        self._no_balance_image_token: str | None = None
        self._referral_image_lock = asyncio.Lock()
        self._referral_image_token: str | None = None
        self._support_image_lock = asyncio.Lock()
        self._support_image_token: str | None = None
        self._animate_photo_preview_lock = asyncio.Lock()
        self._animate_photo_preview_token: str | None = None
        self._payment_help_video_lock = asyncio.Lock()
        self._payment_help_video_token: str | None = None
        self._prompt_help_video_lock = asyncio.Lock()
        self._prompt_help_video_token: str | None = None
        self._chud_refresh_lock = asyncio.Lock()
        self._kras_refresh_lock = asyncio.Lock()
        self._ugolok_refresh_lock = asyncio.Lock()
        self._prompts_refresh_lock = asyncio.Lock()
        self._creation_message_ids: dict[int, str] = {}
        self._menu_message_ids: dict[int, str] = {}
        self._recent_menu_taps: dict[tuple[int, str, str], float] = {}
        self._recent_start_sends: dict[int, tuple[float, str]] = {}
        self._recent_partner_starts: dict[int, tuple[str, int, bool]] = {}
        self._recent_channel_post_codes: dict[int, str] = {}
        self._video_dispatch_wakeup = asyncio.Event()
        self._video_dispatch_refill = False
        self._photo_dislike_notification_wakeup = asyncio.Event()

    async def start(self) -> None:
        if self._generation_workers:
            return
        self._accepting_generations = True
        post_schedule = asyncio.create_task(
            self._channel_post_schedule_loop(), name='channel-post-schedule',
        )
        self._background_tasks.add(post_schedule)
        post_schedule.add_done_callback(self._background_tasks.discard)
        self._generation_workers = [
            asyncio.create_task(
                self._generation_worker(worker_number),
                name=f"generation-worker-{worker_number}",
            )
            for worker_number in range(1, self._generation_concurrency + 1)
        ]
        log.info(
            "Generation queue started: concurrency=%s maxsize=%s",
            self._generation_concurrency,
            self._generation_queue.maxsize,
        )
        await self._resume_interrupted_generation_jobs()
        if self.video is not None:
            self._video_generation_workers = [
                asyncio.create_task(
                    self._video_generation_worker(worker_number),
                    name=f"video-generation-worker-{worker_number}",
                )
                for worker_number in range(1, self._video_generation_concurrency + 1)
            ]
            video_dispatch = asyncio.create_task(
                self._video_dispatch_loop(),
                name="video-generation-dispatcher",
            )
            self._background_tasks.add(video_dispatch)
            video_dispatch.add_done_callback(self._background_tasks.discard)
            log.info(
                "Video queue started: concurrency=%s maxsize=%s model=%s",
                self._video_generation_concurrency,
                self._video_generation_queue.maxsize,
                self.video.model,
            )
        task = asyncio.create_task(
            self._partner_daily_bonus_loop(),
            name="partner-daily-generation-bonus",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        reminder_task = asyncio.create_task(
            self._free_result_reminder_loop(),
            name="free-result-reminders",
        )
        self._background_tasks.add(reminder_task)
        reminder_task.add_done_callback(self._background_tasks.discard)
        hour_offer_task = asyncio.create_task(
            self._hour_subscription_offer_loop(),
            name='new-user-hour-subscription-offer',
        )
        self._background_tasks.add(hour_offer_task)
        hour_offer_task.add_done_callback(self._background_tasks.discard)
        compensation_task = asyncio.create_task(
            self._photo_dislike_notification_loop(),
            name="photo-dislike-notifications",
        )
        self._background_tasks.add(compensation_task)
        compensation_task.add_done_callback(self._background_tasks.discard)
        receipt_task = asyncio.create_task(
            self._delivery_receipt_recovery_loop(), name="delivery-receipt-recovery"
        )
        self._background_tasks.add(receipt_task)
        receipt_task.add_done_callback(self._background_tasks.discard)
        referral_task = asyncio.create_task(
            self._referral_notification_loop(), name="referral-bonus-notifications"
        )
        self._background_tasks.add(referral_task)
        referral_task.add_done_callback(self._background_tasks.discard)
        if UNCERTAIN_IMAGE_REFUND_AFTER > 0:
            uncertain_task = asyncio.create_task(
                self._uncertain_image_refund_loop(), name="uncertain-image-refunds"
            )
            self._background_tasks.add(uncertain_task)
            uncertain_task.add_done_callback(self._background_tasks.discard)

    async def _uncertain_image_refund_loop(self) -> None:
        """Refund image generations whose outcome stayed unknown for too long."""
        while True:
            await asyncio.sleep(60)
            try:
                refunded = await self.db.refund_stale_uncertain_images(
                    UNCERTAIN_IMAGE_REFUND_AFTER)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Uncertain image refund pass failed")
                continue
            if not refunded:
                continue
            reasons: dict[str, int] = {}
            for item in refunded:
                reasons[item['reason']] = reasons.get(item['reason'], 0) + 1
                log.warning("Uncertain image refunded automatically id=%s user=%s cost=%s reason=%s",
                            item['generation_id'], item['user_id'], item['cost'], item['reason'])
                try:
                    await self.max.send_message(
                        item['user_id'],
                        "⚠️ Не удалось подтвердить, что открытка создана и доставлена. "
                        "Генерация возвращена на ваш баланс — попробуйте снова.",
                        main_menu_keyboard(),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Could not notify user about automatic refund id=%s",
                                  item['generation_id'])
            summary = "\n".join(f"• {reason}: {count}" for reason, count in sorted(reasons.items()))
            for admin_id in self.settings.admin_ids:
                try:
                    await self.max.send_message(
                        admin_id,
                        f"↩️ Автовозврат: {len(refunded)} генераций с неподтверждённым "
                        f"исходом возвращены пользователям.\n{summary}",
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Could not send automatic refund summary")

    async def _hour_subscription_offer_loop(self) -> None:
        await HourSubscriptionOffer(
            self.db,
            MaxClient(self.settings.max_bot_token, self.max.session, request_priority='background'),
        ).run()

    async def _referral_notification_loop(self) -> None:
        wakeup = self.db.referral_notification_wakeup
        while True:
            wakeup.clear()
            try:
                due_at = await self.db.next_referral_notification_at()
                if due_at is not None and due_at <= time.time():
                    await self._send_pending_referral_notifications()
                    due_at = await self.db.next_referral_notification_at()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not deliver pending referral bonus notifications")
                await asyncio.sleep(5)
                continue
            await wait_for_queue_change(wakeup, due_at, fallback=60)

    async def _send_pending_referral_notifications(self) -> None:
        async with self._referral_notification_lock:
            for _ in range(25):
                # Claim only the notification about to be attempted. A crash
                # leaves that one uncertain, not a whole unattempted batch.
                rows = await self.db.claim_pending_referral_bonus_notifications(limit=1)
                if not rows:
                    return
                row = rows[0]
                kind, generation_id = row['kind'], row['generation_id']
                try:
                    await self.max.send_message(
                        int(row['referrer_id']),
                        '**🎁 Вам начислена +1 генерация!**\n\n'
                        'Приглашённый друг использовал свою первую бесплатную '
                        'генерацию и получил результат.',
                        main_menu_keyboard(),
                    )
                except MaxDeliveryUncertainError:
                    status, error = 'uncertain', 'delivery.uncertain'
                except MaxAPIError as exc:
                    status = 'pending' if exc.status == 429 else 'unavailable'
                    error = f'max.{exc.status}'
                except asyncio.CancelledError:
                    # The durable sending claim will become uncertain on restart.
                    raise
                except Exception:
                    status, error = 'uncertain', 'delivery.unknown'
                else:
                    status, error = 'sent', None
                await self.db.finish_referral_bonus_notification(
                    kind, generation_id, status=status, error_code=error,
                )

    async def _delivery_receipt_recovery_loop(self) -> None:
        while True:
            try:
                await replay_delivery_receipts(self.db)
                await self._recover_ready_results()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not replay delivered generation receipts")
            try:
                await replay_generation_recovery(self.db)
                await self.animation_gift.cleanup_finished()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not replay generation compensation/task journals")
            await asyncio.sleep(30)

    async def _recover_ready_results(self) -> None:
        for rejected in await self.db.rejected_image_reviews():
            identity = ('image', rejected['generation_id'])
            if identity in self._ready_result_owners:
                continue
            self._ready_result_owners.add(identity)
            try:
                await self._finish_rejected_image(rejected['user_id'], rejected['generation_id'])
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Image rejection recovery deferred id=%s', rejected['generation_id'])
            finally:
                self._ready_result_owners.discard(identity)
        entries = await receipt_io(ready_results, self.db.path)
        due = [e for e in entries if e.get('next_attempt_at', 0) <= time.time()]
        # Bound recovery itself; unavailable old files must not starve every result.
        if due:
            cursor = getattr(self, '_ready_result_cursor', 0) % len(due)
            due = (due[cursor:] + due[:cursor])[:32]
            self._ready_result_cursor = cursor + len(due)
        for offset in range(0, len(due), 8):
            await asyncio.gather(*(self._recover_ready_result(e) for e in due[offset:offset+8]))

    async def _recover_ready_result(self, entry):
        kind, generation_id = entry['kind'], entry['generation_id']
        if entry.get('next_attempt_at', 0) > time.time():
            return
        identity = (kind, generation_id)
        if identity in self._ready_result_owners:
            return
        self._ready_result_owners.add(identity)
        started = delivered = False
        try:
            state = await self.db.generation_recovery_state(kind, generation_id)
            if state is None or state['status'] in {'failed', 'succeeded'} or state['delivery_uncertain']:
                return  # Never resurrect a refunded/terminal/ambiguous job.
            if kind == 'video' and (entry.get('video_review') or {}).get('blocked') is True:
                await self._finish_rejected_video(entry['user_id'], generation_id)
                return
            image = (await receipt_io(load_ready_images, self.db.path, generation_id)
                     if kind == 'image' else None)
            if kind == 'image' and not await self._review_generated_image(
                entry['user_id'], generation_id, image
            ):
                return
            note, buttons = await self._result_balance_context(entry['user_id'], image_result=kind == 'image')
            caption = entry['caption'] + ("\n\n" + note if note else "")
            if kind == 'image' and entry.get('delivery_mode') == 'separate':
                await self._deliver_separate_image_results(
                    entry['user_id'], generation_id, image, caption, buttons,
                )
                return
            tokens = await self._upload_result_images(image) if kind == 'image' else None
            if kind == 'image':
                await begin_result_delivery(self.db.path, kind, generation_id)
                started = True
                response = await self._send_result_images(entry['user_id'], tokens, caption, buttons)
            else:
                async def before_video_send():
                    nonlocal started
                    await begin_result_delivery(self.db.path, kind, generation_id)
                    started = True
                with self._shutdown_critical():
                    response = await self.max.send_video_url(
                        entry['user_id'], entry['output_url'], caption, buttons, silent=True,
                        before_send=before_video_send,
                        before_upload=lambda video: self._review_video_before_upload(generation_id, video),
                    )
            message_id = self._sent_message_id(response)
            if message_id is None:
                raise MaxDeliveryUncertainError(200)
            delivered = True
            await self._finalize_delivered_result(
                kind, generation_id, message_id=message_id,
                output_url=entry.get('output_url'), provider_credits=entry.get('provider_credits'),
            )
        except asyncio.CancelledError:
            raise
        except VideoOutputRejected:
            await self._finish_rejected_video(entry['user_id'], generation_id)
        except MaxDeliveryUncertainError:
            if started:
                await self._record_uncertain_result_delivery(
                    kind, generation_id, output_url=entry.get('output_url'),
                    provider_task_id=entry.get('provider_task_id'), provider_credits=entry.get('provider_credits'),
                )
            else:
                await receipt_io(defer_ready_result, self.db.path, kind, generation_id)
        except MaxAPIError:
            log.exception("Ready result rejected by MAX kind=%s id=%s", kind, generation_id)
            if not started:
                await receipt_io(defer_ready_result, self.db.path, kind, generation_id)
            if started and not delivered:
                await receipt_io(clear_result_delivery_intent, self.db.path, kind, generation_id)
                if kind == 'image':
                    await self._refund_failed_image(generation_id, 'MAX rejected recovered image')
                else:
                    await self._refund_failed_video(generation_id, error='MAX rejected recovered video')
        except Exception:
            log.exception("Ready result delivery recovery deferred kind=%s id=%s", kind, generation_id)
            if not started:
                await receipt_io(defer_ready_result, self.db.path, kind, generation_id)
            if started and not delivered:
                # An unclassified failure after the send began cannot prove
                # rejection. Never automatically repeat that MAX request.
                await self._record_uncertain_result_delivery(
                    kind, generation_id, output_url=entry.get('output_url'),
                    provider_task_id=entry.get('provider_task_id'), provider_credits=entry.get('provider_credits'),
                )
        finally:
            self._ready_result_owners.discard(identity)

    async def _review_generated_image(self, user_id: int, generation_id: str, image: bytes | tuple[bytes, ...]) -> bool:
        review = await self.db.image_review(generation_id)
        if (review is not None and review['status'] == 'approved'
                and review['policy_version'] == OUTPUT_IMAGE_POLICY_VERSION):
            return True
        if review is not None and review['status'] == 'rejected':
            await self._finish_rejected_image(user_id, generation_id)
            return False
        if self.content_safety is None:
            raise ContentSafetyError('Output image checker unavailable')
        images = image if isinstance(image, tuple) else (image,)
        if not images or len(images) > 2:
            raise ContentSafetyError('Invalid image result count')
        blocked = False
        categories = []
        # Approve the parent only after every image passes its native checker.
        # A transient failure retains the complete pair for review recovery.
        for variant in images:
            decision = await self.content_safety.check_generated_image(variant, 'image/png')
            blocked = blocked or decision.blocked
            categories.extend(category for category in decision.categories if category not in categories)
        status = 'rejected' if blocked else 'approved'
        await self.db.set_image_review(
            generation_id, user_id, status, categories, policy_version=OUTPUT_IMAGE_POLICY_VERSION,
        )
        log.info('Generated image output review id=%s status=%s outputs=%s', generation_id, status, len(images))
        if blocked:
            await self._finish_rejected_image(user_id, generation_id)
            return False
        return True

    async def _finish_rejected_image(self, user_id: int, generation_id: str) -> None:
        state = await self.db.generation_recovery_state('image', generation_id)
        if state is None or state['status'] == 'succeeded' or state['delivery_uncertain']:
            return  # Never delete inputs/refund an already delivered or uncertain result.
        # Intent precedes clearing the definitely unsent ready receipt. A crash
        # at either point leaves an owned refund, with no automatic regeneration.
        await persist_failure_intent(self.db.path, 'image', generation_id, 'Output image rejected by content review')
        await receipt_io(clear_rejected_ready_result, self.db.path, generation_id)
        if not await self._refund_failed_image(generation_id, 'Output image rejected by content review'):
            return
        if await self.db.claim_image_rejection_notice(generation_id):
            # Claim before POST: an ambiguous response must never duplicate notices.
            await self.max.send_message(
                user_id,
                'Готовое изображение не прошло проверку. Все списанные за него '
                'генерации возвращены на баланс. Попробуйте другое фото или описание.',
                main_menu_keyboard(),
            )

    async def _refund_failed_image(self, generation_id: str, error: str | None = None) -> bool:
        return await refund_failed_generation(self.db, 'image', generation_id, error)

    async def _review_video_before_upload(self, video_id: str, video: Path) -> None:
        if self.video_output_reviewer is None:
            raise VideoReviewUnavailable('Video output review is unavailable')
        cached = await receipt_io(ready_video_review, self.db.path, video_id)
        review = await self.video_output_reviewer.review(video, cached)
        if review != cached:
            await receipt_io(save_ready_video_review, self.db.path, video_id, review)
        if review['blocked']:
            raise VideoOutputRejected('Output video rejected by content review')

    async def _finish_rejected_video(self, user_id: int, video_id: str) -> None:
        state = await self.db.generation_recovery_state('video', video_id)
        if state is None or state['status'] == 'succeeded' or state['delivery_uncertain']:
            return
        gift = await self.db.animation_gift(video_id) is not None
        error = 'Output video rejected by content review'
        await persist_failure_intent(self.db.path, 'video', video_id, error)
        await receipt_io(clear_rejected_ready_result, self.db.path, video_id, kind='video')
        if not await self._refund_failed_video(video_id, error=error):
            return
        try:
            await self.max.send_message(
                user_id,
                ('Готовое видео не прошло проверку. Подарок остаётся доступен.'
                 if ANIMATION_GIFT_ENABLED else
                 'Готовое видео не прошло проверку. Баланс не изменился.')
                if gift else
                'Готовое видео не прошло проверку. Списанные генерации возвращены на баланс.',
                main_menu_keyboard(),
            )
        except Exception:
            log.exception('Could not notify rejected video id=%s', video_id)

    async def _refund_failed_video(self, video_id: str, *, error: str | None = None) -> bool:
        return await refund_failed_generation(self.db, 'video', video_id, error)

    @contextlib.contextmanager
    def _shutdown_critical(self):
        """Mark a provider or MAX request that a graceful stop must not cut."""
        self._shutdown_critical_sections += 1
        try:
            yield
        finally:
            self._shutdown_critical_sections -= 1

    async def drain_generations(self, timeout: float | None = None) -> None:
        """Let running image jobs and unrecoverable requests finish before a stop.

        Cancelling an image job while its provider request is in flight leaves
        a debited generation that is neither delivered nor refunded. Video
        polling is resumable and is not waited for; only the submission and
        the delivery of a ready video are. After the timeout the old behaviour
        applies and whatever is still running is cancelled.
        """
        if timeout is None:
            try:
                timeout = float(os.getenv('SHUTDOWN_DRAIN_SECONDS', '90'))
            except ValueError:
                timeout = 90.0
        self._accepting_generations = False

        def busy() -> int:
            return (self._active_generations + self._generation_queue.qsize()
                    + self._shutdown_critical_sections)

        waiting = busy()
        if waiting <= 0 or timeout <= 0:
            return
        loop = asyncio.get_running_loop()
        started = loop.time()
        log.info("Shutdown drain started: image_jobs=%s queued=%s critical_requests=%s timeout=%ss",
                 self._active_generations, self._generation_queue.qsize(),
                 self._shutdown_critical_sections, int(timeout))
        while busy() > 0 and loop.time() - started < timeout:
            await asyncio.sleep(0.2)
        log.info("Shutdown drain finished: waited=%.1fs still_running=%s",
                 loop.time() - started, busy())

    async def stop(self) -> None:
        if self.payments is not None:
            await self.payments.stop()
        background_tasks = list(self._background_tasks)
        for task in background_tasks:
            task.cancel()
        if background_tasks:
            await asyncio.gather(*background_tasks, return_exceptions=True)
        self._background_tasks.clear()
        self._accepting_generations = False
        while True:
            try:
                job = self._generation_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                if job.generation_id:
                    await self._refund_failed_image(job.generation_id, 'Generation queue stopped')
            finally:
                self._generation_queue.task_done()

        workers = list(self._generation_workers)
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self._generation_workers.clear()

        video_workers = list(self._video_generation_workers)
        for worker in video_workers:
            worker.cancel()
        if video_workers:
            await asyncio.gather(*video_workers, return_exceptions=True)
        self._video_generation_workers.clear()
        self._queued_video_ids.clear()

    async def _partner_daily_bonus_loop(self) -> None:
        while True:
            try:
                await self._apply_partner_daily_bonuses()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Partner daily generation bonus check failed")
            await asyncio.sleep(PARTNER_DAILY_BONUS_CHECK_INTERVAL_SECONDS)

    @staticmethod
    def photo_dislike_notification_text(amount: int) -> str:
        noun = "генерация" if amount == 1 else "генераций"
        return (
            f"🎁 Вам начислено **+{amount} {noun}**.\n\n"
            "Попробуйте еще раз. Постарайтесь максимально точно описать то, "
            "что вы хотите. Опишите максимально подробно для более "
            "качественного результата."
        )

    async def _send_photo_dislike_notification(
        self, user_id: int, claim_key: str, amount: int
    ) -> None:
        if not await self.db.mark_photo_dislike_notification_attempt(user_id, claim_key):
            return
        try:
            await self.max.send_message(
                user_id,
                self.photo_dislike_notification_text(amount),
                section_back_keyboard(),
            )
        except MaxDeliveryUncertainError:
            await self.db.mark_photo_dislike_notification_uncertain(user_id, claim_key)
            return
        except MaxAPIError as exc:
            if exc.status == 429:
                await self.db.mark_photo_dislike_notification_retry(user_id, claim_key)
                self._photo_dislike_notification_wakeup.set()
            else:
                await self.db.mark_photo_dislike_notification_uncertain(user_id, claim_key)
            return
        except asyncio.CancelledError:
            # The durable sending state prevents a blind retry after restart.
            raise
        except Exception:
            await self.db.mark_photo_dislike_notification_uncertain(user_id, claim_key)
            log.exception("Photo-dislike notification outcome is uncertain for user %s", user_id)
            return
        await self.db.mark_photo_dislike_notified(user_id, claim_key)

    async def _photo_dislike_notification_loop(self) -> None:
        wakeup = self._photo_dislike_notification_wakeup
        while True:
            wakeup.clear()
            try:
                due_at = await self.db.next_photo_dislike_notification_at()
                if due_at is not None and due_at <= time.time():
                    for claim in await self.db.pending_photo_dislike_notifications():
                        try:
                            await self._send_photo_dislike_notification(
                                int(claim["user_id"]), str(claim["claim_key"]), int(claim["amount"]),
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            log.exception("Could not notify photo-dislike bonus")
                    due_at = await self.db.next_photo_dislike_notification_at()
                    if due_at is not None and due_at <= time.time():
                        await asyncio.sleep(30)
                        continue
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not process photo-dislike notifications")
                await asyncio.sleep(30)
                continue
            await wait_for_queue_change(wakeup, due_at, fallback=60)

    async def _free_result_reminder_loop(self) -> None:
        while True:
            try:
                await self._send_due_free_result_reminders()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Free result reminder check failed")
            await asyncio.sleep(FREE_RESULT_REMINDER_CHECK_INTERVAL_SECONDS)

    async def _send_due_free_result_reminders(self) -> None:
        if not FREE_RESULT_REMINDERS_ENABLED:
            return
        reminders = await self.db.claim_due_free_result_reminders(int(time.time()))
        for reminder in reminders:
            user_id = int(reminder['user_id'])
            try:
                if not await self.db.free_result_reminder_eligible(user_id):
                    await self.db.finish_free_result_reminder(user_id, 'skipped')
                    continue
                theme = str(reminder['theme'])
                if theme not in THEMES:
                    await self.db.finish_free_result_reminder(
                        user_id, 'failed', f'Unknown theme: {theme}'
                    )
                    continue
                label = THEMES[theme][0]
                # Joint-photo reminders are deliberately text-only: this category
                # has no fixed example, and should not attach an unrelated image.
                text_only = theme in {'group_photo', 'reference_photo'}
                message = (
                    "🎁 **Хотите создать ещё?**\n\n"
                    f"Вы уже создавали открытку в категории «{label}». "
                    + (
                        "Создайте новое совместное фото!\n\n"
                        if theme == 'group_photo'
                        else "Создайте новое фото по референсу!\n\n"
                        if theme == 'reference_photo'
                        else "Посмотрите, какой ещё вариант можно получить 👆\n\n"
                    )
                    + (
                        "**3 генерации — 90 ₽.** Начислим автоматически сразу "
                        "после оплаты."
                    )
                )
                token = None if text_only else await self.examples.token(theme)
                with marketing_delivery(self.db.marketing_allowed):
                    if text_only:
                        await self.max.send_message(
                            user_id, message, free_result_reminder_keyboard()
                        )
                    else:
                        await self.max.send_image_token(
                            user_id,
                            token,
                            message,
                            free_result_reminder_keyboard(),
                        )
                await self.db.finish_free_result_reminder(user_id, 'sent')
            except MaxDeliveryUncertainError:
                await self.db.finish_free_result_reminder(
                    user_id, 'failed', 'delivery_uncertain'
                )
            except MaxAPIError as exc:
                if exc.code == 'marketing.opted_out':
                    await self.db.finish_free_result_reminder(user_id, 'skipped')
                elif exc.status == 403:
                    await self.db.finish_free_result_reminder(
                        user_id, 'unavailable', str(exc)
                    )
                elif int(reminder['attempts']) >= FREE_RESULT_REMINDER_MAX_ATTEMPTS:
                    await self.db.finish_free_result_reminder(
                        user_id, 'failed', str(exc)
                    )
                else:
                    await self.db.retry_free_result_reminder(
                        user_id,
                        int(time.time()) + FREE_RESULT_REMINDER_RETRY_SECONDS,
                        str(exc),
                    )
            except Exception as exc:
                log.exception("Could not send free result reminder to %s", user_id)
                if int(reminder['attempts']) >= FREE_RESULT_REMINDER_MAX_ATTEMPTS:
                    await self.db.finish_free_result_reminder(
                        user_id, 'failed', str(exc)
                    )
                else:
                    await self.db.retry_free_result_reminder(
                        user_id,
                        int(time.time()) + FREE_RESULT_REMINDER_RETRY_SECONDS,
                        str(exc),
                    )

    async def _apply_partner_daily_bonuses(self) -> None:
        now = int(time.time())
        bonus_date = datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
        granted = await self.db.grant_daily_partner_generation_bonuses(
            bonus_date,
            now - PARTNER_DAILY_BONUS_WINDOW_SECONDS,
            amount=PARTNER_DAILY_BONUS_AMOUNT,
            threshold=PARTNER_DAILY_BONUS_THRESHOLD,
        )
        if granted:
            log.info(
                "Granted daily partner bonus to %s partner(s) for %s",
                len(granted),
                bonus_date,
            )

        pending = await self.db.pending_partner_daily_bonus_notifications()
        for entry in pending:
            partner_id = int(entry['partner_id'])
            entry_date = str(entry['bonus_date'])
            try:
                await self.max.send_message(
                    partner_id,
                    "**🎁 Ежедневный бонус партнёра!**\n\n"
                    f"За последние 7 дней по вашим партнёрским ссылкам пришло "
                    f"**{int(entry['attracted_7d'])} новых пользователей**.\n\n"
                    f"Вам начислено **+{int(entry['amount'])} генераций**.\n"
                    f"Текущий баланс: **{int(entry['balance'])}**.",
                )
            except MaxDeliveryUncertainError:
                await self.db.mark_partner_daily_bonus_notified(
                    partner_id, entry_date, 'uncertain'
                )
                continue
            except MaxAPIError as exc:
                if exc.status == 403:
                    await self.db.mark_partner_daily_bonus_notified(
                        partner_id, entry_date, 'unavailable'
                    )
                else:
                    log.warning(
                        "Could not notify partner %s about daily bonus: %s",
                        partner_id,
                        exc,
                    )
                continue
            await self.db.mark_partner_daily_bonus_notified(
                partner_id, entry_date, 'sent'
            )

    def _enqueue_generation(self, job: GenerationJob) -> int | None:
        if not self._accepting_generations:
            return None
        position = self._active_generations + self._generation_queue.qsize() + 1
        try:
            self._generation_queue.put_nowait(job)
        except asyncio.QueueFull:
            return None
        return position

    async def _remember_generation_job(self, job: GenerationJob) -> None:
        if not job.generation_id:
            return
        try:
            await self.db.save_generation_job(
                job.generation_id, json.dumps(asdict(job), ensure_ascii=False))
        except Exception:
            # Without saved inputs the job simply cannot be resumed after a crash.
            log.exception("Could not save image job inputs id=%s", job.generation_id)

    async def _forget_generation_job(self, job: GenerationJob) -> None:
        if not job.generation_id:
            return
        try:
            await self.db.delete_generation_job(job.generation_id)
        except Exception:
            log.exception("Could not remove saved image job id=%s", job.generation_id)

    async def _resume_interrupted_generation_jobs(self) -> None:
        """Run once more the image jobs that the previous process left unfinished."""
        for payload in self.db.take_resumable_generation_jobs():
            generation_id = str(payload.get('generation_id') or '')
            try:
                job = GenerationJob(
                    user_id=int(payload['user_id']), generation_id=generation_id,
                    photo_url=str(payload['photo_url']), theme=str(payload['theme']),
                    custom_description=payload.get('custom_description'),
                    photo_urls=tuple(payload.get('photo_urls') or ()),
                    variation_index=payload.get('variation_index'),
                    post_template_code=payload.get('post_template_code'),
                )
                queued = self._enqueue_generation(job) is not None
            except Exception:
                log.exception("Saved image job is unusable id=%s", generation_id)
                queued = False
            if queued:
                log.info("Resuming image job interrupted by a restart id=%s", generation_id)
                continue
            try:
                await self.db.delete_generation_job(generation_id)
                await self._refund_failed_image(generation_id, 'Interrupted job could not be resumed')
            except Exception:
                log.exception("Could not refund unresumable image job id=%s", generation_id)

    async def _generation_worker(self, worker_number: int) -> None:
        while True:
            job = await self._generation_queue.get()
            self._active_generations += 1
            fallback_scope = IMAGE_REQUEST.set(ImageRequest(
                'draft' if job.theme == '_channel_post_draft' else 'image',
                job.generation_id or secrets.token_hex(16), job.user_id,
                "**👥 Ваше совместное фото готово!**" if job.theme == 'group_photo' else
                "**🖼 Ваше фото по референсу готово!**" if job.theme == 'reference_photo' else
                "🎉 **Ваша авторская открытка готова!**",
            ))
            try:
                if job.theme == '_channel_post_draft':
                    await self._process_channel_post_draft(job)
                else:
                    await self._remember_generation_job(job)
                    await self._process_photo(
                        user_id=job.user_id,
                        generation_id=job.generation_id,
                        photo_url=job.photo_url,
                        theme=job.theme,
                        custom_description=job.custom_description,
                        photo_urls=job.photo_urls,
                        variation_index=job.variation_index,
                        post_template_code=job.post_template_code,
                    )
                    # The job reached an outcome, whatever it is; only a job cut
                    # short by a crash or a forced stop keeps its saved inputs.
                    await self._forget_generation_job(job)
            except asyncio.CancelledError:
                if job.generation_id and not (
                    job.generation_id in self._delivered_generation_ids
                    or job.generation_id in self._uncertain_generation_ids
                    or delivery_receipt_exists(self.db.path, 'image', job.generation_id)
                ):
                    await self._refund_failed_image(job.generation_id, 'Generation worker stopped')
                raise
            except Exception:
                log.exception(
                    "Unhandled error in generation worker %s", worker_number
                )
                await self._forget_generation_job(job)
            finally:
                IMAGE_REQUEST.reset(fallback_scope)
                self._delivered_generation_ids.discard(job.generation_id)
                self._active_generations -= 1
                self._generation_queue.task_done()

    async def _video_dispatch_loop(self) -> None:
        wakeup = self._video_dispatch_wakeup
        while True:
            wakeup.clear()
            try:
                now = int(time.time())
                await self._dispatch_video_jobs()
                due_at = await self.db.next_video_dispatch_retry_at(now)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not dispatch pending video jobs")
                await asyncio.sleep(3)
                continue
            await wait_for_queue_change(wakeup, due_at, fallback=30)

    async def _dispatch_video_jobs(self) -> None:
        if self.video is None:
            return
        async with self._video_dispatch_lock:
            self._video_dispatch_refill = False
            rows = await self.db.pending_video_generations(
                max(6000, self._video_generation_queue.maxsize * 2)
            )
            for row in rows:
                video_id = str(row['video_id'])
                if (
                    video_id in self._queued_video_ids
                    or video_id in self._delivered_video_ids
                    or delivery_receipt_exists(self.db.path, 'video', video_id)
                    or failure_intent_exists(self.db.path, 'video', video_id)
                ):
                    continue
                try:
                    self._video_generation_queue.put_nowait(
                        VideoGenerationJob(
                            video_id=video_id,
                            user_id=int(row['user_id']),
                            photo_url=str(row['photo_url']),
                            duration=int(row['duration']),
                            audio=bool(row['audio']),
                            cost=int(row['cost']),
                            resolution=str(row.get('resolution') or '480p'),
                            prompt=str(row.get('prompt') or ''),
                            is_animation_gift=bool(row.get('is_animation_gift')),
                            created_at=int(row.get('created_at') or 0),
                            provider_task_id=(
                                str(row['provider_task_id'])
                                if row['provider_task_id'] else None
                            ),
                        )
                    )
                except asyncio.QueueFull:
                    self._video_dispatch_refill = True
                    break
                self._queued_video_ids.add(video_id)

    async def _video_generation_worker(self, worker_number: int) -> None:
        while True:
            job = await self._video_generation_queue.get()
            if self._video_dispatch_refill:
                self._video_dispatch_wakeup.set()
            self._active_video_generations += 1
            try:
                await self._process_video(job)
            except asyncio.CancelledError:
                # The durable database row is intentionally left queued/processing;
                # the dispatcher resumes it after restart.
                raise
            except Exception:
                log.exception(
                    "Unhandled error in video generation worker %s", worker_number
                )
            finally:
                self._active_video_generations -= 1
                self._queued_video_ids.discard(job.video_id)
                self._video_generation_queue.task_done()

    async def _notify_generation_admins(self, kind: str, generation_id: str) -> None:
        for admin_id in self.settings.admin_ids:
            try:
                await self.max.send_message(
                    admin_id,
                    f"⚠️ Требует проверки: {kind}, задача `{generation_id}`. "
                    "Автоматический повтор создания отключён, чтобы избежать "
                    "повторного списания у провайдера.",
                )
            except Exception:
                log.exception("Could not notify administrator about generation %s", generation_id)

    def _report_generation_accounting_issue(self, kind: str, generation_id: str) -> None:
        task = asyncio.create_task(
            self._notify_generation_admins(kind, generation_id),
            name=f"generation-accounting-{kind}-{generation_id}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _finalize_delivered_result(
        self, kind: str, generation_id: str, *, message_id: str | None,
        output_url: str | None = None, provider_credits: int | None = None,
        free_reminder_due_at: int | None = None,
    ) -> int | None:
        try:
            # Own the fsync through cancellation while other handlers can run.
            await receipt_io(persist_delivery_receipt,
                self.db.path, kind, generation_id, message_id=message_id,
                output_url=output_url, provider_credits=provider_credits,
                free_reminder_due_at=free_reminder_due_at,
            )
        except Exception:
            log.exception("Could not persist delivered %s receipt %s", kind, generation_id)
            # A disk failure must not prevent accounting when PostgreSQL is
            # available. Never turn an already delivered result into a refund.
            for delay in (0, 0.25, 1, 2):
                if delay:
                    await asyncio.sleep(delay)
                try:
                    if kind == 'image':
                        result = await self.db.complete_generation(
                            generation_id, True,
                            free_reminder_due_at=free_reminder_due_at,
                        )
                    else:
                        result = await self.db.complete_video_generation(
                            generation_id, True, output_url=output_url,
                            provider_credits=provider_credits,
                        )
                    await receipt_io(clear_completed_delivery_receipt, self.db.path, kind, generation_id)
                    return result
                except Exception:
                    if delay == 2:
                        raise
            raise RuntimeError("Delivered generation accounting retry exhausted")
        return await finalize_delivery_receipt(self.db, kind, generation_id)

    async def _record_uncertain_result_delivery(
        self, kind: str, generation_id: str, *, image_bytes: bytes | None = None,
        output_url: str | None = None, provider_task_id: str | None = None,
        provider_credits: int | None = None,
        reason: str = "MAX delivery response could not confirm the message",
    ) -> None:
        if kind == 'image':
            self._uncertain_generation_ids.add(generation_id)
        else:
            self._delivered_video_ids.add(generation_id)
        result_path = None
        try:
            result_path = await receipt_io(persist_uncertain_delivery_receipt,
                self.db.path, kind, generation_id, reason, image_bytes=image_bytes,
                output_url=output_url, provider_task_id=provider_task_id,
                provider_credits=provider_credits,
            )
        except Exception:
            log.exception("Could not persist uncertain %s delivery %s", kind, generation_id)
        try:
            await self.db.mark_generation_delivery_uncertain(
                kind, generation_id, reason, output_url=output_url,
                provider_task_id=provider_task_id, provider_credits=provider_credits,
                result_path=result_path,
            )
        except Exception:
            # A saved receipt replays this state before interrupted-job refunds.
            log.exception("Could not record uncertain %s delivery %s in database", kind, generation_id)
        if kind == 'image' and UNCERTAIN_IMAGE_REFUND_AFTER > 0:
            # The automatic refund reports these in one summary message.
            log.warning("Uncertain image outcome id=%s reason=%s", generation_id, reason)
            return
        self._report_generation_accounting_issue(f'{kind}: доставка не подтверждена', generation_id)

    async def _submit_video_once(self, job: VideoGenerationJob) -> str:
        # A queued job may predate recovery of an accepted task ID. Never issue
        # another POST when the fsynced journal already knows that task.
        saved = await saved_video_submission(self.db.path, job.video_id)
        if saved is not None:
            try:
                await apply_video_submission(self.db, job.video_id)
            except Exception:
                log.exception("Accepted video ID DB write deferred id=%s", job.video_id)
            return saved
        if not await self.db.claim_video_submission(job.video_id):
            state = await self.db.generation_recovery_state('video', job.video_id)
            if (state and state['status'] in {'queued', 'processing'}
                    and state['provider_task_id']):
                return str(state['provider_task_id'])
            # Recovery may have raced the initial filesystem read.
            saved = await saved_video_submission(self.db.path, job.video_id)
            if saved is not None:
                return saved
            if job.is_animation_gift:
                raise GiftSubmissionUncertain('Gift video submission already claimed without confirmed id')
            raise UncertainVideoSubmissionError(
                "A previous video submission has no confirmed provider task ID"
            )

        async def submit_and_save() -> str:
            if job.is_animation_gift:
                task_id = await self.animation_gift.submit_video(job.photo_url)
            else:
                task_id = await self.video.submit(
                    job.photo_url,
                    duration=job.duration,
                    audio=job.audio,
                    resolution=job.resolution,
                    user_prompt=job.prompt,
                )
            while True:
                try:
                    await persist_video_submission(self.db.path, job.video_id, task_id)
                    break
                except OSError:
                    # If the filesystem is unavailable, the primary DB can still
                    # durably own this known ID. If both stores fail, retain it in
                    # this shielded owner and retry persistence, never the POST.
                    try:
                        await self.db.mark_video_submitted(job.video_id, task_id)
                        state = await self.db.generation_recovery_state('video', job.video_id)
                        if state and state['provider_task_id'] == task_id:
                            return task_id
                    except Exception:
                        pass
                    log.exception("Could not persist accepted video ID; retaining owner id=%s", job.video_id)
                    await asyncio.sleep(5)
            try:
                await apply_video_submission(self.db, job.video_id)
            except Exception:
                # The known ID is already durable. Continue polling this task;
                # a transient DB write failure is not a failed provider job.
                log.exception("Accepted video ID DB write deferred id=%s", job.video_id)
            return task_id

        submission = asyncio.create_task(
            submit_and_save(), name=f"video-submit-{job.video_id}"
        )
        try:
            return await asyncio.shield(submission)
        except asyncio.CancelledError:
            # Normal shutdown must not leave an accepted task without its ID.
            # The durable pre-submission marker also covers a process crash.
            while not submission.done():
                try:
                    await asyncio.shield(submission)
                except asyncio.CancelledError:
                    continue  # Repeated shutdown signals must not cancel the ID write.
                except Exception:
                    break
            if not submission.cancelled():
                try:
                    submission.result()
                except Exception:
                    log.exception("Could not finish recording video submission %s", job.video_id)
            raise

    async def _process_video(self, job: VideoGenerationJob) -> None:
        if self.video is None:
            return
        if (
            job.video_id in self._delivered_video_ids
            or delivery_receipt_exists(self.db.path, 'video', job.video_id)
        ):
            # A previous delivery is waiting for accounting, not another send.
            return
        if job.is_animation_gift:
            state = await self.db.generation_recovery_state('video',job.video_id)
            if state is None or state['status'] in {'succeeded','failed'} or state['delivery_uncertain']:
                return
        self._ready_result_owners.add(('video', job.video_id))
        ready = False
        delivered = False
        result_delivery_started = False
        try:
            if job.is_animation_gift:
                if await self.db.animation_gift(job.video_id) is None or (job.duration,job.resolution,job.cost,job.audio)!=(10,'720p',1,False):
                    raise GiftGenerationFailed('Invalid reserved gift settings')
            elif not valid_reserved_video_cost(job.duration, job.resolution, job.cost):
                raise ValueError(
                    "Stored video cost does not match duration and resolution"
                )
            if job.is_animation_gift and self.animation_gift.video_fallback is not None:
                # Primary and secondary IDs remain separate and durable. Only the
                # selected result enters the existing single-delivery ledger.
                if job.provider_task_id is None:
                    portrait_url = await self.animation_gift.portrait(job)
                    job = replace(job, photo_url=portrait_url)
                result = await self.animation_gift.video_result(
                    job, lambda: self._submit_video_once(job))
                provider_task_id = result.task_id
            else:
                provider_task_id = job.provider_task_id
                if provider_task_id is None:
                    if job.is_animation_gift:
                        portrait_url = await self.animation_gift.portrait(job)
                        job = replace(job, photo_url=portrait_url)
                    with self._shutdown_critical():
                        provider_task_id = await self._submit_video_once(job)
                try:
                    result = await self.video.wait(provider_task_id)
                except Exception as exc:
                    if job.is_animation_gift and not (getattr(exc,'status',None)==200 and getattr(exc,'code',None) not in {'invalid_response',None}):
                        raise GiftRetryLater('Gift video polling unavailable') from exc
                    raise
            heading = '**🎬 Ваше оживлённое фото готово!**'
            if job.is_animation_gift:
                heading += '\n\n🎁 Генерации с баланса не списаны.'
            await receipt_io(persist_ready_result, self.db.path, 'video', job.video_id,
                             user_id=job.user_id, caption=heading,
                             output_url=result.video_url, provider_task_id=provider_task_id,
                             provider_credits=result.credits)
            ready = True
            me = await self.max.me()
            username = me.get('username')
            credit = (
                f"✨ Сделано в [Открытки по фото](https://max.ru/{username}) — "
                "попробуй со своим фото"
                if username else
                "✨ Сделано в Открытки по фото — попробуй со своим фото"
            )
            balance_note, result_keyboard = await self._result_balance_context(
                job.user_id, image_result=False
            )
            async def before_video_send():
                nonlocal result_delivery_started
                await begin_result_delivery(self.db.path, 'video', job.video_id)
                result_delivery_started = True
            with self._shutdown_critical():
                response = await self.max.send_video_url(
                    job.user_id,
                    result.video_url,
                    f"{heading}\n\n"
                    f"{balance_note}\n\n{credit}",
                    result_keyboard,
                    silent=True, before_send=before_video_send,
                    before_upload=lambda video: self._review_video_before_upload(job.video_id, video),
                )
            result_message_id = self._sent_message_id(response)
            if result_message_id is None:
                raise MaxDeliveryUncertainError(200)
            delivered = True
            self._delivered_video_ids.add(job.video_id)
            await self._finalize_delivered_result(
                'video', job.video_id,
                message_id=result_message_id,
                output_url=result.video_url,
                provider_credits=result.credits,
            )
            self._delivered_video_ids.discard(job.video_id)
            if result_message_id is not None:
                try:
                    await self.db.protect_message(
                        result_message_id, job.user_id, kind='generated_video'
                    )
                except Exception:
                    log.exception(
                        "Could not protect generated video message %s",
                        result_message_id,
                    )
        except asyncio.CancelledError:
            raise
        except VideoOutputRejected:
            await self._finish_rejected_video(job.user_id, job.video_id)
        except GiftRetryLater:
            if time.time()-job.created_at >= 3600:
                await self._record_uncertain_result_delivery('video',job.video_id,reason='Gift stage unavailable for one hour; no provider replay')
            else:
                await self.db.defer_animation_gift(job.video_id)
                self._video_dispatch_wakeup.set()
                log.warning('Gift stage deferred without provider resubmission id=%s',job.video_id)
        except GiftSubmissionUncertain as exc:
            await self._record_uncertain_result_delivery('video',job.video_id,reason=str(exc))
        except MaxDeliveryUncertainError:
            if result_delivery_started:
                await self._record_uncertain_result_delivery(
                    'video', job.video_id, output_url=result.video_url,
                    provider_task_id=provider_task_id, provider_credits=result.credits,
                )
            else:
                await receipt_io(defer_ready_result, self.db.path, 'video', job.video_id)
                log.warning("Ready video retained: no MAX result request started id=%s", job.video_id)
        except Exception as exc:
            if delivered:
                log.exception("Delivered video %s needs accounting recovery", job.video_id)
                self._report_generation_accounting_issue('video', job.video_id)
                return
            if ready and not result_delivery_started:
                await receipt_io(defer_ready_result, self.db.path, 'video', job.video_id)
                log.warning("Ready video retained for delivery retry id=%s reason=%s", job.video_id, type(exc).__name__)
                return
            log.exception("Video generation %s failed", job.video_id)
            if result_delivery_started:
                try:
                    await receipt_io(clear_result_delivery_intent, self.db.path, 'video', job.video_id)
                except Exception:
                    log.exception("Could not clear rejected video delivery %s", job.video_id)
                    self._report_generation_accounting_issue('video', job.video_id)
                    return
            refunded = await self._refund_failed_video(job.video_id, error=str(exc) or type(exc).__name__)
            try:
                if job.is_animation_gift:
                    await self.max.send_message(job.user_id,
                        'Не удалось подготовить подарочное оживление. Баланс не изменился. '
                        + ('Подарок остаётся доступен — попробуйте другое фото или повторите позже.'
                           if ANIMATION_GIFT_ENABLED else ''),
                        main_menu_keyboard())
                    return
                uncertain = isinstance(exc, UncertainVideoSubmissionError)
                if uncertain:
                    self._report_generation_accounting_issue('video', job.video_id)
                await self.max.send_message(
                    job.user_id,
                    (
                        "Не удалось создать или отправить видео. Возврат списанных генераций "
                        "сохранён и будет выполнен автоматически после восстановления соединения."
                        if not refunded else
                        "Не удалось подтвердить результат предыдущего запуска видео. "
                        "Повторно автоматически его не запускаю. Списанные генерации "
                        "возвращены на ваш баланс, администратор уведомлён."
                        if uncertain else
                        "Не удалось создать или отправить видео. Списанные генерации "
                        "возвращены на ваш баланс — попробуйте снова позже."
                    ),
                    main_menu_keyboard(),
                )
            except Exception:
                log.exception(
                    "Failed to report video generation failure to user %s",
                    job.user_id,
                )

        finally:
            self._ready_result_owners.discard(('video', job.video_id))
            if job.is_animation_gift:
                try:await self.animation_gift.cleanup_finished()
                except Exception:log.warning('Gift private media cleanup deferred id=%s',job.video_id)


    async def handle_update(self, update: dict[str, Any], *, event_key: str | None = None) -> None:
        # Inbox triggers can replace the payload during admission. The original
        # inbox key also identifies the claim, its completion and redispatch.
        fingerprint = event_key
        if fingerprint is None:
            fingerprint = hashlib.sha256(
                json.dumps(update, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        if not await self.db.claim_update(fingerprint):
            return
        success = False
        try:
            update_type = update.get("update_type")
            if update_type == "bot_started":
                await self._handle_started(update, fingerprint)
            elif update_type == "message_created":
                await self._handle_message_once(update, fingerprint)
            elif update_type == "message_callback":
                await self._handle_callback(update)
            elif update_type in {"bot_added", "bot_removed"}:
                log.info(
                    "Channel/chat discovery event: type=%s chat_id=%s is_channel=%s",
                    update_type,
                    update.get("chat_id"),
                    update.get("is_channel"),
                )
            success = True
        except MaxDeliveryUncertainError:
            # Replaying an event could repeat an already accepted POST. The
            # generation path journals its own uncertainty before reaching here.
            log.warning("MAX response was uncertain; suppressing automatic event replay")
            success = True
        except MaxAPIError as exc:
            # MaxClient already retries 429 responses with backoff and applies a
            # process-wide request limiter. If the limit still persists, leave
            # the update unfinished and return HTTP 500 so MAX redelivers it.
            # Marking it done here would silently lose the user's action.
            if exc.status == 429:
                log.error(
                    "MAX rate limit persisted after retries; requesting webhook "
                    "redelivery: code=%s message=%s",
                    exc.code,
                    exc.message,
                )
                raise
            # MAX can still deliver a queued callback after a user has blocked or
            # suspended the dialog. Retrying cannot succeed and turns an otherwise
            # harmless event into a webhook 500, so acknowledge it as processed.
            if (
                exc.status == 403
                and exc.code == "chat.denied"
                and "error.dialog.suspended" in exc.message
            ):
                log.info("Ignoring update for a suspended MAX dialog")
                success = True
                return
            raise
        finally:
            if not success and update.get("update_type") == "bot_started":
                raw_user_id = (update.get("user") or {}).get("user_id")
                if raw_user_id is not None:
                    self._recent_start_sends.pop(int(raw_user_id), None)
            if not success and update.get("update_type") == "message_created":
                message = update.get("message") or {}
                body = message.get("body") or {}
                if str(body.get("text") or "").strip().lower().startswith("/start"):
                    raw_user_id = (message.get("sender") or {}).get("user_id")
                    if raw_user_id is not None:
                        self._recent_start_sends.pop(int(raw_user_id), None)
            if not success and update.get("update_type") == "message_callback":
                callback = update.get("callback") or {}
                message = update.get("message") or {}
                body = message.get("body") or {}
                raw_user_id = (callback.get("user") or {}).get("user_id")
                message_id = body.get("mid")
                payload = callback.get("payload")
                if raw_user_id is not None and message_id and payload:
                    self._recent_menu_taps.pop((int(raw_user_id), message_id, payload), None)
            self.max.clear_callback_menu_edit()
            await self.db.finish_update(fingerprint, success)

    async def _handle_started(self, update: dict[str, Any], event_key: str) -> None:
        user = update.get("user") or {}
        raw_user_id = user.get("user_id")
        if raw_user_id is None:
            log.info("Ignoring bot_started update without a user_id")
            return
        user_id = int(raw_user_id)
        payload = update.get("payload")
        referrer_id = self._referrer_from_payload(payload)
        acquisition_source, metrica_client_id = self._attribution_from_payload(
            payload, user_id
        )
        vk_visit = await vk_ads.resolve_start(self.db, payload, user_id)
        if vk_visit:
            acquisition_source = "vk_ads"
            metrica_client_id = vk_visit["metrica_client_id"] or str(user_id)
        post_code = self._channel_post_code(payload)
        if post_code is not None:
            post = await self.db.get_channel_post(post_code)
            if post is not None and post['status'] == 'published':
                acquisition_source = 'channel_ideas'
        new_user = await self.db.upsert_user(
            user_id,
            user.get("first_name") or user.get("name"),
            user.get("username"),
            referrer_id,
            acquisition_source,
            metrica_client_id,
            partner_code=partner_code(payload),
            startup_bonus=True,
        )
        await vk_ads.bind_start(self.db, vk_visit, user_id)
        if await self.db.record_start(event_key, user_id) and new_user:
            await self._schedule_metrica("bot_start", user_id)
        campaign_code = self._campaign_from_payload(payload)
        if campaign_code is not None:
            await self.db.record_campaign_visit(event_key, user_id, campaign_code)
        if (code := partner_code(payload)) is not None:
            await self.db.record_partner_visit(event_key, user_id, code)
        if (code := partner_recruit_code(payload)) is not None:
            await self.db.record_partner_recruit_visit(event_key, user_id, code)
        await self.db.cancel_partner_link_session(user_id)
        if await self._start_partner_program(
                user_id, payload, source="bot_started", new_user=new_user):
            return
        if post_code is not None:
            await self._start_channel_post_recreation(
                user_id, post_code, source='bot_started', event_key=event_key
            )
            return
        await self._send_welcome(user_id, source="bot_started", new_user=new_user)

    async def _handle_message_once(self, update: dict[str, Any], event_key: str) -> None:
        source = photo_input(update, event_key, inbox_received_at_ms())
        document_counts = document_image_counts(update)
        if source is not None and document_counts:
            await self.db.record_document_photo_message(source, document_counts)
        if not photos_ready(update):
            note_photo_input('not_ready')
            return
        if source is None:
            await self._handle_message(update, event_key)
            return
        if not await self.db.claim_photo_input(source):
            note_photo_input('duplicate')
            return
        success = False
        try:
            with photo_input_context(source):
                if source.stale:
                    note_photo_input('stale')
                    await self.max.send_message(
                        source.user_id,
                        'Фото пришло с большой задержкой. Отправьте его ещё раз, '
                        'чтобы я использовал его для текущей открытки. '
                        'Сейчас генерации не списаны.',
                    )
                else:
                    await self._handle_message(update, event_key)
            success = True
        except DuplicatePhotoAdmission:
            note_photo_input('duplicate')
            success = True
        except MaxDeliveryUncertainError:
            # Never repeat a possibly delivered reply or a committed admission.
            success = True
            raise
        finally:
            await self.db.finish_photo_input(source, success=success)

    async def _handle_message(self, update: dict[str, Any], event_key: str) -> None:
        message = update.get("message") or {}
        sender = message.get("sender") or {}
        if sender.get("is_bot"):
            return
        raw_user_id = sender.get("user_id")
        if raw_user_id is None:
            log.info("Ignoring message_created update without a sender user_id")
            return
        user_id = int(raw_user_id)
        body = message.get("body") or {}
        text = (body.get("text") or "").strip()

        if text.lower().startswith("/start"):
            parts = text.split(maxsplit=1)
            payload = parts[1] if len(parts) == 2 else None
            referrer_id = self._referrer_from_payload(payload)
            acquisition_source, metrica_client_id = self._attribution_from_payload(
                payload, user_id
            )
            vk_visit = await vk_ads.resolve_start(self.db, payload, user_id)
            if vk_visit:
                acquisition_source = "vk_ads"
                metrica_client_id = vk_visit["metrica_client_id"] or str(user_id)
            post_code = self._channel_post_code(payload)
            if post_code is not None:
                post = await self.db.get_channel_post(post_code)
                if post is not None and post['status'] == 'published':
                    acquisition_source = 'channel_ideas'
            new_user = await self.db.upsert_user(
                user_id,
                sender.get("first_name") or sender.get("name"),
                sender.get("username"),
                referrer_id,
                acquisition_source,
                metrica_client_id,
                partner_code=partner_code(payload),
                startup_bonus=True,
            )
            await vk_ads.bind_start(self.db, vk_visit, user_id)
            if await self.db.record_start(event_key, user_id) and new_user:
                await self._schedule_metrica("bot_start", user_id)
            campaign_code = self._campaign_from_payload(payload)
            if campaign_code is not None:
                await self.db.record_campaign_visit(event_key, user_id, campaign_code)
            if (code := partner_code(payload)) is not None:
                await self.db.record_partner_visit(event_key, user_id, code)
            if (code := partner_recruit_code(payload)) is not None:
                await self.db.record_partner_recruit_visit(event_key, user_id, code)
            await self.db.cancel_partner_link_session(user_id)
            if await self._start_partner_program(
                    user_id, payload, source="message_created", new_user=new_user):
                return
            if post_code is not None:
                await self._start_channel_post_recreation(
                    user_id, post_code, source='message_created', event_key=event_key
                )
                return
            if payload is None:
                previous = self._recent_start_sends.get(user_id)
                if (previous and previous[1] == 'bot_started_post'
                        and time.monotonic() - previous[0] < 3.0):
                    self._recent_start_sends[user_id] = (time.monotonic(), 'paired_post')
                    return
            await self._send_welcome(user_id, source="message_created", new_user=new_user)
            return

        await self.db.upsert_user(
            user_id,
            sender.get("first_name") or sender.get("name"),
            sender.get("username"),
            startup_bonus=True,
        )
        if text.lower() in {"/", "/admin", "/commands"}:
            await self._send_admin_commands(user_id)
            return
        if text.lower() in {"/balance", "баланс"}:
            await self.db.cancel_partner_link_session(user_id)
            await self._send_balance(user_id)
            return
        if text.lower() in {"/ref", "/referral", "рефералы"}:
            await self.db.cancel_partner_link_session(user_id)
            await self._send_referral(user_id)
            return
        if text.lower() in {"/menu", "меню"}:
            await self.db.cancel_partner_link_session(user_id)
            await self._show_themes(user_id)
            return
        if text.lower() in {'/partner', 'партнерская программа', 'партнёрская программа'}:
            await self._cancel_partner_creative_input(user_id)
            await self.db.cancel_partner_link_session(user_id)
            await self.partners.overview(user_id)
            return
        if text.lower() == "/id":
            await self.max.send_message(user_id, f"Ваш MAX user_id: {user_id}")
            return
        if text.lower().startswith("/id "):
            await self._send_user_profile_link(user_id, text)
            return
        if text.lower() == "/stats":
            await self._send_admin_stats(user_id)
            return
        if text.lower() == "/day":
            await self._send_daily_payment_stats(user_id)
            return
        if text.lower() == "/allclients":
            await self._send_payment_customer_stats(user_id)
            return
        if text.lower() == "/orders_all":
            await self._send_payment_package_stats(user_id)
            return
        if text.lower() == "/stat_documents":
            await self._send_document_photo_stats(user_id)
            return
        if text.lower() == "/stat_reminders":
            await self._send_reminder_click_stats(user_id)
            return
        if text.lower() == "/stat_tariffs":
            await self._send_tariff_conversion_stats(user_id)
            return
        if text.lower() == "/top":
            await self._send_payment_top_customers(user_id)
            return
        if text.lower() == "/ostatok":
            await self._send_balance_totals(user_id)
            return
        if text.lower() == "/add" or text.lower().startswith("/add "):
            await self._add_generations(user_id, text, event_key)
            return
        if text.lower() == "/cash" or text.lower().startswith("/cash "):
            await self._record_partner_cash(user_id, text, event_key)
            return
        if text.lower() == "/open" or text.lower().startswith("/open "):
            await self._open_partner_access(user_id, text)
            return
        if text.lower() == '/partners' or text.lower().startswith('/partners '):
            await self.db.cancel_partner_link_session(user_id)
            raw_id = text.partition(' ')[2].strip()
            if raw_id and (not raw_id.isdigit() or len(raw_id) > 20):
                await self.max.send_message(user_id, 'Используйте /partners или /partners ID_партнёра.')
                return
            await self.partners.admin_report(user_id, self.settings.admin_ids,
                                            owner_id=int(raw_id) if raw_id else None)
            return
        if text.lower() == "/categories":
            await self._send_category_stats(user_id)
            return
        if text.lower() == "/chud":
            await self._send_chud_stats(user_id)
            return
        if text.lower() == "/kras":
            await self._send_kras_stats(user_id)
            return
        if text.lower() == "/ugol":
            await self._send_ugolok_stats(user_id)
            return
        if text.lower() == "/prompts":
            await self._send_prompts_stats(user_id)
            return
        if text.lower() == "/promt":
            await self._send_channel_posts_excel(user_id)
            return
        if text.lower() == "/bonus":
            await self._send_bonus_hub_stats(user_id)
            return
        if text.lower() == "/base":
            await self._send_database(user_id)
            return
        if text.lower() == "/link" or text.lower().startswith("/link "):
            campaign_name = text.partition(" ")[2].strip()
            await self._send_campaign_link(user_id, campaign_name)
            return
        if text.lower() == "/get" or text.lower().startswith("/get "):
            await self._begin_partner_creative(user_id)
            return

        user = await self.db.get_user(user_id)
        if user is None:
            return
        if user['state'] == PARTNER_CREATIVE_STATE:
            await self._start_partner_creative(user_id, text)
            return
        if user['state'] == CHANNEL_POST_SCHEDULE_STATE:
            await self._save_channel_post_schedule(user_id, user['custom_description'], text or '')
            return
        if user['state'] == 'awaiting_channel_post_description' and text:
            if not self._can_create_channel_post(user_id):
                await self.db.set_state(user_id, None)
                return
            max_length = self._channel_post_prompt_max_length(user_id)
            if len(text) > max_length:
                await self.max.send_message(
                    user_id,
                    f'Описание должно быть не длиннее {max_length} символов. Сократите его.',
                )
                return
            await self.db.set_state(user_id, 'awaiting_channel_post_photo', None, text)
            await self.max.send_message(
                user_id,
                '**Описание принято.** Пришлите одно фото человека для примера '
                'или нажмите «Сгенерировать без фото».',
                channel_post_photo_keyboard(),
            )
            return
        photo_urls = self._photo_urls(body.get("attachments") or [])
        if len(photo_urls) > 1 and user['selected_theme'] != 'group_photo':
            if user['state'] in {
                'awaiting_reference_example', 'awaiting_reference_person_photo'
            }:
                await self._send_creation_message(
                    user_id,
                    'В разделе «По референсу» отправляйте по одной фотографии '
                    'на каждом шаге.',
                    creation_back_keyboard(),
                )
                return
            if user['state'] in {'awaiting_channel_post_photo', 'awaiting_channel_recreation_photo'}:
                await self.max.send_message(
                    user_id, 'Пришлите только одну фотографию.',
                    return_to_main_menu_keyboard(),
                )
                return
            await self._send_creation_message(
                user_id,
                'Вы отправили несколько фотографий, но выбрана неверная категория. '
                'Для совместных фотографий используйте раздел «👥 Совместное».',
                group_photo_redirect_keyboard(),
            )
            return
        # MAX may attach a link preview to an email. Attachments must not silently
        # bypass an active purchase session; handle_email validates the text.
        if text and await self.partners.accept_name(user_id, text):
            return
        if (self.payments is not None and text
                and await self.payments.handle_email(user_id, text)):
            return
        if user['state'] == 'awaiting_video_description' and text:
            prompt = text.strip()
            if len(prompt) > VIDEO_DESCRIPTION_MAX_LENGTH:
                await self._send_creation_message(
                    user_id,
                    f"**Описание слишком длинное: {len(prompt)} символов.**\n\n"
                    f"Сократите его до **{VIDEO_DESCRIPTION_MAX_LENGTH} символов** и "
                    "оставьте одно простое действие.",
                    None,
                )
                return
            if not await self._moderate_text(
                user_id, prompt, None
            ):
                return
            await self._start_video_generation(user_id, prompt)
            await self._clear_creation_message(user_id)
            return
        if user['state'] == 'awaiting_reference_description' and text:
            instructions = text.strip()
            if len(instructions) > 1000:
                await self._send_creation_message(
                    user_id,
                    'Описание должно быть не длиннее 1000 символов. Сократите его.',
                    creation_back_keyboard(),
                )
                return
            reference_url = str(user['custom_description'] or '').strip()
            if not reference_url:
                await self._show_themes(user_id)
                return
            await self.db.set_state(
                user_id, 'awaiting_reference_person_photo', 'reference_photo',
                json.dumps(
                    {'reference_url': reference_url, 'instructions': instructions},
                    ensure_ascii=False, separators=(',', ':'),
                ),
            )
            await self._send_creation_message(
                user_id, REFERENCE_PERSON_PHOTO, creation_back_keyboard()
            )
            return
        if user['state'] == 'awaiting_toast_wishes' and text:
            await self._send_toast(user_id, text)
            return
        if user['state'] == 'awaiting_invitation_details_photo' and text:
            await self.db.set_state(user_id, 'awaiting_photo', 'invitation', text.strip()[:1000])
            await self._send_creation_message(
                user_id, INVITATION_DETAILS_ACCEPTED_PHOTO, creation_back_keyboard(),
            )
            return
        if user['state'] == 'awaiting_invitation_details_text' and text:
            await self._start_invitation_without_photo(user_id, text.strip()[:1000])
            return
        if user["state"] == "awaiting_custom_description" and text:
            await self.db.set_state(user_id, "awaiting_photo", "custom", text[:1000])
            await self._send_creation_message(
                user_id,
                "**✍️ Описание принято!**\n\n" + SEND_PHOTO,
                creation_back_keyboard(),
            )
            return
        if user['state'] == 'awaiting_photosession_description' and text:
            if user['pending_photo_url']:
                saved = await self.db.set_photosession_description_after_photo(
                    user_id, text.strip()
                )
                if not saved:
                    await self._show_themes(user_id)
                    return
                if not getattr(self.settings, 'subscription_required', True):
                    await self._start_pending_generation(user_id)
                    await self._clear_creation_message(user_id)
                    return
                position = self._active_generations + self._generation_queue.qsize() + 1
                await self.max.send_message(
                    user_id,
                    f"**✅ Фото принято и поставлено в очередь.**\n\n"
                    f"Позиция: **{position}**. Впереди — создание открытки. "
                    "Готовое изображение придёт автоматически."
                    + QUEUE_MAIN_MENU_HINT,
                    return_to_main_menu_keyboard(),
                )
                await self.max.send_message(
                    user_id,
                    SUBSCRIPTION_AFTER_PHOTO,
                    subscription_keyboard(),
                    disable_link_preview=True,
                )
                await self._clear_creation_message(user_id)
                return
            await self.db.set_state(user_id, 'awaiting_photo', 'photosession', text[:4000])
            await self._send_creation_message(
                user_id,
                '**😎 Описание фотосессии принято!**\n\n' + SEND_PHOTOSESSION_PHOTO,
                creation_back_keyboard(),
            )
            return

        if user['state'] == 'awaiting_group_description' and text:
            await self.db.set_state(
                user_id, 'awaiting_group_photos', 'group_photo', text[:2000]
            )
            await self._send_creation_message(
                user_id,
                '**👥 Описание принято!**\n\n' + GROUP_PHOTO_UPLOAD,
                group_photo_progress_keyboard(),
            )
            return

        if user['state'] == 'awaiting_cleanup_description' and text:
            await self.db.set_state(
                user_id, 'awaiting_photo', 'cleanup', text[:2000]
            )
            await self._send_creation_message(
                user_id,
                '**🪄 Описание принято!**\n\n' + SEND_CLEANUP_PHOTO,
                creation_back_keyboard(),
            )
            return

        source_message_id = body.get("mid")
        if user['state'] == 'awaiting_group_photos' and photo_urls:
            stored_urls = await self.db.group_photo_urls(user_id)
            if len(set(stored_urls) | set(photo_urls)) > 4:
                await self._send_creation_message(
                    user_id,
                    '**⛔ Максимум 4 фотографии.** Лишние фото не добавлены. '
                    f'Сейчас загружено: **{len(stored_urls)}**.',
                    group_photo_progress_keyboard(),
                )
                return
        # Only the video workflow still needs its input review. Image content is
        # checked once the generated result exists, before every delivery path.
        if photo_urls and user['selected_theme'] == 'animate_photo' and not await self._moderate_photos(
            user_id,
            photo_urls,
            source_message_id=(
                source_message_id
                if isinstance(source_message_id, str)
                else None
            ),
            retry_keyboard=self._photo_retry_keyboard(user['state']),
        ):
            return
        if user['state'] == 'awaiting_group_photos' and photo_urls:
            count, added, too_many = await self.db.add_group_photo_inputs(user_id, photo_urls)
            if too_many:
                await self._send_creation_message(
                    user_id,
                    '**⛔ Максимум 4 фотографии.** Лишние фото не добавлены. '
                    f'Сейчас загружено: **{count}**.',
                    group_photo_progress_keyboard(),
                )
            elif added:
                remaining = max(0, 4 - count)
                hint = (
                    f'\nМожно добавить ещё: **{remaining}**.'
                    if remaining else
                    '\nДостигнут максимум — 4 фотографии.'
                )
                await self._send_creation_message(
                    user_id,
                    f'**✅ Добавлено фотографий: {count} из 4.**{hint}\n\n'
                    f'Стоимость генерации с {count} фото: '
                    f'**{self._group_photo_cost(count)} '
                    f'{self._generation_balance_word(self._group_photo_cost(count))}**.\n\n'
                    'Минимум — 2. Когда закончите, нажмите '
                    '**«✅ Готово, создать фото»**.',
                    group_photo_progress_keyboard(),
                )
            else:
                await self._send_creation_message(
                    user_id,
                    '**ℹ️ Это фото уже добавлено или загружены все 4 фотографии.**',
                    group_photo_progress_keyboard(),
                )
            return

        photo_url = photo_urls[0] if photo_urls else None
        if photo_url and user['state'] == 'awaiting_reference_example':
            await self.db.set_state(
                user_id, 'awaiting_reference_description', 'reference_photo',
                photo_url,
            )
            await self._send_creation_message(
                user_id, REFERENCE_DESCRIPTION, creation_back_keyboard()
            )
            return
        if photo_url and user['state'] == 'awaiting_reference_person_photo':
            if self._reference_options(user['custom_description']) is None:
                await self._show_themes(user_id)
                return
            await self.db.set_pending_photo(user_id, photo_url)
            if not getattr(self.settings, 'subscription_required', True):
                await self._start_pending_generation(user_id)
                await self._clear_creation_message(user_id)
                return
            position = self._active_generations + self._generation_queue.qsize() + 1
            await self.max.send_message(
                user_id,
                '**✅ Фото для референса принято.**\n\n'
                f'Позиция: **{position}**. После проверки подписки начну '
                'создавать изображение. Результат придёт автоматически.'
                + QUEUE_MAIN_MENU_HINT,
                return_to_main_menu_keyboard(),
            )
            await self.max.send_message(
                user_id, SUBSCRIPTION_AFTER_PHOTO, subscription_keyboard(),
                disable_link_preview=True,
            )
            await self._clear_creation_message(user_id)
            return
        if photo_url and user['state'] == 'awaiting_channel_post_photo':
            await self._queue_channel_post_draft(
                user_id, photo_url, str(user['custom_description'] or '')
            )
            return
        if photo_url and user['state'] == 'awaiting_channel_recreation_photo':
            await self._queue_channel_post_recreation(
                user_id, photo_url, str(user['custom_description'] or '')
            )
            return
        if photo_url and user['state'] == 'awaiting_video_photo':
            await self._request_video_description(user_id, photo_url)
            await self._clear_creation_message(user_id)
            return
        if photo_url and user['state'] == 'awaiting_photosession_description':
            saved = await self.db.set_photosession_photo_before_description(
                user_id, photo_url
            )
            if not saved:
                await self._show_themes(user_id)
                return
            await self._send_creation_message(
                user_id,
                "**✅ Фото принято!**\n\n"
                "Теперь отправьте описание или готовый промпт для фотосессии.",
                return_to_main_menu_keyboard(),
            )
            return
        if photo_url and user["state"] == "awaiting_photo":
            if user['selected_theme'] not in ACTIVE_THEMES:
                await self._show_themes(user_id)
                return
            await self.db.set_pending_photo(user_id, photo_url)
            if not getattr(self.settings, "subscription_required", True):
                await self._start_pending_generation(user_id)
                await self._clear_creation_message(user_id)
                return
            position = self._active_generations + self._generation_queue.qsize() + 1
            await self.max.send_message(
                user_id,
                f"**✅ Фото принято и поставлено в очередь.**\n\n"
                f"Позиция: **{position}**. Впереди — создание открытки. "
                "Готовое изображение придёт автоматически."
                + QUEUE_MAIN_MENU_HINT,
                return_to_main_menu_keyboard(),
            )
            await self.max.send_message(
                user_id,
                SUBSCRIPTION_AFTER_PHOTO,
                subscription_keyboard(),
                disable_link_preview=True,
            )
            await self._clear_creation_message(user_id)
            return

        if photo_url and user['state'] == 'awaiting_group_description':
            await self._send_creation_message(
                user_id,
                'Сначала отправьте описание будущего совместного фото. '
                'После этого я попрошу фотографии.',
                creation_back_keyboard(),
            )
        elif photo_url and user['state'] == 'awaiting_video_description':
            await self._send_creation_message(
                user_id,
                "Фото уже принято. Теперь отправьте текстовое описание движения "
                "или нажмите **«⏭ Пропустить»**.",
                None,
            )
        elif photo_url and user['state'] == 'awaiting_cleanup_description':
            await self._send_creation_message(
                user_id,
                'Сначала опишите, что нужно убрать или исправить. '
                'После этого я попрошу фотографию.',
                creation_back_keyboard(),
            )
        elif photo_url and user['state'] == 'awaiting_reference_description':
            await self._send_creation_message(
                user_id,
                'Референс уже принят. Сначала опишите, что нужно изменить, '
                'затем я попрошу ваше фото.',
                creation_back_keyboard(),
            )
        elif photo_url:
            await self.max.send_message(
                user_id,
                "Сначала нажмите кнопку «🎨 Создать» и выберите тему.",
                main_menu_keyboard(),
            )
        elif user["state"] == "awaiting_photo":
            await self._send_creation_message(
                user_id,
                "Пожалуйста, отправьте именно фотографию лица 📸",
                creation_back_keyboard(),
            )
        elif user["state"] == "awaiting_custom_description":
            await self._send_creation_message(
                user_id, CUSTOM_DESCRIPTION, creation_back_keyboard()
            )
        elif user['state'] == 'awaiting_toast_wishes':
            await self._send_creation_message(user_id, TOAST_INTRO, toast_keyboard())
        elif user['state'] == 'choosing_invitation_mode':
            await self._send_creation_message(
                user_id, INVITATION_CHOICE, invitation_choice_keyboard()
            )
        elif user['state'] in {'awaiting_invitation_details_photo', 'awaiting_invitation_details_text'}:
            await self._send_creation_message(
                user_id, INVITATION_DETAILS, creation_back_keyboard()
            )
        elif user['state'] == 'awaiting_reference_example':
            await self._send_creation_message(
                user_id, REFERENCE_PHOTO_UPLOAD, creation_back_keyboard()
            )
        elif user['state'] == 'awaiting_reference_description':
            await self._send_creation_message(
                user_id, REFERENCE_DESCRIPTION, creation_back_keyboard()
            )
        elif user['state'] == 'awaiting_reference_person_photo':
            await self._send_creation_message(
                user_id, REFERENCE_PERSON_PHOTO, creation_back_keyboard()
            )
        elif user['state'] == 'awaiting_channel_post_description':
            await self.max.send_message(
                user_id, 'Опишите изображение для поста одним сообщением.',
                return_to_main_menu_keyboard(),
            )
        elif user['state'] == 'awaiting_channel_post_photo':
            await self.max.send_message(
                user_id, 'Пришлите одно фото или выберите генерацию без фото.',
                channel_post_photo_keyboard(),
            )
        elif user['state'] == 'awaiting_channel_recreation_photo':
            await self.max.send_message(
                user_id, 'Пришлите одно чёткое фото человека, лицо которого нужно сохранить.',
                return_to_main_menu_keyboard(),
            )
        elif user['state'] == 'awaiting_photosession_description':
            await self._send_creation_message(
                user_id,
                PHOTOSESSION_DESCRIPTION,
                creation_back_keyboard(),
                disable_link_preview=True,
            )
        elif user['state'] == 'awaiting_group_description':
            await self._send_creation_message(
                user_id, GROUP_PHOTO_DESCRIPTION, creation_back_keyboard()
            )
        elif user['state'] == 'awaiting_cleanup_description':
            await self._send_creation_message(
                user_id, CLEANUP_DESCRIPTION, creation_back_keyboard()
            )
        elif user['state'] == 'awaiting_group_photos':
            count = len(await self.db.group_photo_urls(user_id))
            await self._send_creation_message(
                user_id,
                f'Отправьте фотографии как изображения. Сейчас добавлено: **{count} из 4**.',
                group_photo_progress_keyboard(),
            )
        elif user['state'] in {'awaiting_video_duration', 'awaiting_video_quality'}:
            await self._begin_fixed_video(user_id)
        elif user['state'] == 'awaiting_video_sound':
            await self._begin_fixed_video(user_id)
        elif user['state'] == 'awaiting_video_photo':
            await self._send_creation_message(
                user_id,
                "**📸 Отправьте одну фотографию, которую нужно оживить.**\n\n"
                "Лучше всего подойдёт чёткий снимок с хорошо видимым лицом.",
                creation_back_keyboard(),
            )
        elif user['state'] == 'awaiting_video_description':
            await self._send_creation_message(
                user_id,
                VIDEO_DESCRIPTION_TEXT,
                None,
            )
        else:
            await self.max.send_message(
                user_id,
                "Выберите нужное действие с помощью кнопок ниже 👇",
                main_menu_keyboard(),
            )

    async def _moderate_text(
        self,
        user_id: int,
        text: str,
        retry_keyboard: list[dict[str, Any]],
    ) -> bool:
        if self.content_safety is None:
            return True
        try:
            decision = await self.content_safety.check_text(text)
        except ContentSafetyError:
            log.exception("Text moderation failed for user %s", user_id)
            await self._send_creation_message(
                user_id, MODERATION_UNAVAILABLE_MESSAGE, retry_keyboard
            )
            return False
        if not decision.blocked:
            return True
        log.info(
            "Blocked unsafe generation text for user %s; categories=%s",
            user_id,
            ",".join(decision.categories) or "flagged",
        )
        custom_restriction = bool(
            {RESTRICTED_COUNTRY_CATEGORY, RESTRICTED_POLITICIAN_CATEGORY}
            & set(decision.categories)
        )
        message = (
            restriction_message(decision.categories)
            if custom_restriction
            else UNSAFE_TEXT_MESSAGE
        )
        await self._send_creation_message(user_id, message, retry_keyboard)
        return False

    async def _moderate_photos(
        self,
        user_id: int,
        photo_urls: list[str],
        *,
        source_message_id: str | None,
        retry_keyboard: list[dict[str, Any]],
    ) -> bool:
        if self.content_safety is None:
            return True
        try:
            for photo_url in photo_urls:
                photo, content_type = await self.max.download_image(photo_url)
                decision = await self.content_safety.check_image(photo, content_type)
                blocking_categories = tuple(
                    category
                    for category in decision.categories
                    if category in INPUT_PHOTO_BLOCKING_CATEGORIES
                )
                if blocking_categories:
                    log.info(
                        "Blocked unsafe generation image for user %s; categories=%s",
                        user_id,
                        ",".join(blocking_categories),
                    )
                    if source_message_id is not None:
                        await self._delete_message_safely(
                            source_message_id, context="unsafe user photo"
                        )
                    await self._send_creation_message(
                        user_id,
                        (
                            restriction_message(blocking_categories)
                            if RESTRICTED_COUNTRY_CATEGORY in blocking_categories
                            else UNSAFE_IMAGE_MESSAGE
                        ),
                        retry_keyboard,
                    )
                    return False
                if decision.blocked:
                    log.info(
                        "Temporarily allowed input image after non-safety moderation "
                        "match for user %s; categories=%s",
                        user_id,
                        ",".join(decision.categories) or "flagged",
                    )
        except ContentSafetyError:
            log.exception("Image moderation failed for user %s", user_id)
            await self._send_creation_message(
                user_id, MODERATION_UNAVAILABLE_MESSAGE, retry_keyboard
            )
            return False
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception("Could not download image for moderation for user %s", user_id)
            await self._send_creation_message(
                user_id,
                "Не удалось проверить фотографию. Пришлите её ещё раз или "
                "выберите другое изображение.",
                retry_keyboard,
            )
            return False
        return True

    @staticmethod
    def _photo_retry_keyboard(state: Any) -> list[dict[str, Any]]:
        if state == 'awaiting_group_photos':
            return group_photo_progress_keyboard()
        if state in {
            'awaiting_video_photo',
            'awaiting_photosession_description',
            'awaiting_photo',
            'awaiting_reference_example',
            'awaiting_reference_person_photo',
        }:
            return creation_back_keyboard()
        if state in {'awaiting_channel_post_photo', 'awaiting_channel_recreation_photo'}:
            return return_to_main_menu_keyboard()
        return main_menu_keyboard()

    @staticmethod
    def _reference_options(value: Any) -> tuple[str, str] | None:
        try:
            options = json.loads(str(value or ''))
            reference_url = options['reference_url']
            instructions = options['instructions']
        except (ValueError, TypeError, KeyError):
            return None
        if (
            not isinstance(reference_url, str)
            or not isinstance(instructions, str)
            or not reference_url.strip()
            or not instructions.strip()
        ):
            return None
        return reference_url, instructions

    @staticmethod
    def _callback_message_id_to_cleanup(
        update: dict[str, Any], payload: str
    ) -> str | None:
        """Return a callback source message unless it is a menu or finished image."""
        message = update.get("message")
        if not isinstance(message, dict):
            return None
        body = message.get("body")
        if not isinstance(body, dict):
            return None
        message_id = body.get("mid")
        if not isinstance(message_id, str) or not message_id or len(message_id) > 512:
            return None

        text = body.get("text")
        normalized_text = text.strip() if isinstance(text, str) else ""
        protected_text = (
            "Сделано в [Открытки по фото]" in normalized_text
            or "Сделано в Открытки по фото" in normalized_text
            or "Оплата прошла успешно!" in normalized_text
        )
        if protected_text or payload.startswith(('post:', 'kras:', 'kras2:', 'oct08:', 'music_bonus:', 'result:')):
            return None

        # If MAX omits a caption but still returns a generated media attachment,
        # preserve it: completed user results are immutable.
        attachments = body.get("attachments")
        if not normalized_text and isinstance(attachments, list) and any(
            isinstance(attachment, dict)
            and attachment.get("type") in {"image", "video"}
            for attachment in attachments
        ):
            return None
        return message_id

    @staticmethod
    def _sent_message_id(response: Any) -> str | None:
        return message_id_from_response(response)

    async def _delete_message_safely(self, message_id: str, *, context: str) -> None:
        """Automatic cleanup is disabled; keep earlier messages in the chat."""

    def _schedule_message_deletion(
        self, message_id: str, *, context: str,
    ) -> None:
        """Automatic cleanup is disabled; keep earlier messages in the chat."""

    async def _remember_creation_message(self, user_id: int, response: Any) -> None:
        message_id = self._sent_message_id(response)
        if message_id is None:
            return
        previous_id = self._creation_message_ids.get(user_id)
        self._creation_message_ids[user_id] = message_id
        await self._remember_menu_id(user_id, message_id)
        if previous_id is not None and previous_id != message_id:
            self._schedule_message_deletion(
                previous_id, context="previous creation step"
            )

    async def _clear_creation_message(self, user_id: int) -> None:
        message_id = self._creation_message_ids.pop(user_id, None)
        if message_id is not None:
            self._schedule_message_deletion(
                message_id, context="previous creation step"
            )

    async def _send_creation_message(
        self,
        user_id: int,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        *,
        disable_link_preview: bool = True,
        routine_navigation: bool = False,
    ) -> dict[str, Any]:
        if routine_navigation and skip_navigation_reply():
            return {}
        response = await self.max.send_message(
            user_id,
            text,
            attachments,
            disable_link_preview=disable_link_preview,
        )
        await self._remember_creation_message(user_id, response)
        return response

    async def _get_animate_photo_preview_token(self) -> str:
        if self._animate_photo_preview_token is not None:
            return self._animate_photo_preview_token
        async with self._animate_photo_preview_lock:
            if self._animate_photo_preview_token is None:
                image = await asyncio.to_thread(ANIMATE_PHOTO_PREVIEW_PATH.read_bytes)
                self._animate_photo_preview_token = await self.max.upload_image(
                    image, filename=ANIMATE_PHOTO_PREVIEW_PATH.name
                )
            return self._animate_photo_preview_token

    async def _send_animate_photo_menu(self, user_id: int) -> None:
        if skip_navigation_reply():
            return
        gift_available = await self.db.animation_gift_available(user_id)
        text = GIFT_MENU_TEXT if gift_available else ANIMATE_PHOTO_MENU_TEXT
        if gift_available and await self.db.animation_gift_is_additional(user_id):
            text = ('🎁 **Ещё одно оживление фото — в подарок!**\n\n'
                    'Превратим ваше фото в мультяшного персонажа и оживим его — **совершенно бесплатно!** ✨\n\n'
                    '📸 **Отправьте одну фотографию — начнём волшебство:**')
        try:
            token = await self._get_animate_photo_preview_token()
            response = await self.max.send_image_token(
                user_id,
                token,
                text,
                creation_back_keyboard(),
            )
        except MaxDeliveryUncertainError:
            raise
        except MaxAPIError:
            # A cached token can become invalid after a long uptime. Upload the
            # small preview once more and retry with a fresh token.
            self._animate_photo_preview_token = None
            token = await self._get_animate_photo_preview_token()
            response = await self.max.send_image_token(
                user_id,
                token,
                text,
                creation_back_keyboard(),
            )
        await self._remember_creation_message(user_id, response)

    async def _get_payment_help_video_token(self) -> str:
        if self._payment_help_video_token is not None:
            return self._payment_help_video_token
        async with self._payment_help_video_lock:
            if self._payment_help_video_token is None:
                self._payment_help_video_token = await self.max.upload_video_file(
                    PAYMENT_HELP_VIDEO_PATH
                )
            return self._payment_help_video_token

    async def _send_subscription_charge_help(self, user_id: int) -> None:
        await self.max.send_message(
            user_id,
            SUBSCRIPTION_CHARGE_HELP_TEXT,
            return_to_main_menu_keyboard(),
            disable_link_preview=True,
        )

    async def _send_paid_quality_help(self, user_id: int) -> None:
        await self.max.send_message(
            user_id, PAID_QUALITY_HELP_TEXT, return_to_main_menu_keyboard()
        )

    async def _send_referral_bonus_help(self, user_id: int) -> None:
        await self.max.send_message(
            user_id, REFERRAL_BONUS_HELP_TEXT, return_to_main_menu_keyboard()
        )

    async def _send_payment_help(self, user_id: int) -> None:
        buttons = payment_help_keyboard()
        try:
            token = await self._get_payment_help_video_token()
            try:
                response = await self.max.send_video_token(
                    user_id, token, PAYMENT_HELP_TEXT, buttons
                )
            except MaxDeliveryUncertainError:
                raise
            except MaxAPIError:
                # A cached upload token may expire. Refresh it once.
                self._payment_help_video_token = None
                token = await self._get_payment_help_video_token()
                response = await self.max.send_video_token(
                    user_id, token, PAYMENT_HELP_TEXT, buttons
                )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception("Could not send payment help video to user %s", user_id)
            response = await self.max.send_message(user_id, PAYMENT_HELP_TEXT, buttons)
        if message_id := self._sent_message_id(response):
            await self.db.protect_message(message_id, user_id, kind="payment_help")

    async def _get_prompt_help_video_token(self) -> str:
        if self._prompt_help_video_token is not None:
            return self._prompt_help_video_token
        async with self._prompt_help_video_lock:
            if self._prompt_help_video_token is None:
                self._prompt_help_video_token = await self.max.upload_video_file(
                    PROMPT_HELP_VIDEO_PATH
                )
            return self._prompt_help_video_token

    async def _send_prompt_help(self, user_id: int) -> None:
        buttons = prompt_help_keyboard()
        try:
            token = await self._get_prompt_help_video_token()
            try:
                response = await self.max.send_video_token(
                    user_id, token, PROMPT_HELP_TEXT, buttons
                )
            except MaxDeliveryUncertainError:
                raise
            except MaxAPIError:
                self._prompt_help_video_token = None
                token = await self._get_prompt_help_video_token()
                response = await self.max.send_video_token(
                    user_id, token, PROMPT_HELP_TEXT, buttons
                )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception("Could not send prompt help video to user %s", user_id)
            response = await self.max.send_message(user_id, PROMPT_HELP_TEXT, buttons)
        if message_id := self._sent_message_id(response):
            await self.db.protect_message(message_id, user_id, kind="prompt_help")

    async def _handle_callback(self, update: dict[str, Any]) -> None:
        callback = update.get("callback") or {}
        user = callback.get("user") or {}
        raw_user_id = user.get("user_id")
        if raw_user_id is None:
            log.info("Ignoring message_callback update without a user_id")
            return
        user_id = int(raw_user_id)
        payload = callback.get("payload") or ""
        source_message_id = self._callback_message_id_to_cleanup(update, payload)
        if source_message_id and self.max.message_is_retired(source_message_id) is True:
            source_message_id = None
        source_text = str(((update.get("message") or {}).get("body") or {}).get("text") or "").lower()
        edit_video_queue_menu = (
            payload == "main_menu"
            and "позиция:" in source_text
            and "готовое видео придёт автоматически." in source_text
        )
        preserve_queue_notice = (
            ("поставлен" in source_text and "очеред" in source_text)
            or (
                "позиция:" in source_text
                and "готовое изображение придёт автоматически." in source_text
                and "вы можете начать следующее действие" in source_text
            )
        )
        menu_navigation = (
            payload in {"create_card", "balance", "referral", "main_menu", "creation_back", "support"}
            or payload.startswith(("category:", "theme:", "video_duration:",
                                   "video_quality:", "video_audio:"))
            or payload in {
                'partner', 'partner:new', 'partner:creative', 'partner:get',
                'partner:team', 'partner:withdraw',
            }
            or payload.startswith(('partner:link:', 'partner:page:'))
        )
        preserve_bonus_offer = payload.startswith('bonus:')
        callback_id = callback.get("callback_id")
        if (menu_navigation or preserve_bonus_offer or payload in {'support:how_pay', 'support:how_prompt', 'support:subscription_charge', 'support:paid_quality', 'support:referral_bonus'}) and source_message_id and callback_id and not handling_inbox_update():
            tap_key = (user_id, source_message_id, payload)
            now = time.monotonic()
            if now - self._recent_menu_taps.get(tap_key, -100.0) < 5.0:
                return
            self._recent_menu_taps[tap_key] = now
            if len(self._recent_menu_taps) > 5000:
                self._recent_menu_taps = {
                    key: timestamp for key, timestamp in self._recent_menu_taps.items()
                    if now - timestamp < 30.0
                }
        if self._creation_message_ids.get(user_id) == source_message_id:
            # The callback source is deleted after its action succeeds. Forget it
            # now so the newly sent step does not try to delete it a second time.
            self._creation_message_ids.pop(user_id, None)
        has_partner_session = await self.db.refresh_callback_user(
            user_id,
            user.get("first_name") or user.get("name"),
            user.get("username"),
        )

        payment_navigation = (
            payload.startswith(('pay_method:', 'buy_package:', 'buy_accept:', 'buy_email:'))
            or payload in {'buy_no_email', 'buy_generations'}
        )
        edit_source_id = None
        if (
            ((menu_navigation and not cosmetic_requests_deferred())
             or payment_navigation or edit_video_queue_menu)
            and (not preserve_queue_notice or edit_video_queue_menu)
            and source_message_id
            and callback_id
        ):
            current_menu_id = self._menu_message_ids.get(user_id)
            if current_menu_id is None:
                try:
                    current_menu_id = await self.db.last_menu_message_id(user_id)
                    if current_menu_id is not None:
                        self._menu_message_ids.setdefault(user_id, current_menu_id)
                        current_menu_id = self._menu_message_ids[user_id]
                except Exception:
                    log.exception("Could not read current menu for user %s", user_id)
            if source_message_id == current_menu_id:
                edit_source_id = source_message_id

        menu_token = None
        if menu_navigation or payment_navigation:
            menu_token = self.max.begin_callback_menu_edit(
                str(callback_id or ''), user_id, edit_source_id,
                current_menu_id=lambda: self._menu_message_ids.get(user_id),
            )
        menu_before = self._menu_message_ids.get(user_id)
        try:
            if payload != 'partner:new' and has_partner_session:
                await self.db.cancel_partner_link_session(user_id)

            if payload == "check_subscription":
                await self._check_subscription(user_id)
            elif payload == 'bonus:next':
                await self._send_next_bonus_offer(user_id)
            elif payload.startswith('bonus:check:'):
                await self._check_bonus_hub_subscription(user_id, payload.rsplit(':', 1)[-1])
            elif payload == 'chud:check':
                await self._check_chud_subscription(user_id)
            elif payload == 'kras:check':
                await self._check_kras_subscription(user_id)
            elif payload == 'kras:create_card':
                await self._show_themes(user_id)
            elif payload == 'kras2:check':
                await self._check_kras2_subscription(user_id)
            elif payload == 'oct08:check':
                await self._check_oct08_subscription(user_id)
            elif payload == MUSIC_BONUS_CALLBACK or payload.startswith(MUSIC_BONUS_CALLBACK + ':'):
                await check_music_channel_subscription(self, user_id, payload)
            elif payload == MUSIC_BONUS_CREATE_CALLBACK:
                await self._show_themes(user_id)
            elif payload == 'ideas:check':
                await self._check_ideas_subscription(user_id)
            elif payload == 'oct08:create_card':
                await self._show_themes(user_id)
            elif payload == 'kras2:create_card':
                await self._show_themes(user_id)
            elif payload == 'ugolok:check':
                await self._check_ugolok_subscription(user_id)
            elif payload == 'prompts:check':
                await self._check_prompts_subscription(user_id)
            elif payload == "create_card":
                await self._show_themes(user_id)
            elif payload == 'post:create':
                await self._begin_channel_post(user_id)
            elif payload == 'post:without_photo':
                user_state = await self.db.get_user(user_id)
                if (self._can_create_channel_post(user_id) and user_state is not None
                        and user_state['state'] == 'awaiting_channel_post_photo'):
                    await self._queue_channel_post_draft(
                        user_id, '', str(user_state['custom_description'] or '')
                    )
            elif payload.startswith('post:publish:'):
                await self._show_channel_post_publish_choices(user_id, payload.rsplit(':', 1)[-1])
            elif payload.startswith('post:now:'):
                await self._publish_channel_post(user_id, payload.rsplit(':', 1)[-1])
            elif payload.startswith('post:schedule:'):
                await self._ask_channel_post_schedule(user_id, payload.rsplit(':', 1)[-1])
            elif payload.startswith('post:planned:'):
                await self._list_scheduled_channel_posts(user_id, payload.rsplit(':', 1)[-1])
            elif payload.startswith('post:manage:'):
                await self._show_scheduled_channel_post(user_id, payload.rsplit(':', 1)[-1])
            elif payload.startswith('post:move:'):
                await self._manage_channel_post_schedule(user_id, payload.split(':', 2)[-1], cancel=False)
            elif payload.startswith('post:cancel:'):
                await self._manage_channel_post_schedule(user_id, payload.split(':', 2)[-1], cancel=True)
            elif payload.startswith('post:retry:'):
                await self._retry_channel_post(user_id, payload.rsplit(':', 1)[-1])
            elif payload == "balance":
                if self.payments is not None:
                    await self.payments.show_packages(user_id)
                else:
                    await self._send_balance(user_id)
            elif payload == "referral":
                await self._send_referral(user_id)
            elif payload in {'main_menu', 'result:main_menu'}:
                await self.db.set_state(user_id, None)
                await self._send_main_menu(user_id)
            elif payload == 'creation_back':
                await self._creation_back(user_id)
            elif payload == 'group_photo:done':
                await self._finish_group_photos(user_id)
            elif payload.startswith('video_duration:'):
                await self._select_video_duration(user_id, payload.partition(':')[2])
            elif payload.startswith('video_quality:'):
                await self._select_video_quality(user_id, payload.partition(':')[2])
            elif payload.startswith('video_audio:'):
                await self._select_video_audio(user_id, payload.partition(':')[2])
            elif payload == 'video_description:skip':
                await self._send_creation_message(user_id, VIDEO_DESCRIPTION_TEXT, None)
            elif payload == 'partner':
                await self._cancel_partner_creative_input(user_id)
                await self.partners.overview(user_id)
            elif payload == 'support':
                await self._send_support_intro(user_id)
            elif payload == 'support:how_pay':
                await self._send_payment_help(user_id)
            elif payload == 'support:subscription_charge':
                await self._send_subscription_charge_help(user_id)
            elif payload == 'support:paid_quality':
                await self._send_paid_quality_help(user_id)
            elif payload == 'support:referral_bonus':
                await self._send_referral_bonus_help(user_id)
            elif payload == 'support:how_prompt':
                await self._send_prompt_help(user_id)
            elif payload == 'support:dislike_photo':
                claim = await self.db.claim_photo_dislike(user_id)
                if claim is None:
                    await self.max.send_message(
                        user_id,
                        'Бонус уже есть на вашем балансе. '
                        f'По вопросам качества напишите [поддержке]({SUPPORT_URL}).',
                        section_back_keyboard(),
                    )
                else:
                    self._photo_dislike_notification_wakeup.set()
                    try:
                        await self._send_photo_dislike_notification(
                            user_id, str(claim["claim_key"]), int(claim["amount"])
                        )
                    except Exception:
                        # The credit is durable. Retry its notification in the
                        # background instead of granting twice on webhook replay.
                        log.exception("Photo-dislike notification queued for user %s", user_id)
            elif payload.startswith('partner_admin:'):
                parts = payload.split(':')
                if len(parts) == 3 and parts[2].isdigit() and len(parts[2]) <= 20:
                    if parts[1] == 'owner':
                        await self.partners.admin_report(user_id, self.settings.admin_ids, owner_id=int(parts[2]))
                    elif parts[1] == 'page':
                        await self.partners.admin_report(user_id, self.settings.admin_ids, page=int(parts[2]))
            elif payload == 'partner:new':
                await self._cancel_partner_creative_input(user_id)
                await self.partners.begin_create(user_id)
            elif payload in {'partner:creative', 'partner:get'}:
                await self._begin_partner_creative(user_id)
            elif payload == 'partner:team':
                await self.partners.team(user_id)
            elif payload == 'partner:withdraw':
                await self.partners.withdraw(user_id)
            elif payload.startswith('partner:link:'):
                await self.partners.detail(user_id, payload.split(':', 2)[2])
            elif payload.startswith('partner:page:'):
                page = payload.split(':', 2)[2]
                if page.isdigit() and len(page) < 4:
                    await self.partners.overview(user_id, int(page))
            elif payload == 'buy_generations':
                if self.payments is not None:
                    await self.payments.show_packages(user_id)
                else:
                    await self.max.send_message(user_id, f'Купить генерации можно у [менеджера]({MANAGER_URL}).')
            elif payload == OPT_OUT_CALLBACK:
                event_key = ('callback:' + str(callback_id) if callback_id else
                             'update:' + hashlib.sha256(json.dumps(update, sort_keys=True, ensure_ascii=False).encode()).hexdigest())
                await self.db.opt_out_marketing(user_id, event_key)
                await self.max.send_message(
                    user_id,
                    'Вы отказались от рассылок. Больше не будем присылать рекламные сообщения '
                    'и напоминания. Вы по-прежнему можете пользоваться ботом, создавать '
                    'открытки и получать результаты.',
                )
            elif payload == 'buy_cancel':
                await self.db.cancel_purchase_session(user_id)
                await self._send_balance(user_id)
            elif payload == 'buy_no_email' and self.payments is not None:
                await self.payments.use_no_email(user_id)
            elif self.payments is not None and payload in {'reminder_buy:3', 'reminder_buy:5'}:
                event_key = ('callback:' + str(callback_id) if callback_id else
                             'update:' + hashlib.sha256(json.dumps(update, sort_keys=True, ensure_ascii=False).encode()).hexdigest())
                click_id = await self.db.record_reminder_click(user_id, event_key)
                await self.payments.show_consent(user_id, 3, reminder_click_id=click_id)
            elif self.payments is not None and payload.startswith(('buy_package:', 'buy_accept:', 'buy_email:')):
                action, _, raw_quantity = payload.partition(':')
                quantity_text, _, raw_price = raw_quantity.partition(':')
                price_text, _, reminder_click_id = raw_price.partition(':')
                if quantity_text.isdigit():
                    quantity = int(quantity_text)
                    if action == 'buy_package':
                        await self.payments.show_consent(user_id, quantity)
                    else:
                        await self.payments.request_email(
                            user_id, quantity, int(price_text) if price_text.isdigit() else None,
                            force_prompt=action == 'buy_email', reminder_click_id=reminder_click_id or None,
                        )
            elif self.payments is not None and payload.startswith('pay_method:'):
                parts = payload.split(':')
                if len(parts) == 3:
                    await self.payments.choose_method(parts[1], user_id, parts[2])
            elif self.payments is not None and payload.startswith('pay_check:'):
                await self.payments.check_order(payload.partition(':')[2], user_id)
            elif payload.startswith("category:"):
                await self._show_theme_category(user_id, payload.partition(":")[2])
            elif payload == 'toast:start':
                await self._begin_toast(user_id)
            elif payload in {'invitation:photo', 'invitation:text'}:
                await self._select_invitation_mode(user_id, payload.partition(':')[2])
            elif payload.startswith("theme:"):
                theme = payload.partition(":")[2]
                await self._select_theme(user_id, theme)

        finally:
            if menu_token is not None:
                reply_id = self.max.callback_menu_reply_id()
                self.max.end_callback_menu_edit(menu_token)
                if reply_id is not None and self._menu_message_ids.get(user_id) == menu_before:
                    await self._remember_menu_id(user_id, reply_id)

    async def _remember_menu_id(self, user_id: int, message_id: str) -> None:
        if self._menu_message_ids.get(user_id) != message_id:
            self._menu_message_ids[user_id] = message_id
            try:
                await self.db.save_menu_message_id(user_id, message_id)
            except Exception:
                # The user has already received the menu; bookkeeping must not
                # turn a successful navigation into a webhook retry.
                log.exception("Could not save latest menu message for user %s", user_id)

    async def _signed_up_just_now(self, user_id: int) -> bool:
        """MAX may deliver one start twice; the second delivery finds the user already saved."""
        user = await self.db.get_user(user_id)
        created = int(user['created_at'] or 0) if user is not None else 0
        return not created or time.time() - created < NEWCOMER_START_SECONDS

    async def _start_partner_program(
        self, user_id: int, payload: str | None, *, source: str, new_user: bool = False,
    ) -> bool:
        """Route partner deep links, including MAX's paired payload-less /start."""
        now = time.monotonic()
        received_ms = inbox_received_at_ms()
        previous = self._recent_start_sends.get(user_id)
        landing = self._recent_partner_starts.get(user_id)
        paired = bool(
            previous and landing
            and previous[1] in {'bot_started_partner', 'message_created_partner'}
            and previous[1] != f'{source}_partner'
            and (handling_inbox_update() or now - previous[0] < 3.0)
            and abs(received_ms - landing[1]) < 3000
        )
        value = payload.strip().lower() if isinstance(payload, str) else None
        paired = paired and (payload is None or value == landing[0])
        if paired and payload is None:
            value = landing[0]
        code = partner_recruit_code(value)
        if value != PARTNER_PROGRAM_PAYLOAD and code is None:
            # A different explicit start must not be swallowed by welcome pairing.
            if previous and previous[1].endswith('_partner'):
                self._recent_start_sends.pop(user_id, None)
            self._recent_partner_starts.pop(user_id, None)
            return False
        if value == PARTNER_PROGRAM_PAYLOAD and (new_user or await self._signed_up_just_now(user_id)):
            # The public link opens the cabinet only for someone who already uses the bot.
            # A newcomer gets the ordinary welcome and no partner access.
            if previous and previous[1].endswith('_partner'):
                self._recent_start_sends.pop(user_id, None)
            self._recent_partner_starts.pop(user_id, None)
            return False
        if not await self.db.open_partner_link_access(user_id, code):
            return False
        if self.payments is not None:
            await self.db.cancel_purchase_session(user_id)
        await self.db.set_state(user_id, None)
        await self.db.clear_pending_photo(user_id)
        already_shown = bool(paired and landing[0] == value and landing[2])
        hidden = skip_navigation_reply()
        shown = already_shown
        if not hidden and not already_shown:
            await self.partners.overview(user_id)
            shown = True
        self._recent_start_sends[user_id] = (
            now, 'paired_partner' if paired else f'{source}_partner',
        )
        self._recent_partner_starts[user_id] = (value, received_ms, shown)
        if len(self._recent_partner_starts) > 5000:
            self._recent_partner_starts = {
                uid: item for uid, item in self._recent_partner_starts.items()
                if received_ms - item[1] < 30_000
            }
        return True

    async def _send_welcome(
        self, user_id: int, *, source: str = "message_created", new_user: bool = False
    ) -> None:
        now = time.monotonic()
        recent = self._recent_start_sends.get(user_id)
        # MAX may report one opening as both bot_started and /start. Coalesce
        # those paired events, but never suppress a second explicit /start.
        if recent and recent[1] not in {source, "paired"} and now - recent[0] < 3.0 and not handling_inbox_update():
            self._recent_start_sends[user_id] = (now, "paired")
            return
        self._recent_start_sends[user_id] = (now, source)
        if len(self._recent_start_sends) > 5000:
            self._recent_start_sends = {
                key: item for key, item in self._recent_start_sends.items()
                if now - item[0] < 30.0
            }
        if self.payments is not None:
            await self.db.cancel_purchase_session(user_id)
        await self.db.set_state(user_id, None)
        await self.db.clear_pending_photo(user_id)
        if skip_navigation_reply():
            return
        welcome = WELCOME
        buttons = (
            keyboard([
                [{"type": "callback", "text": "🎨 Создать", "payload": "create_card"}],
                *animate_photo_rows(),
            ])
            if new_user else
            self._main_menu_buttons(user_id)
        )
        previous_id = self._menu_message_ids.get(user_id)
        try:
            token = await self._get_welcome_image_token()
            if previous_id is None:
                previous_id = await self.db.last_menu_message_id(user_id)
            response = await self.max.send_image_token(
                user_id,
                token,
                welcome,
                buttons,
            )
            if message_id := self._sent_message_id(response):
                await self._remember_menu_id(user_id, message_id)
                if previous_id and previous_id != message_id:
                    self._schedule_message_deletion(
                        previous_id, context="previous main menu"
                    )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            self._welcome_image_token = None
            log.exception("Failed to send welcome image to user %s", user_id)
            response = await self.max.send_message(
                user_id,
                welcome,
                buttons,
                disable_link_preview=True,
            )
            if message_id := self._sent_message_id(response):
                await self._remember_menu_id(user_id, message_id)
                if previous_id and previous_id != message_id:
                    self._schedule_message_deletion(
                        previous_id, context="previous main menu"
                    )

    async def _get_welcome_image_token(self) -> str:
        if self._welcome_image_token is not None:
            return self._welcome_image_token
        async with self._welcome_image_lock:
            if self._welcome_image_token is None:
                image = await asyncio.to_thread(WELCOME_IMAGE_PATH.read_bytes)
                asset_key = f"welcome:{hashlib.sha256(image).hexdigest()}"
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(image, filename="welcome.png")
                    await self.db.cache_asset_token(asset_key, token)
                self._welcome_image_token = token
            return self._welcome_image_token

    async def _get_video_queued_image_token(self) -> str:
        if self._video_queued_image_token is not None:
            return self._video_queued_image_token
        async with self._video_queued_image_lock:
            if self._video_queued_image_token is None:
                image = await asyncio.to_thread(VIDEO_QUEUED_IMAGE_PATH.read_bytes)
                asset_key = f"video-queued:{hashlib.sha256(image).hexdigest()}"
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(
                        image, filename=VIDEO_QUEUED_IMAGE_PATH.name
                    )
                    await self.db.cache_asset_token(asset_key, token)
                self._video_queued_image_token = token
            return self._video_queued_image_token

    async def _send_video_queued_menu(self, user_id: int, position: int) -> None:
        # The job is already reserved and dispatched. A notice cannot alter it.
        text = f"✅ **Позиция: {position}.** Готовое видео придёт автоматически."
        buttons = return_to_main_menu_keyboard()
        try:
            token = await self._get_video_queued_image_token()
            response = await self.max.send_image_token(user_id, token, text, buttons)
        except MaxDeliveryUncertainError:
            # Do not duplicate a notice whose delivery may have succeeded.
            raise
        except Exception:
            self._video_queued_image_token = None
            log.exception("Could not send queued video banner to user %s", user_id)
            response = await self.max.send_message(user_id, text, buttons)
        if message_id := self._sent_message_id(response):
            await self._remember_menu_id(user_id, message_id)

    async def _get_photo_queued_image_token(self) -> str:
        if self._photo_queued_image_token is not None:
            return self._photo_queued_image_token
        async with self._photo_queued_image_lock:
            if self._photo_queued_image_token is None:
                image = await asyncio.to_thread(PHOTO_QUEUED_IMAGE_PATH.read_bytes)
                asset_key = f"photo-queued:{hashlib.sha256(image).hexdigest()}"
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(
                        image, filename=PHOTO_QUEUED_IMAGE_PATH.name
                    )
                    await self.db.cache_asset_token(asset_key, token)
                self._photo_queued_image_token = token
            return self._photo_queued_image_token

    async def _send_photo_queued_menu(
        self, user_id: int, position: int, *, theme: str | None = None,
    ) -> None:
        # Admission has already succeeded. Notification failures must never
        # reserve another generation or refund a job that is still running.
        result_notice = "Готовое изображение придёт автоматически."
        text = (
            f"**Позиция: {position}**. {result_notice}"
            "\n\nВы можете начать следующее действие 👇"
        )
        rows = [[{"type": "callback", "text": "🎨 Создать", "payload": "create_card"}]]
        if self._can_create_channel_post(user_id):
            rows.append([{"type": "callback", "text": "📝 Создать пост", "payload": "post:create"}])
        buttons = keyboard(rows)
        try:
            token = await self._get_photo_queued_image_token()
            await self.max.send_image_token(user_id, token, text, buttons)
        except MaxDeliveryUncertainError:
            # Never resend a notification whose first delivery is uncertain.
            raise
        except Exception:
            self._photo_queued_image_token = None
            log.exception("Could not send queued photo banner to user %s", user_id)
            await self.max.send_message(user_id, text, buttons)

    async def _send_main_menu(self, user_id: int) -> None:
        if skip_navigation_reply():
            return
        try:
            token = await self._get_main_menu_image_token()
            response = await self.max.send_image_token(
                user_id, token, 'Выберите действие 👇',
                self._main_menu_buttons(user_id)
            )
            if message_id := self._sent_message_id(response):
                await self._remember_menu_id(user_id, message_id)
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            self._main_menu_image_token = None
            log.exception('Failed to send main menu image to user %s', user_id)
            response = await self.max.send_message(
                user_id, 'Выберите действие 👇',
                self._main_menu_buttons(user_id)
            )
            if message_id := self._sent_message_id(response):
                await self._remember_menu_id(user_id, message_id)

    async def _get_main_menu_image_token(self) -> str:
        if self._main_menu_image_token is not None:
            return self._main_menu_image_token
        async with self._main_menu_image_lock:
            if self._main_menu_image_token is None:
                image = await asyncio.to_thread(MAIN_MENU_IMAGE_PATH.read_bytes)
                asset_key = f'main-menu:{hashlib.sha256(image).hexdigest()}'
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(
                        image, filename=MAIN_MENU_IMAGE_PATH.name
                    )
                    await self.db.cache_asset_token(asset_key, token)
                self._main_menu_image_token = token
            return self._main_menu_image_token

    async def _check_subscription(self, user_id: int) -> None:
        if not getattr(self.settings, "subscription_required", True):
            await self._start_pending_generation(user_id)
            return
        initial = await self.db.get_user(user_id)
        if initial is None or not initial["pending_photo_url"]:
            await self.max.send_message(
                user_id,
                "Сначала выберите тему и отправьте фото 👇",
                main_menu_keyboard(),
            )
            return
        missing_config = self.settings.missing_channel_ids
        if missing_config:
            log.error("Channel IDs are not configured: %s", ", ".join(missing_config))
            await self.max.send_message(
                user_id,
                "⚙️ Проверка подписки временно не настроена. Администратор уже получил информацию об ошибке.",
            )
            return
        try:
            checks = await asyncio.gather(
                *(
                    self.max.is_channel_member(channel.chat_id, user_id)
                    for channel in self.settings.channels
                    if channel.chat_id is not None
                )
            )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception("Subscription check failed")
            await self.max.send_message(
                user_id,
                "Не удалось проверить подписку. Убедитесь, что бот назначен администратором каналов, и попробуйте ещё раз.",
            )
            return

        if not all(checks):
            missing = [
                channel.name
                for channel, subscribed in zip(self.settings.channels, checks, strict=True)
                if not subscribed
            ]
            await self.max.send_message(
                user_id,
                "❌ Подписка пока не найдена в каналах:\n• "
                + "\n• ".join(missing)
                + "\n\nПодпишитесь и нажмите «✅ Проверить подписку» ещё раз.",
                subscription_keyboard(),
            )
            return

        result = await self.db.confirm_subscription(user_id)

        if result.bonus_granted:
            self._retention_cache = None
            await self._schedule_metrica("subscription_confirmed", user_id)

        await self._start_pending_generation(user_id, subscription_confirmed=True)

    async def _start_pending_generation(self, user_id: int, *, subscription_confirmed: bool = False) -> None:
        async with self._pending_generation_lock:
            notify = await self._prepare_pending_generation(
                user_id, subscription_confirmed=subscription_confirmed
            )
        # MAX may be slow or unavailable. Never hold the shared reservation lock
        # while sending a message or rendering a menu.
        await notify()

    async def _prepare_pending_generation(
        self, user_id: int, *, subscription_confirmed: bool = False,
    ) -> Callable[[], Awaitable[Any]]:
        """Reserve/enqueue once under the caller's lock; defer all MAX calls."""
        subscription_required = getattr(self.settings, "subscription_required", True)
        retry_keyboard = subscription_keyboard() if subscription_required else keyboard([
            [{"type": "callback", "text": "🔄 Попробовать снова", "payload": "check_subscription"}]
        ])
        pending = await self.db.get_user(user_id)
        if pending is not None and pending["pending_photo_url"]:
            if (pending['selected_theme'] or 'custom') not in ACTIVE_THEMES:
                return partial(self._show_themes, user_id)
            if not self._accepting_generations or self._generation_queue.full():
                return partial(self.max.send_message,
                    user_id,
                    "Очередь сейчас заполнена. Фото сохранено — попробуйте снова немного позже.",
                    retry_keyboard,
                )
            theme = pending["selected_theme"] or "custom"
            group_photo_urls: tuple[str, ...] = ()
            reference_photo_urls: tuple[str, ...] = ()
            job_description = pending['custom_description']
            if theme == 'reference_photo':
                reference_options = self._reference_options(job_description)
                if reference_options is None:
                    await self.db.set_state(user_id, None)
                    return partial(self.max.send_message,
                        user_id,
                        'Не удалось восстановить референс. Выберите «По референсу» '
                        'и отправьте фотографии заново.',
                        main_menu_keyboard(),
                    )
                reference_url, job_description = reference_options
                reference_photo_urls = (
                    reference_url, str(pending['pending_photo_url'])
                )
            if theme == 'group_photo':
                group_photo_urls = tuple(await self.db.group_photo_urls(user_id))
                if len(group_photo_urls) < 2:
                    return partial(self.max.send_message,
                        user_id,
                        'Для совместного фото нужно загрузить минимум 2 фотографии.',
                        group_photo_progress_keyboard(),
                    )
            cost = self._group_photo_cost(len(group_photo_urls)) if theme == 'group_photo' else 1
            variation_index = (
                await self.db.count_theme_generations(user_id, theme)
                if theme in PER_GENERATION_THEMES
                else None
            )
            if theme == 'group_photo':
                generation_id = await self.db.reserve_generation(
                    user_id, theme, cost=cost
                )
            else:
                generation_id = await self.db.reserve_generation(user_id, theme)
            if generation_id is None:
                if theme == 'group_photo':
                    return partial(self._send_group_photo_paid_required,
                        user_id, cost, retry_payload='check_subscription'
                    )
                else:
                    return partial(self._send_no_balance, user_id)
            position = self._enqueue_generation(
                GenerationJob(
                    user_id=user_id,
                    generation_id=generation_id,
                    photo_url=str(pending["pending_photo_url"]),
                    theme=theme,
                    custom_description=job_description,
                    photo_urls=group_photo_urls or reference_photo_urls,
                    variation_index=variation_index,
                )
            )
            if position is None:
                await self._refund_failed_image(generation_id, 'Generation queue is full or unavailable')
                if theme == 'group_photo':
                    await self.db.set_pending_group_photo(user_id)
                else:
                    await self.db.set_pending_photo(
                        user_id, str(pending["pending_photo_url"])
                    )
                return partial(self.max.send_message,
                    user_id,
                    "Очередь сейчас недоступна. Фото сохранено, а генерация возвращена на баланс — попробуйте снова немного позже.",
                    retry_keyboard,
                )
            if theme == 'group_photo':
                await self.db.clear_group_photo_inputs(user_id)
            return partial(self._send_photo_queued_menu, user_id, position, theme=theme)
        return partial(self.max.send_message,
            user_id,
            "Фото уже передано на генерацию или отсутствует. Выберите тему и отправьте фото для новой открытки 👇",
            main_menu_keyboard(),
        )

    async def _finish_group_photos(self, user_id: int) -> None:
        user = await self.db.get_user(user_id)
        if (
            user is None
            or user['selected_theme'] != 'group_photo'
            or user['state'] != 'awaiting_group_photos'
        ):
            await self._show_themes(user_id)
            return
        urls = await self.db.group_photo_urls(user_id)
        if len(urls) < 2:
            await self._send_creation_message(
                user_id,
                f'**Нужно ещё фото.** Добавлено: **{len(urls)} из 4**, '
                'а для совместного фото нужно минимум 2.',
                group_photo_progress_keyboard(),
            )
            return
        cost = self._group_photo_cost(len(urls))
        if self._group_available_balance(user) < cost:
            await self._send_group_photo_paid_required(
                user_id, cost, user, retry_payload='group_photo:done'
            )
            return
        if not await self.db.set_pending_group_photo(user_id):
            return
        if not getattr(self.settings, 'subscription_required', True):
            await self._start_pending_generation(user_id)
            await self._clear_creation_message(user_id)
            return
        position = self._active_generations + self._generation_queue.qsize() + 1
        await self.max.send_message(
            user_id,
            f'**✅ {len(urls)} фотографии приняты и поставлены в очередь.**\n\n'
            f'Позиция: **{position}**. Готовое изображение придёт автоматически.'
            + QUEUE_MAIN_MENU_HINT,
            return_to_main_menu_keyboard(),
        )
        await self.max.send_message(
            user_id,
            SUBSCRIPTION_AFTER_PHOTO,
            subscription_keyboard(),
            disable_link_preview=True,
        )
        await self._clear_creation_message(user_id)

    async def _show_themes(self, user_id: int) -> None:
        if self.payments is not None:
            await self.db.cancel_purchase_session(user_id)
        user = await self.db.get_user(user_id)
        if user is None:
            return
        if int(user["balance"]) < 1 and (int(user["subscription_bonus_claimed"]) == 1 or not getattr(self.settings, "subscription_required", True)):
            await self._send_no_balance(user_id)
            return
        await self.db.set_state(user_id, "choosing_theme")
        await self._send_creation_message(user_id, CHOOSE_THEME, theme_keyboard(), routine_navigation=True)

    async def _creation_back(self, user_id: int) -> None:
        if (
            await self.db.has_processing_generation(user_id)
            or await self.db.has_processing_video_generation(user_id)
        ):
            await self.max.send_message(
                user_id,
                "✅ В данный момент у вас уже запущена активная генерация, "
                "скоро она будет готова, но вы можете создать новую открытку или фото",
                return_to_main_menu_keyboard(),
            )
            return
        user = await self.db.get_user(user_id)
        if user is not None and user["pending_photo_url"]:
            if getattr(self.settings, "subscription_required", True):
                await self.max.send_message(
                    user_id,
                    "✅ Фото уже принято. Завершите проверку подписки — после неё начнётся генерация.",
                    subscription_keyboard(),
                )
            else:
                await self.max.send_message(
                    user_id,
                    "✅ Фото уже принято и сохранено. Запрос не отменён — "
                    "нажмите «Попробовать снова» в последнем сообщении бота.",
                )
            return
        if user is not None and user['selected_theme'] == 'reference_photo':
            if user['state'] == 'awaiting_reference_person_photo':
                options = self._reference_options(user['custom_description'])
                if options is not None:
                    await self.db.set_state(
                        user_id, 'awaiting_reference_description',
                        'reference_photo', options[0],
                    )
                    await self._send_creation_message(
                        user_id, REFERENCE_DESCRIPTION, creation_back_keyboard()
                    )
                    return
            if user['state'] == 'awaiting_reference_description':
                await self.db.set_state(
                    user_id, 'awaiting_reference_example', 'reference_photo'
                )
                await self._send_creation_message(
                    user_id, REFERENCE_PHOTO_UPLOAD, creation_back_keyboard()
                )
                return
        if user is not None and user['selected_theme'] == 'animate_photo':
            if user['state'] == 'awaiting_video_description':
                try:
                    options = json.loads(str(user['custom_description'] or '{}'))
                    options.pop('photo_url', None)
                    options.pop('prompt', None)
                except (TypeError, json.JSONDecodeError):
                    options = {}
                await self.db.set_state(
                    user_id,
                    'awaiting_video_photo',
                    'animate_photo',
                    json.dumps(options, ensure_ascii=False, separators=(',', ':')),
                )
                await self._send_creation_message(
                    user_id,
                    "**📸 Отправьте одну фотографию, которую нужно оживить.**\n\n"
                    "Лучше всего подойдёт чёткий снимок с хорошо видимым лицом.",
                    creation_back_keyboard(),
                )
                return
            if user['state'] == 'awaiting_video_photo':
                await self._show_themes(user_id)
                return
            if user['state'] in {'awaiting_video_sound', 'awaiting_video_duration', 'awaiting_video_quality'}:
                await self._show_themes(user_id)
                return
        await self._show_themes(user_id)

    async def _begin_fixed_video(self, user_id: int) -> None:
        if not ANIMATE_PHOTO_ENABLED:
            await self._send_animate_photo_unavailable(user_id)
            return
        gift_available = await self.db.animation_gift_available(user_id)
        if not gift_available:
            user = await self.db.get_user(user_id)
            if user is None or self._group_available_balance(user) < VIDEO_GENERATION_COST:
                await self._send_animate_photo_paid_required(user_id, user)
                return
        await self.db.set_state(
            user_id, 'awaiting_video_photo', 'animate_photo',
            json.dumps({'duration': VIDEO_DURATION, 'resolution': VIDEO_RESOLUTION, 'audio': False, 'animation_gift': gift_available},
                       separators=(',', ':')),
        )
        await self._send_animate_photo_menu(user_id)

    async def _select_video_duration(self, user_id: int, raw_duration: str) -> None:
        # Old cards may still be clicked after the upgrade. They cannot retain
        # obsolete settings or create a job directly.
        user = await self.db.get_user(user_id)
        if user and user['selected_theme'] == 'animate_photo' and user['state'] in {
            'awaiting_video_duration', 'awaiting_video_quality', 'awaiting_video_sound'
        }:
            await self._begin_fixed_video(user_id)
        else:
            await self._show_themes(user_id)

    async def _select_video_quality(self, user_id: int, resolution: str) -> None:
        await self._select_video_duration(user_id, '')

    async def _select_video_audio(self, user_id: int, raw_audio: str) -> None:
        # Legacy sound buttons only reopen the current silent workflow.
        user = await self.db.get_user(user_id)
        if user and user['selected_theme'] == 'animate_photo' and user['state'] == 'awaiting_video_sound':
            await self._begin_fixed_video(user_id)
        else:
            await self._show_themes(user_id)

    async def _request_video_description(self, user_id: int, photo_url: str) -> None:
        if not ANIMATE_PHOTO_ENABLED:
            await self._send_animate_photo_unavailable(user_id)
            return
        user = await self.db.get_user(user_id)
        if (
            user is None
            or user['selected_theme'] != 'animate_photo'
            or user['state'] != 'awaiting_video_photo'
        ):
            await self._show_themes(user_id)
            return
        try:
            options = json.loads(str(user['custom_description'] or '{}'))
            duration = VIDEO_DURATION
            resolution = VIDEO_RESOLUTION
            options.update(duration=duration, resolution=resolution)
            audio = False
            options['audio'] = False
            video_cost(duration, resolution)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            await self._show_themes(user_id)
            return
        if await self.db.animation_gift_available(user_id):
            video_id = await self.db.reserve_animation_gift(user_id,photo_url)
            if video_id is None:
                await self.max.send_message(user_id,'Подарок уже готовится или был получен. Откройте «Оживить фото», чтобы продолжить.',return_to_main_menu_keyboard())
                return
            self._video_dispatch_wakeup.set()
            position = await self.db.video_queue_position(video_id) or 1
            await self._send_video_queued_menu(user_id,position)
            return
        payer = await self.db.get_user(user_id)
        if payer is None or self._group_available_balance(payer) < VIDEO_GENERATION_COST:
            await self._send_animate_photo_paid_required(user_id, payer)
            return
        options['photo_url'] = photo_url
        await self.db.set_state(
            user_id,
            'awaiting_video_description',
            'animate_photo',
            json.dumps(options, ensure_ascii=False, separators=(',', ':')),
        )
        await self._send_creation_message(
            user_id,
            VIDEO_DESCRIPTION_TEXT,
            None,
        )

    async def _start_video_generation(self, user_id: int, prompt: str) -> None:
        if not ANIMATE_PHOTO_ENABLED:
            await self._send_animate_photo_unavailable(user_id)
            return
        if self.video is None:
            await self.max.send_message(
                user_id,
                "Оживление фото временно недоступно. Попробуйте немного позже.",
                main_menu_keyboard(),
            )
            return
        if not prompt.strip():
            await self._send_creation_message(user_id, VIDEO_DESCRIPTION_TEXT, None)
            return
        user = await self.db.get_user(user_id)
        if (
            user is None
            or user['selected_theme'] != 'animate_photo'
            or user['state'] != 'awaiting_video_description'
        ):
            await self._show_themes(user_id)
            return
        try:
            options = json.loads(str(user['custom_description'] or '{}'))
            duration = VIDEO_DURATION
            resolution = VIDEO_RESOLUTION
            options.update(duration=duration, resolution=resolution)
            audio = False
            options['audio'] = False
            photo_url = str(options['photo_url'])
            if not photo_url.startswith(('http://', 'https://')):
                raise ValueError
            cost = video_cost(duration, resolution)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            await self._show_themes(user_id)
            return
        if await self.db.animation_gift_available(user_id):
            video_id = await self.db.reserve_animation_gift(user_id,photo_url)
            if video_id is not None:
                self._video_dispatch_wakeup.set()
                position = await self.db.video_queue_position(video_id) or 1
                await self._send_video_queued_menu(user_id,position)
            return
        video_id = await self.db.reserve_video_generation(
            user_id,
            photo_url,
            duration,
            audio,
            cost,
            prompt=prompt.strip()[:VIDEO_DESCRIPTION_MAX_LENGTH],
            resolution=resolution,
        )
        if video_id is None:
            refreshed = await self.db.get_user(user_id)
            if (refreshed is not None and refreshed['state'] == 'awaiting_video_description'
                    and int(refreshed['balance']) >= cost
                    and self._group_available_balance(refreshed) < cost):
                await self._send_animate_photo_paid_required(user_id, refreshed)
                return
            if refreshed is not None and refreshed['state'] == 'awaiting_video_description':
                await self.max.send_message(
                    user_id,
                    f"Для оживления нужно **{cost} {self._generation_balance_word(cost)}**.\n"
                    f"Ваш баланс: **{int(refreshed['balance'])}**.",
                    no_balance_keyboard(),
                )
            return
        self._video_dispatch_wakeup.set()
        position = await self.db.video_queue_position(video_id) or 1
        await self._send_video_queued_menu(user_id, position)

    async def _select_theme(self, user_id: int, theme: str) -> None:
        if theme == 'animate_photo' and not ANIMATE_PHOTO_ENABLED:
            await self._send_animate_photo_unavailable(user_id)
            return
        # Retired menu entry: old category buttons open the current custom flow.
        # Already-reserved jobs and existing sessions retain their original theme.
        if theme == 'photosession':
            theme = 'custom'
        if theme not in ACTIVE_THEMES:
            await self.max.send_message(user_id, 'Эта категория больше недоступна. Выберите одну из новых тем 👇')
            await self._show_themes(user_id)
            return
        user = await self.db.get_user(user_id)
        if user is None:
            return
        if theme == 'group_photo' and self._group_available_balance(user) < 1:
            await self._send_group_photo_paid_required(user_id, 1, user)
            return
        gift_entry = theme == 'animate_photo' and await self.db.animation_gift_available(user_id)
        if not gift_entry and int(user["balance"]) < 1 and (int(user["subscription_bonus_claimed"]) == 1 or not getattr(self.settings, "subscription_required", True)):
            await self._send_no_balance(user_id)
            return
        if theme == 'photosession':
            await self.db.set_state(user_id, 'awaiting_photosession_description', theme)
            await self._send_theme_example(
                user_id,
                theme,
                PHOTOSESSION_DESCRIPTION,
            )
        elif theme == 'group_photo':
            await self.db.set_state(user_id, 'awaiting_group_description', theme)
            await self._send_creation_message(
                user_id, GROUP_PHOTO_DESCRIPTION, creation_back_keyboard(),
                routine_navigation=True,
            )
        elif theme == 'cleanup':
            await self.db.set_state(user_id, 'awaiting_cleanup_description', theme)
            await self._send_theme_example(
                user_id,
                theme,
                CLEANUP_DESCRIPTION,
            )
        elif theme == 'reference_photo':
            await self.db.set_state(
                user_id, 'awaiting_reference_example', theme
            )
            await self._send_creation_message(
                user_id, REFERENCE_PHOTO_UPLOAD, creation_back_keyboard(),
                routine_navigation=True,
            )
        elif theme == 'animate_photo':
            if self.video is None:
                await self.max.send_message(
                    user_id,
                    "Оживление фото временно недоступно. Попробуйте немного позже.",
                    creation_back_keyboard(),
                )
                return
            await self._begin_fixed_video(user_id)
        elif theme == 'invitation':
            await self.db.set_state(user_id, 'choosing_invitation_mode', theme)
            await self._send_creation_message(
                user_id, INVITATION_CHOICE, invitation_choice_keyboard(),
                routine_navigation=True,
            )
        elif theme == "custom":
            await self.db.set_state(user_id, "awaiting_custom_description", theme)
            await self._send_theme_example(
                user_id,
                theme,
                CUSTOM_DESCRIPTION,
            )
        elif theme in {"morning", "birthday", "night", "anniversary", "new_year"}:
            await self.db.set_state(user_id, "awaiting_photo", theme)
            await self._send_creation_message(
                user_id, "📸 Отправьте фото:", creation_back_keyboard(),
                routine_navigation=True,
            )
        else:
            await self.db.set_state(user_id, "awaiting_photo", theme)
            photo_instruction = (
                SEND_COUPLE_PHOTO if theme == "age_couple_future" else SEND_PHOTO
            )
            await self._send_theme_example(
                user_id,
                theme,
                photo_instruction,
            )

    async def _select_invitation_mode(self, user_id: int, mode: str) -> None:
        user = await self.db.get_user(user_id)
        if user is None or int(user['balance']) < 1:
            await self._send_no_balance(user_id)
            return
        state = ('awaiting_invitation_details_photo' if mode == 'photo'
                 else 'awaiting_invitation_details_text')
        await self.db.set_state(user_id, state, 'invitation')
        await self._send_creation_message(
            user_id, INVITATION_DETAILS, creation_back_keyboard(), routine_navigation=True,
        )

    async def _start_invitation_without_photo(self, user_id: int, details: str) -> None:
        """Queue an invitation drawn from the text alone, through the usual admission."""
        await self.db.set_state(user_id, 'awaiting_photo', 'invitation', details)
        await self.db.set_pending_photo(user_id, TEXT_ONLY_SOURCE)
        if not getattr(self.settings, 'subscription_required', True):
            await self._start_pending_generation(user_id)
            await self._clear_creation_message(user_id)
            return
        position = self._active_generations + self._generation_queue.qsize() + 1
        await self.max.send_message(
            user_id,
            f'**✅ Описание принято и поставлено в очередь.**\n\n'
            f'Позиция: **{position}**. Готовое приглашение придёт автоматически.'
            + QUEUE_MAIN_MENU_HINT,
            return_to_main_menu_keyboard(),
        )
        await self.max.send_message(
            user_id, SUBSCRIPTION_AFTER_PHOTO, subscription_keyboard(),
            disable_link_preview=True,
        )
        await self._clear_creation_message(user_id)

    async def _begin_toast(self, user_id: int) -> None:
        if self.toasts is None:
            await self.max.send_message(user_id, TOAST_UNAVAILABLE, toast_keyboard())
            return
        await self.db.set_state(user_id, 'awaiting_toast_wishes')
        await self._send_creation_message(
            user_id, TOAST_INTRO, toast_keyboard(), routine_navigation=True,
        )

    async def _send_toast(self, user_id: int, wishes: str) -> None:
        """A free toast from the user's wishes; at most TOAST_DAILY_LIMIT a day."""
        if self.toasts is None:
            await self.max.send_message(user_id, TOAST_UNAVAILABLE, toast_keyboard())
            return
        day = moscow_date().isoformat()
        left = await self.db.reserve_toast(user_id, day, TOAST_DAILY_LIMIT)
        if left is None:
            await self.max.send_message(
                user_id, TOAST_LIMIT_REACHED.format(limit=TOAST_DAILY_LIMIT), toast_keyboard(),
            )
            return
        try:
            toast = await self.toasts.write(wishes)
        except ToastError as exc:
            log.warning('Toast for user %s failed: %s', user_id, exc)
            await self.db.release_toast(user_id, day)
            await self.max.send_message(user_id, TOAST_FAILED, toast_keyboard())
            return
        response = await self.max.send_message(
            user_id,
            f'**🥂 Ваш тост:**\n\n{toast}\n\n'
            f'Отправьте новые пожелания — напишу ещё один. Осталось сегодня: **{left}**.',
            toast_keyboard(),
        )
        # A written toast is a result: menu navigation must open a new message
        # instead of replacing or deleting it.
        try:
            if message_id := self._sent_message_id(response):
                await self.db.protect_message(message_id, user_id, kind='toast')
        except Exception:
            log.exception('Could not protect toast message for user %s', user_id)

    async def _send_theme_example(self, user_id: int, theme: str, caption: str) -> None:
        if skip_navigation_reply():
            return
        try:
            token = await self.examples.token(theme)
            response = await self.max.send_image_token(
                user_id, token, caption, creation_back_keyboard()
            )
            await self._remember_creation_message(user_id, response)
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            # Preview delivery must not block the photo/description workflow.
            # Do not generate a replacement on demand or charge the user.
            log.exception('Could not deliver fixed example for theme %s', theme)
            await self._send_creation_message(
                user_id, caption, creation_back_keyboard()
            )

    async def _show_theme_category(self, user_id: int, category: str) -> None:
        await self._show_themes(user_id)

    @staticmethod
    def _can_manage_scheduled_channel_posts(user_id: int) -> bool:
        return user_id in (CHANNEL_POST_OWNER_ID, CHANNEL_POST_STAFF_ID)

    def _main_menu_buttons(self, user_id: int) -> list[dict]:
        return main_menu_keyboard(
            can_create_post=self._can_create_channel_post(user_id),
            can_manage_scheduled_posts=self._can_manage_scheduled_channel_posts(user_id),
        )

    def _can_create_channel_post(self, user_id: int) -> bool:
        return user_id == CHANNEL_POST_STAFF_ID or user_id in getattr(
            self.settings, 'admin_ids', ()
        )

    @staticmethod
    def _channel_post_prompt_max_length(user_id: int) -> int:
        return (
            CHANNEL_POST_STAFF_PROMPT_MAX_LENGTH
            if user_id == CHANNEL_POST_STAFF_ID
            else CHANNEL_POST_PROMPT_MAX_LENGTH
        )

    @staticmethod
    def _channel_post_code(payload: Any) -> str | None:
        if not isinstance(payload, str):
            return None
        match = CHANNEL_POST_RE.fullmatch(payload.strip())
        return match.group(1).lower() if match else None

    async def _begin_channel_post(self, user_id: int) -> None:
        if not self._can_create_channel_post(user_id):
            await self.max.send_message(user_id, 'Эта функция недоступна.')
            return
        await self.db.set_state(user_id, 'awaiting_channel_post_description')
        await self.max.send_message(
            user_id,
            '**📝 Создать пост для канала**\n\n'
            'Опишите изображение, обстановку, одежду и стиль. '
            'После описания можно будет отправить фото человека для примера '
            'или сгенерировать изображение без фото. Генерация черновика бесплатна.',
            return_to_main_menu_keyboard(),
        )

    async def _queue_channel_post_draft(
        self, user_id: int, photo_url: str, description: str
    ) -> None:
        if not self._can_create_channel_post(user_id) or not description.strip():
            return
        position = self._enqueue_generation(GenerationJob(
            user_id=user_id, generation_id='', photo_url=photo_url,
            theme='_channel_post_draft', custom_description=description,
        ))
        if position is None:
            await self.max.send_message(
                user_id, 'Очередь сейчас заполнена. Повторите отправку немного позже.',
                channel_post_photo_keyboard(),
            )
            return
        await self.db.set_state(user_id, None)
        await self.max.send_message(
            user_id,
            f'**✅ Черновик поставлен в очередь.** Позиция: **{position}**. '
            'Готовую картинку пришлю на подтверждение. С баланса ничего не списано.',
            return_to_main_menu_keyboard(),
        )

    async def _process_channel_post_draft(self, job: GenerationJob) -> None:
        description = str(job.custom_description or '').strip()
        try:
            if job.photo_url:
                photo, content_type = await self.max.download_image(job.photo_url)
                result = await self.images.create_postcard(
                    photo, content_type, build_prompt(
                        'custom', description,
                        custom_description_max_length=self._channel_post_prompt_max_length(job.user_id),
                    ),
                    quality='high',
                )
            else:
                result = await self.images.generate_image(
                    'Create one polished finished image following this creative '
                    f'description exactly: {description}. Do not add unrequested '
                    'text, logos, watermarks, or extra people.',
                    quality='high', size=self.images.size,
                )
            if self.content_safety is None:
                raise ContentSafetyError('Output image checker unavailable')
            decision = await self.content_safety.check_generated_image(result, 'image/png')
            if decision.blocked:
                await self.max.send_message(
                    job.user_id, '⛔ Готовое изображение не прошло проверку. Попробуйте другое описание.',
                    return_to_main_menu_keyboard(),
                )
                return
            code = secrets.token_hex(8)
            CHANNEL_POST_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
            image_file = f'{code}.png'
            await asyncio.to_thread((CHANNEL_POST_IMAGE_DIR / image_file).write_bytes, result)
            await self.db.create_channel_post_draft(
                code, job.user_id, description, image_file
            )
            await self.max.send_image(
                job.user_id, result,
                '**Черновик поста готов.** Если картинка нравится, нажмите '
                '«Опубликовать пост». До нажатия в канал ничего не отправляется.',
                channel_post_preview_keyboard(code),
            )
        except asyncio.CancelledError:
            raise
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('Could not create channel post draft for user %s', job.user_id)
            await self.max.send_message(
                job.user_id,
                'Не удалось создать черновик. Генерации с баланса не списаны. '
                'Попробуйте снова позже.',
                return_to_main_menu_keyboard(),
            )
        finally:
            ctx=IMAGE_REQUEST.get()
            fallback=getattr(self.images,'fallback',None)
            if ctx is not None and ctx.kind=='draft' and fallback is not None:
                await fallback.clear_media('draft',ctx.job_id)

    async def _retry_channel_post(self, user_id: int, code: str) -> None:
        if not self._can_create_channel_post(user_id) or not CHANNEL_POST_CODE_RE.fullmatch(code):
            return
        row = await self.db.get_channel_post(code)
        if row is None or row['status'] != 'draft' or (
            int(row['creator_id']) != user_id and user_id not in self.settings.admin_ids
        ):
            await self.max.send_message(user_id, 'Этот черновик уже недоступен.')
            return
        await self.db.set_state(
            user_id, 'awaiting_channel_post_photo', None, str(row['description'])
        )
        await self.max.send_message(
            user_id,
            'Для нового варианта пришлите одно фото или выберите генерацию без фото. '
            'Описание сохранено.',
            channel_post_photo_keyboard(),
        )

    async def _channel_post_for_publishing(self, user_id: int, code: str):
        if not self._can_create_channel_post(user_id) or not CHANNEL_POST_CODE_RE.fullmatch(code):
            return None
        row = await self.db.get_channel_post(code)
        if row is None or (
            int(row['creator_id']) != user_id and user_id not in self.settings.admin_ids
        ):
            await self.max.send_message(user_id, 'Этот черновик недоступен.')
            return None
        if row['status'] != 'draft':
            await self.max.send_message(user_id, 'Публикация уже выполнена или проверяется.')
            return None
        if row['scheduled_at'] is not None:
            stamp = datetime.fromtimestamp(row['scheduled_at'], CHANNEL_POST_TIMEZONE)
            await self.max.send_message(user_id, f'Пост уже запланирован на {stamp:%d.%m.%Y в %H:%M} МСК.')
            return None
        return row

    async def _show_channel_post_publish_choices(self, user_id: int, code: str) -> None:
        if await self._channel_post_for_publishing(user_id, code) is None:
            return
        await self.max.send_message(user_id, 'Когда опубликовать пост?', keyboard([
            [{'type': 'callback', 'text': '✅ Опубликовать сейчас', 'payload': f'post:now:{code}'}],
            [{'type': 'callback', 'text': '🗓 Запланировать', 'payload': f'post:schedule:{code}'}],
        ]))

    @staticmethod
    def _scheduled_posts_button(offset: int = 0) -> dict:
        return {'type': 'callback', 'text': '🗓 Запланированные посты', 'payload': f'post:planned:{offset}'}

    async def _list_scheduled_channel_posts(self, user_id: int, offset_text: str) -> None:
        if not self._can_manage_scheduled_channel_posts(user_id) or not re.fullmatch(r'[0-9]{1,6}', offset_text):
            return
        offset = int(offset_text)
        page_size = 8
        creator_id = None if user_id == CHANNEL_POST_OWNER_ID else user_id
        posts = await self.db.scheduled_channel_posts(creator_id, limit=page_size+1, offset=offset)
        buttons = []
        for post in posts[:page_size]:
            stamp = datetime.fromtimestamp(post['scheduled_at'], CHANNEL_POST_TIMEZONE)
            label = ' '.join(post['description'].split())[:44]
            buttons.append([{'type': 'callback', 'text': f'{stamp:%d.%m.%Y %H:%M} · {label}',
                             'payload': f"post:manage:{post['code']}"}])
        if offset:
            buttons.append([{'type': 'callback', 'text': '← Предыдущие',
                             'payload': f'post:planned:{max(0, offset-page_size)}'}])
        if len(posts)>page_size:
            buttons.append([{'type': 'callback', 'text': 'Следующие →',
                             'payload': f'post:planned:{offset+page_size}'}])
        buttons.append([{'type': 'callback', 'text': '🏠 Главное меню', 'payload': 'main_menu'}])
        title = '🗓 Запланированные посты · время МСК' if posts else 'В этом списке пока нет запланированных постов.'
        await self.max.send_message(user_id, title, keyboard(buttons))

    async def _scheduled_channel_post(self, user_id: int, code: str):
        if not self._can_manage_scheduled_channel_posts(user_id) or not CHANNEL_POST_CODE_RE.fullmatch(code):
            return None
        row = await self.db.get_channel_post(code)
        if (row is None or row['status'] != 'draft' or row['scheduled_at'] is None
                or (int(row['creator_id']) != user_id and user_id != CHANNEL_POST_OWNER_ID)):
            await self.max.send_message(
                user_id, 'Эта публикация уже снята с расписания или отправляется.',
                keyboard([[self._scheduled_posts_button()]]),
            )
            return None
        return row

    async def _show_scheduled_channel_post(self, user_id: int, code: str) -> None:
        row = await self._scheduled_channel_post(user_id, code)
        if row is None:
            return
        stamp = datetime.fromtimestamp(row['scheduled_at'], CHANNEL_POST_TIMEZONE)
        identity = f"{code}:{row['scheduled_at']}"
        await self.max.send_message(user_id, f'🗓 Публикация запланирована на **{stamp:%d.%m.%Y в %H:%M} МСК**.', keyboard([
            [{'type': 'callback', 'text': '✏️ Изменить время', 'payload': f'post:move:{identity}'}],
            [{'type': 'callback', 'text': '✖️ Отменить публикацию', 'payload': f'post:cancel:{identity}'}],
            [self._scheduled_posts_button()],
        ]))

    async def _manage_channel_post_schedule(self, user_id: int, identity: str, *, cancel: bool) -> None:
        code, _, epoch = identity.partition(':')
        if not re.fullmatch(r'[0-9]{1,14}', epoch):
            return
        row = await self._scheduled_channel_post(user_id, code)
        if row is None:
            return
        previous_at = int(epoch)
        if row['scheduled_at'] != previous_at:
            await self.max.send_message(user_id, 'Время этого поста уже изменилось. Откройте его из списка заново.',
                                        keyboard([[self._scheduled_posts_button()]]))
            return
        if not cancel:
            await self._request_channel_post_schedule(user_id, identity)
            return
        if not await self.db.change_channel_post_schedule(code, previous_at, None):
            await self.max.send_message(user_id, 'Расписание уже изменилось или пост отправляется.',
                                        keyboard([[self._scheduled_posts_button()]]))
            return
        await self.max.send_message(user_id, '✅ Публикация отменена. Черновик сохранён.',
                                    channel_post_preview_keyboard(code))

    async def _ask_channel_post_schedule(self, user_id: int, code: str) -> None:
        if await self._channel_post_for_publishing(user_id, code) is not None:
            await self._request_channel_post_schedule(user_id, code)

    async def _request_channel_post_schedule(self, user_id: int, identity: str) -> None:
        await self.db.set_state(user_id, CHANNEL_POST_SCHEDULE_STATE, None, identity)
        example = datetime.now(CHANNEL_POST_TIMEZONE) + timedelta(days=1)
        await self.max.send_message(
            user_id,
            '🗓 Отправьте дату и время публикации по Москве в формате ДД.ММ.ГГГГ ЧЧ:ММ.\n'
            f'Например, **{example:%d.%m.%Y} 10:30**.',
            return_to_main_menu_keyboard(),
        )

    async def _save_channel_post_schedule(self, user_id: int, identity: str, text: str) -> None:
        code, _, epoch = (identity or '').partition(':')
        if epoch and not re.fullmatch(r'[0-9]{1,14}', epoch):
            await self.db.set_state(user_id, None)
            return
        previous_at = int(epoch) if epoch else None
        lookup = self._channel_post_for_publishing if previous_at is None else self._scheduled_channel_post
        if await lookup(user_id, code) is None:
            await self.db.set_state(user_id, None)
            return
        try:
            if not re.fullmatch(r'\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}', text.strip()):
                raise ValueError
            stamp = datetime.strptime(text.strip(), '%d.%m.%Y %H:%M').replace(
                tzinfo=CHANNEL_POST_TIMEZONE,
            )
        except ValueError:
            await self.max.send_message(user_id, 'Укажите дату и время в формате ДД.ММ.ГГГГ ЧЧ:ММ.')
            return
        scheduled_at = int(stamp.timestamp())
        if scheduled_at <= time.time():
            await self.max.send_message(user_id, 'Укажите будущую дату и время по Москве.')
            return
        if previous_at is None:
            saved = await self.db.schedule_channel_post(code, scheduled_at)
        else:
            saved = await self.db.change_channel_post_schedule(code, previous_at, scheduled_at)
        await self.db.set_state(user_id, None)
        message = (f'✅ Пост запланирован на **{stamp:%d.%m.%Y в %H:%M} МСК**.' if saved
                   else 'Расписание уже изменилось или пост отправляется.')
        buttons = (keyboard([[self._scheduled_posts_button()]])
                   if self._can_manage_scheduled_channel_posts(user_id) else None)
        await self.max.send_message(user_id, message, buttons)

    async def _channel_post_schedule_loop(self) -> None:
        while True:
            try:
                for row in await self.db.due_channel_posts(int(time.time())):
                    try:
                        await self._publish_channel_post(
                            int(row['creator_id']), row['code'], scheduled_at=row['scheduled_at'],
                        )
                    except Exception:
                        log.exception('Could not handle scheduled channel post %s', row['code'])
            except Exception:
                log.exception('Could not read scheduled channel posts')
            await asyncio.sleep(5)

    async def _publish_channel_post(
        self, user_id: int, code: str, *, scheduled_at: int | None = None
    ) -> None:
        if scheduled_at is None and await self._channel_post_for_publishing(user_id, code) is None:
            return
        image_path = CHANNEL_POST_IMAGE_DIR / f'{code}.png'
        try:
            token = await self.max.upload_image(await asyncio.to_thread(image_path.read_bytes))
            me = await self.max.me()
            username = str(me.get('username') or 'se14274224_1_bot')
        except Exception:
            log.exception('Could not prepare channel post %s for publishing', code)
            if scheduled_at is not None:
                await self.db.defer_channel_post(code, scheduled_at)
            else:
                await self.max.send_message(user_id, 'Не удалось подготовить пост. Попробуйте позже.')
            return
        if not await self.db.claim_channel_post_publish(code, scheduled_at=scheduled_at):
            if scheduled_at is None:
                await self.max.send_message(user_id, 'Пост уже публикуется, опубликован или запланирован.')
            return
        link = f'https://max.ru/{username}?start=post_{code}'
        button = keyboard([[{
            'type': 'link', 'text': 'Создать', 'url': link,
        }]])
        caption = (
            '**Повторите этот образ со своим фото!**\n\n'
            'Нажмите кнопку ниже👇'
        )
        try:
            response = await self.max.send_channel_image_token(
                CHANNEL_POST_CHAT_ID, token, caption, button
            )
            message = response.get('message') or response
            body = message.get('body') or {}
            message_id = body.get('mid')
            if not isinstance(message_id, str) or not message_id:
                raise RuntimeError('Channel post API returned no message ID')
            channel_url = message.get('url')
            await self.db.finish_channel_post_publish(
                code, message_id,
                channel_url=channel_url if isinstance(channel_url, str) else None,
            )
        except asyncio.CancelledError:
            await self.db.finish_channel_post_publish(code, None, uncertain=True)
            raise
        except Exception:
            log.exception('Channel post %s publication outcome uncertain', code)
            await self.db.finish_channel_post_publish(code, None, uncertain=True)
            await self.max.send_message(
                user_id,
                'Не удалось подтвердить публикацию. Проверьте канал вручную; '
                'повторная отправка заблокирована, чтобы не создать дубль.',
            )
            return
        await self.max.send_message(user_id, '✅ Пост опубликован в канале.',)

    async def _start_channel_post_recreation(
        self, user_id: int, code: str, *, source: str,
        event_key: str | None = None,
    ) -> None:
        row = await self.db.get_channel_post(code)
        if row is None or row['status'] != 'published':
            await self.max.send_message(
                user_id, 'Этот пост пока недоступен. Выберите другое действие.',
                self._main_menu_buttons(user_id),
            )
            return
        now = time.monotonic()
        previous = self._recent_start_sends.get(user_id)
        if (previous and previous[1] in {'bot_started_post', 'message_created_post'}
                and previous[1] != f'{source}_post' and now - previous[0] < 3.0
                and self._recent_channel_post_codes.get(user_id) == code):
            self._recent_start_sends[user_id] = (now, 'paired_post')
            return
        if event_key is not None:
            await self.db.record_channel_post_visit(event_key, user_id, code)
        self._recent_start_sends[user_id] = (now, f'{source}_post')
        self._recent_channel_post_codes[user_id] = code
        if len(self._recent_channel_post_codes) > 5000:
            self._recent_start_sends = {
                uid: item for uid, item in self._recent_start_sends.items()
                if now - item[0] < 30.0
            }
            active = set(self._recent_start_sends)
            self._recent_channel_post_codes = {
                uid: value for uid, value in self._recent_channel_post_codes.items()
                if uid in active
            }
        await self.db.set_state(user_id, 'awaiting_channel_recreation_photo', None, code)
        await self.max.send_message(
            user_id,
            '📸 **Создадим такой же образ с вашим лицом**\n\n'
            'Пришлите одну чёткую фотографию человека.\n\n'
            'Стоимость — 1 генерация.',
            return_to_main_menu_keyboard(),
        )

    async def _queue_channel_post_recreation(
        self, user_id: int, photo_url: str, code: str
    ) -> None:
        if not CHANNEL_POST_CODE_RE.fullmatch(code):
            await self.max.send_message(user_id, 'Пост не найден. Откройте ссылку ещё раз.')
            return
        row = await self.db.get_channel_post(code)
        if row is None or row['status'] != 'published':
            await self.max.send_message(user_id, 'Этот пост больше недоступен.')
            return
        if not self._accepting_generations or self._generation_queue.full():
            await self.max.send_message(
                user_id, 'Очередь заполнена. Фото пока не принято — повторите отправку позже.',
                return_to_main_menu_keyboard(),
            )
            return
        generation_id = await self.db.reserve_generation(user_id, 'custom')
        if generation_id is None:
            await self._send_no_balance(user_id)
            return
        try:
            await self.db.record_channel_post_generation(generation_id, code)
        except asyncio.CancelledError:
            from .generation_recovery import wait_uninterrupted
            await wait_uninterrupted(self._refund_failed_image(
                generation_id, 'Channel post admission canceled',
            ))
            raise
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('Could not record channel post generation %s', generation_id)
            await self._refund_failed_image(generation_id, 'Channel post tracking unavailable')
            await self.max.send_message(
                user_id, 'Не удалось принять фото. Генерация возвращена; попробуйте позже.',
                return_to_main_menu_keyboard(),
            )
            return
        position = self._enqueue_generation(GenerationJob(
            user_id=user_id, generation_id=generation_id, photo_url=photo_url,
            theme='custom', custom_description=str(row['description']),
            post_template_code=code,
        ))
        if position is None:
            await self._refund_failed_image(generation_id, 'Channel post generation queue unavailable')
            await self.db.set_state(user_id, 'awaiting_channel_recreation_photo', None, code)
            await self.max.send_message(
                user_id, 'Очередь недоступна. Генерация возвращена; повторите фото позже.',
                return_to_main_menu_keyboard(),
            )
            return
        await self._send_photo_queued_menu(user_id, position, theme='channel_template')

    async def _process_photo(
        self,
        user_id: int,
        generation_id: str,
        photo_url: str,
        theme: str,
        custom_description: str | None,
        photo_urls: tuple[str, ...] = (),
        variation_index: int | None = None,
        post_template_code: str | None = None,
    ) -> None:
        self._ready_result_owners.add(('image', generation_id))
        ready = False
        try:
            text_only = theme == 'invitation' and photo_url == TEXT_ONLY_SOURCE and not photo_urls
            source_urls = () if text_only else (photo_urls or (photo_url,))
            downloaded = await asyncio.gather(
                *(self.max.download_image(url) for url in source_urls)
            )
            photo, content_type = downloaded[0] if downloaded else (b'', 'image/jpeg')
            if post_template_code is not None:
                if not CHANNEL_POST_CODE_RE.fullmatch(post_template_code):
                    raise ValueError('Invalid channel post template code')
                post = await self.db.get_channel_post(post_template_code)
                if post is None or post['status'] != 'published':
                    raise ValueError('Channel post template is unavailable')
                prompt = build_channel_post_recreation_prompt(str(post['description']))
            elif theme == 'reference_photo':
                if len(downloaded) != 2:
                    raise ValueError('A reference and an identity photo are required')
                scene = await describe_reference_scene(self.content_safety, *downloaded[0])
                reference_ratio = await asyncio.to_thread(reference_aspect_ratio, downloaded[0][0])
                prompt = build_reference_photo_prompt(custom_description or '', scene)
            elif theme == 'invitation':
                prompt = build_invitation_prompt(custom_description, with_photo=not text_only)
            else:
                prompt = build_prompt(
                    theme, custom_description,
                    variation_index=(variation_index or 0) if theme in PER_GENERATION_THEMES else variation_index,
                )
            if post_template_code is not None:
                inputs = [(photo, content_type)]
            elif theme == 'reference_photo':
                inputs = [downloaded[1]]  # Sole identity photo; scene pixels never reach Muse.
            else:
                inputs = list(downloaded)
            single_group = theme == 'group_photo' and post_template_code is None
            result_category = 'channel_template' if post_template_code is not None else theme
            if post_template_code is not None:
                result = await self.images.create_channel_template(inputs, prompt)
            elif single_group:
                result = await self.images.create_group_photo(inputs, prompt)
            elif theme == 'reference_photo':
                result = await self.images.create_reference_photo(inputs, prompt, aspect_ratio=reference_ratio)
            elif text_only:
                result = await self.images.create_text_image(prompt, category=result_category)
            else:
                result = await self.images.create_interactive_image(
                    inputs, prompt, category=result_category,
                )
            # Persist the native single before review or optional DB reads.
            ready_caption = ("**👥 Ваше совместное фото готово!**" if single_group else
                             "**🖼 Ваше фото по референсу готово!**" if theme == 'reference_photo' else
                             "**💌 Ваше приглашение готово!**" if theme == 'invitation' else
                             "🎉 **Ваша авторская открытка готова!**")
            await receipt_io(persist_ready_result, self.db.path, 'image', generation_id,
                             user_id=user_id, caption=ready_caption, image_bytes=result)
            ready = True
            if not await self._review_generated_image(user_id, generation_id, result):
                return
            balance_note, result_keyboard = await self._result_balance_context(
                user_id
            )
            caption = await self._result_caption(theme, balance_note)
            await self._deliver_single_image_result(
                user_id, generation_id, result, caption, result_keyboard,
                category=result_category,
            )
        except ImageFallbackUncertain as exc:
            await self._record_uncertain_result_delivery('image', generation_id, reason=str(exc))
        except MaxDeliveryUncertainError:
            log.warning("MAX rejection notice was not confirmed for generation %s", generation_id)
        except Exception as exc:
            if ready:
                log.exception("Ready image %s retained for delivery/accounting recovery", generation_id)
                return
            log.exception("Generation %s failed", generation_id)
            refunded = await self._refund_failed_image(generation_id, str(exc) or type(exc).__name__)
            try:
                await self.max.send_message(
                    user_id,
                    (
                        "Не удалось создать или отправить открытку. "
                        "Возврат списанных генераций сохранён и будет выполнен автоматически "
                        "после восстановления соединения."
                        if not refunded else
                        "Фото или описание не прошло проверку сервиса генерации. "
                        "Списанные генерации возвращены на ваш баланс. "
                        "Выберите другое фото или измените описание, затем создайте заново."
                        if re.search(r'\breAPI task failed code=80006\b', str(exc)) else
                        "Не удалось создать или отправить совместное фото. "
                        "Все списанные генерации возвращены на ваш баланс — "
                        "попробуйте снова."
                        if theme == 'group_photo' else
                        "Не удалось создать фото по референсу. "
                        "Генерация возвращена на ваш баланс — попробуйте снова."
                        if theme == 'reference_photo' else
                        "Не удалось создать или отправить открытку. "
                        "Генерация возвращена на ваш баланс — "
                        "нажмите «🎨 Создать» и попробуйте снова."
                    ),
                    main_menu_keyboard(),
                )
            except Exception:
                log.exception("Failed to report generation failure to user %s", user_id)

        finally:
            self._ready_result_owners.discard(('image', generation_id))

    async def _deliver_single_image_result(self, user_id, generation_id, image, caption, buttons, *, category="unknown"):
        """Use the native single-result journal; never replay an ambiguous POST."""
        started = delivered = False
        try:
            tokens = await self._upload_result_images(image)
            await begin_result_delivery(self.db.path, 'image', generation_id)
            started = True
            response = await self._send_result_images(user_id, tokens, caption, buttons)
            message_id = self._sent_message_id(response)
            if message_id is None:
                raise MaxDeliveryUncertainError(200)
            delivered = True
            self._delivered_generation_ids.add(generation_id)
            await self._finalize_delivered_result(
                'image', generation_id, message_id=message_id,
                free_reminder_due_at=(int(time.time()) + FREE_RESULT_REMINDER_DELAY_SECONDS
                                      if FREE_RESULT_REMINDERS_ENABLED else None),
            )
            log.info('Single image delivered generation=%s outputs=1 category=%s', generation_id, category)
        except asyncio.CancelledError:
            raise
        except MaxDeliveryUncertainError:
            await self._record_uncertain_result_delivery('image', generation_id)
        except MaxAPIError:
            if started and not delivered:
                await receipt_io(clear_result_delivery_intent, self.db.path, 'image', generation_id)
                await self._refund_failed_image(generation_id, 'MAX rejected single image')
            else:
                raise  # Upload failed before any send; retain the ready result.
        except Exception:
            if started and not delivered:
                await self._record_uncertain_result_delivery('image', generation_id)
            raise  # Ready/delivered journals retain the result for native recovery.

    async def _deliver_separate_image_results(self, user_id, generation_id, images, caption, buttons):
        """Deliver a durable confirmed prefix, then only the remaining image."""
        progress = await receipt_io(prepare_separate_image_delivery, self.db.path, generation_id, caption)
        confirmed = progress['message_ids']
        caption = progress['delivery_caption']
        # Upload both before sending either; on recovery upload only unsent images.
        tokens = await self._upload_result_images(images[len(confirmed):]) if len(confirmed) < 2 else ()
        for token in tokens:
            await begin_image_message(self.db.path, generation_id)
            try:
                # One photo per POST; navigation is attached only to the final photo.
                variant_caption = caption.replace(
                    "🎉 **Ваша авторская открытка готова!**",
                    f"🎉 Ваша авторская открытка ({len(confirmed) + 1}) готова!",
                    1,
                )
                if variant_caption != caption:
                    variant_caption = re.sub(r"(?m)^💳 Осталось: \*\*(.+)\*\*\.$",
                                             r"💳 Осталось: \1.", variant_caption)
                response = await self.max.send_image_token(
                    user_id, token, variant_caption, buttons if len(confirmed) == 1 else None,
                )
                message_id = self._sent_message_id(response)
                if message_id is None:
                    raise MaxDeliveryUncertainError(200)
                await receipt_io(confirm_image_message, self.db.path, generation_id, message_id)
            except asyncio.CancelledError:
                # The intent survives cancellation/startup; never infer rejection.
                raise
            except MaxDeliveryUncertainError:
                await self._record_uncertain_result_delivery('image', generation_id)
                return
            except MaxAPIError as exc:
                if not confirmed:
                    # No result was delivered, so the native whole-action refund applies.
                    await receipt_io(clear_result_delivery_intent, self.db.path, 'image', generation_id)
                    await self._refund_failed_image(generation_id, 'MAX rejected first image')
                elif exc.status in {400, 401, 403, 404} and exc.code != 'attachment.not.ready':
                    # A blocked/invalid destination cannot receive the rest automatically.
                    # Keep the confirmed first message and both outputs for investigation.
                    await self._record_uncertain_result_delivery(
                        'image', generation_id,
                        reason=f"First image confirmed; second image rejected by MAX status={exc.status} code={exc.code}",
                    )
                else:
                    # A definite rejection of the second POST can be retried safely;
                    # the confirmed prefix is kept and is never sent again.
                    await receipt_io(reset_rejected_image_message, self.db.path, generation_id)
                    log.warning('Second image delivery deferred generation=%s status=%s', generation_id, exc.status)
                return
            except Exception:
                # Includes failure to fsync a confirmed response: do not repeat its POST.
                await self._record_uncertain_result_delivery('image', generation_id)
                return
            confirmed.append(message_id)
            try:
                await self.db.protect_message(message_id, user_id, kind='generated_image')
            except Exception:
                log.exception('Image protection deferred generation=%s', generation_id)
        self._delivered_generation_ids.add(generation_id)
        log.info('Image pair delivered separately generation=%s outputs=2 messages=%s', generation_id, ','.join(confirmed))
        await self._finalize_delivered_result(
            'image', generation_id, message_id=confirmed[-1],
            free_reminder_due_at=(int(time.time()) + FREE_RESULT_REMINDER_DELAY_SECONDS
                                  if FREE_RESULT_REMINDERS_ENABLED else None),
        )

    async def _upload_result_images(self, images):
        # Uploads happen before the message-delivery intent: retrying an upload
        # cannot duplicate a customer message. Legacy single-image recovery stays supported.
        if isinstance(images, bytes):
            images = (images,)
        if not isinstance(images, tuple) or not 1 <= len(images) <= 2:
            raise ValueError("Invalid result image count")
        return tuple([await self.max.upload_image(image) for image in images])

    async def _send_result_images(self, user_id, tokens, caption, buttons):
        if not isinstance(tokens, tuple) or not 1 <= len(tokens) <= 2:
            raise ValueError("Invalid uploaded result count")
        attachments = [{"type": "image", "payload": {"token": token}} for token in tokens[1:]]
        attachments.extend(buttons or [])
        # Native attachment-readiness retry and uncertain-delivery guards apply
        # to this ONE POST containing both photos and one shared keyboard.
        return await self.max.send_image_token(user_id, tokens[0], caption, attachments)

    async def _result_caption(
        self,
        theme: str,
        balance_note: str = "",
    ) -> str:
        if theme in USSR_ROLE_DESCRIPTIONS:
            role, joke = USSR_ROLE_DESCRIPTIONS[theme]
            heading = f"**🚀 Ваша роль в СССР — {role}!**\n{joke}"
        elif theme.startswith("age_"):
            heading = "**✨ Ваш новый образ готов!**"
        elif theme.startswith("past_"):
            heading = "**📻 Ваше фото из прошлого готово!**"
        elif theme == 'photosession':
            heading = '**😎 Ваша фотосессия готова!**'
        elif theme == 'group_photo':
            heading = '**👥 Ваше совместное фото готово!**'
        elif theme == 'reference_photo':
            heading = '**🖼 Ваше фото по референсу готово!**'
        elif theme == 'cleanup':
            heading = '**🪄 Ваша фотография скорректирована!**'
        elif theme == 'invitation':
            heading = '**💌 Ваше приглашение готово!**'
        else:
            heading = "🎉 **Ваша авторская открытка готова!**"

        me = await self.max.me()
        username = me.get("username")
        if username:
            credit = (
                f"✨ Сделано в [Открытки по фото](https://max.ru/{username}) — "
                "попробуй со своим фото"
            )
        else:
            credit = "✨ Сделано в Открытки по фото — попробуй со своим фото"
        balance_block = f"\n\n{balance_note}" if balance_note else ""
        return f"{heading}{balance_block}\n\n{credit}"

    @staticmethod
    def _generation_balance_word(balance: int) -> str:
        value = abs(balance) % 100
        if 11 <= value <= 14:
            return "генераций"
        value %= 10
        if value == 1:
            return "генерация"
        if 2 <= value <= 4:
            return "генерации"
        return "генераций"

    async def _result_balance_context(
        self, user_id: int, *, image_result: bool = True
    ) -> tuple[str, list[dict[str, Any]]]:
        try:
            user = await self.db.get_user(user_id)
            balance = int(user["balance"]) if user is not None else 0
            note = (
                f"💳 Осталось: **{balance} "
                f"{self._generation_balance_word(balance)}**."
            )
            result_keyboard = image_result_keyboard() if image_result else video_result_keyboard()
            if image_result and balance <= 0:
                note = (
                    f"💳 Осталось: {balance} генераций.\n"
                    "Баланс закончился — пополните его, чтобы продолжить создавать."
                )
            elif balance <= 1 and await self.db.has_successful_payment(user_id):
                note += (
                    "\nБаланс почти закончился — пополните его, чтобы продолжить "
                    "без паузы."
                )
                result_keyboard = image_result_keyboard() if image_result else video_result_keyboard(low_balance=True)
            return note, result_keyboard
        except Exception:
            log.warning("Result balance unavailable; sending without balance user=%s", user_id)
            return "", image_result_keyboard() if image_result else video_result_keyboard()


    async def _send_balance(self, user_id: int) -> None:
        if skip_navigation_reply():
            return
        user = await self.db.get_user(user_id)
        balance = int(user["balance"]) if user else 0
        invited, awarded = await self.db.referral_stats(user_id)
        message = (
            f"**💳 Баланс: {balance} генераций**\n"
            f"👥 Приглашено: {invited}\n"
            f"🎁 Начислено за рефералов: {awarded}"
        )
        try:
            token = await self._get_balance_image_token()
            response = await self.max.send_image_token(
                user_id, token, message, balance_keyboard()
            )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            self._balance_image_token = None
            log.exception("Failed to send balance image to user %s", user_id)
            response = await self.max.send_message(user_id, message, balance_keyboard())
        if message_id := self._sent_message_id(response):
            await self._remember_menu_id(user_id, message_id)

    async def _get_balance_image_token(self) -> str:
        if self._balance_image_token is not None:
            return self._balance_image_token
        async with self._balance_image_lock:
            if self._balance_image_token is None:
                image = await asyncio.to_thread(BALANCE_IMAGE_PATH.read_bytes)
                asset_key = f"balance:{hashlib.sha256(image).hexdigest()}"
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(
                        image, filename=BALANCE_IMAGE_PATH.name
                    )
                    await self.db.cache_asset_token(asset_key, token)
                self._balance_image_token = token
            return self._balance_image_token

    async def _send_no_balance(self, user_id: int) -> None:
        text = (
            "**Хотите создать ещё?**\n\n"
            "Пополните баланс всего за пару минут. Начислим автоматически."
        )
        buttons = no_balance_keyboard()
        try:
            token = await self._get_no_balance_image_token()
            response = await self.max.send_image_token(user_id, token, text, buttons)
        except MaxDeliveryUncertainError:
            # Do not duplicate a message whose delivery may have succeeded.
            raise
        except Exception:
            self._no_balance_image_token = None
            log.exception("Could not send no-balance collage to user %s", user_id)
            response = await self.max.send_message(user_id, text, buttons)
        if message_id := self._sent_message_id(response):
            await self._remember_menu_id(user_id, message_id)

    async def _get_no_balance_image_token(self) -> str:
        if self._no_balance_image_token is not None:
            return self._no_balance_image_token
        async with self._no_balance_image_lock:
            if self._no_balance_image_token is None:
                image = await asyncio.to_thread(NO_BALANCE_IMAGE_PATH.read_bytes)
                asset_key = f"create-more:{hashlib.sha256(image).hexdigest()}"
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(
                        image, filename=NO_BALANCE_IMAGE_PATH.name
                    )
                    await self.db.cache_asset_token(asset_key, token)
                self._no_balance_image_token = token
            return self._no_balance_image_token

    @staticmethod
    def _group_available_balance(user: Any) -> int:
        return max(
            0,
            int(user['balance']) - int(user['free_bonus_balance'])
            + int(user['manual_bonus_balance']),
        )

    @staticmethod
    def _group_photo_cost(photo_count: int) -> int:
        if photo_count not in (1, 2, 3, 4):
            raise ValueError('Joint photo supports up to 4 photos')
        return (photo_count + 1) // 2

    async def _send_animate_photo_unavailable(self, user_id: int) -> None:
        """Old buttons and unfinished dialogs end here while the section is off."""
        await self.db.set_state(user_id, None)
        await self.max.send_message(
            user_id,
            '🎬 **Оживление фото временно недоступно.**\n\nВыберите другой раздел 👇',
            self._main_menu_buttons(user_id),
        )

    async def _send_animate_photo_paid_required(self, user_id: int, user: Any | None = None) -> None:
        if user is None:
            user = await self.db.get_user(user_id)
        available = self._group_available_balance(user) if user is not None else 0
        await self._send_creation_message(
            user_id,
            '**🎬 Для оживления фото нужны купленные или вручную начисленные генерации.**\n\n'
            f'Стоимость: **{VIDEO_GENERATION_COST} {self._generation_balance_word(VIDEO_GENERATION_COST)}**.\n'
            f'Ваш доступный остаток: **{available}**. '
            'Стартовые, реферальные и другие обычные бонусы в этой категории не используются.',
            no_balance_keyboard(),
        )

    async def _send_group_photo_paid_required(
        self, user_id: int, required: int, user: Any | None = None,
        *, retry_payload: str | None = None,
    ) -> None:
        if user is None:
            user = await self.db.get_user(user_id)
        available = self._group_available_balance(user) if user is not None else 0
        await self._send_creation_message(
            user_id,
            '**👥 Для совместного фото нужны купленные или вручную начисленные генерации.**\n\n'
            f'Стоимость: **{required} {self._generation_balance_word(required)}** '
            '(2 фото = 1 генерация; 3–4 фото = 2 генерации).\n'
            f'Ваш доступный остаток: **{available}**. '
            'Реферальные и другие обычные бонусы в этой категории не используются.',
            paid_group_photo_keyboard(retry_payload),
        )

    async def _send_referral(self, user_id: int) -> None:
        if skip_navigation_reply():
            return
        me = await self.max.me()
        username = me.get("username")
        if not username:
            await self.max.send_message(
                user_id, "Реферальная ссылка временно недоступна: у бота не задан username."
            )
            return
        invited, awarded = await self.db.referral_stats(user_id)
        link = f"https://max.ru/{username}?start=ref_{user_id}"
        message = (
            '🎁 **Приглашайте друзей и получайте +1 генерацию!**\n\n'
            'Новый друг впервые открывает бот по вашей ссылке и получает 1 бесплатную генерацию.\n\n'
            f"**Ваша ссылка:**\n{link}\n\n"
            f"Приглашено: {invited}\nНачислено: {awarded}"
        )
        try:
            token = await self._get_referral_image_token()
            await self.max.send_image_token(
                user_id, token, message, referral_keyboard(link)
            )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            self._referral_image_token = None
            log.exception("Failed to send referral image to user %s", user_id)
            await self.max.send_message(
                user_id, message, referral_keyboard(link), disable_link_preview=True
            )

    async def _get_referral_image_token(self) -> str:
        if self._referral_image_token is not None:
            return self._referral_image_token
        async with self._referral_image_lock:
            if self._referral_image_token is None:
                image = await asyncio.to_thread(REFERRAL_IMAGE_PATH.read_bytes)
                asset_key = f"referral:{hashlib.sha256(image).hexdigest()}"
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(
                        image, filename=REFERRAL_IMAGE_PATH.name
                    )
                    await self.db.cache_asset_token(asset_key, token)
                self._referral_image_token = token
            return self._referral_image_token

    def _bonus_hub_chat_id(self, channel_code: str) -> int | None:
        if channel_code in BONUS_HUB_CHAT_IDS:
            return BONUS_HUB_CHAT_IDS[channel_code]
        name, _ = BONUS_HUB_DETAILS[channel_code]
        channel = next(
            (item for item in self.settings.channels if item.name == name), None
        )
        return channel.chat_id if channel is not None else None

    async def _send_next_bonus_offer(self, user_id: int) -> None:
        """Send one eligible channel as a new message, keeping earlier messages."""
        test_admin = (user_id == BONUS_TEST_ADMIN_ID
                      and user_id in self.settings.admin_ids)
        for channel_code in BONUS_HUB_CHANNELS:
            status = await self.db.bonus_hub_status(
                user_id, channel_code, allow_existing=test_admin,
            )
            if status == 'new':
                chat_id = self._bonus_hub_chat_id(channel_code)
                if chat_id is None:
                    log.error('Bonus channel %s is not configured', channel_code)
                    await self.max.send_message(
                        user_id, 'Проверка подписки временно недоступна. Попробуйте позже.'
                    )
                    return
                already_member = False
                if not test_admin:
                    try:
                        already_member = user_id in await self.max.channel_members(
                            chat_id, [user_id]
                        )
                    except MaxDeliveryUncertainError:
                        raise
                    except Exception:
                        log.exception('Bonus baseline check failed for %s', channel_code)
                        await self.max.send_message(
                            user_id, 'Не удалось проверить подписку. Попробуйте чуть позже.'
                        )
                        return
                status = await self.db.bonus_hub_record_first_check(
                    user_id, channel_code, already_member=already_member,
                    allow_existing=test_admin,
                )
            if status != 'eligible':
                continue
            name, url = BONUS_HUB_DETAILS[channel_code]
            await self.max.send_message(
                user_id,
                '**🎁 Получите +1 генерацию!**\n\n'
                f'Подпишитесь на канал [{name}]({url}) и нажмите '
                '«✅ Проверить подписку».\n\n'
                'Бонус доступен только новым подписчикам и начисляется один раз.',
                bonus_offer_keyboard(url, channel_code),
                disable_link_preview=True,
            )
            return
        await self.max.send_message(
            user_id,
            '🎁 Сейчас для вас нет новых бонусов за подписку на эти каналы.',
            keyboard([[{'type': 'callback', 'text': '🎨 Создать открытку',
                       'payload': 'create_card'}]]),
        )

    async def _check_bonus_hub_subscription(
        self, user_id: int, channel_code: str,
    ) -> None:
        if channel_code not in BONUS_HUB_CHANNELS:
            await self.max.send_message(user_id, 'Предложение не найдено.')
            return
        test_admin = (user_id == BONUS_TEST_ADMIN_ID
                      and user_id in self.settings.admin_ids)
        status = await self.db.bonus_hub_status(
            user_id, channel_code, allow_existing=test_admin,
        )
        if status == 'claimed':
            await self.max.send_message(
                user_id, '🎁 Генерация за подписку на этот канал уже начислена.',
                bonus_success_keyboard(),
            )
            return
        if status == 'ineligible':
            await self.max.send_message(
                user_id, 'Бонус доступен только новым подписчикам этого канала.',
                keyboard([[{'type': 'callback', 'text': '🎁 Другой бонус',
                           'payload': 'bonus:next'}]]),
            )
            return
        if status != 'eligible':
            await self.max.send_message(
                user_id, 'Сначала откройте предложение через кнопку '
                         '«Получить бесплатные генерации» в разделе «Пригласить друга».',
            )
            return
        name, url = BONUS_HUB_DETAILS[channel_code]
        chat_id = self._bonus_hub_chat_id(channel_code)
        if chat_id is None:
            log.error('Bonus channel %s is not configured', channel_code)
            await self.max.send_message(user_id, 'Проверка подписки временно недоступна.')
            return
        try:
            member = user_id in await self.max.channel_members(chat_id, [user_id])
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('Bonus membership check failed for %s', channel_code)
            await self.max.send_message(
                user_id, 'Не удалось проверить подписку. Попробуйте чуть позже.',
                bonus_offer_keyboard(url, channel_code),
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                f'Подписка на [{name}]({url}) пока не найдена. '
                'Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.',
                bonus_offer_keyboard(url, channel_code),
                disable_link_preview=True,
            )
            return
        result, balance = await self.db.bonus_hub_claim(
            user_id, channel_code, allow_existing=test_admin,
        )
        if result == 'credited':
            await self.max.send_message(
                user_id,
                '**🎉 Подписка подтверждена!**\n\n'
                f'Вам начислена **+1 генерация**. Ваш баланс: **{balance}**.',
                bonus_success_keyboard(),
            )
        elif result == 'claimed':
            await self.max.send_message(
                user_id, '🎁 Эта генерация уже начислена на ваш баланс.',
                bonus_success_keyboard(),
            )
        else:
            await self.max.send_message(
                user_id, 'Бонус доступен только новым подписчикам этого канала.',
            )

    async def _send_bonus_hub_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        stats = await self.db.bonus_hub_stats()
        await self.max.send_message(
            user_id,
            '**🎁 Бесплатные генерации из раздела «Пригласить друга»**\n\n'
            f'Уникальных пользователей: **{stats["users"]}**\n'
            f'Всего начислено генераций: **{stats["generations"]}**\n\n'
            f'Уголок Открыток: {stats["ugolok"]}\n'
            f'Чудесные открытки: {stats["chud"]}\n'
            f'Красивые открытки: {stats["kras"]}\n'
            f'Идеи для фотосессий: {stats["ideas"]}\n'
            f'Песни с душой: {stats["songs"]}',
        )

    async def _send_support_intro(self, user_id: int) -> None:
        if skip_navigation_reply():
            return
        message = SUPPORT_INTRO_TEXT
        buttons = support_keyboard()
        try:
            token = await self._get_support_image_token()
            await self.max.send_image_token(user_id, token, message, buttons)
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            self._support_image_token = None
            log.exception('Failed to send support image to user %s', user_id)
            await self.max.send_message(user_id, message, buttons)

    async def _get_support_image_token(self) -> str:
        if self._support_image_token is not None:
            return self._support_image_token
        async with self._support_image_lock:
            if self._support_image_token is None:
                image = await asyncio.to_thread(SUPPORT_IMAGE_PATH.read_bytes)
                asset_key = f'support:{hashlib.sha256(image).hexdigest()}'
                token = await self.db.cached_asset_token(asset_key)
                if not token:
                    token = await self.max.upload_image(
                        image, filename=SUPPORT_IMAGE_PATH.name
                    )
                    await self.db.cache_asset_token(asset_key, token)
                self._support_image_token = token
            return self._support_image_token

    async def _send_category_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, "Команда доступна только администратору.")
            return
        recorded = await self.db.category_stats()
        by_theme = {
            str(row["theme"]): row for row in recorded
            if str(row["theme"]) in ACTIVE_THEMES
        }
        for theme in ACTIVE_THEMES:
            by_theme.setdefault(theme, {
                "theme": theme, "requests": 0, "users": 0,
                "succeeded": 0, "failed": 0, "processing": 0,
            })
        rows = sorted(by_theme.values(), key=lambda row: (-int(row["requests"]), str(row["theme"])))
        total = sum(int(row["requests"]) for row in rows)
        succeeded = sum(int(row["succeeded"]) for row in rows)
        header = (
            "**📊 Популярность доступных категорий — за всё время**\n"
            "Рейтинг по запросам генерации (не по нажатиям на темы).\n"
            f"Всего запросов: **{total}** · Успешно: **{succeeded}**\n"
            "Пользователи — уникальные внутри каждой категории; "
            "один человек может входить в несколько категорий.\n\n"
        )
        message = header
        for rank, row in enumerate(rows, 1):
            theme = str(row["theme"])
            label = THEMES[theme][0]
            label = re.sub(r'([\\*_`\[\]])', r'\\\1', label)
            requests = int(row["requests"])
            share = requests / total * 100 if total else 0
            block = (
                f"**{rank}. {label}**\n"
                f"• Запросов: {requests} ({share:.1f}%) · Пользователей: {row['users']}\n"
                f"• Успешно: {row['succeeded']} · Ошибок: {row['failed']} "
                f"· В обработке: {row['processing']}\n\n"
            )
            if len(message) + len(block) > 3500:
                await self.max.send_message(user_id, message.rstrip())
                message = header
            message += block
        await self.max.send_message(user_id, message.rstrip())

    async def _send_document_photo_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            return
        now = datetime.now(ZoneInfo("Europe/Moscow"))
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        lines = ["📎 PNG/JPG, отправленные документом", "Учёт с момента включения поддержки; дни по Москве."]
        for label, start, end in (
            ("Сегодня", today.timestamp(), (today + timedelta(days=1)).timestamp()),
            ("Вчера", (today - timedelta(days=1)).timestamp(), today.timestamp()),
            ("Всего", 0, now.timestamp() + 1),
        ):
            stats = await self.db.document_photo_stats(int(start), int(end))
            lines.append(f"{label}: {stats['messages']} сообщений, {stats['users']} пользователей; "
                         f"PNG: {stats['png']}, JPG: {stats['jpeg']} вложений.")
        await self.max.send_message(user_id, "\n\n".join(lines))

    async def _send_admin_commands(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            return
        await self.max.send_message(user_id, ADMIN_COMMANDS_TEXT)

    async def _send_channel_posts_excel(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            return
        try:
            rows = await self.db.channel_post_report_rows()
            for row in rows:
                if row['channel_url'] or not row['channel_message_id']:
                    continue
                try:
                    message = await self.max.get_message(str(row['channel_message_id']))
                    url = message.get('url') or (message.get('message') or {}).get('url')
                    if isinstance(url, str) and url.startswith('https://max.ru/'):
                        row['channel_url'] = url
                        await self.db.update_channel_post_url(str(row['code']), url)
                except Exception:
                    log.warning('Could not fetch channel post URL for %s', row['code'])
            with tempfile.TemporaryDirectory(prefix='channel-posts-') as directory:
                path = Path(directory) / 'statistika_shablonov.xlsx'
                await asyncio.to_thread(create_channel_posts_workbook, rows, path)
                await self.max.send_file(
                    user_id, path, '📊 Статистика опубликованных шаблонов',
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('Could not send channel post Excel report')
            await self.max.send_message(user_id, 'Не удалось подготовить Excel-файл. Попробуйте позже.')

    async def _send_user_profile_link(self, admin_id: int, text: str) -> None:
        if admin_id not in self.settings.admin_ids:
            await self.max.send_message(
                admin_id, "Команда доступна только администратору."
            )
            return
        raw_id = text.partition(" ")[2].strip()
        if not re.fullmatch(r"[0-9]{1,19}", raw_id) or not 0 < int(raw_id) <= 2**63 - 1:
            await self.max.send_message(
                admin_id, "Укажите числовой MAX ID после команды, например: `/id 27157131`."
            )
            return
        target_id = int(raw_id)
        user = await self.db.get_user(target_id)
        display_name = (
            str(user["first_name"] or user["username"] or f"Пользователь {target_id}")
            if user is not None else f"Пользователь {target_id}"
        )
        await self.max.send_message(
            admin_id,
            f"👤 [{markdown_safe(display_name)}](max://user/{target_id})\n"
            f"MAX ID: `{target_id}`",
        )

    def _chud_chat_id(self) -> int:
        channel = next(
            (channel for channel in self.settings.channels
             if channel.name == CHUD_CHANNEL_NAME), None
        )
        if channel is None or channel.chat_id is None:
            raise RuntimeError('Chud channel ID is not configured')
        return channel.chat_id

    async def _check_chud_subscription(self, user_id: int) -> None:
        if await self.db.bonus_hub_status(user_id, 'chud') == 'claimed':
            await self.max.send_message(user_id, 'Бонус за этот канал уже начислен.')
            return
        entry = await self.db.chud_recipient(user_id)
        if entry is not None and entry['delivery_status'] == 'uncertain':
            await self.db.chud_confirm_received(user_id)
            entry = await self.db.chud_recipient(user_id)
        if entry is None or entry['delivery_status'] != 'sent':
            await self.max.send_message(
                user_id, 'Эта акция доступна получателям рассылки после её запуска.'
            )
            return
        if entry['historical_member'] or entry['baseline_member']:
            await self.max.send_message(
                user_id, 'Вы уже состояли в канале до начала акции. '
                         'Бонусная генерация положена только новым подписчикам.'
            )
            return
        if entry['credited_at'] is not None:
            user = await self.db.get_user(user_id)
            await self.max.send_message(
                user_id, f"🎁 Бонус за подписку уже начислен. Ваш баланс: **{user['balance']}** генераций.",
                main_menu_keyboard(),
            )
            return
        try:
            member = user_id in await self.max.channel_members(self._chud_chat_id(), [user_id])
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('Chud channel membership check failed for %s', user_id)
            await self.max.send_message(
                user_id, 'Не удалось проверить подписку. Попробуйте ещё раз чуть позже.',
                chud_offer_keyboard(),
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                f'Подписка на [{CHUD_CHANNEL_NAME}]({CHUD_CHANNEL_URL}) пока не найдена. '
                'Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.',
                chud_offer_keyboard(), disable_link_preview=True,
            )
            return
        result, balance = await self.db.chud_claim(user_id)
        if result == 'credited':
            message = f'**🎉 Подписка подтверждена!**\n\nНачислена **+1 генерация**. Ваш баланс: **{balance}**.'
        elif result == 'already':
            message = f'🎁 Бонус за подписку уже начислен. Ваш баланс: **{balance}** генераций.'
        else:
            message = 'Не удалось начислить бонус: акция доступна только новым подписчикам из рассылки.'
        await self.max.send_message(user_id, message, main_menu_keyboard())

    async def _refresh_chud_membership(self) -> None:
        async with self._chud_refresh_lock:
            previous = await self.db.chud_stats()
            if previous['last_refresh_at'] and time.time() - previous['last_refresh_at'] < 60:
                return
            user_ids = await self.db.chud_refresh_ids()
            chat_id = self._chud_chat_id()
            member_ids: set[int] = set()
            batches = [user_ids[offset:offset + MEMBERSHIP_BATCH_SIZE]
                       for offset in range(0, len(user_ids), MEMBERSHIP_BATCH_SIZE)]
            for offset in range(0, len(batches), RETENTION_REQUESTS_PER_WAVE):
                wave = batches[offset:offset + RETENTION_REQUESTS_PER_WAVE]
                results = await asyncio.gather(
                    *(self.max.channel_members(chat_id, batch) for batch in wave)
                )
                for members in results:
                    member_ids.update(members)
                if offset + RETENTION_REQUESTS_PER_WAVE < len(batches):
                    await asyncio.sleep(1)
            await self.db.chud_record_membership_refresh(user_ids, member_ids)

    async def _send_chud_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        if not await self.db.chud_snapshot_complete():
            await self.max.send_message(user_id, '📊 Рассылка «Чудесные открытки» ещё не запущена.')
            return
        error_note = ''
        try:
            await self._refresh_chud_membership()
        except Exception:
            log.exception('Could not refresh Chud channel retention')
            error_note = '\n⚠️ Состав канала обновить не удалось; показана последняя проверка.'
        stats = await self.db.chud_stats()
        checked_at = (
            datetime.fromtimestamp(stats['last_refresh_at'], timezone(timedelta(hours=3)))
            .strftime('%d.%m %H:%M МСК')
            if stats['last_refresh_at'] else 'ещё не проверялся'
        )
        await self.max.send_message(
            user_id,
            '**📊 Рассылка «Чудесные открытки»**\n\n'
            f"• Адресатов: {stats['total']}\n"
            f"• Доставлено: {stats['sent']}\n"
            f"• Не доставлено: {stats['failed']}\n"
            f"• В очереди: {stats['pending'] + stats['sending']}\n"
            f"• Статус отправки неизвестен: {stats['uncertain']}\n\n"
            '**📣 Новые подписчики после рассылки**\n'
            f"• Подписались: {stats['joined']}\n"
            f"• Получили +1 генерацию: {stats['credited']}\n"
            f"• Остались в канале: {stats['remaining']}\n"
            f"• Отписались: {stats['left']}\n"
            f"• Уже состояли до акции (среди доставленных): {stats['excluded']}\n\n"
            f'Состав канала проверен: {checked_at}.{error_note}',
        )

    def _kras_chat_id(self) -> int:
        channel = next(
            (channel for channel in self.settings.channels
             if channel.name == KRAS_CHANNEL_NAME), None
        )
        if channel is None or channel.chat_id is None:
            raise RuntimeError('Kras channel ID is not configured')
        return channel.chat_id

    @staticmethod
    def _kras2_offer_keyboard() -> list[dict]:
        return keyboard([
            [{'type': 'link', 'text': '📣 Подписаться на канал', 'url': KRAS_CHANNEL_URL}],
            [{'type': 'callback', 'text': '✅ Проверить', 'payload': 'kras2:check'}],
            [{'type': 'callback', 'text': '🎨 Создать открытку',
              'payload': 'kras2:create_card'}],
        ])

    async def _check_kras2_subscription(self, user_id: int) -> None:
        if await self.db.bonus_hub_status(user_id, 'kras') == 'claimed':
            await self.max.send_message(user_id, 'Бонус за этот канал уже начислен.')
            return
        entry = await self.db.kras20261005_recipient(user_id)
        if entry is not None and entry['delivery_status'] == 'uncertain':
            await self.db.kras20261005_confirm_received(user_id)
            entry = await self.db.kras20261005_recipient(user_id)
        if entry is None or entry['delivery_status'] != 'sent':
            await self.max.send_message(
                user_id, 'Эта акция доступна получателям рассылки после её запуска.'
            )
            return
        if entry['baseline_member'] or entry['previously_credited']:
            await self.max.send_message(
                user_id, 'Бонус за подписку на этот канал вам уже недоступен: '
                         'он предназначен только новым подписчикам и начисляется один раз.'
            )
            return
        if entry['credited_at'] is not None:
            user = await self.db.get_user(user_id)
            await self.max.send_message(
                user_id, f"🎁 Бонус уже начислен. Ваш баланс: **{user['balance']}** генераций.",
                main_menu_keyboard(),
            )
            return
        try:
            member = user_id in await self.max.channel_members(self._kras_chat_id(), [user_id])
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('October Kras channel membership check failed for %s', user_id)
            await self.max.send_message(
                user_id, 'Не удалось проверить подписку. Попробуйте ещё раз чуть позже.',
                self._kras2_offer_keyboard(),
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                f'Подписка на [{KRAS_CHANNEL_NAME}]({KRAS_CHANNEL_URL}) пока не найдена. '
                'Подпишитесь и нажмите «✅ Проверить» ещё раз.',
                self._kras2_offer_keyboard(), disable_link_preview=True,
            )
            return
        result, balance = await self.db.kras20261005_claim(user_id)
        if result == 'credited':
            message = f'**🎉 Подписка подтверждена!**\n\nНачислена **+1 генерация**. Ваш баланс: **{balance}**.'
        elif result == 'already':
            message = f'🎁 Бонус уже начислен. Ваш баланс: **{balance}** генераций.'
        else:
            message = 'Бонус доступен только новым подписчикам из этой рассылки и начисляется один раз.'
        await self.max.send_message(user_id, message, main_menu_keyboard())

    async def _check_ideas_subscription(self, user_id: int) -> None:
        channel_url = PROMPTS_CHANNEL_URL
        buttons = keyboard([
            [{"type": "link", "text": "📣 Подписаться", "url": channel_url}],
            [{"type": "callback", "text": "✅ Проверить подписку", "payload": "ideas:check"}],
            [{"type": "callback", "text": "🎨 Создать новую открытку", "payload": "create_card"}],
        ])
        entry = await self.db.ideas_bonus_recipient(user_id)
        if entry is None:
            await self.max.send_message(
                user_id, "Этот бонус доступен после получения рассылки.", buttons,
            )
            return
        if entry["baseline_member"] is None:
            await self.max.send_message(
                user_id, "Проверка участников канала ещё не завершена. Попробуйте чуть позже.",
                buttons,
            )
            return
        if entry["credited_at"] is not None:
            await self.max.send_message(
                user_id, "🎁 Бонус за подписку на этот канал уже начислен.", buttons,
            )
            return
        if entry["baseline_member"]:
            await self.max.send_message(
                user_id, "Бонус доступен только новым подписчикам этого канала.", buttons,
            )
            return
        try:
            member = user_id in await self.max.channel_members(PROMPTS_CHANNEL_ID, [user_id])
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception("Ideas channel membership check failed for %s", user_id)
            await self.max.send_message(
                user_id, "Не удалось проверить подписку. Попробуйте чуть позже.", buttons,
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                "Подписка пока не найдена. Подпишитесь на канал и нажмите "
                "«Проверить подписку» ещё раз.",
                buttons,
            )
            return
        result, balance = await self.db.ideas_bonus_claim(user_id)
        if result == "credited":
            message = (
                "**🎉 Подписка подтверждена!**\n\n"
                f"Вам начислена **+1 генерация**. Ваш баланс: **{balance}**."
            )
        elif result == "already":
            message = "🎁 Бонус за подписку на этот канал уже начислен."
        else:
            message = "Бонус доступен только новым подписчикам из рассылки."
        await self.max.send_message(user_id, message, buttons)

    async def _check_oct08_subscription(self, user_id: int) -> None:
        if await self.db.oct08_bonus_claimed(user_id):
            user = await self.db.get_user(user_id)
            await self.max.send_message(
                user_id,
                f"🎁 Бонус за подписку уже начислен. Ваш баланс: **{user['balance']}** генераций.",
                main_menu_keyboard(),
            )
            return
        try:
            member = user_id in await self.max.channel_members(OCT08_CHANNEL_ID, [user_id])
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception("October 8 channel membership check failed for %s", user_id)
            await self.max.send_message(
                user_id, "Не удалось проверить подписку. Попробуйте ещё раз чуть позже.",
                oct08_offer_keyboard(),
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                f"Подписка на [{OCT08_CHANNEL_NAME}]({OCT08_CHANNEL_URL}) пока не найдена. "
                "Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.",
                oct08_offer_keyboard(), disable_link_preview=True,
            )
            return
        result, balance = await self.db.oct08_claim_bonus(user_id)
        if result == "credited":
            message = (
                "**🎉 Подписка подтверждена!**\n\n"
                f"Начислена **+1 генерация**. Ваш баланс: **{balance}**."
            )
        else:
            message = f"🎁 Бонус уже начислен. Ваш баланс: **{balance}** генераций."
        await self.max.send_message(user_id, message, main_menu_keyboard())

    async def _check_kras_subscription(self, user_id: int) -> None:
        if await self.db.bonus_hub_status(user_id, 'kras') == 'claimed':
            await self.max.send_message(user_id, 'Бонус за этот канал уже начислен.')
            return
        entry = await self.db.kras_recipient(user_id)
        if entry is not None and entry['delivery_status'] == 'uncertain':
            await self.db.kras_confirm_received(user_id)
            entry = await self.db.kras_recipient(user_id)
        if entry is None or entry['delivery_status'] != 'sent':
            await self.max.send_message(
                user_id, 'Эта акция доступна получателям рассылки после её запуска.'
            )
            return
        if entry['historical_member'] or entry['baseline_member']:
            await self.max.send_message(
                user_id, 'Вы уже состояли в канале до начала акции. '
                         'Бонусная генерация положена только новым подписчикам.'
            )
            return
        if entry['credited_at'] is not None:
            user = await self.db.get_user(user_id)
            await self.max.send_message(
                user_id, f"🎁 Бонус за подписку уже начислен. Ваш баланс: **{user['balance']}** генераций.",
                main_menu_keyboard(),
            )
            return
        try:
            member = user_id in await self.max.channel_members(self._kras_chat_id(), [user_id])
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('Kras channel membership check failed for %s', user_id)
            await self.max.send_message(
                user_id, 'Не удалось проверить подписку. Попробуйте ещё раз чуть позже.',
                kras_offer_keyboard(),
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                f'Подписка на [{KRAS_CHANNEL_NAME}]({KRAS_CHANNEL_URL}) пока не найдена. '
                'Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.',
                kras_offer_keyboard(), disable_link_preview=True,
            )
            return
        result, balance = await self.db.kras_claim(user_id)
        if result == 'credited':
            message = f'**🎉 Подписка подтверждена!**\n\nНачислена **+1 генерация**. Ваш баланс: **{balance}**.'
        elif result == 'already':
            message = f'🎁 Бонус за подписку уже начислен. Ваш баланс: **{balance}** генераций.'
        else:
            message = 'Не удалось начислить бонус: акция доступна только новым подписчикам из рассылки.'
        await self.max.send_message(user_id, message, main_menu_keyboard())

    async def _refresh_kras_membership(self) -> None:
        async with self._kras_refresh_lock:
            previous = await self.db.kras_stats()
            if previous['last_refresh_at'] and time.time() - previous['last_refresh_at'] < 60:
                return
            user_ids = await self.db.kras_refresh_ids()
            chat_id = self._kras_chat_id()
            member_ids: set[int] = set()
            batches = [user_ids[offset:offset + MEMBERSHIP_BATCH_SIZE]
                       for offset in range(0, len(user_ids), MEMBERSHIP_BATCH_SIZE)]
            for offset in range(0, len(batches), RETENTION_REQUESTS_PER_WAVE):
                wave = batches[offset:offset + RETENTION_REQUESTS_PER_WAVE]
                results = await asyncio.gather(
                    *(self.max.channel_members(chat_id, batch) for batch in wave)
                )
                for members in results:
                    member_ids.update(members)
                if offset + RETENTION_REQUESTS_PER_WAVE < len(batches):
                    await asyncio.sleep(1)
            await self.db.kras_record_membership_refresh(user_ids, member_ids)

    async def _send_kras_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        if not await self.db.kras_snapshot_complete():
            await self.max.send_message(user_id, '📊 Рассылка «Красивые открытки» ещё не запущена.')
            return
        error_note = ''
        try:
            await self._refresh_kras_membership()
        except Exception:
            log.exception('Could not refresh Kras channel retention')
            error_note = '\n⚠️ Состав канала обновить не удалось; показана последняя проверка.'
        stats = await self.db.kras_stats()
        checked_at = (
            datetime.fromtimestamp(stats['last_refresh_at'], timezone(timedelta(hours=3)))
            .strftime('%d.%m %H:%M МСК')
            if stats['last_refresh_at'] else 'ещё не проверялся'
        )
        await self.max.send_message(
            user_id,
            '**📊 Рассылка «Красивые открытки»**\n\n'
            f"• Адресатов: {stats['total']}\n"
            f"• Доставлено: {stats['sent']}\n"
            f"• Не доставлено: {stats['failed']}\n"
            f"• В очереди: {stats['pending'] + stats['sending']}\n"
            f"• Статус отправки неизвестен: {stats['uncertain']}\n\n"
            '**📣 Новые подписчики после рассылки**\n'
            f"• Подписались: {stats['joined']}\n"
            f"• Получили +1 генерацию: {stats['credited']}\n"
            f"• Остались в канале: {stats['remaining']}\n"
            f"• Отписались: {stats['left']}\n"
            f"• Уже состояли до акции (среди доставленных): {stats['excluded']}\n\n"
            f'Состав канала проверен: {checked_at}.{error_note}',
        )

    def _ugolok_chat_id(self) -> int:
        channel = next(
            (channel for channel in self.settings.channels
             if channel.name == UGOLOK_CHANNEL_NAME), None
        )
        if channel is None or channel.chat_id is None:
            raise RuntimeError('Ugolok channel ID is not configured')
        return channel.chat_id

    async def _check_ugolok_subscription(self, user_id: int) -> None:
        if await self.db.bonus_hub_status(user_id, 'ugolok') == 'claimed':
            await self.max.send_message(user_id, 'Бонус за этот канал уже начислен.')
            return
        entry = await self.db.ugolok_recipient(user_id)
        if entry is not None and entry['delivery_status'] == 'uncertain':
            await self.db.ugolok_confirm_received(user_id)
            entry = await self.db.ugolok_recipient(user_id)
        if entry is None or entry['delivery_status'] != 'sent':
            await self.max.send_message(
                user_id, 'Эта акция доступна получателям рассылки после её запуска.'
            )
            return
        if entry['historical_member'] or entry['baseline_member']:
            await self.max.send_message(
                user_id, 'Вы уже состояли в канале до начала акции. '
                         'Бонусная генерация положена только новым подписчикам.'
            )
            return
        if entry['credited_at'] is not None:
            user = await self.db.get_user(user_id)
            await self.max.send_message(
                user_id, f"🎁 Бонус за подписку уже начислен. Ваш баланс: **{user['balance']}** генераций.",
                main_menu_keyboard(),
            )
            return
        try:
            member = user_id in await self.max.channel_members(
                self._ugolok_chat_id(), [user_id]
            )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception('Ugolok channel membership check failed for %s', user_id)
            await self.max.send_message(
                user_id, 'Не удалось проверить подписку. Попробуйте ещё раз чуть позже.',
                ugolok_offer_keyboard(),
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                f'Подписка на [{UGOLOK_CHANNEL_NAME}]({UGOLOK_CHANNEL_URL}) пока не найдена. '
                'Подпишитесь и нажмите «✅ Проверить подписку» ещё раз.',
                ugolok_offer_keyboard(), disable_link_preview=True,
            )
            return
        result, balance = await self.db.ugolok_claim(user_id)
        if result == 'credited':
            message = f'**🎉 Подписка подтверждена!**\n\nНачислена **+1 генерация**. Ваш баланс: **{balance}**.'
        elif result == 'already':
            message = f'🎁 Бонус за подписку уже начислен. Ваш баланс: **{balance}** генераций.'
        else:
            message = 'Не удалось начислить бонус: акция доступна только новым подписчикам из рассылки.'
        await self.max.send_message(user_id, message, main_menu_keyboard())

    async def _refresh_ugolok_membership(self) -> None:
        async with self._ugolok_refresh_lock:
            previous = await self.db.ugolok_stats()
            if previous['last_refresh_at'] and time.time() - previous['last_refresh_at'] < 60:
                return
            user_ids = await self.db.ugolok_refresh_ids()
            chat_id = self._ugolok_chat_id()
            member_ids: set[int] = set()
            batches = [user_ids[offset:offset + MEMBERSHIP_BATCH_SIZE]
                       for offset in range(0, len(user_ids), MEMBERSHIP_BATCH_SIZE)]
            for offset in range(0, len(batches), RETENTION_REQUESTS_PER_WAVE):
                wave = batches[offset:offset + RETENTION_REQUESTS_PER_WAVE]
                results = await asyncio.gather(
                    *(self.max.channel_members(chat_id, batch) for batch in wave)
                )
                for members in results:
                    member_ids.update(members)
                if offset + RETENTION_REQUESTS_PER_WAVE < len(batches):
                    await asyncio.sleep(1)
            await self.db.ugolok_record_membership_refresh(user_ids, member_ids)

    async def _send_ugolok_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        if not await self.db.ugolok_snapshot_complete():
            await self.max.send_message(user_id, '📊 Рассылка «Уголок Открыток» ещё не запущена.')
            return
        error_note = ''
        try:
            await self._refresh_ugolok_membership()
        except Exception:
            log.exception('Could not refresh Ugolok channel retention')
            error_note = '\n⚠️ Состав канала обновить не удалось; показана последняя проверка.'
        stats = await self.db.ugolok_stats()
        checked_at = (
            datetime.fromtimestamp(stats['last_refresh_at'], timezone(timedelta(hours=3)))
            .strftime('%d.%m %H:%M МСК')
            if stats['last_refresh_at'] else 'ещё не проверялся'
        )
        await self.max.send_message(
            user_id,
            '**📊 Рассылка «Уголок Открыток»**\n\n'
            f"• Адресатов: {stats['total']}\n"
            f"• Доставлено: {stats['sent']}\n"
            f"• Не доставлено: {stats['failed']}\n"
            f"• В очереди: {stats['pending'] + stats['sending']}\n"
            f"• Статус отправки неизвестен: {stats['uncertain']}\n\n"
            '**📣 Новые подписчики после рассылки**\n'
            f"• Подписались: {stats['joined']}\n"
            f"• Получили +1 генерацию: {stats['credited']}\n"
            f"• Остались в канале: {stats['remaining']}\n"
            f"• Отписались: {stats['left']}\n"
            f"• Уже состояли до акции (среди доставленных): {stats['excluded']}\n\n"
            f'Состав канала проверен: {checked_at}.{error_note}',
        )

    async def _check_prompts_subscription(self, user_id: int) -> None:
        entry = await self.db.prompts_recipient(user_id)
        if entry is not None and entry['delivery_status'] == 'uncertain':
            await self.db.prompts_confirm_received(user_id)
            entry = await self.db.prompts_recipient(user_id)
        if entry is None or entry['delivery_status'] != 'sent':
            await self.max.send_message(
                user_id,
                'Эта акция доступна получателям рассылки после её запуска.',
            )
            return
        if entry['credited_at'] is not None:
            user = await self.db.get_user(user_id)
            await self.max.send_message(
                user_id,
                f"🎁 Бонус за подписку уже начислен. Ваш баланс: "
                f"**{user['balance']}** генераций.",
                main_menu_keyboard(),
            )
            return
        try:
            member = user_id in await self.max.channel_members(
                PROMPTS_CHANNEL_ID, [user_id]
            )
        except MaxDeliveryUncertainError:
            raise
        except Exception:
            log.exception(
                'Prompts channel membership check failed for %s', user_id
            )
            await self.max.send_message(
                user_id,
                'Не удалось проверить подписку. Попробуйте ещё раз чуть позже.',
                prompts_offer_keyboard(),
            )
            return
        if not member:
            await self.max.send_message(
                user_id,
                f'Подписка на [{PROMPTS_CHANNEL_NAME}]({PROMPTS_CHANNEL_URL}) '
                'пока не найдена. Подпишитесь и нажмите '
                '«✅ Проверить подписку» ещё раз.',
                prompts_offer_keyboard(),
                disable_link_preview=True,
            )
            return
        result, balance = await self.db.prompts_claim(user_id)
        if result == 'credited':
            message = (
                '**🎉 Подписка подтверждена!**\n\n'
                f'Начислено **+2 генерации**. Ваш баланс: **{balance}**.'
            )
        elif result == 'already':
            message = (
                f'🎁 Бонус за подписку уже начислен. Ваш баланс: '
                f'**{balance}** генераций.'
            )
        else:
            message = (
                'Не удалось начислить бонус: акция доступна только '
                'получателям рассылки, которые не были подписаны на канал '
                'на момент её запуска.'
            )
        await self.max.send_message(user_id, message, main_menu_keyboard())

    async def _refresh_prompts_membership(self) -> None:
        async with self._prompts_refresh_lock:
            previous = await self.db.prompts_stats()
            if (
                previous['last_refresh_at']
                and time.time() - previous['last_refresh_at'] < 60
            ):
                return
            user_ids = await self.db.prompts_refresh_ids()
            member_ids: set[int] = set()
            batches = [
                user_ids[offset:offset + MEMBERSHIP_BATCH_SIZE]
                for offset in range(0, len(user_ids), MEMBERSHIP_BATCH_SIZE)
            ]
            for offset in range(0, len(batches), RETENTION_REQUESTS_PER_WAVE):
                wave = batches[offset:offset + RETENTION_REQUESTS_PER_WAVE]
                results = await asyncio.gather(
                    *(
                        self.max.channel_members(PROMPTS_CHANNEL_ID, batch)
                        for batch in wave
                    )
                )
                for members in results:
                    member_ids.update(members)
                if offset + RETENTION_REQUESTS_PER_WAVE < len(batches):
                    await asyncio.sleep(1)
            await self.db.prompts_record_membership_refresh(
                user_ids, member_ids
            )

    async def _send_prompts_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(
                user_id, 'Команда доступна только администратору.'
            )
            return
        if not await self.db.prompts_snapshot_complete():
            await self.max.send_message(
                user_id, '📊 Рассылка «Готовые промпты» ещё не запущена.'
            )
            return
        # A full membership refresh can take longer than MAX allows for a
        # webhook response. Return the latest snapshot immediately and refresh
        # it once in the background for the next request.
        if not self._prompts_refresh_lock.locked():
            task = asyncio.create_task(
                self._refresh_prompts_membership_background(),
                name="prompts-membership-refresh",
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        stats = await self.db.prompts_stats()
        checked_at = (
            datetime.fromtimestamp(
                stats['last_refresh_at'], timezone(timedelta(hours=3))
            ).strftime('%d.%m %H:%M МСК')
            if stats['last_refresh_at']
            else 'ещё не проверялся'
        )
        await self.max.send_message(
            user_id,
            '**📊 Рассылка «Готовые промпты»**\n\n'
            f"• Пользователей в базе на старте: {stats['snapshot_users']}\n"
            f"• Уже были подписаны и исключены: {stats['baseline_members']}\n"
            f"• Адресатов: {stats['total']}\n"
            f"• Доставлено: {stats['sent']}\n"
            f"• Не доставлено: {stats['failed']}\n"
            f"• В очереди: {stats['pending'] + stats['sending']}\n"
            f"• Статус отправки неизвестен: {stats['uncertain']}\n\n"
            '**📣 Новые подписчики после рассылки**\n'
            f"• Подписались: {stats['joined']}\n"
            f"• Получили +2 генерации: {stats['credited']}\n"
            f"• Остались в канале: {stats['remaining']}\n"
            f"• Отписались: {stats['left']}\n\n"
            f'Состав канала проверен: {checked_at}.',
        )

    async def _refresh_prompts_membership_background(self) -> None:
        try:
            await self._refresh_prompts_membership()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('Could not refresh prompts channel retention')

    async def _send_balance_totals(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(
                user_id, "Команда доступна только администратору."
            )
            return
        totals = await self.db.balance_totals()
        await self.max.send_message(
            user_id,
            "**💰 Остаток генераций на балансах**\n\n"
            f"• Платные: **{totals['paid_balance']}**\n"
            f"• Бесплатные: **{totals['free_balance']}**\n\n"
            f"• Всего: **{totals['total_balance']}**\n\n"
            "**💳 Покупатели**\n"
            f"• LTV одного платящего пользователя: "
            f"**{totals['ltv_kopecks'] / 100:.2f} ₽**",
        )

    async def _send_admin_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, "Команда доступна только администратору.")
            return
        stats = await self.db.admin_stats()
        await self.max.send_message(
            user_id,
            "**📊 Статистика бота**\n\n"
            "**👥 Общая статистика пользователей**\n"
            f"• Всего пользователей: {stats['users']}\n"
            f"• Всего запусков: {stats['starts']}\n\n"
            "**🎁 Реферальная программа**\n"
            f"• Пришли по ссылкам: {stats['referrals']}\n"
            f"• Выполнили условия: {stats['awarded_referrals']}\n\n"
            "**🖼 Сгенерированные открытки**\n"
            f"• Пользователей создали открытку: {stats['generation_users']}\n"
            f"• Всего запросов: {stats['generation_requests']}\n"
            f"• Успешно: {stats['generations']}\n"
            f"• С ошибкой: {stats['failed_generations']}\n\n"
            '**💳 Оплаты через ЮKassa**\n'
            f"• Оплаченных заказов: {stats['paid_orders']}\n"
            f"• Покупателей: {stats['paying_users']}\n"
            f"• Куплено генераций: {stats['paid_generations']}\n"
            f"• Сумма оплат (до комиссии): {stats['payment_revenue_kopecks'] / 100:.2f} ₽\n"
            f"• Ожидают оплаты / проверки: {stats['pending_payments']}",
        )

    async def _send_daily_payment_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(
                user_id, 'Команда доступна только администратору.'
            )
            return
        days = (await self.db.payment_daily_stats())[:3]
        header = '**📅 Статистика за последние 3 дня**\n\n'
        if not days:
            await self.max.send_message(user_id, header + 'Пользователей и успешных оплат пока нет.')
            return
        message = header
        for day in days:
            year, month, date = str(day['date']).split('-')
            block = (
                f'**{date}.{month}.{year}**\n'
                f"• Новых пользователей: {day['new_users']}\n"
                f"• Куплено генераций: {day['paid_generations']}\n"
                f"• Сумма: {int(day['revenue_kopecks']) / 100:.2f} ₽\n"
                f"• Начислено партнёрам: "
                f"{int(day['partner_commission_kopecks']) / 100:.2f} ₽\n\n"
            )
            if len(message) + len(block) > 3500:
                await self.max.send_message(user_id, message.rstrip())
                message = header
            message += block
        await self.max.send_message(user_id, message.rstrip())

    async def _send_payment_customer_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(
                user_id, 'Команда доступна только администратору.'
            )
            return
        stats = await self.db.payment_customer_stats()
        await self.max.send_message(
            user_id,
            '**👥 Статистика покупателей**\n\n'
            f"• Уникальных покупателей: {stats['unique_customers']}\n"
            f"• Повторных продаж: {stats['repeat_sales']}\n"
            f"• Сумма повторных продаж: "
            f"{stats['repeat_revenue_kopecks'] / 100:.2f} ₽\n\n"
            '_Повторная продажа — каждая успешная оплата пользователя после его первой покупки._',
        )

    async def _send_payment_package_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(
                user_id, 'Команда доступна только администратору.'
            )
            return
        overall, packages = await self.db.payment_package_stats()
        header = (
            '**💳 Покупки тарифов за всё время**\n\n'
            '**Итого по всем тарифам**\n'
            f"• Успешных оплат: {overall['paid_orders']}\n"
            f"• Уникальных покупателей: {overall['unique_customers']}\n"
            f"• Повторных покупок: {overall['repeat_orders']}\n\n"
            '**По тарифам**\n'
        )
        if not packages:
            await self.max.send_message(user_id, header + 'Успешных оплат пока нет.')
            return
        message = header
        for package_stats in packages:
            generations = int(package_stats['generations'])
            amount_kopecks = int(package_stats['amount_kopecks'])
            known = PACKAGES.get(generations)
            if known is not None and known.rubles * 100 == amount_kopecks:
                label = known.label
            else:
                noun = 'генерация' if generations == 1 else 'генераций'
                label = f'{generations} {noun} — {amount_kopecks / 100:.2f} ₽'
            block = (
                f'\n**{label}**\n'
                f"• Покупателей: {package_stats['unique_customers']}\n"
                f"• Повторных: {package_stats['repeat_orders']}\n"
                f"• Всего оплат: {package_stats['paid_orders']}\n"
            )
            if len(message) + len(block) > 3500:
                await self.max.send_message(user_id, message.rstrip())
                message = '**💳 Покупки тарифов — продолжение**\n'
            message += block
        message += (
            '\n_Повторная по тарифу — вторая и последующая покупка пользователем '
            'того же пакета по той же цене._'
        )
        await self.max.send_message(user_id, message.rstrip())

    async def _add_generations(
        self, admin_id: int, text: str, event_key: str
    ) -> None:
        if (
            admin_id not in self.settings.admin_ids
            and admin_id not in ADD_GENERATIONS_OPERATOR_IDS
        ):
            await self.max.send_message(
                admin_id, 'Команда доступна только администратору.'
            )
            return
        parts = text.split()
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            await self.max.send_message(
                admin_id,
                '**Начисление генераций**\n\nИспользуйте: `/add ID количество`',
            )
            return
        target_id = int(parts[1])
        amount = int(parts[2])
        if target_id <= 0 or amount <= 0 or amount > 100_000:
            await self.max.send_message(
                admin_id,
                'ID должен быть положительным числом, количество — от 1 до 100000.',
            )
            return
        grant_id = f'admin:{admin_id}:{event_key}'
        result = await self.db.grant_generations(grant_id, target_id, amount)
        if result is None:
            await self.max.send_message(
                admin_id,
                f'Пользователь `{target_id}` не найден в базе бота.',
            )
            return
        status = '✅ Начислено' if result['applied'] else 'ℹ️ Уже было начислено'
        await self.max.send_message(
            admin_id,
            f'**{status}: {amount} генераций**\n\n'
            f'Пользователь: `{target_id}`\n'
            f"Баланс: {result['balance_before']} → {result['balance_after']}",
        )

    async def _open_partner_access(self, admin_id: int, text: str) -> None:
        if admin_id not in self.settings.admin_ids:
            await self.max.send_message(admin_id, 'Команда доступна только администратору.')
            return
        parts = text.split()
        if len(parts) != 2 or not parts[1].isdigit() or len(parts[1]) > 20:
            await self.max.send_message(
                admin_id, 'Используйте: `/open ID` — ID пользователя бота.'
            )
            return
        target_id = int(parts[1])
        if target_id <= 0:
            await self.max.send_message(admin_id, 'ID должен быть положительным числом.')
            return
        status = await self.db.open_partner_access(target_id, admin_id)
        if status == 'missing':
            message = f'Пользователь `{target_id}` не найден в базе бота.'
        elif status == 'existing':
            message = f'ℹ️ Партнёрская программа уже доступна пользователю `{target_id}`.'
        else:
            message = f'✅ Партнёрская программа открыта пользователю `{target_id}`.'
        await self.max.send_message(admin_id, message)

    async def _record_partner_cash(
        self, admin_id: int, text: str, event_key: str
    ) -> None:
        if admin_id not in self.settings.admin_ids:
            await self.max.send_message(
                admin_id, 'Команда доступна только администратору.'
            )
            return
        parts = text.split()
        if len(parts) != 3 or not parts[1].isdigit():
            await self.max.send_message(
                admin_id,
                '**Учёт выплаты партнёру**\n\nИспользуйте: `/cash ID СУММА`\n'
                'Сумма указывается в рублях, например: `/cash 12345678 1500`',
            )
            return
        target_id = int(parts[1])
        raw_amount = parts[2].replace(',', '.')
        if not re.fullmatch(r'\d{1,9}(?:\.\d{1,2})?', raw_amount):
            rubles = Decimal(0)
        else:
            try:
                rubles = Decimal(raw_amount)
            except InvalidOperation:
                rubles = Decimal(0)
        if target_id <= 0 or rubles <= 0 or rubles > Decimal('100000000'):
            await self.max.send_message(
                admin_id,
                'ID должен быть положительным числом. Сумма — от 0,01 до '
                '100 000 000 рублей, не более двух знаков после запятой.',
            )
            return
        amount_kopecks = int(rubles * 100)
        payout_id = f'admin:{admin_id}:{event_key}'
        result = await self.db.record_partner_payout(
            payout_id, target_id, admin_id, amount_kopecks
        )
        if result is None:
            await self.max.send_message(
                admin_id, f'Пользователь `{target_id}` не найден в базе бота.'
            )
            return
        if result['status'] == 'insufficient':
            await self.max.send_message(
                admin_id,
                '**Недостаточно доступного заработка**\n\n'
                f'Партнёр: `{target_id}`\n'
                f"Запрошено: {amount_kopecks / 100:.2f} ₽\n"
                f"Доступно: {int(result['available_before_kopecks']) / 100:.2f} ₽",
            )
            return
        status = '✅ Выплата учтена' if result['applied'] else 'ℹ️ Выплата уже была учтена'
        await self.max.send_message(
            admin_id,
            f'**{status}**\n\n'
            f'Партнёр: `{target_id}`\n'
            f'Сумма: **{amount_kopecks / 100:.2f} ₽**\n'
            f"Выплачено: {int(result['paid_before_kopecks']) / 100:.2f} ₽ → "
            f"{int(result['paid_after_kopecks']) / 100:.2f} ₽\n"
            f"Доступно к выводу: {int(result['available_before_kopecks']) / 100:.2f} ₽ → "
            f"{int(result['available_after_kopecks']) / 100:.2f} ₽",
        )

    async def _send_payment_top_customers(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        customers = await self.db.payment_top_customers()
        header = (
            '**🏆 Топ-10 покупателей**\n'
            'По общей сумме успешных оплат за всё время, до комиссии.\n\n'
        )
        if not customers:
            await self.max.send_message(user_id, header + 'Успешных оплат пока нет.')
            return
        lines = [
            f"**{index}. ID {customer['user_id']} — "
            f"{customer['revenue_kopecks'] / 100:.2f} ₽**\n"
            f"Оплат: {customer['paid_orders']} · "
            f"Куплено генераций: {customer['paid_generations']}"
            for index, customer in enumerate(customers, 1)
        ]
        await self.max.send_message(user_id, header + '\n\n'.join(lines))

    async def _send_reminder_click_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        stats = await self.db.reminder_click_stats()
        opt_out = await self.db.marketing_opt_out_stats()
        opt_out_started = datetime.fromtimestamp(opt_out['started_at'], timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M:%S МСК')
        started = datetime.fromtimestamp(stats['started_at'], timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M:%S МСК')
        conversion = f"{stats['buyers'] * 100 / stats['clicked_users']:.2f}%" if stats['clicked_users'] else 'нет данных'
        await self.max.send_message(
            user_id,
            '**📊 Кнопка покупки в напоминании**\n\n'
            f'Автоматические напоминания: **{"включены" if FREE_RESULT_REMINDERS_ENABLED else "временно отключены"}**.\n\n'
            f'Учёт с {started}.\n'
            f"• Отправлено напоминаний: **{stats['sent']}**\n"
            f"• Нажатий кнопки: **{stats['clicks']}**\n"
            f"• Нажали пользователей: **{stats['clicked_users']}**\n"
            f"• Создано заказов из кнопки: **{stats['checkout_orders']}**\n"
            f"• Оплатили пользователей: **{stats['buyers']}**\n"
            f"• Успешных оплат: **{stats['paid_orders']}**\n"
            f"• Сумма: **{stats['revenue_kopecks'] / 100:.2f} ₽**\n"
            f'• Нажатие → покупка: **{conversion}**\n\n'
            f'**Отказ от рассылок** (с {opt_out_started})\n'
            f"• Нажатий «Отказаться от рассылки»: **{opt_out['clicks']}**\n"
            f"• Уникальных отказавшихся: **{opt_out['users']}**\n\n"
            '_Учитываются только заказы, оформленные через эту кнопку, и подтверждённые '
            'оплаты с зачислением генераций. Оформление через кнопку доступно в течение '
            '24 часов после нажатия. Старые нажатия не восстанавливаются._',
        )

    async def _send_tariff_conversion_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(
                user_id, 'Команда доступна только администратору.'
            )
            return
        stats = await self.db.tariff_conversion_stats(TARIFF_CHANGE_CUTOFF_AT)
        one_bonus_started = await self.db.analytics_milestone('startup_one_bonus')
        new_cohort = await self.db.new_user_first_purchase_stats(
            NEW_USER_CONVERSION_STARTED_AT, until_at=one_bonus_started
        )
        one_bonus_cohort = await self.db.new_user_first_purchase_stats(one_bonus_started)
        one_bonus_date = datetime.fromtimestamp(
            one_bonus_started, timezone(timedelta(hours=3))
        ).strftime('%d.%m.%Y %H:%M:%S МСК')
        new_cohort_started = datetime.fromtimestamp(
            NEW_USER_CONVERSION_STARTED_AT, timezone(timedelta(hours=3))
        ).strftime('%d.%m.%Y %H:%M:%S МСК')

        def conversion(users: int, buyers: int) -> str:
            return f'{buyers * 100 / users:.2f}%' if users else 'нет данных'

        before_users = int(stats['before_users'])
        before_buyers = int(stats['before_first_buyers'])
        after_users = int(stats['after_users'])
        after_buyers = int(stats['after_first_buyers'])
        before_rate = before_buyers * 100 / before_users if before_users else None
        after_rate = after_buyers * 100 / after_users if after_users else None
        if before_rate is not None and after_rate is not None:
            delta = after_rate - before_rate
            comparison = f'Изменение: **{delta:+.2f} п.п.**'
        else:
            comparison = 'Изменение: **пока недостаточно данных**'

        await self.max.send_message(
            user_id,
            '**📊 Конверсия в первую покупку**\n\n'
            '**До изменения тарифов**\n'
            '_Новые пользователи по 26.09.2026 включительно; первая успешная '
            'покупка также совершена не позднее этой даты._\n'
            f'• Новых пользователей: **{before_users}**\n'
            f'• Первых покупателей: **{before_buyers}**\n'
            f'• Конверсия: **{conversion(before_users, before_buyers)}**\n\n'
            '**После изменения тарифов**\n'
            '_Новые пользователи начиная с 27.09.2026._\n'
            f'• Новых пользователей: **{after_users}**\n'
            f'• Первых покупателей: **{after_buyers}**\n'
            f'• Конверсия: **{conversion(after_users, after_buyers)}**\n\n'
            f'{comparison}\n\n'
            '**Новый замер: 3 бесплатные генерации**\n'
            f'_Регистрации с {new_cohort_started} до {one_bonus_date}._\n'
            f"• Новых пользователей: **{new_cohort['new_users']}**\n"
            f"• Первых покупателей: **{new_cohort['first_buyers']}**\n"
            f"• Конверсия: **{conversion(new_cohort['new_users'], new_cohort['first_buyers'])}**\n\n"
            '**Текущий замер: 1 бесплатная генерация**\n'
            f'_Новые пользователи с {one_bonus_date}._\n'
            f"• Новых пользователей: **{one_bonus_cohort['new_users']}**\n"
            f"• Первых покупателей: **{one_bonus_cohort['first_buyers']}**\n"
            f"• Конверсия: **{conversion(one_bonus_cohort['new_users'], one_bonus_cohort['first_buyers'])}**\n\n"
            '_Первая покупка — успешная оплата с зачислением генераций. '
            'Каждый покупатель учитывается один раз; покупки ранее '
            'зарегистрированных пользователей в новый замер не входят._\n\n'
            '_Показатель «после» обновляется автоматически после каждого нового '
            'пользователя и его первой успешной покупки._',
        )

    @staticmethod
    def _payment_source_text(source: dict[str, int | str]) -> str:
        name = markdown_safe(str(source['name']))
        return (
            f"**{name}**\n"
            f"• Привлечено: {source['attracted_users']} | "
            f"Создали: {source['generated_users']} пользователей\n"
            f"• Сумма оплат: {int(source['revenue_kopecks']) / 100:.2f} ₽"
        )

    async def _cancel_partner_creative_input(self, user_id: int) -> None:
        user = await self.db.get_user(user_id)
        if user is not None and user['state'] == PARTNER_CREATIVE_STATE:
            await self.db.set_state(user_id, None)

    @staticmethod
    def _partner_creative_back() -> list[dict]:
        return keyboard([[{'type': 'callback', 'text': '↩️ Партнёрам', 'payload': 'partner'}]])

    async def _begin_partner_creative(self, user_id: int) -> None:
        if not await self.partners._require_access(user_id):
            return
        await self.db.cancel_purchase_session(user_id)
        await self.db.cancel_partner_link_session(user_id)
        await self.db.set_state(user_id, PARTNER_CREATIVE_STATE)
        await self.max.send_message(
            user_id,
            '**🎨 Создать рекламный креатив**\n\n'
            'Опишите, какую картинку хотите: сюжет, стиль и надпись на изображении, если нужна. '
            'Пришлю готовый пост с новой партнёрской ссылкой. '
            'Можно создать до 50 креативов в день по Москве.',
            self._partner_creative_back(),
        )

    async def _start_partner_creative(self, user_id: int, text: str) -> None:
        if not await self.partners._require_access(user_id):
            await self._cancel_partner_creative_input(user_id)
            return
        description = text.strip()
        buttons = self._partner_creative_back()
        if not description or len(description)>PARTNER_CREATIVE_DESCRIPTION_LIMIT:
            await self.max.send_message(user_id, 'Пришлите описание картинки от 1 до 1000 символов.', buttons)
            return
        previous = self._partner_creative_tasks.get(user_id)
        if previous is not None and not previous.done():
            await self.max.send_message(user_id, 'Предыдущий креатив ещё создаётся. Дождитесь его отправки.', buttons)
            return
        usage_date = datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat()
        if not await self.db.reserve_partner_get(user_id, usage_date):
            await self.db.set_state(user_id, None)
            await self.max.send_message(
                user_id, 'На сегодня использован лимит в 50 креативов. Он обновится в 00:00 МСК.', buttons
            )
            return
        try:
            await self.db.set_state(user_id, None)
        except BaseException:
            await self.db.release_partner_get(user_id, usage_date)
            raise
        job = asyncio.create_task(
            self._send_partner_creative(user_id, description, usage_date),
            name=f'partner-creative-{user_id}',
        )
        self._partner_creative_tasks[user_id] = job
        self._background_tasks.add(job)
        job.add_done_callback(self._background_tasks.discard)
        job.add_done_callback(lambda completed: self._clear_partner_creative_task(user_id, completed))
        await self.max.send_message(user_id, '✅ Описание принято. Пришлю готовый креатив сюда.', buttons)

    def _clear_partner_creative_task(self, user_id: int, job: asyncio.Task[Any]) -> None:
        if self._partner_creative_tasks.get(user_id) is job:
            self._partner_creative_tasks.pop(user_id, None)

    async def _send_partner_creative(self, user_id: int, description: str, usage_date: str) -> None:
        submitted = False
        buttons = self._partner_creative_back()
        try:
            if self.content_safety is None:
                raise ContentSafetyError('Creative moderation unavailable')
            # The description itself is not moderated; the finished image is.
            prompt = (
                'Create one polished square advertising image for a service that turns selfies into '
                'personalized photo sessions. Follow the partner’s creative description. '
                'Do not add any text unless explicitly requested in the description. '
                f'Creative description: {description}'
            )
            async with self._partner_creative_generation_slots:
                image = await self.images.generate_partner_creative(prompt)
            if (await self.content_safety.check_generated_image(image, 'image/png')).blocked:
                await self.max.send_message(user_id, 'Изображение не прошло проверку. Попробуйте другое описание.', buttons)
                return
            token = await self.max.upload_image(image)
            name = f"Креатив {datetime.now(ZoneInfo('Europe/Moscow')):%d.%m %H:%M} · {secrets.token_hex(4)}"
            item = await self.db.create_partner_link(user_id, name, creative=True)
            link = await self.partners.link_url(item['code'])
            if not link:
                raise RuntimeError('Bot username is unavailable')
            submitted = True
            await self.max.send_image_token(user_id, token, f'{PARTNER_CREATIVE_CAPTION}\n\n{link}')
        except asyncio.CancelledError:
            raise
        except MaxDeliveryUncertainError:
            log.warning('Partner creative delivery could not be confirmed')
        except Exception as exc:
            log.warning('Partner creative failed before delivery confirmation: %s', type(exc).__name__)
            if isinstance(exc, MaxAPIError):
                submitted = False
            if not submitted:
                try:
                    await self.max.send_message(user_id, 'Не удалось подготовить креатив. Попробуйте ещё раз.', buttons)
                except Exception:
                    log.warning('Could not notify about a partner creative failure')
        else:
            try:
                await self._send_main_menu(user_id)
            except Exception as exc:
                log.warning('Main menu delivery failed after partner creative: %s', type(exc).__name__)
        finally:
            if not submitted:
                await self.db.release_partner_get(user_id, usage_date)

    async def _send_campaign_link(self, user_id: int, campaign_name: str) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, "Команда доступна только администратору.")
            return
        normalized_name = " ".join(campaign_name.split())
        if not normalized_name:
            await self.max.send_message(
                user_id,
                "**Создание рекламной ссылки**\n\n"
                "Укажите понятное название после команды. Например:\n"
                "`/link Канал Марии`\n\n"
                "Повторите ту же команду позже, чтобы увидеть актуальную статистику ссылки.",
            )
            return
        if not CAMPAIGN_NAME_RE.fullmatch(normalized_name):
            await self.max.send_message(
                user_id,
                "Название должно содержать не более 80 символов: буквы, цифры, пробел, точку, дефис или подчёркивание.",
            )
            return

        code, stored_name = await self.db.create_campaign(normalized_name)
        me = await self.max.me()
        username = me.get("username")
        if not username:
            await self.max.send_message(
                user_id, "Не удалось создать ссылку: у бота не задан username."
            )
            return
        link = f"https://max.ru/{username}?start=ad_{code}"
        campaigns = await self.db.campaign_stats(limit=100)
        current = next(campaign for campaign in campaigns if campaign["code"] == code)
        users = int(current["users"])
        subscribed = int(current["subscribed"])
        starts = int(current["starts"])
        conversion = subscribed * 100 / users if users else 0
        payment_sources = await self.db.payment_source_stats()
        payments = next(source for source in payment_sources if source['source'] == f'campaign:{code}')
        await self.max.send_message(
            user_id,
            "**🔗 Рекламная ссылка**\n\n"
            f"**Метка:** {stored_name}\n"
            f"{link}\n\n"
            "**Статистика:**\n"
            f"• Уникальных пользователей: {users}\n"
            f"• Всего запусков: {starts}\n"
            f"• Прошли обязательную подписку: {subscribed}\n"
            f"• Конверсия в подписку: {conversion:.1f}%\n\n"
            '**💳 Оплаты по первому источнику привлечения**\n'
            f"• Оплат: {payments['paid_orders']}\n"
            f"• Покупателей: {payments['paying_users']}\n"
            f"• Куплено генераций: {payments['paid_generations']}\n"
            f"• Сумма оплат (до комиссии): {int(payments['revenue_kopecks']) / 100:.2f} ₽",
            disable_link_preview=True,
        )

    async def _send_database(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, "Команда доступна только администратору.")
            return

        async with self._base_export_lock:
            created_at = datetime.now().astimezone()
            stamp = created_at.strftime("%Y%m%d-%H%M%S")
            try:
                with tempfile.TemporaryDirectory(
                    prefix="db-export-", dir=self.db.path.parent
                ) as temporary_directory:
                    directory = Path(temporary_directory)
                    database_path = directory / (
                        "bot.dump" if self.db.is_postgres else "bot.db"
                    )
                    archive_path = directory / f"max-postcard-bot-{stamp}.zip"
                    await self.db.backup_to(database_path)
                    await asyncio.to_thread(
                        self._create_database_archive, database_path, archive_path
                    )
                    await self.max.send_file(
                        user_id,
                        archive_path,
                        "**🗄 Резервная копия базы данных**\n\n"
                        f"Создана: {created_at:%d.%m.%Y %H:%M}",
                    )
            except MaxDeliveryUncertainError:
                raise
            except Exception:
                log.exception("Failed to export database for admin %s", user_id)
                await self.max.send_message(
                    user_id,
                    "Не удалось подготовить базу данных. Попробуйте вызвать /base ещё раз.",
                )

    @staticmethod
    def _create_database_archive(database_path: Path, archive_path: Path) -> None:
        with zipfile.ZipFile(
            archive_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.write(database_path, arcname=database_path.name)

    async def _subscription_retention(self) -> dict[str, Any]:
        now = asyncio.get_running_loop().time()
        if self._retention_cache and now - self._retention_cache[0] < RETENTION_CACHE_SECONDS:
            return self._retention_cache[1]

        async with self._retention_lock:
            now = asyncio.get_running_loop().time()
            if self._retention_cache and now - self._retention_cache[0] < RETENTION_CACHE_SECONDS:
                return self._retention_cache[1]

            user_ids = await self.db.subscribed_user_ids()
            member_sets: dict[str, set[int]] = {
                channel.name: set() for channel in self.settings.channels
            }
            requests: list[tuple[str, int, list[int]]] = []
            for channel in self.settings.channels:
                if channel.chat_id is None:
                    raise RuntimeError(f"Channel ID is missing for {channel.name}")
                for offset in range(0, len(user_ids), MEMBERSHIP_BATCH_SIZE):
                    requests.append(
                        (
                            channel.name,
                            channel.chat_id,
                            user_ids[offset : offset + MEMBERSHIP_BATCH_SIZE],
                        )
                    )

            for offset in range(0, len(requests), RETENTION_REQUESTS_PER_WAVE):
                wave = requests[offset : offset + RETENTION_REQUESTS_PER_WAVE]
                results = await asyncio.gather(
                    *(self.max.channel_members(chat_id, batch) for _, chat_id, batch in wave)
                )
                for (channel_name, _, _), members in zip(wave, results, strict=True):
                    member_sets[channel_name].update(members)
                if offset + RETENTION_REQUESTS_PER_WAVE < len(requests):
                    await asyncio.sleep(1)

            all_channels = (
                len(set.intersection(*member_sets.values())) if member_sets else 0
            )
            result: dict[str, Any] = {
                "total": len(user_ids),
                "channels": {
                    name: len(members) for name, members in member_sets.items()
                },
                "all_channels": all_channels,
                "left_any": len(user_ids) - all_channels,
            }
            self._retention_cache = (now, result)
            return result

    async def _schedule_metrica(self, event_name: str, user_id: int) -> None:
        if self.metrica is None:
            return
        sample_percent = min(
            100, int(getattr(self.settings, "metrica_sample_percent", 100))
        )
        if not self._is_metrica_sampled(user_id, sample_percent):
            log.debug(
                "Skipping %s event for user %s outside %s%% Metrica sample",
                event_name,
                user_id,
                sample_percent,
            )
            return
        user = await self.db.get_user(user_id)
        if user is None:
            return
        client_id = str(user["metrica_client_id"] or user_id)
        source = str(user["acquisition_source"] or "legacy")
        task = asyncio.create_task(
            self._send_metrica_safely(event_name, user_id, client_id, source)
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    @staticmethod
    def _is_metrica_sampled(user_id: int, sample_percent: int) -> bool:
        """Keep a stable percentage of users so all their events stay together."""
        if sample_percent <= 0:
            return False
        if sample_percent >= 100:
            return True
        digest = hashlib.sha256(f"metrica:{user_id}".encode()).digest()
        bucket = int.from_bytes(digest[:8], "big") % 100
        return bucket < sample_percent

    async def _send_metrica_safely(
        self, event_name: str, user_id: int, client_id: str, source: str
    ) -> None:
        try:
            if event_name == "bot_start":
                await self.metrica.track_start(user_id, client_id, source)  # type: ignore[union-attr]
            else:
                await self.metrica.track_subscription(  # type: ignore[union-attr]
                    user_id, client_id, source
                )
        except Exception:
            log.exception("Failed to send %s event to Yandex Metrica", event_name)

    @staticmethod
    def _referrer_from_payload(payload: Any) -> int | None:
        if not isinstance(payload, str):
            return None
        match = REFERRAL_RE.fullmatch(payload.strip())
        return int(match.group(1)) if match else None

    @staticmethod
    def _campaign_from_payload(payload: Any) -> str | None:
        if not isinstance(payload, str):
            return None
        value = payload.strip().lower()
        match = CAMPAIGN_RE.fullmatch(value)
        if match:
            return match.group(1)
        if value.startswith("ad_"):
            return CAMPAIGN_CODE_ALIASES.get(value[3:])
        return None

    @staticmethod
    def _attribution_from_payload(payload: Any, user_id: int) -> tuple[str, str]:
        if isinstance(payload, str):
            value = payload.strip()
            direct_match = DIRECT_RE.fullmatch(value)
            if direct_match:
                return "yandex_direct", str(int(direct_match.group(1)))
            site_match = SITE_RE.fullmatch(value)
            if site_match:
                return "site", str(int(site_match.group(1)))
            if value.lower() == "direct":
                return "yandex_direct", str(user_id)
            campaign_code = BotService._campaign_from_payload(value)
            if campaign_code:
                return f"campaign:{campaign_code}", str(user_id)
            if REFERRAL_RE.fullmatch(value):
                return "referral", str(user_id)
            if (code := partner_code(value)) is not None:
                return 'partner:' + code, str(user_id)
        return "organic", str(user_id)

    @staticmethod
    def _photo_url(attachments: list[dict[str, Any]]) -> str | None:
        urls = BotService._photo_urls(attachments)
        return urls[0] if urls else None

    @staticmethod
    def _photo_urls(attachments: list[dict[str, Any]]) -> list[str]:
        urls: list[str] = []
        for attachment in attachments:
            if is_photo_attachment(attachment):
                payload = attachment.get("payload") or {}
                if payload.get("url"):
                    urls.append(str(payload["url"]))
        return urls
