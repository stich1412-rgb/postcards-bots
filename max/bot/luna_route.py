"""Route only GPT-6 Luna to the owner-configured Timeweb Responses endpoint."""
from __future__ import annotations
import os
from urllib.parse import urlsplit
from .openai_endpoint import openai_endpoint


def _timeweb_configuration():
    base=os.environ.get('TIMEWEB_LUNA_API_BASE_URL','').rstrip('/')
    key=os.environ.get('TIMEWEB_LUNA_API_KEY','').strip()
    if not base and not key:
        return None
    p=urlsplit(base)
    if (p.scheme!='https' or p.hostname!='api.timeweb.ai' or p.port not in (None,443)
            or p.path!='/v1' or p.username is not None or p.password is not None
            or p.query or p.fragment or not key):
        raise ValueError('Invalid Timeweb Luna HTTPS configuration')
    return base,key


def response_provider(model: str, *, safety_review: bool = False) -> str:
    if (model in {'gpt-6-luna','openai/gpt-6-luna'} or (safety_review and model in {'gpt-6.1-sol','openai/gpt-6.1-sol'})) and _timeweb_configuration():
        return 'timeweb'
    return 'openai'


def response_route(payload: dict, openai_key: str, *, safety_review: bool = False):
    # Shallow-copy only the top-level model; input/schema/reasoning remain native.
    if response_provider(payload.get('model',''), safety_review=safety_review)=='timeweb':
        base,key=_timeweb_configuration()
        wire_payload=dict(payload)
        wire_payload['model']='openai/'+payload['model'].removeprefix('openai/')
        return base+'/responses', {'Authorization':'Bearer '+key,
            'Host':'api.timeweb.ai','Content-Type':'application/json'},wire_payload,'timeweb'
    return openai_endpoint('responses'), {'Authorization':'Bearer '+openai_key,
        'Host':'api.openai.com','Content-Type':'application/json'},payload,'openai'
