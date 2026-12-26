from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

from . import banka
from .db import Database
from .keyboards import keyboard, main_menu_for_user
from .max_client import MaxAPIError, MaxClient
from .payment_catalog import (AGREEMENT_URL, PRIVACY_URL, STARTER_PACKAGE, available_package,
                              available_packages)
from .partners import money
from .yandex_metrica import YandexMetricaClient


log = logging.getLogger(__name__)
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}$")
PRICING_IMAGE_PATH = Path(__file__).resolve().parent / 'assets' / 'pricing.png'
PAYMENT_GIFT_IMAGE_PATH = Path(__file__).resolve().parent / 'assets' / 'payment_success.png'
SONG_GIFT_SECRET_PATH = Path('/run/secrets/payment-song-gift')
SONG_GIFT_API_URL = os.getenv(
    'SONG_GIFT_API_URL',
    'https://bot.wildglade.site/moyapesnya/internal/postcard-gift',
)
NO_EMAIL_RECEIPT_ADDRESS = 'example@mail.ru'
# 2026-11-01 00:00 Europe/Moscow, independent of the server timezone.
VAT_5_START_AT = int(datetime(2026, 11, 1, tzinfo=timezone(timedelta(hours=3))).timestamp())


def receipt_vat_code(created_at: int) -> int:
    # Bind VAT to the durable order, never the retry time: the same provider
    # idempotence key must retain exactly the same request across midnight.
    return 7 if created_at >= VAT_5_START_AT else 1


async def grant_song_demo_for_payment(
    session: aiohttp.ClientSession, order_id: str, user_id: int,
) -> None:
    """Ask the song bot to persist one demo, authenticated and idempotent by order."""
    if not SONG_GIFT_SECRET_PATH.is_file():
        raise FileNotFoundError('Song gift authentication is unavailable')
    body = json.dumps(
        {'order_id': order_id, 'user_id': user_id}, separators=(',', ':'),
    ).encode()
    signature = hmac.new(
        SONG_GIFT_SECRET_PATH.read_bytes().strip(), body, hashlib.sha256,
    ).hexdigest()
    async with session.post(
        SONG_GIFT_API_URL, data=body,
        headers={
            'Content-Type': 'application/json',
            'X-Postcard-Gift-Signature': signature,
        },
        timeout=aiohttp.ClientTimeout(total=10),
    ) as response:
        response.raise_for_status()
        result = await response.json()
        if result.get('ok') is not True:
            raise RuntimeError('Song gift was not confirmed')


def valid_email(email: str) -> bool:
    return len(email) <= 254 and len(email.partition('@')[0]) <= 64 and bool(EMAIL_RE.fullmatch(email)) and '..' not in email


def masked_email(email: str) -> str:
    local, _, domain = email.partition('@')
    visible = local[:2] if len(local) > 2 else local[:1]
    return f'{visible}***@{domain}'


def payment_keyboard(order_id: str, url: str | None = None, *, via_banka: bool = False) -> list[dict]:
    rows = []
    if via_banka:
        url = banka.checkout_url(url)
    if url:
        rows.append([{'type': 'link', 'text': '💳 Оплатить', 'url': url}])
    rows.append([{'type': 'callback', 'text': '✅ Проверить оплату', 'payload': f'pay_check:{order_id}'}])
    rows.append([{'type': 'callback', 'text': '↩️ К пакетам', 'payload': 'buy_generations'}])
    return keyboard(rows)


class YooKassaError(RuntimeError):
    def __init__(self, status: int, code: str):
        super().__init__(f'YooKassa HTTP {status} ({code})')
        self.status = status


class YooKassaClient:
    BASE_URL = os.getenv('YOOKASSA_API_BASE_URL', 'https://api.yookassa.ru/v3')

    def __init__(self, shop_id: str, secret_key: str, session: aiohttp.ClientSession,
                 return_url: str):
        self.shop_id = shop_id
        self.secret_key = secret_key
        self.session = session
        self.return_url = return_url
        self.test = secret_key.startswith('test_')

    async def _request(self, method: str, path: str, *, body: dict | None = None,
                       idempotence_key: str | None = None) -> dict[str, Any]:
        for attempt in range(4):
            try:
                async with self.session.request(
                    method, self.BASE_URL + path, json=body,
                    auth=aiohttp.BasicAuth(self.shop_id, self.secret_key),
                    headers={'Idempotence-Key': idempotence_key} if idempotence_key else {},
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as response:
                    try:
                        payload = await response.json(content_type=None)
                    except (ValueError, aiohttp.ClientError):
                        raise YooKassaError(response.status, 'invalid_response') from None
                    if response.status >= 400:
                        raise YooKassaError(response.status, str(payload.get('code', 'unknown')))
                    if not isinstance(payload, dict):
                        raise YooKassaError(502, 'invalid_response')
                    return payload
            except (aiohttp.ClientError, asyncio.TimeoutError, YooKassaError) as exc:
                retryable = not isinstance(exc, YooKassaError) or exc.status == 429 or exc.status >= 500
                if not retryable or attempt == 3:
                    raise
                log.warning('YooKassa transient error; retry %s/3', attempt + 1)
                await asyncio.sleep(min(2 ** attempt, 8))
        raise RuntimeError('Unreachable')

    async def me(self) -> dict[str, Any]:
        return await self._request('GET', '/me')

    async def get_payment(self, payment_id: str) -> dict[str, Any]:
        uuid.UUID(payment_id)
        return await self._request('GET', f'/payments/{payment_id}')

    async def create_payment(self, order: Any) -> dict[str, Any]:
        amount = f"{Decimal(order['amount_kopecks']) / 100:.2f}"
        description = f"Доступ к сервису «Пикси | AI фотосессии»: {order['generations']} генераций"
        body = {
            'amount': {'value': amount, 'currency': 'RUB'},
            'capture': True,
            'confirmation': {'type': 'redirect', 'return_url': self.return_url},
            'description': description,
            'metadata': {'order_id': order['order_id'], 'user_id': str(order['user_id']),
                         'generations': str(order['generations'])},
            'receipt': {
                'customer': {'email': order['email']},
                'items': [{'description': description, 'quantity': '1.000',
                           'amount': {'value': amount, 'currency': 'RUB'},
                           'vat_code': receipt_vat_code(order['created_at']),
                           'payment_mode': 'full_payment',
                           'payment_subject': 'service', 'measure': 'piece'}],
                'internet': True,
            },
        }
        if order['checkout_method'] == 'sbp':
            # The buyer chose SBP: open the YooKassa page on that method.
            body['payment_method_data'] = {'type': 'sbp'}
        return await self._request('POST', '/payments', body=body, idempotence_key=order['order_id'])


class PaymentService:
    def __init__(self, client: YooKassaClient, db: Database, max_client: MaxClient,
                 admin_ids: frozenset[int], metrica: YandexMetricaClient | None = None):
        self.client = client
        self.db = db
        self.max = max_client
        self.admin_ids = admin_ids
        self.metrica = metrica
        self._worker: asyncio.Task | None = None
        self._notification_lock = asyncio.Lock()
        self._metrica_lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(3)
        # Repeat buyers may pay by SBP through BANKA; everything else stays with YooKassa.
        # The key stays loaded when BANKA is switched off so that payments already
        # created there are still checked and credited.
        self.banka_key = os.getenv('BANKA_API_KEY', '').strip()
        self.banka_new_orders = banka.enabled()
        self._payment_wakeup = asyncio.Event()
        self._pricing_image_token: str | None = None
        self._pricing_image_lock = asyncio.Lock()
        self._gift_image_token: str | None = None
        self._gift_image_lock = asyncio.Lock()

    async def start(self) -> None:
        me = await self.client.me()
        if (str(me.get('account_id')) != self.client.shop_id
                or me.get('status') != 'enabled'
                or me.get('test') is not self.client.test
                or not me.get('fiscalization', {}).get('enabled')
                or me.get('fiscalization', {}).get('provider') != 'yoo_receipt'):
            raise RuntimeError('YooKassa shop or receipt settings do not match configuration')
        self._worker = asyncio.create_task(self._reconcile_loop(), name='yookassa-reconcile')

    async def stop(self) -> None:
        if self._worker:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None

    async def show_packages(self, user_id: int) -> None:
        await self.db.cancel_purchase_session(user_id)
        rows = [[{'type': 'callback', 'text': package.label, 'payload': f'buy_package:{quantity}'}]
                for quantity, package in available_packages().items()]
        rows.append([{'type': 'callback', 'text': '↩️ Назад', 'payload': 'main_menu'}])
        user = await self.db.get_user(user_id)
        balance = int(user['balance']) if user else 0
        message = f'💳 Баланс: {balance} генераций'
        attachments = keyboard(rows)
        try:
            token = await self._pricing_token()
            await self.max.send_image_token(user_id, token, message, attachments)
        except Exception:
            log.exception('Could not send pricing image to user %s', user_id)
            await self.max.send_message(user_id, message, attachments)

    async def _pricing_token(self) -> str:
        async with self._pricing_image_lock:
            if self._pricing_image_token:
                return self._pricing_image_token
            content = await asyncio.to_thread(PRICING_IMAGE_PATH.read_bytes)
            asset_key = f'pricing:{hashlib.sha256(content).hexdigest()}'
            token = await self.db.cached_asset_token(asset_key)
            if not token:
                token = await self.max.upload_image(content, PRICING_IMAGE_PATH.name)
                await self.db.cache_asset_token(asset_key, token)
            self._pricing_image_token = token
            return token

    async def _gift_token(self) -> str:
        async with self._gift_image_lock:
            if self._gift_image_token:
                return self._gift_image_token
            content = await asyncio.to_thread(PAYMENT_GIFT_IMAGE_PATH.read_bytes)
            asset_key = f'payment-gift:{hashlib.sha256(content).hexdigest()}'
            token = await self.db.cached_asset_token(asset_key)
            if not token:
                token = await self.max.upload_image(content, PAYMENT_GIFT_IMAGE_PATH.name)
                await self.db.cache_asset_token(asset_key, token)
            self._gift_image_token = token
            return token

    async def show_consent(self, user_id: int, quantity: int) -> None:
        package = available_package(quantity)
        if package is None:
            await self.show_packages(user_id)
            return
        # Legacy entry point now goes directly to receipt details.
        await self.request_email(user_id, quantity, package.rubles)

    async def request_email(
        self, user_id: int, quantity: int, accepted_rubles: int | None = None,
        *, force_prompt: bool = False,
    ) -> None:
        package = available_package(quantity)
        if package is None:
            await self.show_packages(user_id)
            return
        if accepted_rubles != package.rubles:
            # Stale checkout callbacks must return to current package prices.
            await self.show_packages(user_id)
            return
        await self.db.set_purchase_session(user_id, quantity)
        saved_email = await self.db.saved_receipt_email(user_id)
        if saved_email and valid_email(saved_email) and not force_prompt:
            await self._create_order(user_id, package, saved_email, saved=True)
            return
        await self.max.send_message(
            user_id, '📧 Отправьте email для чека\n\n'
            'Пример: example@yandex.ru (для чека).',
            self._email_keyboard(include_no_email=True),
        )

    @staticmethod
    def _email_keyboard(*, include_no_email: bool = True) -> list[dict]:
        rows = []
        if include_no_email:
            rows.append([{'type': 'callback', 'text': 'У меня нет почты', 'payload': 'buy_no_email'}])
        return keyboard(rows)

    async def use_no_email(self, user_id: int) -> None:
        session = await self.db.purchase_session(user_id)
        if session is None:
            await self.show_packages(user_id)
            return
        package = available_package(int(session['generations']))
        if package is None:
            await self.show_packages(user_id)
            return
        # This fallback is for one purchase only, not the user's saved address.
        await self._create_order(
            user_id, package, NO_EMAIL_RECEIPT_ADDRESS, saved=False, fallback=True
        )

    async def handle_email(self, user_id: int, text: str) -> bool:
        session = await self.db.purchase_session(user_id)
        if session is None:
            return False
        email = text.strip()
        if not valid_email(email):
            await self.max.send_message(
                user_id,
                'Проверьте email и отправьте его ещё раз, например: example@yandex.ru',
                self._email_keyboard(),
            )
            return True
        quantity = int(session['generations'])
        package = available_package(quantity)
        if package is None:
            await self.show_packages(user_id)
            return True
        await self.db.save_receipt_email(user_id, email)
        await self._create_order(user_id, package, email, saved=False)
        return True

    async def _create_order(
        self, user_id: int, package: Any, email: str, *, saved: bool,
        fallback: bool = False,
    ) -> None:
        # Every buyer picks the method first, as in the MAX postcard bot.
        choose = True
        order = await self.db.create_payment_order(
            user_id, email, package.rubles * 100, package.generations,
            expires_at=package.expires_at, choose_method=choose,
        )
        if order is not None and choose:
            label = f"{order['generations']} генераций — {order['amount_kopecks'] / 100:.2f} ₽"
            order_id = order['order_id']
            await self.max.send_message(user_id, f'**💳 {label}**\n\nВыберите способ оплаты:', keyboard([
                [{'type': 'callback', 'text': '🇷🇺 СБП (любой банк)', 'payload': f'pay_method:{order_id}:sbp'}],
                [{'type': 'callback', 'text': '🏦 Другие способы', 'payload': f'pay_method:{order_id}:other'}],
                [{'type': 'callback', 'text': '↩️ К пакетам', 'payload': 'buy_generations'}],
            ]))
        elif order is not None:
            await self.check_order(order['order_id'], user_id, create=True)
        elif not package.available():
            await self.show_packages(user_id)

    async def choose_method(self, order_id: str, user_id: int, choice: str) -> None:
        # Provider-specific values are chosen here, never taken from a button.
        if choice == 'sbp':
            # Repeat buyers pay by SBP through BANKA, a first purchase through YooKassa.
            if (self.banka_new_orders and self.banka_key
                    and await self.db.has_successful_payment(user_id)):
                method = 'banka_sbp_webhook' if banka.callback_url() else 'banka_sbp'
            else:
                method = 'sbp'
        elif choice == 'other':
            method = 'yookassa'
        else:
            method = ''
        order = await self.db.select_checkout_method(order_id, user_id, method)
        if order is None:
            current = await self.db.payment_order(order_id)
            if (current is not None and current['user_id'] == user_id
                    and current['status'] != 'choosing_method'):
                # A second tap: show the payment that already exists for this order.
                await self.check_order(order_id, user_id)
                return
            await self.max.send_message(
                user_id, 'Выбор оплаты устарел или недоступен. Выберите пакет заново.',
                keyboard([[{'type': 'callback', 'text': '🛒 Пополнить', 'payload': 'buy_generations'}]]))
            return
        await self.check_order(order_id, user_id, create=True)

    async def _check_banka(self, order: Any, *, background: bool = False) -> Any:
        """Create or re-read the order's BANKA payment and apply its verified state."""
        if order['status'] not in {'creating', 'pending'}:
            return order
        order_id = order['order_id']
        await self.db.touch_payment_check(order_id)
        creating = not order['payment_id']
        try:
            if creating and not (self.banka_new_orders and self.banka_key):
                raise banka.BankaUnavailable('BANKA is switched off')
            if creating and time.time() - order['created_at'] >= 23 * 3600:
                raise banka.BankaUnavailable('Creation window expired')
            payment_id, status, url = await banka.payment(
                self.client.session, self.banka_key, order,
                description=f"Пикси | AI фотосессии — {order['generations']} генераций",
                background=background, return_url=self.client.return_url,
            )
        except (banka.BankaUnavailable, aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            if not creating:
                raise
            # Nothing was shown to the buyer yet. Hand the order to YooKassa SBP; a BANKA
            # payment that may exist after an unanswered request stays unused.
            if not await self.db.fallback_checkout_method(order_id):
                raise
            log.warning('BANKA payment not created, using YooKassa: order=%s reason=%s',
                        order_id, type(exc).__name__ if not isinstance(exc, banka.BankaUnavailable) else exc)
            return await self.db.payment_order(order_id)
        await self.db.apply_verified_payment(
            order_id, payment_id, status, url, None, admin_ids=self.admin_ids,
            metrica_enabled=self.metrica is not None, vk_enabled=not self.client.test,
        )
        if status == 'pending':
            await self.db.defer_payment_check(
                order_id, banka.poll_delay(int(time.time()) - int(order['created_at'])))
        elif status == 'review':
            await self._alert_admin(f'⚠️ BANKA. Неполная оплата заказа {order_id}, генерации не начислены.')
        return await self.db.payment_order(order_id)

    async def handle_banka_event(self, event_id: str, payment_id: str, order_id: Any, status: str) -> None:
        """A webhook never credits anything: it only wakes the authenticated check."""
        order = await self.db.payment_order_by_provider_id(payment_id)
        if order is None:
            local = (await self.db.payment_order(order_id)
                     if isinstance(order_id, str) and len(order_id) == 36 else None)
            if (local is not None and local['checkout_method'] in banka.ORDER_METHODS
                    and local['status'] == 'creating'):
                # The event beat our own create response; the provider will retry.
                raise banka.BankaUnavailable('Waiting for payment ID')
            if status == 'paid':
                log.error('BANKA paid event for an unknown payment: order=%s', order_id)
                await self._alert_admin(
                    f'⚠️ BANKA сообщила об оплате, которой нет в боте. Заказ: {order_id}. Сверьте в кабинете BANKA.')
            return
        if order['checkout_method'] not in banka.ORDER_METHODS or order['order_id'] != order_id:
            raise ValueError('Payment order mismatch')
        if await self.db.schedule_banka_check(event_id, order):
            self._payment_wakeup.set()

    async def _fetch_and_apply(self, order: Any, *, background: bool = False) -> Any:
        if order['status'] == 'choosing_method':
            return order
        if order['checkout_method'] in banka.ORDER_METHODS:
            order = await self._check_banka(order, background=background)
            if order['checkout_method'] in banka.ORDER_METHODS:
                return order
            # BANKA could not create the payment: the order now belongs to YooKassa.
        await self.db.touch_payment_check(order['order_id'])
        if order['payment_id']:
            payment = await self.client.get_payment(order['payment_id'])
        elif order['status'] == 'creating':
            # Provider idempotence keys expire after 24 hours. Never blindly create again later.
            if int(time.time()) - order['created_at'] >= 23 * 3600:
                await self.db.mark_payment_creation_failed(order['order_id'], review=True)
                await self._alert_admin(f"⚠️ Требуется сверка неопределённого платежа: {order['order_id']}")
                return await self.db.payment_order(order['order_id'])
            payment = await self.client.create_payment(order)
        else:
            return order
        await self._apply(order, payment)
        return await self.db.payment_order(order['order_id'])

    async def _apply(self, order: Any, payment: dict[str, Any]) -> None:
        if order['checkout_method'] in banka.ORDER_METHODS:
            raise ValueError('Incorrect payment provider')
        payment_id = str(payment.get('id', ''))
        uuid.UUID(payment_id)
        metadata = payment.get('metadata') or {}
        try:
            value = Decimal(payment.get('amount', {}).get('value', 'invalid'))
            amount_matches = value.is_finite() and value * 100 == order['amount_kopecks']
        except (InvalidOperation, TypeError):
            amount_matches = False
        if (not amount_matches or payment.get('amount', {}).get('currency') != 'RUB'
                or str(payment.get('recipient', {}).get('account_id')) != self.client.shop_id
                or payment.get('test') is not self.client.test
                or metadata.get('order_id') != order['order_id']
                or metadata.get('user_id') != str(order['user_id'])
                or metadata.get('generations') != str(order['generations'])
                or (order['payment_id'] and payment_id != order['payment_id'])):
            raise ValueError('YooKassa payment validation failed')
        status = payment.get('status')
        if status not in {'pending', 'waiting_for_capture', 'succeeded', 'canceled'}:
            raise ValueError('Unexpected payment status')
        if status == 'succeeded' and payment.get('paid') is not True:
            raise ValueError('Succeeded payment is not paid')
        url = payment.get('confirmation', {}).get('confirmation_url')
        if url:
            parsed = urlparse(url)
            if (parsed.scheme != 'https' or parsed.username or parsed.password
                    or parsed.hostname not in {'yoomoney.ru', 'yookassa.ru', '3ds-gate.yoomoney.ru'}):
                raise ValueError('Unexpected payment confirmation URL')
        await self.db.apply_verified_payment(
            order['order_id'], payment_id, status, url, payment.get('receipt_registration'),
            admin_ids=self.admin_ids, metrica_enabled=self.metrica is not None,
            vk_enabled=not self.client.test,
        )
        current = await self.db.payment_order(order['order_id'])
        if (current['receipt_alerted_at'] is None and current['credited_at'] is not None and
                (current['receipt_status'] == 'canceled' or
                 (current['receipt_status'] == 'pending' and current['credited_at'] is not None
                  and int(time.time()) - current['credited_at'] >= 3 * 86400))):
            await self._alert_admin(f"⚠️ Проверьте регистрацию чека в ЮKassa. Заказ: {order['order_id']}")
            await self.db.mark_receipt_alerted(order['order_id'])

    async def check_order(self, order_id: str, user_id: int, *, create: bool = False) -> None:
        order = await self.db.payment_order(order_id)
        if order is None or order['user_id'] != user_id:
            await self.max.send_message(user_id, 'Платёж не найден.')
            return
        try:
            async with self._semaphore:
                order = await self._fetch_and_apply(order)
        except YooKassaError as exc:
            if create and 400 <= exc.status < 500 and exc.status != 429:
                await self.db.mark_payment_creation_failed(order_id)
            log.error('YooKassa order %s: %s', order_id, exc)
            await self.max.send_message(user_id, 'Не удалось подготовить или проверить оплату. '
                                        'Если вы уже оплатили, не платите повторно — проверка продолжится автоматически.',
                                        payment_keyboard(order_id))
            return
        except (aiohttp.ClientError, asyncio.TimeoutError, banka.BankaUnavailable):
            await self.max.send_message(user_id, 'Платёжный сервис временно недоступен. Не оплачивайте повторно: '
                                        'проверка продолжится автоматически.', payment_keyboard(order_id))
            return
        except ValueError:
            log.error('Payment verification mismatch; order=%s', order_id)
            provider = 'BANKA' if order['checkout_method'] in banka.ORDER_METHODS else 'ЮKassa'
            await self._alert_admin(f'⚠️ Ошибка сверки платежа. Проверьте заказ {order_id} в {provider}.')
            await self.max.send_message(user_id, 'Не удалось подтвердить данные платежа. '
                                        'Не оплачивайте повторно, обратитесь к менеджеру.', payment_keyboard(order_id))
            return
        if order['credited_at'] is not None:
            await self._notify_orders()
            user = await self.db.get_user(user_id)
            await self.max.send_message(user_id, f"✅ Оплата подтверждена. Баланс: **{user['balance']}** генераций.", await main_menu_for_user(self.db, user_id))
        elif order['status'] == 'pending':
            label = f"{order['generations']} генераций — {order['amount_kopecks'] / 100:.2f} ₽"
            await self.max.send_message(user_id, f'**💳 {label}**\n\n'
                                        f'Нажимая «Оплатить», вы соглашаетесь с '
                                        f'[Пользовательским соглашением]({AGREEMENT_URL}) и '
                                        f'[Политикой конфиденциальности]({PRIVACY_URL}).',
                                        payment_keyboard(order_id, order['confirmation_url'],
                                                         via_banka=order['checkout_method'] in banka.ORDER_METHODS))
        elif order['status'] == 'waiting_for_capture':
            await self.max.send_message(user_id, 'Платёж обрабатывается. Подтверждение придёт автоматически.', payment_keyboard(order_id))
        elif order['status'] in {'canceled', 'failed'}:
            await self.max.send_message(user_id, 'Платёж отменён или не создан. Вы можете выбрать пакет заново.',
                                        keyboard([[{'type': 'callback', 'text': '🛒 Пополнить', 'payload': 'buy_generations'}]]))
        else:
            await self.max.send_message(user_id, 'Платёж проверяется. Не оплачивайте повторно; обратитесь к менеджеру, если проверка затянется.', payment_keyboard(order_id))

    async def handle_webhook(self, payload: dict[str, Any]) -> None:
        if payload.get('type') != 'notification' or payload.get('event') not in {'payment.succeeded', 'payment.canceled'}:
            return
        obj = payload.get('object') or {}
        payment_id = obj.get('id')
        try:
            uuid.UUID(str(payment_id))
        except (ValueError, TypeError, AttributeError):
            return
        order = await self.db.payment_order_by_provider_id(payment_id)
        if order is None:
            # A webhook may beat the create-payment response. Metadata is only a lookup hint;
            # all fields are then independently checked via authenticated provider API.
            order = await self.db.payment_order(str((obj.get('metadata') or {}).get('order_id', '')))
        if order is None:
            return
        async with self._semaphore:
            payment = await self.client.get_payment(payment_id)
            await self._apply(order, payment)
        await self._notify_orders()

    async def _notify_orders(self) -> None:
        async with self._notification_lock:
            for order in await self.db.payment_notifications():
                try:
                    credited_generations = (
                        int(order['generations']) + int(order['promo_bonus_generations'])
                    )
                    text = (
                        '**🎉 Оплата прошла успешно!**\n\n'
                        f'Вам начислено **{credited_generations}** генераций. '
                        'Создайте новую фотосессию в Пикси 📸'
                    )
                    response = await self.max.send_image_token(
                        order['user_id'], await self._gift_token(),
                        text, await main_menu_for_user(self.db, order['user_id']),
                    )
                    body = response.get('body') if isinstance(response, dict) else None
                    message_id = body.get('mid') if isinstance(body, dict) else None
                    if isinstance(message_id, str) and message_id:
                        try:
                            await self.db.protect_message(
                                message_id, int(order['user_id']), 'payment_confirmation',
                            )
                        except Exception:
                            # The caption is protected by callback handling too.
                            # Do not send a duplicate confirmation just to retry bookkeeping.
                            log.exception('Could not protect paid order message %s', order['order_id'])
                    await self.db.mark_payment_notified(order['order_id'], 'sent')
                except MaxAPIError as exc:
                    if exc.status == 403:
                        await self.db.mark_payment_notified(order['order_id'], 'denied')
                    else:
                        log.warning('Could not notify paid order %s', order['order_id'])
                except Exception:
                    log.warning('Could not notify paid order %s', order['order_id'])
            for order in await self.db.payment_admin_notifications():
                amount = f"{Decimal(order['amount_kopecks']) / 100:.2f}".rstrip('0').rstrip('.').replace('.', ',')
                text = f'🥳 **Ура! Новая оплата** - {amount} ₽'
                try:
                    await self.max.send_message(order['admin_id'], text)
                    await self.db.mark_payment_admin_notified(order['order_id'], order['admin_id'], 'sent')
                except MaxAPIError as exc:
                    if exc.status == 403:
                        await self.db.mark_payment_admin_notified(order['order_id'], order['admin_id'], 'denied')
                    else:
                        log.warning('Could not notify admin %s of paid order %s', order['admin_id'], order['order_id'])
                except Exception:
                    log.warning('Could not notify admin %s of paid order %s', order['admin_id'], order['order_id'])
            for order in await self.db.payment_partner_notifications():
                amount = money(order['commission_kopecks']).replace(',00 ₽', ' ₽')
                text = f'💰 Вам начислено: {amount}'
                try:
                    await self.max.send_message(
                        order['partner_id'], text,
                        keyboard([[{'type': 'callback', 'text': '🤝 Моя статистика',
                                   'payload': 'partner'}]]),
                    )
                    await self.db.mark_payment_partner_notified(order['order_id'], 'sent')
                except MaxAPIError as exc:
                    if exc.status == 403:
                        await self.db.mark_payment_partner_notified(order['order_id'], 'denied')
                    else:
                        log.warning('Could not notify partner %s of paid order %s',
                                    order['partner_id'], order['order_id'])
                except Exception:
                    log.warning('Could not notify partner %s of paid order %s',
                                order['partner_id'], order['order_id'])

    async def _alert_admin(self, text: str) -> None:
        for admin_id in self.admin_ids:
            try:
                await self.max.send_message(admin_id, text)
            except Exception:
                log.warning('Could not deliver payment alert to admin')

    async def _send_metrica_payments(self) -> None:
        if self.metrica is None:
            return
        async with self._metrica_lock:
            for order in await self.db.pending_payment_metrica_events():
                try:
                    await self.metrica.track_payment(
                        int(order['user_id']),
                        str(order['metrica_client_id'] or order['user_id']),
                        str(order['acquisition_source'] or 'legacy'),
                        str(order['order_id']),
                        int(order['amount_kopecks']),
                        int(order['generations']),
                    )
                except Exception:
                    log.exception('Could not send payment_max for order %s', order['order_id'])
                    await self.db.mark_payment_metrica_attempt(order['order_id'], sent=False)
                else:
                    await self.db.mark_payment_metrica_attempt(order['order_id'], sent=True)

    async def _reconcile_one(self, order: Any) -> None:
        async with self._semaphore:
            try:
                await self._fetch_and_apply(order, background=True)
            except YooKassaError as exc:
                if order['status'] == 'creating' and 400 <= exc.status < 500 and exc.status != 429:
                    await self.db.mark_payment_creation_failed(order['order_id'])
                log.warning('Payment reconciliation error: order=%s %s', order['order_id'], exc)
            except Exception:
                log.warning('Payment reconciliation failed: order=%s', order['order_id'])

    async def _reconcile_loop(self) -> None:
        while True:
            self._payment_wakeup.clear()
            try:
                await self.db.expire_unchosen_payments()
                await asyncio.gather(*(self._reconcile_one(order) for order in await self.db.payments_to_reconcile()))
                await self._notify_orders()
                await self._send_metrica_payments()
            except Exception:
                log.exception('YooKassa reconciliation loop failed')
            try:
                # A verified BANKA webhook makes its order due at once.
                await asyncio.wait_for(self._payment_wakeup.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass
