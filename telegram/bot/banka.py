"""BANKA merchant API. Only authenticated provider responses can credit an order."""
import hashlib
import hmac
import json
import os
import re
import uuid
from decimal import Decimal

import aiohttp


METHODS = {'banka_sbp': 'sbp', 'banka_card': 'card'}
# Retain the original POST body for in-flight orders on idempotent retries.
SIGNED_METHODS = {name + '_webhook': method for name, method in METHODS.items()}
CALLBACK_URL = 'https://bot.myyumortg.com/postcard-tg/banka/webhook'
SUCCESS_URL = 'https://t.me/otrkrytkyy_bot'
ORDER_METHODS = frozenset(METHODS) | frozenset(SIGNED_METHODS) | {'banka'}


class BankaUnavailable(RuntimeError):
    pass


def checkout_url(url):
    if isinstance(url, str) and re.fullmatch(r'https://pay\.banka\.bot/[A-Za-z0-9_-]+', url):
        return url
    return None


async def payment(session, key, order):
    if not key:
        raise BankaUnavailable('Missing BANKA key')
    checkout = order['checkout_method']
    selected = SIGNED_METHODS.get(checkout) or METHODS.get(checkout)
    headers = {'Authorization': 'Bearer ' + key}
    endpoint = 'https://api.banka.bot/v1/payments'
    options = {}
    method = 'GET'
    if order['payment_id']:
        endpoint += '/' + str(uuid.UUID(order['payment_id']))
    else:
        method = 'POST'
        headers['Idempotency-Key'] = order['order_id']
        rubles, remainder = divmod(order['amount_kopecks'], 100)
        if remainder or rubles <= 0:
            raise ValueError('Expected positive whole-ruble package price')
        options['json'] = {
            'amount': rubles, 'currency': 'RUB', 'order_id': order['order_id'],
            'description': f"Открытки по фото — {order['generations']} генераций",
        }
        if checkout in SIGNED_METHODS:
            options['json']['callback_url'] = CALLBACK_URL
            options['json']['success_url'] = SUCCESS_URL
        if selected:
            options['json']['method'] = selected
    async with session.request(method, endpoint, headers=headers, allow_redirects=False,
                               timeout=aiohttp.ClientTimeout(total=12), **options) as response:
        if response.status not in (200, 201):
            raise BankaUnavailable(f'BANKA HTTP {response.status}')
        data = json.loads(await response.read(), parse_float=Decimal, parse_int=Decimal)
    if not isinstance(data, dict):
        raise ValueError('Invalid BANKA response')
    if selected and data.get('method') != selected:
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
        raise ValueError('Invalid checkout link or buyer surcharge')
    return payment_id, status, url

def verify_event(raw, signature):
    secret = os.environ.get('BANKA_WEBHOOK_SECRET')
    if not secret:
        raise BankaUnavailable('Webhook disabled')
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not re.fullmatch('[a-f0-9]{64}', signature) or not hmac.compare_digest(expected, signature):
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
            str(uuid.UUID(str(payment_data.get('payment_id')))), payment_data.get('order_id'))
