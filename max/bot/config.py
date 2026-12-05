from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


CHANNELS = (
    (
        "Красивые открытки",
        "https://max.ru/join/ovlxQHYG3AikzW7BH1hsm4cudyjkvvFoSQlYK0lpkJs",
        "CHANNEL_1_ID",
    ),
    (
        "Уголок Открыток",
        "https://max.ru/join/qgsu2R-YJK263Jt-rNKNUfuAg4M751_T7XOmBz-t5W8",
        "CHANNEL_2_ID",
    ),
    (
        "Чудесные открытки",
        "https://max.ru/join/MM6NwbOCG4TfNKAMtXTABDm3N3kuU_AfsRAY0sHwQco",
        "CHANNEL_3_ID",
    ),
)


@dataclass(frozen=True)
class Channel:
    name: str
    url: str
    chat_id: int | None


@dataclass(frozen=True)
class Settings:
    max_bot_token: str
    openai_api_key: str
    channels: tuple[Channel, ...]
    admin_ids: frozenset[int]
    mode: str
    database_path: Path
    log_level: str
    image_model: str
    image_quality: str
    image_size: str
    generation_concurrency: int
    generation_queue_size: int
    openai_max_retries: int
    openai_retry_base_seconds: float
    openai_retry_max_seconds: float
    webhook_public_url: str | None
    webhook_path: str
    webhook_secret: str | None
    port: int
    metrica_counter_id: int | None
    metrica_measurement_secret: str | None
    metrica_site_url: str
    metrica_sample_percent: int
    content_safety_model: str = "gpt-5.4-nano"
    content_safety_fallback_model: str = "gpt-5.4-mini"
    content_safety_image_detail: str = "high"
    yookassa_enabled: bool = False
    yookassa_shop_id: str = ""
    yookassa_secret_key: str = ""
    yookassa_return_url: str = "https://max.ru/se14274224_1_bot"
    subscription_required: bool = True
    database_url: str = ""
    reapi_api_key: str = ""
    reapi_video_model: str = "grok-imagine-1.0-video"
    reapi_video_resolution: str = "480p"
    reapi_video_aspect_ratio: str = "9:16"
    video_generation_concurrency: int = 30
    video_generation_queue_size: int = 3000

    image_provider: str = "openai"
    reapi_image_api_key: str = field(default="", repr=False)
    reapi_image_model: str = "gpt-image-2.5-sunburst-official"
    reapi_requests_per_second: int = 15
    # Legacy field names below select the active safety transport/model too.
    # Keep them compatible with deployed ANALYSIS_PROVIDER, not retired photo analysis.
    analysis_provider: str = "openai"
    reapi_analysis_model: str = "gpt-6.1-sol"

    @property
    def missing_channel_ids(self) -> list[str]:
        return [channel.name for channel in self.channels if channel.chat_id is None]


def _optional_int(name: str) -> int | None:
    value = os.getenv(name, "").strip()
    return int(value) if value else None


def _admin_ids() -> frozenset[int]:
    raw = os.getenv("ADMIN_IDS", "")
    return frozenset(int(item.strip()) for item in raw.split(",") if item.strip())


def _int_setting(name: str, default: int, *, minimum: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer") from None
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


def _float_setting(name: str, default: float, *, minimum: float) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a number") from None
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


def load_settings() -> Settings:
    load_dotenv()
    max_token = os.getenv("MAX_BOT_TOKEN", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not max_token:
        raise RuntimeError("MAX_BOT_TOKEN is required")
    if not openai_key:
        raise RuntimeError("OPENAI_API_KEY is required")

    mode = os.getenv("MODE", "polling").strip().lower()
    if mode not in {"polling", "webhook"}:
        raise RuntimeError("MODE must be polling or webhook")

    channels = tuple(
        Channel(name=name, url=url, chat_id=_optional_int(env_name))
        for name, url, env_name in CHANNELS
    )
    webhook_public_url = os.getenv("WEBHOOK_PUBLIC_URL", "").strip() or None
    webhook_secret = os.getenv("WEBHOOK_SECRET", "").strip() or None
    if mode == "webhook" and (not webhook_public_url or not webhook_secret):
        raise RuntimeError("WEBHOOK_PUBLIC_URL and WEBHOOK_SECRET are required in webhook mode")

    image_provider = os.getenv("IMAGE_PROVIDER", "openai").strip().lower()
    reapi_image_key = os.getenv("REAPI_IMAGE_API_KEY", "").strip()
    if image_provider not in {"openai", "reapi"}:
        raise RuntimeError("IMAGE_PROVIDER must be openai or reapi")
    analysis_provider = os.getenv("ANALYSIS_PROVIDER", "openai").strip().lower()
    if analysis_provider not in {"openai", "reapi"}:
        raise RuntimeError("ANALYSIS_PROVIDER must be openai or reapi")
    if analysis_provider == "reapi":
        if not reapi_image_key:
            raise RuntimeError("REAPI_IMAGE_API_KEY is required for reAPI safety checks")
        if mode != "webhook" or not (webhook_public_url or "").startswith("https://"):
            raise RuntimeError("reAPI safety checks require an HTTPS webhook origin")
    if image_provider == "reapi":
        if not reapi_image_key:
            raise RuntimeError("REAPI_IMAGE_API_KEY is required")
        if mode != "webhook" or not (webhook_public_url or "").startswith("https://"):
            raise RuntimeError("reAPI images require an HTTPS webhook origin")

    metrica_counter_raw = os.getenv("YANDEX_METRICA_COUNTER_ID", "").strip()
    metrica_counter_id = int(metrica_counter_raw) if metrica_counter_raw else None
    metrica_secret = os.getenv("YANDEX_METRICA_MEASUREMENT_SECRET", "").strip() or None
    if bool(metrica_counter_id) != bool(metrica_secret):
        raise RuntimeError(
            "YANDEX_METRICA_COUNTER_ID and YANDEX_METRICA_MEASUREMENT_SECRET "
            "must be configured together"
        )

    yookassa_enabled = os.getenv('YOOKASSA_ENABLED', 'false').lower() in {'true','1','yes'}
    yookassa_shop_id = os.getenv('YOOKASSA_SHOP_ID', '').strip()
    yookassa_secret_key = os.getenv('YOOKASSA_SECRET_KEY', '').strip()
    if yookassa_enabled and (not yookassa_shop_id or not yookassa_secret_key):
        raise RuntimeError('YOOKASSA_SHOP_ID and YOOKASSA_SECRET_KEY are required when payments are enabled')

    content_safety_image_detail = os.getenv(
        "OPENAI_CONTENT_SAFETY_IMAGE_DETAIL", "high"
    ).strip().lower()
    if content_safety_image_detail not in {"low", "high", "auto", "original"}:
        raise RuntimeError(
            "OPENAI_CONTENT_SAFETY_IMAGE_DETAIL must be low, high, auto, or original"
        )

    return Settings(
        analysis_provider=analysis_provider,
        image_provider=image_provider,
        reapi_image_api_key=reapi_image_key,
        reapi_image_model=os.getenv("REAPI_IMAGE_MODEL", "gpt-image-2.5-sunburst-official").strip(),
        reapi_requests_per_second=_int_setting("REAPI_REQUESTS_PER_SECOND", 15, minimum=1),
        max_bot_token=max_token,
        openai_api_key=openai_key,
        channels=channels,
        admin_ids=_admin_ids(),
        subscription_required=os.getenv("SUBSCRIPTION_REQUIRED", "true").lower() in {"true", "1", "yes"},
        mode=mode,
        database_path=Path(os.getenv("DATABASE_PATH", "data/bot.db")),
        database_url=os.getenv("DATABASE_URL", "").strip(),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        image_model=os.getenv(
            "OPENAI_IMAGE_MODEL", "gpt-image-2.5-sunburst-2026-09-08"
        ),
        image_quality=os.getenv("OPENAI_IMAGE_QUALITY", "high"),
        image_size=os.getenv("OPENAI_IMAGE_SIZE", "1024x1536"),
        generation_concurrency=_int_setting(
            "GENERATION_CONCURRENCY", 3, minimum=1
        ),
        generation_queue_size=_int_setting(
            "GENERATION_QUEUE_SIZE", 1000, minimum=1
        ),
        openai_max_retries=_int_setting("OPENAI_MAX_RETRIES", 5, minimum=0),
        openai_retry_base_seconds=_float_setting(
            "OPENAI_RETRY_BASE_SECONDS", 1.0, minimum=0.0
        ),
        openai_retry_max_seconds=_float_setting(
            "OPENAI_RETRY_MAX_SECONDS", 30.0, minimum=0.0
        ),
        webhook_public_url=webhook_public_url,
        webhook_path=os.getenv("WEBHOOK_PATH", "/max/webhook"),
        webhook_secret=webhook_secret,
        port=int(os.getenv("PORT", "8080")),
        metrica_counter_id=metrica_counter_id,
        metrica_measurement_secret=metrica_secret,
        metrica_site_url=os.getenv("YANDEX_METRICA_SITE_URL", "https://artizone.site").rstrip("/"),
        metrica_sample_percent=_int_setting(
            "YANDEX_METRICA_SAMPLE_PERCENT", 100, minimum=0
        ),
        content_safety_model=os.getenv(
            "OPENAI_CONTENT_SAFETY_MODEL", "gpt-5.4-nano"
        ).strip(),
        content_safety_fallback_model=os.getenv(
            "OPENAI_CONTENT_SAFETY_FALLBACK_MODEL", "gpt-5.4-mini"
        ).strip(),
        content_safety_image_detail=content_safety_image_detail,
        yookassa_enabled=yookassa_enabled,
        yookassa_shop_id=yookassa_shop_id,
        yookassa_secret_key=yookassa_secret_key,
        yookassa_return_url=os.getenv('YOOKASSA_RETURN_URL', 'https://max.ru/se14274224_1_bot'),
        reapi_api_key=os.getenv('REAPI_API_KEY', '').strip(),
        reapi_video_model=os.getenv(
            'REAPI_VIDEO_MODEL', 'grok-imagine-1.0-video'
        ).strip(),
        reapi_video_resolution=os.getenv('REAPI_VIDEO_RESOLUTION', '480p').strip(),
        reapi_video_aspect_ratio=os.getenv('REAPI_VIDEO_ASPECT_RATIO', '9:16').strip(),
        video_generation_concurrency=_int_setting(
            'VIDEO_GENERATION_CONCURRENCY', 30, minimum=1
        ),
        video_generation_queue_size=_int_setting(
            'VIDEO_GENERATION_QUEUE_SIZE', 3000, minimum=1
        ),
    )
