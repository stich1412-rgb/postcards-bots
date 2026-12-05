"""Select direct OpenAI HTTPS or the private SSH-forwarded HTTPS endpoint."""
from __future__ import annotations

import os
from urllib.parse import urlsplit


def openai_endpoint(resource: str) -> str:
    base = os.environ.get("OPENAI_API_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    parsed = urlsplit(base)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.openai.com"
        or parsed.port not in (None, 443, 18444)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != "/v1"
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Invalid OpenAI HTTPS endpoint configuration")
    if resource not in {"responses", "moderations", "images/edits", "images/generations"}:
        raise ValueError("Unsupported OpenAI resource")
    return f"{base}/{resource}"
