"""Task-local audit metadata. Never record prompts, media, or reference URLs."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import replace
from functools import wraps
from inspect import signature
from typing import Any, Callable


POLICY_VERSION = '2026-11-04.output-only.1'


class SafetyAuditError(RuntimeError):
    pass


@dataclass(frozen=True)
class AuditScope:
    writer: Callable[..., Any] | None
    user_id: int
    generation_id: str | None
    stage: str
    theme: str | None = None


_scope: ContextVar[AuditScope | None] = ContextVar('safety_audit_scope', default=None)


@contextmanager
def audit_scope(writer, user_id: int, generation_id: str | None = None,
                stage: str = 'image_generation', *, theme: str | None = None):
    token = _scope.set(AuditScope(writer, user_id, generation_id, stage, theme))
    try:
        yield
    finally:
        _scope.reset(token)


def generation_audit_context():
    scope = _scope.get()
    return (scope.generation_id, scope.theme) if scope else (None, None)


async def audit_event(event: str, *, stage: str | None = None,
                      categories=(), model: str | None = None,
                      task_id: str | None = None, error_code: str | None = None,
                      message_id: str | None = None) -> None:
    scope = _scope.get()
    if scope is None or scope.writer is None:
        return
    try:
        await scope.writer(
            user_id=scope.user_id, generation_id=scope.generation_id,
            stage=stage or scope.stage, event=event, categories=tuple(categories),
            model=model, task_id=task_id, error_code=error_code,
            message_id=message_id, policy_version=POLICY_VERSION,
        )
    except Exception:
        raise SafetyAuditError('Could not persist safety audit metadata') from None


@contextmanager
def audit_stage(stage: str):
    current = _scope.get()
    token = _scope.set(replace(current, stage=stage) if current else None)
    try:
        yield
    finally:
        _scope.reset(token)


def audited(stage: str):
    def decorate(method):
        parameters = signature(method)

        @wraps(method)
        async def wrapped(self, *args, **kwargs):
            bound = parameters.bind(self, *args, **kwargs).arguments
            job = bound.get('job')
            user_id = bound.get('user_id', getattr(job, 'user_id', 0))
            generation_id = bound.get('generation_id', getattr(job, 'generation_id', None)) or None
            writer = getattr(self.db, 'record_safety_event', None)
            theme = bound.get("theme", getattr(job, "theme", None))
            with audit_scope(writer, user_id, generation_id, stage, theme=theme):
                return await method(self, *args, **kwargs)
        return wrapped
    return decorate
