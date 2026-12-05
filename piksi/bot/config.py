from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


CHANNELS = ()
_LEGACY_CHANNELS = (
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
    analysis_model: str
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
    content_safety_model: str = "gpt-6-luna"
    content_safety_fallback_model: str = "gpt-6-luna"
    content_safety_image_detail: str = "high"
    yookassa_enabled: bool = False
    yookassa_shop_id: str = ""
    yookassa_secret_key: str = ""
    yookassa_return_url: str = "https://max.ru/se14274224_1_bot"
    subscription_required: bool = True
    database_url: str = ""
    reapi_image_model: str = "gpt-image-2.5-sunburst-official"
    reapi_image_resolution: str = "1k"
    media_public_url: str = ""
    reapi_api_key: str = ""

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
    if not os.getenv('REAPI_API_KEY', '').strip():
        raise RuntimeError('REAPI_API_KEY is required')
    if not os.getenv('MEDIA_PUBLIC_URL', '').strip():
        raise RuntimeError('MEDIA_PUBLIC_URL is required for reference uploads')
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
        max_bot_token=max_token,
        openai_api_key=openai_key,
        channels=channels,
        admin_ids=_admin_ids(),
        subscription_required=os.getenv("SUBSCRIPTION_REQUIRED", "false").lower() in {"true", "1", "yes"},
        mode=mode,
        database_path=Path(os.getenv("DATABASE_PATH", "data/bot.db")),
        database_url=os.getenv("DATABASE_URL", "").strip(),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        image_model=os.getenv(
            "OPENAI_IMAGE_MODEL", "gpt-image-2.5-sunburst-2026-09-08"
        ),
        analysis_model=os.getenv("OPENAI_ANALYSIS_MODEL", "gpt-6-luna"),
        image_quality=os.getenv("OPENAI_IMAGE_QUALITY", "medium"),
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
            "OPENAI_CONTENT_SAFETY_MODEL", "gpt-6-luna"
        ).strip(),
        content_safety_fallback_model=os.getenv(
            "OPENAI_CONTENT_SAFETY_FALLBACK_MODEL", "gpt-6-luna"
        ).strip(),
        content_safety_image_detail=content_safety_image_detail,
        yookassa_enabled=yookassa_enabled,
        yookassa_shop_id=yookassa_shop_id,
        yookassa_secret_key=yookassa_secret_key,
        yookassa_return_url=os.getenv('YOOKASSA_RETURN_URL', 'https://max.ru/se14274224_1_bot'),
        reapi_image_model=os.getenv('REAPI_IMAGE_MODEL', 'gpt-image-2.5-sunburst-official').strip(),
        reapi_image_resolution=os.getenv('REAPI_IMAGE_RESOLUTION', '1k').strip(),
        media_public_url=os.getenv('MEDIA_PUBLIC_URL', '').rstrip('/'),
        reapi_api_key=os.getenv('REAPI_API_KEY', '').strip(),

    )
