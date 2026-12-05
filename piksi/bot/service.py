from __future__ import annotations

from .music_channel_bonus import MUSIC_BONUS_CALLBACK, MUSIC_BONUS_CREATE_CALLBACK, check_music_channel_subscription

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import time
import zipfile
import aiohttp
from dataclasses import dataclass
from collections.abc import Awaitable, Callable
from functools import partial
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .channel_posts_excel import create_channel_posts_workbook
from .content_safety import ContentSafetyClient, ContentSafetyError
from .safety_audit import SafetyAuditError, audit_event, audit_stage, audited
from .db import Database, STARTUP_BONUS_GENERATIONS
from .delivery_recovery_db import UNCONFIRMED_DELIVERY_GRACE_SECONDS
from .bonus_hub_db import BONUS_HUB_CHANNELS, BONUS_TEST_ADMIN_ID
from .daily_styles import PER_GENERATION_THEMES
from .keyboards import (
    MANAGER_URL,
    SUPPORT_URL,
    balance_keyboard,
    begin_keyboard,
    bonus_offer_keyboard,
    bonus_success_keyboard,
    channel_post_photo_keyboard,
    channel_post_preview_keyboard,
    creation_back_keyboard,
    free_result_reminder_keyboard,
    group_photo_progress_keyboard,
    group_photo_redirect_keyboard,
    photosession_photos_keyboard,
    photosession_retry_keyboard,
    main_menu_for_user,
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
)
from .max_client import MarketingOptedOut, MaxAPIError, MaxClient
from .openai_images import (
    OpenAIImagesClient, build_channel_post_recreation_prompt,
    build_reference_photo_prompt, build_prompt,
)
from .payment_catalog import PACKAGES, STARTER_PACKAGE
from .texts import (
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
BONUS_HUB_DETAILS = {
    'ugolok': (UGOLOK_CHANNEL_NAME, UGOLOK_CHANNEL_URL),
    'chud': (CHUD_CHANNEL_NAME, CHUD_CHANNEL_URL),
    'kras': (KRAS_CHANNEL_NAME, KRAS_CHANNEL_URL),
}
REFERRAL_RE = re.compile(r"^ref_(\d+)$")
DIRECT_RE = re.compile(r"^(?:yd|direct)_(\d{1,32})$", re.IGNORECASE)
SITE_RE = re.compile(r"^site_(\d{1,32})$", re.IGNORECASE)
CAMPAIGN_RE = re.compile(r"^ad_([a-f0-9]{16})$", re.IGNORECASE)
CHANNEL_POST_RE = re.compile(r"^post_([a-f0-9]{16})$", re.IGNORECASE)
CHANNEL_POST_CODE_RE = re.compile(r"^[a-f0-9]{16}$")
CHANNEL_POST_STAFF_ID = 224109567
CHANNEL_POST_PROMPT_MAX_LENGTH = 1000
CHANNEL_POST_STAFF_PROMPT_MAX_LENGTH = 3000
CHANNEL_POST_CHAT_ID = int(os.getenv('CHANNEL_POST_CHAT_ID', '0'))
CHANNEL_POST_IMAGE_DIR = Path('data/channel_posts')
ADD_GENERATIONS_OPERATOR_IDS = frozenset({131335867})
# A published ad link accidentally omitted its final character. Keep this exact
# legacy payload mapped to the existing campaign; do not accept arbitrary short IDs.
CAMPAIGN_CODE_ALIASES = {
    "acf3d20c6b3f2ba": "acf3d20c6b3f2ba2",
    "29514a21cbc3f32": "29514a21cbc3f320",  # vk_ads_12october
    "294fc6bfcc23f10": "294fc6bfcc23f100",  # mom_25october
}
CAMPAIGN_NAME_RE = re.compile(r"^[\w .-]{1,80}$", re.UNICODE)
RETENTION_CACHE_SECONDS = 600
FREE_RESULT_REMINDER_DELAY_SECONDS = 30 * 60
MEMBERSHIP_BATCH_SIZE = 100
RETENTION_REQUESTS_PER_WAVE = 15
PARTNER_DAILY_BONUS_AMOUNT = 5
PARTNER_DAILY_BONUS_THRESHOLD = 100
PARTNER_DAILY_BONUS_WINDOW_SECONDS = 7 * 24 * 60 * 60
PARTNER_DAILY_BONUS_CHECK_INTERVAL_SECONDS = 60 * 60
MOM_POST_USER_ID = 54034798
PARTNER_CREATIVE_STATE = 'awaiting_partner_creative'
PARTNER_CREATIVE_CAPTION = '**В MAX появился бот**, в котором обычные селфи превращаются в крутые фотосессии ✨'
PARTNER_CREATIVE_DESCRIPTION_LIMIT = 1000
MOM_POST_VARIANTS = (
    ("29-year-old woman, long dark brown wavy hair", "Доброе утро!", "peonies and warm sunrise"),
    ("43-year-old woman, short honey-blonde bob", "Хорошего дня!", "spring flowers and golden daylight"),
    ("56-year-old woman, shoulder-length auburn curls", "Доброе утро!", "roses and soft morning light"),
    ("35-year-old woman, straight black hair with bangs", "Хорошего дня!", "lilacs and bright garden light"),
    ("48-year-old woman, long chestnut hair in a loose braid", "Доброе утро!", "daisies and a sunny terrace"),
    ("62-year-old woman, elegant silver pixie cut", "Хорошего дня!", "pastel flowers and a cheerful veranda"),
)
# Every blocked classification is enforced; no non-safety bypass remains.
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


QUEUE_MAIN_MENU_HINT = (
    "\n\nПока можете вернуться в главное меню и начать "
    "следующую генерацию."
)
TARIFF_CHANGE_CUTOFF_AT = 1_790_456_400  # 2026-09-27 00:00:00 Europe/Moscow
WELCOME_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "welcome.png"
MAIN_MENU_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "main_menu.png"
BALANCE_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "balance.png"
REFERRAL_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "referral.png"
SUPPORT_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "support.png"
PAYMENT_HELP_VIDEO_PATH = Path(__file__).resolve().parent / "assets" / "help" / "payment_help.mp4"
PROMPT_HELP_VIDEO_PATH = Path(__file__).resolve().parent / "assets" / "help" / "prompt_help.mp4"
PAYMENT_HELP_TEXT = (
    "**💳 Как купить генерации**\n\n"
    "1. В главном меню нажмите **«🛒 Пополнить»**.\n"
    "2. Выберите подходящий пакет.\n"
    "3. Если бот попросит, отправьте email для чека.\n"
    "4. Перейдите по кнопке **«💳 Оплатить»** и завершите оплату.\n"
    "5. Генерации начислятся автоматически. Если баланс не обновился, "
    "нажмите **«✅ Проверить оплату»** под ссылкой на оплату.\n\n"
    "Следуйте шагам выше 👆"
)
PROMPT_HELP_TEXT = (
    "**✍️ Как правильно описать будущую фотосессию**\n\n"
    "1. Нажмите **«📸 Создать»**.\n"
    "2. Напишите, **где находится человек и что происходит**: место, "
    "одежда, поза, настроение, освещение и желаемый стиль.\n"
    "3. Уточните важные детали: например, **«сохранить лицо человека "
    "с фото»**, **«без надписей»** или укажите точный текст надписи.\n"
    "4. Пришлите **одну чёткую фотографию** с хорошо видимым лицом. "
    "Создание начнётся автоматически, когда будут получены описание и фото.\n"
    "5. Для совместного фото отправьте 2–4 снимка **одним сообщением**. "
    "Один результат стоит **1 генерацию**.\n\n"
    "**Пример:** «Сохранить лицо женщины с фото. Она сидит в уютном кафе "
    "у окна, в синем платье, улыбается. Мягкий дневной свет, "
    "реалистичная фотография. Без надписей».\n\n"
    "Чем конкретнее описание, тем легче получить задуманный результат. "
    "Начните с описания вашей идеи 👆"
)
SUBSCRIPTION_CHARGE_HELP_TEXT = (
    "💸 **Списали деньги за подписку**\n\n"
    "**У нас нет подписок и автоматических списаний**. "
    "Генерации оплачиваются только после того, как вы сами открыли ссылку "
    "на оплату и подтвердили платёж через банк.\n\n"
    "Проверьте чек и название продавца: возможно, списание относится "
    "к другому сервису. Если вы уверены, что оплачивали в нашем сервисе, "
    f"пришлите чек в поддержку: {SUPPORT_URL}"
)
SUPPORT_INTRO_TEXT = "🆘 **Поддержка**\n\nВыберите тему, с которой нужна помощь:"
PAID_QUALITY_HELP_TEXT = (
    "✨ **Качество изображений**\n\n"
    "Пикси создаёт квадратные фотографии **1:1**. "
    "Для платных и бесплатных генераций используется одинаковое качество (medium). "
    "Чтобы получить хороший результат, пришлите чёткие фото "
    "и подробно опишите желаемый образ."
)
REFERRAL_BONUS_HELP_TEXT = (
    "🎁 **Почему не начислили за друга?**\n\n"
    "Друг должен **впервые открыть бота по вашей ссылке** и успешно "
    "использовать свою **первую бесплатную генерацию**. После получения "
    "им результата бонус начислится автоматически. Если друг уже раньше "
    "открывал бота, бонус за него не начисляется."
)
ADMIN_COMMANDS_TEXT = """**🛠 Команды администратора**

**Основные команды**
`/start` — приветствие и главное меню
`/menu` — создание фотосессии по описанию
`/balance` — баланс генераций
`/ref` — реферальная программа
`/partner` — партнёрская программа
`/id` — показать ваш MAX ID
`/id ID` — кликабельная ссылка на пользователя (только администратор)

**Статистика**
`/stats` — общая статистика и оплаты по источникам
`/day` — статистика по дням за последние 3 дня
`/allclients` — уникальные покупатели и повторные продажи
`/orders_all` — покупки каждого тарифа за всё время
`/stat_tariffs` — конверсия до и после изменения тарифов
`/stat_reminders` — напоминания и отказы от рассылок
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
ANALYSIS_THEMES = frozenset(
    {"age_guess", "past_birth_guess", "archetype", "profession_guess", "gender_swap"}
)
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


class PhotoSafetyRejected(ContentSafetyError):
    pass


class BotService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        max_client: MaxClient,
        image_client: OpenAIImagesClient,
        metrica_client: YandexMetricaClient | None = None,
        payment_service: PaymentService | None = None,
        content_safety_client: ContentSafetyClient | None = None,
        marketing_client: MaxClient | None = None,
    ):
        self.settings = settings
        self.db = db
        self.max = max_client
        self.images = image_client
        self.metrica = metrica_client
        self.partners = PartnerProgram(db, max_client)
        self.payments = payment_service
        self.content_safety = content_safety_client
        self.marketing = marketing_client
        self.examples = ThemeExamples(db, max_client)
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._get_post_tasks: dict[int, asyncio.Task[Any]] = {}
        self._partner_creative_tasks: dict[int, asyncio.Task[Any]] = {}
        self._get_post_generation_slots = asyncio.Semaphore(2)
        self._mom_post_index = secrets.randbelow(len(MOM_POST_VARIANTS))
        self._generation_concurrency = max(
            1, int(getattr(settings, "generation_concurrency", 3))
        )
        self._generation_queue: asyncio.Queue[GenerationJob] = asyncio.Queue(
            maxsize=max(1, int(getattr(settings, "generation_queue_size", 1000)))
        )
        self._generation_workers: list[asyncio.Task[None]] = []
        self._unsettled_deliveries: dict[str, int] = {}
        self._unsettled_failures: dict[str, tuple[str, str]] = {}
        self._inflight_generations: set[str] = set()
        self._active_generations = 0
        self._accepting_generations = False
        self._retention_cache: tuple[float, dict[str, Any]] | None = None
        self._retention_lock = asyncio.Lock()
        self._base_export_lock = asyncio.Lock()
        self._pending_generation_lock = asyncio.Lock()
        self._welcome_image_lock = asyncio.Lock()
        self._welcome_image_token: str | None = None
        self._main_menu_image_lock = asyncio.Lock()
        self._main_menu_image_token: str | None = None
        self._balance_image_lock = asyncio.Lock()
        self._balance_image_token: str | None = None
        self._referral_image_lock = asyncio.Lock()
        self._referral_image_token: str | None = None
        self._support_image_lock = asyncio.Lock()
        self._support_image_token: str | None = None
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
        self._recent_channel_post_codes: dict[int, str] = {}

    async def start(self) -> None:
        if self._generation_workers:
            return
        self._accepting_generations = True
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
        task = asyncio.create_task(
            self._partner_daily_bonus_loop(),
            name="partner-daily-generation-bonus",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        compensation_task = asyncio.create_task(
            self._photo_dislike_notification_loop(),
            name="photo-dislike-notifications",
        )
        self._background_tasks.add(compensation_task)
        compensation_task.add_done_callback(self._background_tasks.discard)
        delivery_recovery_task = asyncio.create_task(
            self._delivered_generation_recovery_loop(),
            name="delivered-generation-recovery",
        )
        self._background_tasks.add(delivery_recovery_task)
        delivery_recovery_task.add_done_callback(self._background_tasks.discard)
        if self.marketing is not None:
            reminder_task = asyncio.create_task(
                self._free_result_reminder_loop(), name='free-result-reminders',
            )
            self._background_tasks.add(reminder_task)
            reminder_task.add_done_callback(self._background_tasks.discard)

    async def _delivered_generation_recovery_loop(self) -> None:
        while True:
            try:
                for generation_id, due_at in list(self._unsettled_deliveries.items()):
                    if generation_id in self._inflight_generations:
                        continue
                    await self._complete_delivered_generation(
                        generation_id, reminder_due_at=due_at,
                    )
                await self.db.recover_delivered_generations(
                    exclude_generation_ids=frozenset(self._inflight_generations),
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not settle delivered generations; receipts retained")
            try:
                for generation_id, (error, error_code) in list(self._unsettled_failures.items()):
                    if generation_id in self._inflight_generations:
                        continue
                    await self._complete_failed_generation(
                        generation_id, error, error_code=error_code,
                    )
                await self.db.recover_failed_generations(
                    exclude_generation_ids=frozenset(self._inflight_generations),
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not settle failed generations; refund receipts retained")
            try:
                compensated = await self.db.compensate_unconfirmed_generations(
                    exclude_generation_ids=frozenset(self._inflight_generations),
                )
                if compensated:
                    log.info('Compensated %s unconfirmed image deliveries', compensated)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Could not compensate unconfirmed deliveries; intents retained')
            await asyncio.sleep(30)

    async def _free_result_reminder_loop(self) -> None:
        while True:
            try:
                await self._send_due_free_result_reminders()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Free result reminder check failed')
            await asyncio.sleep(30)

    async def _send_due_free_result_reminders(self) -> None:
        if self.marketing is None:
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
                    await self.db.finish_free_result_reminder(user_id, 'failed', 'unknown_theme')
                    continue
                text_only = theme in {'group_photo', 'reference_photo'}
                message = (
                    '🎁 **Хотите создать ещё?**\n\n'
                    f'Вы уже создавали фото в категории «{THEMES[theme][0]}». '
                    + ('Создайте новое совместное фото!\n\n' if theme == 'group_photo'
                       else 'Создайте новое фото по референсу!\n\n' if text_only
                       else 'Посмотрите, какой ещё вариант можно получить 👆\n\n')
                    + f'**{STARTER_PACKAGE.label}.** Начислим автоматически сразу после оплаты.'
                )
                if text_only:
                    await self.marketing.send_message(user_id, message, free_result_reminder_keyboard())
                else:
                    token = await self.examples.token(theme)
                    await self.marketing.send_image_token(
                        user_id, token, message, free_result_reminder_keyboard(),
                    )
                await self.db.finish_free_result_reminder(user_id, 'sent')
            except MarketingOptedOut:
                await self.db.finish_free_result_reminder(user_id, 'skipped', 'marketing_opt_out')
            except MaxAPIError as exc:
                code = f'http_{exc.status}'
                if exc.status == 429 and int(reminder['attempts']) < 3:
                    await self.db.retry_free_result_reminder(user_id, int(time.time()) + 600, code)
                else:
                    await self.db.finish_free_result_reminder(
                        user_id, 'unavailable' if exc.status == 403 else 'failed', code,
                    )
            except Exception:
                # A timeout may follow an accepted POST. Do not replay ambiguous sends.
                log.warning('Reminder delivery not confirmed; automatic resend disabled')
                await self.db.finish_free_result_reminder(user_id, 'failed', 'delivery_outcome_unknown')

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
                    await self._complete_failed_generation(
                        job.generation_id, "Generation queue stopped",
                        error_code="GenerationQueueStopped", max_attempts=1,
                    )
            finally:
                self._generation_queue.task_done()

        workers = list(self._generation_workers)
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self._generation_workers.clear()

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
        except MaxAPIError as exc:
            if exc.status == 429:
                state = 'retry'
            elif 400 <= exc.status < 500 and exc.status not in {408, 409}:
                state = 'unavailable'
            else:
                state = 'unknown'
            await self.db.finish_photo_dislike_notification(
                user_id, claim_key, state, f'HTTP_{exc.status}',
            )
            return
        except aiohttp.ClientConnectorError:
            await self.db.finish_photo_dislike_notification(
                user_id, claim_key, 'retry', 'ClientConnectorError',
            )
            return
        except asyncio.CancelledError:
            # The durable sending claim excludes retries even if cancellation
            # interrupts cleanup. Startup classifies it as an unknown send.
            raise
        except Exception as exc:
            await self.db.finish_photo_dislike_notification(
                user_id, claim_key, 'unknown', type(exc).__name__,
            )
            return
        await self.db.mark_photo_dislike_notified(user_id, claim_key)

    async def _photo_dislike_notification_loop(self) -> None:
        while True:
            try:
                for claim in await self.db.pending_photo_dislike_notifications():
                    try:
                        await self._send_photo_dislike_notification(
                            int(claim["user_id"]),
                            str(claim["claim_key"]),
                            int(claim["amount"]),
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception(
                            "Could not notify photo-dislike bonus for user %s",
                            claim["user_id"],
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not process photo-dislike notifications")
            await asyncio.sleep(30)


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

    async def _generation_worker(self, worker_number: int) -> None:
        while True:
            job = await self._generation_queue.get()
            self._active_generations += 1
            try:
                if job.theme == '_channel_post_draft':
                    await self._process_channel_post_draft(job)
                else:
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
            except asyncio.CancelledError:
                if job.generation_id:
                    due_at = self._unsettled_deliveries.get(job.generation_id)
                    if due_at is not None:
                        await self._complete_delivered_generation(
                            job.generation_id, reminder_due_at=due_at,
                        )
                    else:
                        await self._complete_failed_generation(
                            job.generation_id, "Generation worker stopped",
                            error_code="GenerationWorkerStopped", max_attempts=1,
                        )
                raise
            except Exception:
                log.exception(
                    "Unhandled error in generation worker %s", worker_number
                )
            finally:
                self._active_generations -= 1
                self._generation_queue.task_done()


    async def handle_update(self, update: dict[str, Any]) -> None:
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
                await self._handle_message(update, fingerprint)
            elif update_type == "message_callback":
                await self._handle_callback(update, event_key=fingerprint)
            elif update_type in {"bot_added", "bot_removed"}:
                log.info(
                    "Channel/chat discovery event: type=%s chat_id=%s is_channel=%s",
                    update_type,
                    update.get("chat_id"),
                    update.get("is_channel"),
                )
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

    async def _start_partner_program(
        self, user_id: int, payload: Any, *, source: str, event_key: str,
    ) -> bool:
        now = time.monotonic()
        previous = self._recent_start_sends.get(user_id)
        other = 'message_created' if source == 'bot_started' else 'bot_started'
        # MAX may pair a deep-link event with /start without the payload.
        if payload is None:
            if (previous and previous[1].startswith(other + ':partner:')
                    and now - previous[0] < 3.0):
                self._recent_start_sends[user_id] = (now, 'paired_partner')
                return True
            return False
        if not isinstance(payload, str):
            return False
        value = payload.strip().lower()
        code = partner_recruit_code(value)
        if value != PARTNER_PROGRAM_PAYLOAD and code is None:
            return False
        if code is not None:
            # Attach before overview creates the partner's first promotion link.
            # The existing first-recruiter/active-partner protections stay intact.
            await self.db.record_partner_recruit_visit(event_key, user_id, code)
        status = await self.db.open_partner_link_access(user_id, code)
        if status not in {'created', 'existing'}:
            return False
        if (previous and previous[1] == other + ':partner:' + value
                and now - previous[0] < 3.0):
            self._recent_start_sends[user_id] = (now, 'paired_partner')
            return True
        self._recent_start_sends[user_id] = (now, source + ':partner:' + value)
        if len(self._recent_start_sends) > 5000:
            self._recent_start_sends = {
                uid: item for uid, item in self._recent_start_sends.items()
                if now - item[0] < 30.0
            }
        if self.payments is not None:
            await self.db.cancel_purchase_session(user_id)
        await self.db.set_state(user_id, None)
        await self.db.clear_pending_photo(user_id)
        await self.partners.overview(user_id)
        return True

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
        await self.db.cancel_partner_link_session(user_id)
        if await self._start_partner_program(user_id, payload, source='bot_started', event_key=event_key):
            return
        if post_code is not None:
            await self._start_channel_post_recreation(
                user_id, post_code, source='bot_started', event_key=event_key
            )
            return
        await self._send_welcome(user_id, source="bot_started", is_new_user=new_user)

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
            await self.db.cancel_partner_link_session(user_id)
            if await self._start_partner_program(user_id, payload, source='message_created', event_key=event_key):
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
            await self._send_welcome(user_id, source="message_created", is_new_user=new_user)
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
        if text.lower() == "/stat_tariffs":
            await self._send_tariff_conversion_stats(user_id)
            return
        if text.lower() == '/stat_reminders':
            await self._send_reminder_stats(user_id)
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
            if user_id != MOM_POST_USER_ID or text.lower() != '/get':
                await self._begin_partner_creative(user_id)
                return
            running = self._get_post_tasks.get(user_id)
            if running is not None and not running.done():
                await self.max.send_message(
                    user_id, "Предыдущий пост ещё создаётся. Дождитесь его отправки."
                )
                return
            usage_date = datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
            if not await self.db.reserve_partner_get(user_id, usage_date):
                await self.max.send_message(
                    user_id,
                    "Сегодня лимит команды /get исчерпан. Можно создать не более "
                    "10 постов в день. Следующий пост — после 00:00 по Москве.",
                )
                return
            task = asyncio.create_task(
                self._send_mom_post(user_id),
                name=f"get-promo-post-{user_id}",
            )
            self._get_post_tasks[user_id] = task
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
            task.add_done_callback(
                lambda completed, owner=user_id: self._clear_get_post_task(owner, completed)
            )
            return

        user = await self.db.get_user(user_id)
        if user is not None and (
            str(user['state']).startswith('awaiting_video_')
            or user['selected_theme'] == 'animate_photo'
        ):
            await self._show_themes(user_id)
            return
        if user is None:
            return
        if user['state'] == PARTNER_CREATIVE_STATE:
            await self._start_partner_creative(user_id, text)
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
        if user['selected_theme'] == 'group_photo' and user['state'] in {
            'awaiting_group_description', 'awaiting_group_photos', 'awaiting_subscription_after_photo'
        }:
            await self.db.migrate_legacy_group_draft(user_id)
            user = await self.db.get_user(user_id)
        photo_urls = self._photo_urls(body.get("attachments") or [])
        collecting_photosession = (
            user['selected_theme'] == 'photosession'
            and user['state'] in {'awaiting_photosession_description',
                                  'awaiting_photosession_photos', 'awaiting_photo'}
        )
        if len(photo_urls) > 1 and user['selected_theme'] != 'group_photo' and not collecting_photosession:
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
                'Для фото из нескольких снимков нажмите «📸 Создать», '
                'опишите результат и загрузите фотографии.',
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
        if user["state"] == "awaiting_custom_description" and text:
            await self.db.set_state(user_id, "awaiting_photo", "custom", text[:1000])
            await self._send_creation_message(
                user_id,
                "**✍️ Описание принято!**\n\n" + SEND_PHOTO,
                creation_back_keyboard(),
            )
            return
        if user['state'] in {'awaiting_photosession_description', 'awaiting_photosession_photos'} and text:
            async with self._pending_generation_lock:
                current = await self.db.get_user(user_id)
                if (current is None or current['selected_theme'] != 'photosession'
                        or current['state'] not in {'awaiting_photosession_description',
                                                    'awaiting_photosession_photos'}):
                    return
                if not await self.db.set_photosession_description(user_id, text.strip()):
                    return
            user = await self.db.get_user(user_id)
            if not photo_urls:
                if await self.db.photosession_photo_urls(user_id):
                    await self._finish_photosession(user_id)
                else:
                    await self._send_photosession_progress(user_id, description_saved=True)
                return
            # Keep the caption with the same reference batch; output is checked before delivery.
            collecting_photosession = True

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
        if collecting_photosession and photo_urls:
            photo_urls = list(dict.fromkeys(photo_urls))
            if len(photo_urls) > 4:
                await self._send_creation_message(
                    user_id, '**Максимум 4 фотографии в одном сообщении.** '
                    'Эти фотографии не приняты. Пришлите одно фото или до 4 снимков вместе.',
                    photosession_photos_keyboard(),
                )
                return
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
        if collecting_photosession and photo_urls:
            # A message is one reference batch. Separate uploads replace it;
            # they can never silently turn an ordinary portrait into a group.
            async with self._pending_generation_lock:
                if not await self.db.replace_photosession_inputs(user_id, photo_urls):
                    return
            await self._finish_photosession(user_id)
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
                f"Позиция: **{position}**. Впереди — создание фотографии. "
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
                await main_menu_for_user(self.db, user_id),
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
        elif user['state'] == 'awaiting_photosession_photos':
            await self._send_photosession_progress(user_id)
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
        else:
            await self.max.send_message(
                user_id,
                "Выберите нужное действие с помощью кнопок ниже 👇",
                await main_menu_for_user(self.db, user_id),
            )

    async def _photo_retry_keyboard(self, user_id: int, state: Any) -> list[dict[str, Any]]:
        if state in {'awaiting_photosession_description', 'awaiting_photosession_photos'}:
            return photosession_photos_keyboard()
        if state == 'awaiting_group_photos':
            return group_photo_progress_keyboard()
        if state in {'awaiting_channel_post_photo', 'awaiting_channel_recreation_photo'}:
            return return_to_main_menu_keyboard()
        return await main_menu_for_user(self.db, user_id)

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
            "Сделано в [Пикси | AI фотосессии]" in normalized_text
            or "Сделано в Пикси | AI фотосессии" in normalized_text
            or "Оплата прошла успешно!" in normalized_text
        )
        if protected_text or payload.startswith(('post:', 'kras:', 'kras2:', 'oct08:', 'music_bonus:')):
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
        if not isinstance(response, dict):
            return None
        envelope = response.get('message')
        message = envelope if isinstance(envelope, dict) else response
        body = message.get("body")
        message_id = body.get("mid") if isinstance(body, dict) else None
        if isinstance(message_id, str) and message_id and len(message_id) <= 512:
            return message_id
        return None

    async def _delete_message_safely(
        self, message_id: str, *, user_id: int, context: str
    ) -> None:
        try:
            if await self.db.is_message_protected(message_id, user_id):
                return
            deleted = await self.max.delete_message(message_id)
            if not deleted:
                log.warning("MAX did not delete %s message %s", context, message_id)
        except MaxAPIError as exc:
            if exc.status not in (403, 404):
                log.exception("Failed to delete %s message %s", context, message_id)
                return
            # MAX refuses to delete messages that are too old or already gone.
            # Nothing can be done about it, so this is not an error.
            log.info(
                "MAX refused to delete %s message %s: %s %s",
                context, message_id, exc.status, exc.code,
            )
        except Exception:
            # The requested next step has already succeeded. Cleanup is optional
            # and must never turn navigation into an error for the user.
            log.exception("Failed to delete %s message %s", context, message_id)

    def _schedule_message_deletion(
        self, message_id: str, *, user_id: int, context: str
    ) -> None:
        task = asyncio.create_task(
            self._delete_message_safely(message_id, user_id=user_id, context=context),
            name="delete-message",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _remember_creation_message(self, user_id: int, response: Any) -> None:
        message_id = self._sent_message_id(response)
        if message_id is None:
            return
        self._creation_message_ids[user_id] = message_id
        try:
            # Keep instructions in chat, including after later button presses
            # and process restarts. Reuse the navigation protection ledger.
            await self.db.protect_message(message_id, user_id, kind="creation_step")
        except Exception:
            # Sending already succeeded; never replay it for failed bookkeeping.
            log.exception("Could not protect creation step message %s", message_id)

    async def _clear_creation_message(self, user_id: int) -> None:
        # Clear tracking only. Previous instructions remain in the chat.
        self._creation_message_ids.pop(user_id, None)

    async def _send_creation_message(
        self,
        user_id: int,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        *,
        disable_link_preview: bool = True,
    ) -> dict[str, Any]:
        response = await self.max.send_message(
            user_id,
            text,
            attachments,
            disable_link_preview=disable_link_preview,
        )
        await self._remember_creation_message(user_id, response)
        return response


    async def _get_payment_help_video_token(self) -> str:
        if self._payment_help_video_token is not None:
            return self._payment_help_video_token
        async with self._payment_help_video_lock:
            if self._payment_help_video_token is None:
                if not PAYMENT_HELP_VIDEO_PATH.is_file():
                    raise FileNotFoundError("Packaged payment help video is unavailable")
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
            except MaxAPIError:
                # A cached upload token may expire. Refresh it once.
                self._payment_help_video_token = None
                token = await self._get_payment_help_video_token()
                response = await self.max.send_video_token(
                    user_id, token, PAYMENT_HELP_TEXT, buttons
                )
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
                if not PROMPT_HELP_VIDEO_PATH.is_file():
                    raise FileNotFoundError("Packaged prompt help video is unavailable")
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
            except MaxAPIError:
                self._prompt_help_video_token = None
                token = await self._get_prompt_help_video_token()
                response = await self.max.send_video_token(
                    user_id, token, PROMPT_HELP_TEXT, buttons
                )
        except Exception:
            log.exception("Could not send prompt help video to user %s", user_id)
            response = await self.max.send_message(user_id, PROMPT_HELP_TEXT, buttons)
        if message_id := self._sent_message_id(response):
            await self.db.protect_message(message_id, user_id, kind="prompt_help")

    async def _handle_callback(self, update: dict[str, Any], *, event_key: str | None = None) -> None:
        callback = update.get("callback") or {}
        user = callback.get("user") or {}
        raw_user_id = user.get("user_id")
        if raw_user_id is None:
            log.info("Ignoring message_callback update without a user_id")
            return
        user_id = int(raw_user_id)
        payload = callback.get("payload") or ""
        # Retired buttons in previously delivered messages only open the menu.
        if payload == "marketing:unsubscribe":
            payload = "main_menu"
        if payload.startswith((
            "video_duration:", "video_quality:", "video_audio:", "video_description:",
        )) or payload in {"animate_photo", "theme:animate_photo", "category:animate_photo"}:
            payload = "create_card"
        source_message_id = self._callback_message_id_to_cleanup(update, payload)
        if source_message_id == self._creation_message_ids.get(user_id):
            source_message_id = None
        source_text = str(((update.get("message") or {}).get("body") or {}).get("text") or "").lower()
        preserve_queue_notice = (
            payload == "main_menu"
            and "поставлен" in source_text
            and "очеред" in source_text
        )
        preserve_roles_broadcast = (
            payload == "create_card"
            and "кем сегодня станет герой вашей открытки?" in source_text
        )
        if source_message_id is not None:
            try:
                if await self.db.is_message_protected(source_message_id, user_id):
                    source_message_id = None
            except Exception:
                # Cleanup is cosmetic. If protection lookup is unavailable, keep
                # the source message rather than risk deleting a finished image.
                log.exception(
                    "Could not verify protected callback message %s",
                    source_message_id,
                )
                source_message_id = None
        menu_navigation = (
            payload in {"create_card", "balance", "referral", "main_menu", "creation_back", "support"}
            or payload in {'partner', 'partner:new', 'partner:creative', 'partner:get',
                           'partner:team', 'partner:withdraw'}
            or payload.startswith(("category:", "theme:", "partner:link:", "partner:page:"))
        )
        preserve_bonus_offer = payload.startswith('bonus:')
        callback_id = callback.get("callback_id")
        if (menu_navigation or preserve_bonus_offer or payload in {'support:how_pay', 'support:how_prompt', 'support:subscription_charge', 'support:paid_quality', 'support:referral_bonus'}) and source_message_id and callback_id:
            tap_key = (user_id, source_message_id, payload)
            now = time.monotonic()
            if now - self._recent_menu_taps.get(tap_key, -100.0) < 5.0:
                await self.max.answer_callback(str(callback_id), user_id=user_id)
                return
            self._recent_menu_taps[tap_key] = now
            if len(self._recent_menu_taps) > 5000:
                self._recent_menu_taps = {
                    key: timestamp for key, timestamp in self._recent_menu_taps.items()
                    if now - timestamp < 30.0
                }
        await self.db.upsert_user(
            user_id,
            user.get("first_name") or user.get("name"),
            user.get("username"),
            startup_bonus=True,
        )

        edit_token = None
        if (
            menu_navigation
            and payload != 'main_menu'
            and not preserve_roles_broadcast
            and source_message_id
            and callback_id
        ):
            edit_token = self.max.begin_callback_menu_edit(
                str(callback_id), user_id, source_message_id
            )
        elif callback_id:
            notification = "Проверяю…" if payload in {
                "check_subscription", "chud:check", "kras:check", "kras2:check",
                "ugolok:check", "oct08:check", "ideas:check", MUSIC_BONUS_CALLBACK,
            } or payload.startswith('bonus:check:') else "Готово"
            try:
                await self.max.answer_callback(str(callback_id), notification, user_id=user_id)
            except Exception:
                log.exception("Failed to answer callback")

        if payload != 'partner:new':
            await self.db.cancel_partner_link_session(user_id)
        if menu_navigation and payload not in {'partner:creative', 'partner:get'}:
            await self._cancel_partner_creative_input(user_id)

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
        elif payload == MUSIC_BONUS_CALLBACK:
            await check_music_channel_subscription(self, user_id)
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
            await self._publish_channel_post(user_id, payload.rsplit(':', 1)[-1])
        elif payload.startswith('post:retry:'):
            await self._retry_channel_post(user_id, payload.rsplit(':', 1)[-1])
        elif payload == "balance":
            await self._send_balance(user_id)
        elif payload == "referral":
            await self._send_referral(user_id)
        elif payload == 'main_menu':
            await self.db.set_state(user_id, None)
            await self._send_main_menu(user_id)
        elif payload == 'creation_back':
            await self._creation_back(user_id)
        elif payload == 'group_photo:done':
            await self.db.migrate_legacy_group_draft(user_id)
            current = await self.db.get_user(user_id)
            if current is not None and current['selected_theme'] == 'photosession':
                await self._finish_photosession(user_id)
            else:
                await self._show_themes(user_id)
        elif payload in {'photosession:done', 'photosession:retry'}:
            await self._finish_photosession(user_id)
        elif payload == 'partner':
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
                await self.partners.my_links(user_id, int(page))
        elif payload == 'buy_generations':
            if self.payments is not None:
                await self.payments.show_packages(user_id)
            else:
                await self.max.send_message(user_id, f'Купить генерации можно у [менеджера]({MANAGER_URL}).')
        elif payload == 'buy_cancel':
            await self.db.cancel_purchase_session(user_id)
            await self._send_balance(user_id)
        elif payload == 'buy_no_email' and self.payments is not None:
            await self.payments.use_no_email(user_id)
        elif self.payments is not None and payload.startswith(('buy_package:', 'buy_accept:', 'buy_email:')):
            action, _, raw_quantity = payload.partition(':')
            quantity_text, _, price_text = raw_quantity.partition(':')
            if quantity_text.isdigit():
                quantity = int(quantity_text)
                if action == 'buy_package':
                    await self.payments.show_consent(user_id, quantity)
                else:
                    await self.payments.request_email(
                        user_id, quantity, int(price_text) if price_text.isdigit() else None,
                        force_prompt=action == 'buy_email',
                    )
        elif self.payments is not None and payload.startswith('pay_check:'):
            await self.payments.check_order(payload.partition(':')[2], user_id)
        elif payload.startswith("category:"):
            await self._show_theme_category(user_id, payload.partition(":")[2])
        elif payload.startswith("theme:"):
            theme = payload.partition(":")[2]
            await self._select_theme(user_id, theme)

        edited_menu = edit_token is not None and self.max.callback_menu_edit_used()
        if edit_token is not None:
            if not edited_menu:
                try:
                    await self.max.answer_callback(str(callback_id), user_id=user_id)
                except Exception:
                    log.info("Could not acknowledge an already processed menu callback")
            self.max.end_callback_menu_edit(edit_token)
        if edited_menu and source_message_id is not None:
            await self._remember_menu_id(user_id, source_message_id)
        elif source_message_id is not None and not (
            preserve_queue_notice or preserve_roles_broadcast or preserve_bonus_offer
        ):
            self._schedule_message_deletion(
                source_message_id, user_id=user_id, context="callback source"
            )

    async def _remember_menu_id(self, user_id: int, message_id: str) -> None:
        if self._menu_message_ids.get(user_id) != message_id:
            self._menu_message_ids[user_id] = message_id
            try:
                await self.db.save_menu_message_id(user_id, message_id)
            except Exception:
                # The user has already received the menu; bookkeeping must not
                # turn a successful navigation into a webhook retry.
                log.exception("Could not save latest menu message for user %s", user_id)

    async def _send_welcome(
        self, user_id: int, *, source: str = "message_created", is_new_user: bool = False,
    ) -> None:
        now = time.monotonic()
        recent = self._recent_start_sends.get(user_id)
        # MAX may report one opening as both bot_started and /start. Coalesce
        # those paired events, but never suppress a second explicit /start.
        if recent and recent[1] not in {source, "paired"} and now - recent[0] < 3.0:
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
        welcome = WELCOME
        previous_id = self._menu_message_ids.get(user_id)
        buttons = (
            begin_keyboard() if is_new_user else
            await main_menu_for_user(self.db, user_id, can_create_post=self._can_create_channel_post(user_id))
        )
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
                        previous_id, user_id=user_id, context="previous main menu"
                    )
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
                        previous_id, user_id=user_id, context="previous main menu"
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

    async def _send_main_menu(self, user_id: int) -> None:
        try:
            token = await self._get_main_menu_image_token()
            response = await self.max.send_image_token(
                user_id, token, 'Выберите действие 👇',
                await main_menu_for_user(self.db, user_id, can_create_post=self._can_create_channel_post(user_id))
            )
            if message_id := self._sent_message_id(response):
                await self._remember_menu_id(user_id, message_id)
        except Exception:
            self._main_menu_image_token = None
            log.exception('Failed to send main menu image to user %s', user_id)
            response = await self.max.send_message(
                user_id, 'Выберите действие 👇',
                await main_menu_for_user(self.db, user_id, can_create_post=self._can_create_channel_post(user_id))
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
                await main_menu_for_user(self.db, user_id),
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
        if (pending is not None and pending['selected_theme'] == 'group_photo'
                and pending['state'] == 'awaiting_subscription_after_photo'):
            await self.db.migrate_legacy_group_draft(user_id)
            pending = await self.db.get_user(user_id)
        if (pending is not None and pending['selected_theme'] == 'photosession'
                and pending['state'] in {'awaiting_photosession_description', 'awaiting_photosession_photos'}):
            return await self._prepare_photosession_generation(
                user_id, subscription_confirmed=subscription_confirmed,
            )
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
            photosession_urls: tuple[str, ...] = ()
            reference_photo_urls: tuple[str, ...] = ()
            job_description = pending['custom_description']
            if theme == 'photosession':
                photosession_urls = tuple(await self.db.photosession_photo_urls(user_id))
            if theme == 'reference_photo':
                reference_options = self._reference_options(job_description)
                if reference_options is None:
                    await self.db.set_state(user_id, None)
                    return partial(self.max.send_message,
                        user_id,
                        'Не удалось восстановить референс. Выберите «По референсу» '
                        'и отправьте фотографии заново.',
                        await main_menu_for_user(self.db, user_id),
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
                    photo_urls=photosession_urls or group_photo_urls or reference_photo_urls,
                    variation_index=variation_index,
                )
            )
            if position is None:
                refunded = await self._complete_failed_generation(
                    generation_id, "Generation queue is full or unavailable",
                    error_code="GenerationQueueUnavailable",
                )
                if theme == 'group_photo':
                    await self.db.set_pending_group_photo(user_id)
                elif theme == 'photosession':
                    await self.db.restore_pending_photosession(
                        user_id, str(pending["pending_photo_url"])
                    )
                else:
                    await self.db.set_pending_photo(
                        user_id, str(pending["pending_photo_url"])
                    )
                return partial(self.max.send_message,
                    user_id,
                    "Очередь сейчас недоступна. Фото сохранено. "
                    + ("Генерация возвращена на баланс. " if refunded else
                       "Возврат генерации будет завершён автоматически. ")
                    + "Попробуйте снова немного позже.",
                    retry_keyboard,
                )
            if theme in {'group_photo', 'photosession'}:
                await self.db.clear_group_photo_inputs(user_id)
            queued_message = (
                f"**✅ Фото принято и поставлено в очередь.**\n\n"
                + (
                    f"Списано: **{cost} {self._generation_balance_word(cost)} "
                    "с баланса**.\n"
                    if theme == 'group_photo' else ''
                )
                + f"Позиция: **{position}**. Впереди — создание "
                + ("изображения по референсу. " if theme == 'reference_photo'
                   else "фотографии. ")
                + "Готовое изображение придёт автоматически."
                + QUEUE_MAIN_MENU_HINT
            )
            return partial(self.max.send_message,
                user_id,
                queued_message if theme == 'group_photo' else (
                    SUBSCRIPTION_CONFIRMED_GENERATION if subscription_confirmed
                    else queued_message
                ),
                return_to_main_menu_keyboard(),
            )
        return partial(self.max.send_message,
            user_id,
            "Фото уже передано на генерацию или отсутствует. Выберите тему и отправьте фото для новой фотографии 👇",
            await main_menu_for_user(self.db, user_id),
        )

    async def _send_photosession_progress(self, user_id: int, *, description_saved: bool = False) -> None:
        user = await self.db.get_user(user_id)
        if user is None:
            return
        count = len(await self.db.photosession_photo_urls(user_id))
        if user['state'] == 'awaiting_photosession_description':
            text = ('**✅ Фотографии приняты!**\n\n' if count > 1 else '**✅ Фото принято!**\n\n')
            text += 'Теперь отправьте описание или готовый промпт для фотосессии.'
        else:
            text = ('😎 **Описание фотосессии принято!**\n\n' if description_saved else '')
            text += SEND_PHOTOSESSION_PHOTO
        await self._send_creation_message(user_id, text, photosession_photos_keyboard())

    async def _finish_photosession(self, user_id: int) -> None:
        # Automatic intake and legacy callbacks share one reservation path.
        async with self._pending_generation_lock:
            notify = await self._prepare_photosession_generation(user_id)
        await notify()

    async def _prepare_photosession_generation(
        self, user_id: int, *, subscription_confirmed: bool = False,
    ) -> Callable[[], Awaitable[Any]]:
        """Freeze one message's references under the reservation lock; defer MAX."""
        user = await self.db.get_user(user_id)
        if user is not None and user['selected_theme'] == 'photosession':
            if user['state'] == 'awaiting_photosession_description':
                return partial(self._send_photosession_progress, user_id)
            if user['state'] == 'awaiting_photosession_photos':
                if not await self.db.photosession_photo_urls(user_id):
                    return partial(self._send_photosession_progress, user_id)
                if not self._accepting_generations or self._generation_queue.full():
                    return partial(self.max.send_message, user_id,
                        'Очередь сейчас недоступна. Фото сохранено — попробуйте позже.',
                        photosession_retry_keyboard())
                if not await self.db.prepare_photosession_references(user_id):
                    return partial(self._send_photosession_progress, user_id)
                user = await self.db.get_user(user_id)
            if user['state'] == 'awaiting_subscription_after_photo':
                if getattr(self.settings, 'subscription_required', True) and not subscription_confirmed:
                    return partial(self.max.send_message, user_id, SUBSCRIPTION_AFTER_PHOTO,
                                   subscription_keyboard())
                return await self._prepare_pending_generation(
                    user_id, subscription_confirmed=subscription_confirmed,
                )
        return partial(self.max.send_message, user_id,
            'Фото уже передано на создание. Для новой фотосессии нажмите «Создать».',
            return_to_main_menu_keyboard())

    async def _finish_group_photos(self, user_id: int) -> None:
        # Compatibility for old buttons; all new work uses the unified one-credit flow.
        await self.db.migrate_legacy_group_draft(user_id)
        await self._finish_photosession(user_id)

    async def _show_themes(self, user_id: int) -> None:
        if self.payments is not None:
            await self.db.cancel_purchase_session(user_id)
        await self.db.clear_pending_photo(user_id)
        await self._select_theme(user_id, 'photosession')

    async def _creation_back(self, user_id: int) -> None:
        if (
            await self.db.has_processing_generation(user_id)
        ):
            await self.max.send_message(
                user_id,
                "✅ В данный момент у вас уже запущена активная генерация, "
                "скоро она будет готова, но вы можете создать новую фотографию или фото",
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
        if (
            user is not None
            and user['selected_theme'] == 'photosession'
            and user['state'] == 'awaiting_photosession_description'
        ):
            await self.db.set_state(user_id, None)
            await self._send_main_menu(user_id)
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
        await self._show_themes(user_id)


    async def _select_theme(self, user_id: int, theme: str) -> None:
        if theme == 'group_photo':
            theme = 'photosession'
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
        if int(user["balance"]) < 1 and (int(user["subscription_bonus_claimed"]) == 1 or not getattr(self.settings, "subscription_required", True)):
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
                user_id, GROUP_PHOTO_DESCRIPTION, creation_back_keyboard()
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
                user_id, REFERENCE_PHOTO_UPLOAD, creation_back_keyboard()
            )
        elif theme == "custom":
            await self.db.set_state(user_id, "awaiting_custom_description", theme)
            await self._send_theme_example(
                user_id,
                theme,
                CUSTOM_DESCRIPTION,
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

    async def _send_theme_example(self, user_id: int, theme: str, caption: str) -> None:
        try:
            token = await self.examples.token(theme)
            response = await self.max.send_image_token(
                user_id, token, caption, creation_back_keyboard()
            )
            await self._remember_creation_message(user_id, response)
        except Exception:
            # Preview delivery must not block the photo/description workflow.
            # Do not generate a replacement on demand or charge the user.
            log.exception('Could not deliver fixed example for theme %s', theme)
            await self._send_creation_message(
                user_id, caption, creation_back_keyboard()
            )

    async def _show_theme_category(self, user_id: int, category: str) -> None:
        await self._show_themes(user_id)

    def _can_create_channel_post(self, user_id: int) -> bool:
        return bool(CHANNEL_POST_CHAT_ID) and user_id in getattr(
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

    @audited('image_generation')
    async def _process_channel_post_draft(self, job: GenerationJob) -> None:
        description = str(job.custom_description or '').strip()
        try:
            if job.photo_url:
                photo, content_type = await self.max.download_image(job.photo_url)
                result = await self.images.create_postcard(
                    photo, content_type, build_prompt('custom', description),
                    quality='high',
                )
            else:
                result = await self.images.generate_image(
                    'Create one polished finished image following this creative '
                    f'description exactly: {description}. Do not add unrequested '
                    'text, logos, watermarks, or extra people.',
                    quality='high', size=self.images.size,
                )
            await self._validate_generated_photo(result)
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
        except Exception:
            log.exception('Could not create channel post draft for user %s', job.user_id)
            await self.max.send_message(
                job.user_id,
                'Не удалось создать черновик. Генерации с баланса не списаны. '
                'Попробуйте снова позже.',
                return_to_main_menu_keyboard(),
            )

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

    @audited('channel_publication')
    async def _publish_channel_post(self, user_id: int, code: str) -> None:
        if not self._can_create_channel_post(user_id) or not CHANNEL_POST_CODE_RE.fullmatch(code):
            return
        row = await self.db.get_channel_post(code)
        if row is None or (
            int(row['creator_id']) != user_id and user_id not in self.settings.admin_ids
        ):
            await self.max.send_message(user_id, 'Этот черновик недоступен.')
            return
        if row['status'] != 'draft':
            await self.max.send_message(
                user_id,
                'Публикация уже выполнена или проверяется. Повторно не отправляю.',
            )
            return
        image_path = CHANNEL_POST_IMAGE_DIR / f'{code}.png'
        if not image_path.is_file():
            await self.max.send_message(user_id, 'Файл черновика не найден. Пост не опубликован.')
            return
        try:
            content = await asyncio.to_thread(image_path.read_bytes)
            await self._validate_generated_photo(content)
            token = await self.max.upload_image(content)
            me = await self.max.me()
            username = str(me.get('username') or 'se14274224_1_bot')
        except Exception:
            log.exception('Could not prepare channel post %s for publishing', code)
            await self.max.send_message(user_id, 'Не удалось подготовить пост. Попробуйте позже.')
            return
        if not await self.db.claim_channel_post_publish(code):
            await self.max.send_message(user_id, 'Пост уже публикуется или опубликован.')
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
                await main_menu_for_user(self.db, user_id, can_create_post=self._can_create_channel_post(user_id)),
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
        except Exception:
            log.exception('Could not record channel post generation %s', generation_id)
            refunded = await self._complete_failed_generation(
                generation_id, 'Channel post tracking unavailable',
                error_code='ChannelPostTrackingUnavailable',
            )
            await self.max.send_message(
                user_id, 'Не удалось принять фото. '
                + ('Генерация возвращена; попробуйте позже.' if refunded else
                   'Возврат генерации будет завершён автоматически.'),
                return_to_main_menu_keyboard(),
            )
            return
        position = self._enqueue_generation(GenerationJob(
            user_id=user_id, generation_id=generation_id, photo_url=photo_url,
            theme='custom', custom_description=str(row['description']),
            post_template_code=code,
        ))
        if position is None:
            refunded = await self._complete_failed_generation(
                generation_id, 'Channel post generation queue unavailable',
                error_code='ChannelPostQueueUnavailable',
            )
            await self.db.set_state(user_id, 'awaiting_channel_recreation_photo', None, code)
            await self.max.send_message(
                user_id, 'Очередь недоступна. '
                + ('Генерация возвращена; повторите фото позже.' if refunded else
                   'Возврат генерации будет завершён автоматически.'),
                return_to_main_menu_keyboard(),
            )
            return
        await self.max.send_message(
            user_id,
            f'**✅ Фото принято.** Позиция в очереди: **{position}**. '
            'Результат придёт автоматически.',
            return_to_main_menu_keyboard(),
        )

    async def _validate_generated_photo(self, result: bytes) -> None:
        if self.content_safety is None:
            raise ContentSafetyError('Generated photo moderation is unavailable')
        content_type = ('image/png' if result.startswith(b'\x89PNG') else
                        'image/webp' if result.startswith(b'RIFF') else 'image/jpeg')
        with audit_stage('output_photo'):
            try:
                decision = await self.content_safety.check_custom_restrictions_image(result, content_type)
            except ContentSafetyError:
                await audit_event('moderation_error', error_code='unavailable')
                raise
            await audit_event('output_rejected' if decision.blocked else 'output_allowed',
                              categories=decision.categories)
        if decision.blocked:
            raise PhotoSafetyRejected('Generated photo failed safety policy')

    @audited('image_generation')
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
        delivered = False
        delivery_attempted = False
        self._inflight_generations.add(generation_id)
        try:
            source_urls = photo_urls or (photo_url,)
            downloaded = await asyncio.gather(
                *(self.max.download_image(url) for url in source_urls)
            )
            photo, content_type = downloaded[0]
            analysis = (
                await self.images.analyze_photo(photo, content_type, theme)
                if theme in ANALYSIS_THEMES
                else None
            )
            if post_template_code is not None:
                if not CHANNEL_POST_CODE_RE.fullmatch(post_template_code):
                    raise ValueError('Invalid channel post template code')
                post = await self.db.get_channel_post(post_template_code)
                if post is None or post['status'] != 'published':
                    raise ValueError('Channel post template is unavailable')
                reference = await asyncio.to_thread(
                    (CHANNEL_POST_IMAGE_DIR / f'{post_template_code}.png').read_bytes
                )
                prompt = build_channel_post_recreation_prompt(str(post['description']))
            elif theme == 'reference_photo':
                if len(downloaded) != 2:
                    raise ValueError('A reference and an identity photo are required')
                prompt = build_reference_photo_prompt(custom_description or '')
            else:
                prompt = build_prompt(
                    'group_photo' if theme == 'photosession' and len(downloaded) > 1 else theme,
                    custom_description, analysis,
                    variation_index=variation_index,
                )
            quality = "medium"
            if post_template_code is not None:
                result = await self.images.create_postcard_multi(
                    [(reference, 'image/png'), (photo, content_type)],
                    prompt, quality=quality,
                )
            elif theme in {'group_photo', 'reference_photo'} or len(downloaded) > 1:
                result = await self.images.create_postcard_multi(
                    list(downloaded), prompt, quality=quality
                )
            else:
                result = await self.images.create_postcard(
                    photo, content_type, prompt, quality=quality
                )
            await self._validate_generated_photo(result)
            balance_note, result_keyboard = await self._result_balance_context(
                user_id
            )
            caption = await self._result_caption(theme, analysis, balance_note)
            reminder_due_at = int(time.time()) + FREE_RESULT_REMINDER_DELAY_SECONDS
            # Uploading bytes cannot deliver a message. Persist an uncertain
            # send only after upload succeeds, immediately before /messages.
            image_token = await self.max.upload_image(result)
            try:
                self.db.prepare_generation_delivery(
                    generation_id, free_reminder_due_at=reminder_due_at,
                )
            except Exception:
                # A partial file write still precedes any network send, so it
                # can be removed safely before the ordinary refund path.
                try:
                    self.db.cancel_generation_delivery(generation_id)
                except Exception:
                    # If the intent itself cannot be cleared, keep the debit
                    # held for reconciliation rather than claim a refund.
                    delivery_attempted = True
                    raise
                raise
            delivery_attempted = True
            try:
                response = await self.max.send_image_token(
                    user_id, image_token, caption, result_keyboard,
                )
            except MaxAPIError as exc:
                if 400 <= exc.status < 500 and exc.status not in {408, 409}:
                    self.db.cancel_generation_delivery(generation_id)
                    delivery_attempted = False
                raise
            except aiohttp.ClientConnectorError:
                # No connection means this POST did not reach MAX. It can be
                # refunded immediately, unlike a lost response after dispatch.
                self.db.cancel_generation_delivery(generation_id)
                delivery_attempted = False
                raise
            delivered = True
            self._unsettled_deliveries[generation_id] = reminder_due_at
            try:
                self.db.record_generation_delivery(
                    generation_id, free_reminder_due_at=reminder_due_at,
                )
            except Exception:
                # Still try database accounting if the data volume is impaired.
                # The accepted response must never enter the refund path.
                log.exception("Could not persist delivery receipt for generation %s", generation_id)
            result_message_id = self._sent_message_id(response)
            try:
                await audit_event('delivery_accepted', stage='delivery', message_id=result_message_id)
            except SafetyAuditError:
                log.error('Could not record accepted MAX delivery for generation %s', generation_id)
            if result_message_id is not None:
                try:
                    await self.db.protect_message(result_message_id, user_id)
                except Exception:
                    # The image is already delivered, so protection bookkeeping
                    # must not refund it or turn a successful generation into an
                    # error. Caption-based protection remains as a fallback.
                    log.exception(
                        "Could not persist generated result message %s",
                        result_message_id,
                    )
            referrer_id = await self._complete_delivered_generation(
                generation_id, reminder_due_at=reminder_due_at,
            )
            if referrer_id is not None:
                try:
                    await self.max.send_message(
                        referrer_id,
                        '**🎁 Вам начислена +1 генерация!**\n\n'
                        'Приглашённый друг использовал свою первую бесплатную бонусную генерацию и получил результат.',
                        await main_menu_for_user(self.db, referrer_id),
                    )
                except Exception:
                    log.exception('Failed to notify referrer %s', referrer_id)
        except (ContentSafetyError, SafetyAuditError) as exc:
            if delivered:
                log.exception("Post-delivery accounting failed for generation %s; no refund", generation_id)
                return
            if delivery_attempted:
                await self._report_unconfirmed_delivery(user_id, generation_id, error_code=type(exc).__name__)
                return
            refunded = await self._complete_failed_generation(generation_id,
                'Generated photo rejected by policy' if isinstance(exc, PhotoSafetyRejected)
                else 'Generated photo safety verification unavailable',
                error_code=type(exc).__name__)
            try:
                await self.max.send_message(
                    user_id,
                    ('⛔ Полученное фото не прошло проверку безопасности. '
                     'Попробуйте другое описание. ' if isinstance(exc, PhotoSafetyRejected)
                     else 'Не удалось завершить проверку безопасности фото. Попробуйте позже. ')
                    + ('Списанные генерации возвращены на ваш баланс.' if refunded else
                       'Возврат списанных генераций будет завершён автоматически.'),
                    await main_menu_for_user(self.db, user_id),
                )
            except Exception:
                log.warning('Could not report safety refund for generation %s', generation_id)
        except Exception as exc:
            if delivered:
                log.exception("Post-delivery accounting failed for generation %s; no refund", generation_id)
                return
            if delivery_attempted:
                await self._report_unconfirmed_delivery(user_id, generation_id, error_code=type(exc).__name__)
                return
            log.exception("Generation %s failed", generation_id)
            refunded = await self._complete_failed_generation(
                generation_id, str(exc) or type(exc).__name__,
                error_code=type(exc).__name__,
            )
            try:
                await self.max.send_message(
                    user_id,
                    (
                        "Не удалось создать или отправить совместное фото. "
                        "Все списанные генерации возвращены на ваш баланс — "
                        "попробуйте снова."
                        if theme == 'group_photo' else
                        "Не удалось создать фото по референсу. "
                        "Генерация возвращена на ваш баланс — попробуйте снова."
                        if theme == 'reference_photo' else
                        "Не удалось создать или отправить фотографию. "
                        "Генерация возвращена на ваш баланс — "
                        "нажмите «📸 Создать» и попробуйте снова."
                    ) if refunded else (
                        'Не удалось создать или отправить фотографию. '
                        'Возврат генерации будет завершён автоматически. '
                        'Попробуйте снова немного позже.'
                    ),
                    await main_menu_for_user(self.db, user_id),
                )
            except Exception:
                log.exception("Failed to report generation failure to user %s", user_id)
        finally:
            self._inflight_generations.discard(generation_id)

    async def _report_unconfirmed_delivery(
        self, user_id: int, generation_id: str, *, error_code: str | None = None,
    ) -> None:
        log.error("MAX delivery outcome unknown for generation %s; reconciliation required", generation_id)
        try:
            await audit_event('delivery_unconfirmed', stage='delivery', error_code=error_code)
        except SafetyAuditError:
            log.warning('Could not audit unconfirmed delivery; intent retained')
        try:
            await self.max.send_message(
                user_id,
                'Не удалось подтвердить доставку фотографии. '
                f'Если подтверждение не появится в течение {UNCONFIRMED_DELIVERY_GRACE_SECONDS // 60} минут, '
                'списанная генерация автоматически вернётся на баланс. '
                'Повторно отправлять этот запрос не нужно.',
                return_to_main_menu_keyboard(),
            )
        except Exception:
            log.warning("Could not report unconfirmed delivery for generation %s", generation_id)

    async def _complete_delivered_generation(
        self, generation_id: str, *, reminder_due_at: int,
    ) -> int | None:
        for attempt in range(3):
            try:
                referrer_id = await self.db.complete_generation(
                    generation_id, True, free_reminder_due_at=reminder_due_at,
                )
                self._unsettled_deliveries.pop(generation_id, None)
                return referrer_id
            except Exception:
                log.exception("Could not settle delivered generation %s (attempt %s)",
                              generation_id, attempt + 1)
                if attempt < 2:
                    await asyncio.sleep(0.25 * 2 ** attempt)
        # The durable receipt is retried by the background reconciliation loop
        # and on restart. Never resend the image or return its spent credit.
        return None

    async def _complete_failed_generation(
        self, generation_id: str, error: str, *, error_code: str, max_attempts: int = 3,
    ) -> bool:
        # Persist the refund before touching accounting, so a temporary DB
        # failure or cancellation cannot consume the worker's only retry.
        # The filesystem record contains a safe code, never exception content.
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', error_code):
            error_code = 'GenerationFailed'
        self._unsettled_failures[generation_id] = (error, error_code)
        try:
            if not self.db.record_generation_failure(generation_id, error_code=error_code):
                # An accepted or ambiguous send takes priority over a refund.
                self._unsettled_failures.pop(generation_id, None)
                return False
        except Exception:
            log.exception("Could not persist refund for generation %s", generation_id)
            # A write-only volume failure must not block a healthy accounting
            # database. A readable delivery receipt still takes precedence;
            # unreadable evidence must fail closed and retain the memory retry.
            try:
                receipt = self.db.generation_receipts.get(generation_id)
            except Exception:
                log.exception("Could not read delivery evidence for generation %s", generation_id)
                return False
            if receipt is not None and receipt.get('state', 'accepted') != 'refund':
                self._unsettled_failures.pop(generation_id, None)
                return False
        for attempt in range(max_attempts):
            try:
                await self.db.complete_generation(generation_id, False, error)
                self._unsettled_failures.pop(generation_id, None)
                return True
            except Exception:
                log.exception("Could not refund generation %s (attempt %s)",
                              generation_id, attempt + 1)
                if attempt < max_attempts - 1:
                    await asyncio.sleep(0.25 * 2 ** attempt)
        # Recovery retries this exact generation without resending or
        # regenerating the photo; complete_generation is idempotent.
        return False

    async def _result_caption(
        self,
        theme: str,
        analysis: dict[str, Any] | None = None,
        balance_note: str = "",
    ) -> str:
        analysis = analysis or {}
        if theme == "age_guess":
            age = int(analysis.get("age_estimate", 30))
            confidence = int(analysis.get("confidence", 65))
            explanation = str(analysis.get("explanation", "Визуальная оценка по фотографии."))
            heading = (
                f"**🎯 Нейросеть предполагает: {age} лет**\n"
                f"Вероятность версии: **{confidence}%**\n"
                f"{explanation}\n\n"
                "Это развлекательная визуальная оценка, а не достоверное определение возраста."
            )
        elif theme == "past_birth_guess":
            year = int(analysis["birth_year_estimate"])
            heading = (
                f"**📻 Нейросеть предполагает: {year} год рождения**\n\n"
                f"{analysis.get('explanation', '')}\n\n"
                "Это развлекательное предположение по внешности, а не достоверный год рождения. "
                "Расчёт предполагает, что фото сделано недавно; день рождения неизвестен."
            )
        elif theme == "archetype":
            visual_cues = "\n".join(
                f"• {item}" for item in analysis.get("visual_cues", [])
            )
            strengths = "\n".join(
                f"• {item}" for item in analysis.get("strengths", [])
            )
            heading = (
                f"**🧭 Архетип образа: {analysis.get('archetype', 'Творец')}**\n\n"
                f"**Общее впечатление:** {analysis.get('impression', 'Яркий творческий образ.')}\n\n"
                f"**Что подсказало этот образ:**\n{visual_cues}\n\n"
                f"**Сильные стороны образа:**\n{strengths}\n\n"
                f"**Стиль общения:** {analysis.get('communication_style', 'Открытый и выразительный.')}\n"
                f"**Подходящая атмосфера:** {analysis.get('atmosphere', 'Вдохновляющее пространство.')}\n\n"
                "Это творческая интерпретация внешнего образа, а не оценка реального характера."
            )
        elif theme == "profession_guess":
            heading = (
                f"**💼 Творческое предположение: {analysis.get('profession', 'творческий профессионал')}**\n\n"
                f"**Обстановка:** {analysis.get('environment', 'Современное рабочее пространство.')}\n"
                f"**Образ:** {analysis.get('outfit', 'Профессиональная одежда.')}\n"
                f"**Почему возникла эта версия:** {analysis.get('rationale', 'По общему впечатлению от фотографии.')}\n"
                f"**Вероятность версии:** {int(analysis.get('confidence', 60))}%\n\n"
                "Это развлекательная гипотеза, а не определение настоящей профессии."
            )
        elif theme == "gender_swap":
            target = analysis.get("target_presentation", "feminine")
            target_label = "женском" if target == "feminine" else "мужском"
            heading = (
                f"**🔄 Ваш образ в {target_label} стиле готов!**\n\n"
                "Это художественная версия внешности, а не вывод о гендерной идентичности."
            )
        elif theme in USSR_ROLE_DESCRIPTIONS:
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
        else:
            heading = "**🎉 Ваша фотосессия готова!**"

        me = await self.max.me()
        username = me.get("username")
        if username:
            credit = (
                f"✨ Сделано в [Пикси | AI фотосессии](https://max.ru/{username}) — "
                "попробуй со своим фото"
            )
        else:
            credit = "✨ Сделано в Пикси | AI фотосессии — попробуй со своим фото"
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
        self, user_id: int
    ) -> tuple[str, list[dict[str, Any]]]:
        user = await self.db.get_user(user_id)
        balance = int(user["balance"]) if user is not None else 0
        note = (
            f"💳 Осталось: **{balance} "
            f"{self._generation_balance_word(balance)}**."
        )
        result_keyboard = await main_menu_for_user(self.db, user_id)
        if balance <= 2 and await self.db.has_successful_payment(user_id):
            note += (
                "\nБаланс почти закончился — пополните его, чтобы продолжить "
                "без паузы."
            )
            result_keyboard = balance_keyboard()
        return note, result_keyboard

    async def _send_balance(self, user_id: int) -> None:
        if self.payments is not None:
            await self.payments.show_packages(user_id)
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
            await self.max.send_image_token(
                user_id, token, message, balance_keyboard()
            )
        except Exception:
            self._balance_image_token = None
            log.exception("Failed to send balance image to user %s", user_id)
            await self.max.send_message(user_id, message, balance_keyboard())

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
        starter = STARTER_PACKAGE
        await self.max.send_message(
            user_id,
            "**Хотите создать ещё?**\n\n"
            f"**{starter.label}.** "
            "Начислим автоматически сразу после оплаты.\n\n"
            "Также можно получить **+1 генерацию**: пригласите нового друга. "
            "Когда он использует свою первую бесплатную генерацию и получит "
            "результат, бонус будет начислен вам автоматически.",
            no_balance_keyboard(),
        )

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
        return 1

    async def _send_group_photo_paid_required(
        self, user_id: int, required: int, user: Any | None = None,
        *, retry_payload: str | None = None,
    ) -> None:
        # Old callers must not reintroduce paid-only or multi-credit pricing.
        await self._send_no_balance(user_id)

    async def _send_referral(self, user_id: int) -> None:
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
            '🎁 **Бесплатные**\n\n'
            'Приглашайте друзей и получайте +1 генерацию!\n\n'
            f'Новый друг впервые открывает бот по вашей ссылке и получает {STARTUP_BONUS_GENERATIONS} бесплатные генерации. Когда он использует первую и получит результат, вам начислится +1 генерация.\n\n'
            f"**Ваша ссылка:**\n{link}\n\n"
            f"Приглашено: {invited}\nНачислено: {awarded}"
        )
        try:
            token = await self._get_referral_image_token()
            await self.max.send_image_token(
                user_id, token, message, referral_keyboard(link)
            )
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

    async def _send_next_bonus_offer(self, user_id: int) -> None:
        """Send one eligible channel as a new message, keeping earlier messages."""
        await self._send_referral(user_id)
        return

        test_admin = (user_id == BONUS_TEST_ADMIN_ID
                      and user_id in self.settings.admin_ids)
        for channel_code in BONUS_HUB_CHANNELS:
            status = await self.db.bonus_hub_status(
                user_id, channel_code, allow_existing=test_admin,
            )
            if status == 'new':
                name, _ = BONUS_HUB_DETAILS[channel_code]
                channel = next(
                    (item for item in self.settings.channels if item.name == name), None
                )
                if channel is None or channel.chat_id is None:
                    log.error('Bonus channel %s is not configured', channel_code)
                    await self.max.send_message(
                        user_id, 'Проверка подписки временно недоступна. Попробуйте позже.'
                    )
                    return
                already_member = False
                if not test_admin:
                    try:
                        already_member = user_id in await self.max.channel_members(
                            channel.chat_id, [user_id]
                        )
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
            keyboard([[{'type': 'callback', 'text': '🎨 Создать фото',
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
                         '«Получить бесплатные генерации» в разделе «Бесплатные».',
            )
            return
        name, url = BONUS_HUB_DETAILS[channel_code]
        channel = next(
            (item for item in self.settings.channels if item.name == name), None
        )
        if channel is None or channel.chat_id is None:
            log.error('Bonus channel %s is not configured', channel_code)
            await self.max.send_message(user_id, 'Проверка подписки временно недоступна.')
            return
        try:
            member = user_id in await self.max.channel_members(channel.chat_id, [user_id])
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
            '**🎁 Бонусы из раздела «Бесплатные»**\n\n'
            f'Уникальных пользователей: **{stats["users"]}**\n'
            f'Всего начислено генераций: **{stats["generations"]}**\n\n'
            f'Уголок Открыток: {stats["ugolok"]}\n'
            f'Чудесные открытки: {stats["chud"]}\n'
            f'Красивые открытки: {stats["kras"]}',
        )

    async def _send_support_intro(self, user_id: int) -> None:
        message = SUPPORT_INTRO_TEXT
        buttons = support_keyboard()
        try:
            token = await self._get_support_image_token()
            await self.max.send_image_token(user_id, token, message, buttons)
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
                await main_menu_for_user(self.db, user_id),
            )
            return
        try:
            member = user_id in await self.max.channel_members(self._chud_chat_id(), [user_id])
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
        await self.max.send_message(user_id, message, await main_menu_for_user(self.db, user_id))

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
            [{'type': 'callback', 'text': '🎨 Создать фото',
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
                await main_menu_for_user(self.db, user_id),
            )
            return
        try:
            member = user_id in await self.max.channel_members(self._kras_chat_id(), [user_id])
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
        await self.max.send_message(user_id, message, await main_menu_for_user(self.db, user_id))

    async def _check_ideas_subscription(self, user_id: int) -> None:
        channel_url = PROMPTS_CHANNEL_URL
        buttons = keyboard([
            [{"type": "link", "text": "📣 Подписаться", "url": channel_url}],
            [{"type": "callback", "text": "✅ Проверить подписку", "payload": "ideas:check"}],
            [{"type": "callback", "text": "🎨 Создать новую фотографию", "payload": "create_card"}],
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
                await main_menu_for_user(self.db, user_id),
            )
            return
        try:
            member = user_id in await self.max.channel_members(OCT08_CHANNEL_ID, [user_id])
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
        await self.max.send_message(user_id, message, await main_menu_for_user(self.db, user_id))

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
                await main_menu_for_user(self.db, user_id),
            )
            return
        try:
            member = user_id in await self.max.channel_members(self._kras_chat_id(), [user_id])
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
        await self.max.send_message(user_id, message, await main_menu_for_user(self.db, user_id))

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
                await main_menu_for_user(self.db, user_id),
            )
            return
        try:
            member = user_id in await self.max.channel_members(
                self._ugolok_chat_id(), [user_id]
            )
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
        await self.max.send_message(user_id, message, await main_menu_for_user(self.db, user_id))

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
                await main_menu_for_user(self.db, user_id),
            )
            return
        try:
            member = user_id in await self.max.channel_members(
                PROMPTS_CHANNEL_ID, [user_id]
            )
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
        await self.max.send_message(user_id, message, await main_menu_for_user(self.db, user_id))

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
        payment_source_stats = getattr(self.db, 'admin_payment_source_stats', None)
        if payment_source_stats is None:
            payment_source_stats = self.db.payment_source_stats
        source_rows = await payment_source_stats()
        direct = next(
            (source for source in source_rows if source['source'] == 'yandex_direct'),
            None,
        )
        direct_buyers = int(direct['paying_users']) if direct else 0
        direct_revenue = int(direct['revenue_kopecks']) if direct else 0
        today = datetime.now(ZoneInfo('Europe/Moscow')).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        channel_stats = await self.db.channel_post_stats(
            int(today.timestamp()), int((today + timedelta(days=1)).timestamp())
        )
        await self.max.send_message(
            user_id,
            "**📊 Статистика бота**\n\n"
            "**👥 Общая статистика пользователей**\n"
            f"• Всего пользователей: {stats['users']}\n"
            f"• Всего запусков: {stats['starts']}\n\n"
            "**📣 Яндекс.Директ**\n"
            f"• Пользователей: {stats['direct_users']}\n"
            f"• Запусков: {stats['direct_starts']}\n"
            f"• Покупателей: {direct_buyers}\n"
            f"• Сумма оплат: {direct_revenue / 100:.2f} ₽\n\n"
            "**💡 Идеи фотосессий — канал**\n"
            f"• Переходов всего: {channel_stats['visits_total']} "
            f"(уникальных: {channel_stats['visitors_unique']})\n"
            f"• Переходов сегодня: {channel_stats['visits_today']}\n"
            f"• Генераций по постам сегодня: "
            f"{channel_stats['post_generations_today']}\n"
            f"• Всего генераций у пользователей этого источника сегодня: "
            f"{channel_stats['acquired_generations_today']}\n\n"
            "**🎁 Реферальная программа**\n"
            f"• Пришли по ссылкам: {stats['referrals']}\n"
            f"• Выполнили условия: {stats['awarded_referrals']}\n\n"
            "**🖼 Сгенерированные фотографии**\n"
            f"• Пользователей создали фото: {stats['generation_users']}\n"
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
        partner_rows = [
            source for source in source_rows
            if str(source.get('source', '')).startswith('partner:')
        ]
        sources = [
            source for source in source_rows
            if int(source['revenue_kopecks']) > 0
            and not str(source.get('source', '')).startswith('partner:')
        ]
        if partner_rows:
            partner_totals = {
                key: sum(int(source[key]) for source in partner_rows)
                for key in (
                    'attracted_users', 'generated_users', 'paid_orders',
                    'paying_users', 'paid_generations', 'revenue_kopecks',
                )
            }
            if partner_totals['revenue_kopecks'] > 0:
                sources.append({
                    'source': 'partners_total',
                    'name': 'Партнёры — всего',
                    **partner_totals,
                })
        sources.sort(key=lambda source: int(source['revenue_kopecks']), reverse=True)
        header = (
            '**💳 Оплаты по источникам**\n'
            'Пользователи распределены по первому источнику привлечения. '
            'Учитываются только успешные генерации и оплаты; суммы до комиссии.\n\n'
        )
        message = header
        for source in sources:
            block = self._payment_source_text(source) + '\n\n'
            if len(message) + len(block) > 3500:
                await self.max.send_message(user_id, message.rstrip())
                message = header
            message += block
        await self.max.send_message(user_id, message.rstrip() if sources else header + 'Источников пока нет.')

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

    async def _send_reminder_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        zone = ZoneInfo('Europe/Moscow')
        day = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
        stats = await self.db.reminder_statistics(int(day.timestamp()), int((day + timedelta(days=1)).timestamp()))
        statuses = stats['statuses']
        started = (
            datetime.fromtimestamp(stats['tracking_started_at'], zone).strftime('%d.%m.%Y %H:%M')
            if stats['tracking_started_at'] is not None else 'этого обновления'
        )
        await self.max.send_message(
            user_id,
            '**📊 Напоминания и отказы от рассылок**\n\n'
            + ('⏸ Автоматические напоминания временно отключены.\n\n' if not stats['enabled'] else '')
            + f"• Отправлено напоминаний: **{statuses.get('sent', 0)}**; сегодня: **{stats['sent_today']}**\n"
            f"• Ожидают отправки: **{statuses.get('pending', 0) + statuses.get('sending', 0)}**\n"
            f"• Пропущено / отменено: **{statuses.get('skipped', 0)}**\n"
            f"• Недоступные диалоги: **{statuses.get('unavailable', 0)}**\n"
            f"• Ошибки отправки: **{statuses.get('failed', 0)}**\n\n"
            '**Кнопка «Отказаться от рассылки»**\n'
            f"• Отказавшихся пользователей: **{stats['opted_out_users']}**; сегодня: **{stats['opted_out_today']}**\n"
            f"• Нажатий: **{stats['clicks']}**; сегодня: **{stats['clicks_today']}**\n"
            f"• Повторных нажатий: **{stats['repeat_clicks']}**\n\n"
            f'Нажатия учитываются с {started} МСК. Повторная доставка одного события не увеличивает счётчик.\n'
            'Отказ действует для всех рекламных рассылок.',
        )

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

    async def _send_tariff_conversion_stats(self, user_id: int) -> None:
        if user_id not in self.settings.admin_ids:
            await self.max.send_message(
                user_id, 'Команда доступна только администратору.'
            )
            return
        stats = await self.db.tariff_conversion_stats(TARIFF_CHANGE_CUTOFF_AT)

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
        if not description or len(description) > PARTNER_CREATIVE_DESCRIPTION_LIMIT:
            await self.max.send_message(user_id, 'Пришлите описание картинки от 1 до 1000 символов.', buttons)
            return
        previous = self._partner_creative_tasks.get(user_id)
        if previous is not None and not previous.done():
            await self.max.send_message(user_id, 'Предыдущий креатив ещё создаётся. Дождитесь его отправки.', buttons)
            return
        usage_date = datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat()
        if not await self.db.reserve_partner_creative(user_id, usage_date):
            await self.db.set_state(user_id, None)
            await self.max.send_message(
                user_id, 'На сегодня использован лимит в 50 креативов. Он обновится в 00:00 МСК.', buttons
            )
            return
        try:
            await self.db.set_state(user_id, None)
        except BaseException:
            await self.db.release_partner_creative(user_id, usage_date)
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

    @audited('image_generation')
    async def _send_partner_creative(self, user_id: int, description: str, usage_date: str) -> None:
        submitted = False
        buttons = self._partner_creative_back()
        try:
            if self.content_safety is None:
                raise ContentSafetyError('Creative moderation unavailable')
            if (await self.content_safety.check_text(description)).blocked:
                await self.max.send_message(user_id, 'Описание не прошло проверку. Попробуйте другое.', buttons)
                return
            prompt = (
                'Create one polished square advertising image for a service that turns selfies into '
                'personalized photo sessions. Follow the partner’s creative description. '
                'Do not add any text unless explicitly requested in the description. '
                f'Creative description: {description}'
            )
            async with self._get_post_generation_slots:
                image = await self.images.generate_partner_creative(prompt)
            await self._validate_generated_photo(image)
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
        except PhotoSafetyRejected:
            await self.max.send_message(user_id, 'Изображение не прошло проверку. Попробуйте другое описание.', buttons)
        except Exception as exc:
            log.warning('Partner creative failed before delivery confirmation: %s', type(exc).__name__)
            if isinstance(exc, MaxAPIError) and 400 <= exc.status < 500:
                submitted = False
            if not submitted:
                try:
                    await self.max.send_message(user_id, 'Не удалось подготовить креатив. Попробуйте ещё раз.', buttons)
                except Exception:
                    log.warning('Could not notify about a partner creative failure')
        finally:
            if not submitted:
                await self.db.release_partner_creative(user_id, usage_date)

    def _clear_get_post_task(self, user_id: int, task: asyncio.Task[Any]) -> None:
        if self._get_post_tasks.get(user_id) is task:
            self._get_post_tasks.pop(user_id, None)

    @audited('image_generation')
    async def _send_mom_post(
        self, user_id: int, *, partner_link_code: str | None = None
    ) -> None:
        variant = MOM_POST_VARIANTS[self._mom_post_index % len(MOM_POST_VARIANTS)]
        self._mom_post_index += 1
        woman, greeting, decor = variant
        prompt = (
            "Generate a new, square, photorealistic Russian-language promotional "
            "before/after image for a personalized photo-greeting-card bot. "
            "A clean vertical split exactly in the middle with a thin white divider. "
            f"Both halves show the SAME entirely fictional {woman}, clearly the same "
            "person and age on both sides, but a fresh face unlike any previous ad. "
            "LEFT: ordinary unretouched casual indoor phone portrait, natural light, "
            "everyday clothing and plain background. At the top, large legible white "
            "Cyrillic label exactly 'ДО'. RIGHT: beautiful realistic greeting-card "
            f"transformation with {decor}, festive but tasteful outfit, preserving "
            "her identity. At the top, large legible white Cyrillic label exactly "
            f"'ПОСЛЕ'. At the bottom of the right half, a decorative banner with "
            f"large accurately spelled Russian greeting exactly '{greeting}'. "
            "Strong visual contrast between casual before and elegant after. "
            "No other text, no logos, no watermarks, no duplicated faces, no collage "
            "of different women. The person is fictional and not a real individual's likeness."
        )
        stage = "generation"
        try:
            async with self._get_post_generation_slots:
                image = await self.images.generate_image(
                    prompt, quality="medium", size="1024x1024"
                )
            await self._validate_generated_photo(image)
            if partner_link_code is not None:
                link = await self.partners.link_url(partner_link_code)
                label = partner_link_code
            else:
                me = await self.max.me()
                username = me.get("username")
                if not username:
                    raise RuntimeError("Bot username is unavailable")
                code, label = await self.db.create_random_mom_campaign()
                link = f"https://max.ru/{username}?start=ad_{code}"
            if not link:
                raise RuntimeError("Bot username is unavailable")
            caption = (
                "**В MAX появился бот,** в котором можно создавать AI фотосессии по своему фото.\n\n"
                f"❤️ Загрузи фотографию — [попробуй бесплатную фотосессию]({link})"
            )
            stage = "first_message"
            await self.max.send_image(user_id, image, caption)
            stage = "second_message"
            await self.max.send_message(user_id, f"Создать фото - {link}")
            log.info("Created promo post for user %s with campaign %s", user_id, label)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Failed to create or send promo post at stage %s", stage)
            if stage != "second_message":
                try:
                    await self.max.send_message(
                        user_id, "Не удалось создать пост. Попробуйте команду /get ещё раз."
                    )
                except Exception:
                    log.exception("Failed to report promo post error to user %s", user_id)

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
            if attachment.get("type") in {"image", "photo"}:
                payload = attachment.get("payload") or {}
                if payload.get("url"):
                    urls.append(str(payload["url"]))
        return urls
