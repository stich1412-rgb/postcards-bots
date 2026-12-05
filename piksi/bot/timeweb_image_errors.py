"""Decode the gateway's structured image rejection without logging request content."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

import aiohttp


MAX_ERROR_BYTES = 16_384
SAFETY_CODES = frozenset({
    'content_filter', 'content_policy_violation', 'image_safety_violation',
    'moderation_blocked', 'safety_system_rejection', 'safety_violations',
})
SAFETY_HINT = re.compile(
    r'\b(?:safety|moderation|content[ _-](?:filter|policy)|unsafe)\b', re.I,
)
VALIDATION_TYPES = frozenset({'image_generation_user_error', 'invalid_request_error'})
VALUE_REASONS = {
    'size': 'invalid_output_size',
    'quality': 'invalid_quality',
    'output_format': 'invalid_output_format',
}
FILE_REASONS = {
    'invalid_image_file': 'invalid_image_data',
    'unsupported_image_format': 'unsupported_input_format',
    'invalid_image_format': 'invalid_input_format',
}
FILE_FIELDS = frozenset({'image', 'image[]', 'images'})
SAFE_FIELDS = FILE_FIELDS | VALUE_REASONS.keys() | {'prompt', 'model', 'n', 'background'}
MACHINE_CODE = re.compile(r'(?:[a-z][a-z0-9_]{0,62}|[0-9]{2,6})', re.ASCII)
REQUEST_ID = re.compile(r'(?:req_[A-Za-z0-9]{8,70}|[a-fA-F0-9-]{16,64})', re.ASCII)


@dataclass(frozen=True)
class Rejection:
    code: str = 'unknown'
    field: str = '-'
    reason: str = 'unclassified_rejection'
    reserve: bool = False


def _error_layers(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('error'), dict):
        return ()
    outer = payload['error']
    message = outer.get('message')
    if not isinstance(message, str) or not message.lstrip().startswith('{'):
        return (outer,)
    try:
        inner = json.loads(message)
    except (ValueError, RecursionError):
        return (outer,)
    if isinstance(inner, dict) and isinstance(inner.get('error'), dict):
        return outer, inner['error']
    return (outer,)


def classify_rejection(payload, *, valid_inputs=False):
    layers = _error_layers(payload)
    if not layers:
        return Rejection()
    error = layers[-1]
    code = error.get('code')
    field = error.get('param')
    code = code if isinstance(code, str) and MACHINE_CODE.fullmatch(code) else 'unknown'
    field = field if isinstance(field, str) and field in SAFE_FIELDS else '-'
    for layer in layers:
        tag = layer.get('code')
        message = layer.get('message')
        if ((isinstance(tag, str) and tag in SAFETY_CODES)
                or (isinstance(message, str) and SAFETY_HINT.search(message))):
            return Rejection(code, field, 'content_safety_rejection')
    kind = error.get('type')
    if not (isinstance(kind, str) and kind in VALIDATION_TYPES):
        return Rejection(code, field)
    if code == 'invalid_value' and field in VALUE_REASONS:
        return Rejection(code, field, VALUE_REASONS[field], True)
    if code in FILE_REASONS and field in FILE_FIELDS:
        return Rejection(code, field, FILE_REASONS[code], valid_inputs)
    return Rejection(code, field)


async def read_rejection(response, *, validate_inputs=None):
    """Bound the read and fail closed if the error body is missing or incomplete."""
    try:
        body = bytearray()
        async for chunk in response.content.iter_chunked(4096):
            body.extend(chunk)
            if len(body) > MAX_ERROR_BYTES:
                return Rejection(reason='oversize_error_body')
        payload = json.loads(body)
    except (ValueError, RecursionError, aiohttp.ClientError, TimeoutError):
        return Rejection(reason='unreadable_error_body')
    rejection = classify_rejection(payload)
    if (validate_inputs is not None and rejection.code in FILE_REASONS
            and rejection.reason == FILE_REASONS[rejection.code]):
        return classify_rejection(payload, valid_inputs=await validate_inputs())
    return rejection


def correlation_id(headers):
    for name in ('x-timeweb-request-id', 'x-request-id', 'request-id'):
        value = headers.get(name, '')
        if REQUEST_ID.fullmatch(value):
            return value
    return '-'
