"""Keep every queued action, but omit presentations already superseded by input."""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import re
import time

_defer_cosmetics = ContextVar('webhook_backlog_cosmetics', default=False)
_superseded_navigation = ContextVar('webhook_superseded_navigation', default=False)
_inbox_handling = ContextVar('durable_webhook_handling', default=False)
_inbox_received_at = ContextVar('durable_webhook_received_at', default=None)
_skipped_replies = deque()
_optional_expirations = deque()
_NAVIGATION = frozenset({'create_card','music_bonus:create','main_menu','balance','referral','support','kras:create_card','kras2:create_card','oct08:create_card'})


def handling_inbox_update() -> bool:
    return _inbox_handling.get()


def inbox_received_at_ms() -> int:
    received_at = _inbox_received_at.get()
    return int(received_at) // 1_000_000 if received_at is not None else time.time_ns() // 1_000_000


def cosmetic_requests_deferred() -> bool:
    return _defer_cosmetics.get()


def should_check_supersession(update: dict, received_at: int) -> bool:
    # A later same-user event, checked in PostgreSQL, is the proof of supersession.
    # No minimum age: fresh intermediate menus are equally obsolete.
    typ=update.get('update_type')
    if typ=='bot_started':
        return True
    if typ=='message_created':
        message=update.get('message') or {}
        body=message.get('body') or {}
        text=body.get('text')
        return isinstance(text,str) and (text.strip()=='/start' or text.strip().startswith('/start '))
    if typ!='message_callback':
        return False
    p=(update.get('callback') or {}).get('payload')
    return isinstance(p,str) and (p in _NAVIGATION or re.fullmatch(r'(theme|category):[A-Za-z0-9_]+',p) is not None)


def skip_navigation_reply() -> bool:
    if not _superseded_navigation.get():
        return False
    _skipped_replies.append(time.monotonic())
    navigation_reply_stats()
    return True


def note_optional_expiration(kind: str) -> None:
    _optional_expirations.append((time.monotonic(),kind))
    navigation_reply_stats()


def navigation_reply_stats() -> dict:
    cutoff=time.monotonic()-60
    while _skipped_replies and _skipped_replies[0]<cutoff:
        _skipped_replies.popleft()
    while _optional_expirations and _optional_expirations[0][0]<cutoff:
        _optional_expirations.popleft()
    return {'superseded_navigation_replies_skipped_60s':len(_skipped_replies),
            'optional_ack_expired_60s':sum(k=='ack' for _,k in _optional_expirations),
            'optional_cleanup_expired_60s':sum(k=='cleanup' for _,k in _optional_expirations)}


@contextmanager
def webhook_backlog_context(received_at: int, *, superseded: bool=False):
    # Trusted server receipt time only; old/displaced cosmetics are disposable.
    old=time.time_ns()-int(received_at)>5_000_000_000
    cosmetic_token=_defer_cosmetics.set(old or superseded)
    navigation_token=_superseded_navigation.set(superseded)
    inbox_token=_inbox_handling.set(True)
    receipt_token=_inbox_received_at.set(received_at)
    try:
        yield
    finally:
        _inbox_received_at.reset(receipt_token)
        _inbox_handling.reset(inbox_token)
        _superseded_navigation.reset(navigation_token)
        _defer_cosmetics.reset(cosmetic_token)
