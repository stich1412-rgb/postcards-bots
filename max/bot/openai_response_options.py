"""Direct Responses API settings for the selected Luna/Sol checks."""
from typing import Any


def response_options(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("model") not in {"gpt-6-luna", "gpt-6.1-sol"}:
        return payload
    # Responses counts reasoning tokens against max_output_tokens as well.
    return {
        **payload,
        "max_output_tokens": max(4096, payload.get("max_output_tokens", 0)),
        "reasoning": {"effort": "low"},
        "store": False,
    }
