"""Keep Telegram credentials out of persisted errors and formatted tracebacks."""
from __future__ import annotations

import logging
import re


_TELEGRAM_TOKEN = re.compile(
    r'(https?://api\.telegram\.org(?::443)?/(?:file/)?bot)[^/\s\'"<>?]+',
    re.IGNORECASE,
)


def redact_telegram_tokens(value: str) -> str:
    return _TELEGRAM_TOKEN.sub(r'\g<1>[REDACTED]', value)


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact_telegram_tokens(super().format(record))
