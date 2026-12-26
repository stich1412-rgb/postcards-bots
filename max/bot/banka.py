"""BANKA merchant API. Only authenticated provider responses can credit an order."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import time
import uuid
from decimal import Decimal

import aiohttp


# checkout_method -> BANKA method. The "_webhook" variants were created with a
# callback URL; the variant is frozen with the order so an idempotent retry of
# the POST always carries exactly the same body.
METHODS = {'banka_sbp': 'sbp'}
SIGNED_METHODS = {name + '_webhook': method for name, method in METHODS.items()}
ORDER_METHODS = frozenset(METHODS) | frozenset(SIGNED_METHODS)
API_URL = 'https://api.banka.bot/v1'
# One API key allows 120 requests a minute and is shared between bots. Background
# status polls are spaced out; creating a payment for a waiting buyer is not.
POLL_INTERVAL = 0.7
_poll_lock = asyncio.Lock()
_last_poll = 0.0


class BankaUnavailable(RuntimeError):
    pass


def enabled() -> bool:
    return (os.getenv('BANKA_ENABLED', '').strip().lower() in {'1', 'true', 'yes'}
            and bool(os.getenv('BANKA_API_KEY', '').strip()))


def callback_url() -> str | None:
    url = os.getenv('BANKA_WEBHOOK_URL', '').strip()
    if os.getenv('BANKA_WEBHOOK_SECRET') and re.fullmatch(r'https://[A-Za-z0-9.-]+(/[A-Za-z0-9._/-]*)?', url):
        return url
    return None


def checkout_url(url):
    if isinstance(url, str) and re.fullmatch(r'https://pay\.banka\.bot/[A-Za-z0-9_-]+', url):
        return url
    return None


def poll_delay(age: int) -> int:
    """Seconds until the next background status poll of a pending payment.

    The webhook is the primary signal; polling only covers a lost webhook.
    """
    if age < 120:
        return 60
    if age < 600:
        return 120
    if age < 1800:
        return 300
    return 600


async def payment(session, key, order, *, description, background=False, return_url=None):
    """Create the order's payment or read its state; return (payment_id, status, url)."""
    global _last_poll
    if not key:
        raise BankaUnavailable('Missing BANKA key')
    checkout = order['checkout_method']
    selected = SIGNED_METHODS.get(checkout) or METHODS.get(checkout)
    if not selected:
        raise ValueError('Not a BANKA order')
    headers = {'Authorization': 'Bearer ' + key}
    endpoint = API_URL + '/payments'
    options = {}
    method = 'GET'
    if order['payment_id']:
        endpoint += '/' + str(uuid.UUID(order['payment_id']))
    else:
        method = 'POST'
        headers['Idempotency-Key'] = order['order_id']
        rubles, remainder = divmod(int(order['amount_kopecks']), 100)
        if remainder or rubles <= 0:
            raise ValueError('Expected positive whole-ruble package price')
        options['json'] = {
            'amount': rubles, 'currency': 'RUB', 'order_id': order['order_id'],
            'description': description, 'method': selected,
            'payer': {'user_id': str(int(order['user_id']))},
        }
        if return_url and str(return_url).startswith('https://'):
            # The payment page offers "return to the shop" with this link instead
            # of the provider's own bot. It never confirms a payment.
            options['json']['success_url'] = options['json']['fail_url'] = str(return_url)
        if checkout in SIGNED_METHODS:
            url = callback_url()
            if not url:
                raise BankaUnavailable('Webhook address is not configured')
            options['json']['callback_url'] = url
    if background and method == 'GET':
        async with _poll_lock:
            wait = _last_poll + POLL_INTERVAL - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            _last_poll = time.monotonic()
    async with session.request(method, endpoint, headers=headers, allow_redirects=False,
                               timeout=aiohttp.ClientTimeout(total=12), **options) as response:
        if response.status not in (200, 201):
            raise BankaUnavailable(f'BANKA HTTP {response.status}')
        data = json.loads(await response.read(), parse_float=Decimal, parse_int=Decimal)
    if not isinstance(data, dict):
        raise ValueError('Invalid BANKA response')
    if data.get('method') != selected:
        raise ValueError('Unexpected BANKA payment method')
    payment_id = str(uuid.UUID(str(data.get('payment_id'))))
    amount = data.get('amount')
    if (data.get('order_id') != order['order_id'] or data.get('currency') != 'RUB'
            or not isinstance(amount, Decimal) or amount * 100 != order['amount_kopecks']
            or (order['payment_id'] and payment_id != order['payment_id'])):
        raise ValueError('BANKA payment mismatch')
    states = {'paid': 'succeeded', 'pending': 'pending', 'expired': 'canceled',
              'cancelled': 'canceled', 'failed': 'failed', 'underpaid': 'review'}
    status = states.get(data.get('status'))
    if not status:
        raise ValueError('Unknown BANKA status')
    url = checkout_url(data.get('payment_url'))
    if status == 'pending' and (not url or data.get('amount_total') != amount):
        # Never show a link that would charge the buyer more than the package price.
        raise ValueError('Invalid checkout link or buyer surcharge')
    return payment_id, status, url


def verify_event(raw, signature):
    """Authenticate a webhook; return (event_id, payment_id, order_id, status)."""
    secret = os.environ.get('BANKA_WEBHOOK_SECRET')
    if not secret:
        raise BankaUnavailable('Webhook disabled')
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if (not isinstance(signature, str) or not re.fullmatch('[a-f0-9]{64}', signature)
            or not hmac.compare_digest(expected, signature)):
        raise ValueError('Invalid signature')
    event = json.loads(raw)
    if not isinstance(event, dict) or not isinstance(event.get('payment'), dict):
        raise ValueError('Invalid event')
    payment_data = event['payment']
    status = payment_data.get('status')
    if (status not in ('paid', 'expired', 'cancelled', 'failed', 'underpaid')
            or event.get('event_type') != 'payment.' + status):
        raise ValueError('Invalid payment event')
    return (str(uuid.UUID(str(event.get('event_id')))),
            str(uuid.UUID(str(payment_data.get('payment_id')))),
            payment_data.get('order_id'), status)
