"""Separate MAX delivery URL from existing payment/media public origins."""
import os
from urllib.parse import urlsplit

def registration_url(original: str) -> str:
    override = os.environ.get('MAX_INGRESS_WEBHOOK_URL', '').strip()
    if not override:
        return original
    source = urlsplit(original)
    target = urlsplit(override)
    if (target.scheme != 'https' or target.hostname != 'maxhook.myyumortg.com'
            or target.port not in (None, 443) or target.username is not None
            or target.password is not None or target.query or target.fragment
            or target.path not in {'/max/webhook', '/piksi/max/webhook'}
            or target.path != source.path):
        raise ValueError('Invalid direct MAX webhook HTTPS URL')
    return override
