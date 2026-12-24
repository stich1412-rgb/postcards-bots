from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

from . import banka
from .db import Database
from .keyboards import keyboard, main_menu_keyboard
from .max_client import MaxAPIError, MaxClient, MaxDeliveryUncertainError
from .payment_catalog import (AGREEMENT_URL, PRIVACY_URL, available_package,
                              available_packages)
from .payment_tax import purchase_tax_text, receipt_vat_code
from .partners import money, safe as partner_safe
from .payment_cutover import VATPaymentLinkReplacement
from .yandex_metrica import YandexMetricaClient


log = logging.getLogger(__name__)
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}$")
PRICING_IMAGE_PATH = Path(__file__).resolve().parent / 'assets' / 'pricing.png'
PAYMENT_GIFT_IMAGE_PATH = Path(__file__).resolve().parent / 'assets' / 'main_menu.png'
def valid_email(email: str) -> bool:
    return len(email) <= 254 and len(email.partition('@')[0]) <= 64 and bool(EMAIL_RE.fullmatch(email)) and '..' not in email


def masked_email(email: str) -> str:
    local, _, domain = email.partition('@')
    visible = local[:2] if len(local) > 2 else local[:1]
    return f'{visible}***@{domain}'


def safe_confirmation_url(url: Any) -> str | None:
    """Validate a link for display, independently of authenticated payment state."""
    if not isinstance(url, str) or not url or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return None
    try:
        parsed = urlparse(url)
        if (parsed.scheme != 'https' or parsed.username is not None
                or parsed.password is not None or parsed.port not in {None, 443}
                or parsed.hostname not in {'yoomoney.ru', 'yookassa.ru', '3ds-gate.yoomoney.ru'}):
            return None
    except ValueError:
        return None
    return url


def payment_keyboard(order_id: str, url: str | None = None, *, via_banka: bool = False) -> list[dict]:
    rows = []
    url = banka.checkout_url(url) if via_banka else safe_confirmation_url(url)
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
        description = f"Доступ к сервису «Открытки по фото»: {order['generations']} генераций"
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
        method = order['checkout_method'] if 'checkout_method' in order.keys() else None
        if method not in {None, 'other', 'sberbank', 'sbp'}:
            raise ValueError('Invalid checkout method')
        if method in {'sberbank', 'sbp'}:
            body['payment_method_data'] = {'type': method}
        return await self._request('POST', '/payments', body=body, idempotence_key=order['order_id'])


class PaymentService:
    def __init__(self, client: YooKassaClient, db: Database, max_client: MaxClient,
                 admin_ids: frozenset[int], metrica: YandexMetricaClient | None = None):
        self.client = client
        self.banka_key = os.getenv("BANKA_API_KEY", "").strip() if not client.test else ""
        self.db = db
        self.max = max_client
        self.admin_ids = admin_ids
        self.metrica = metrica
        self._worker: asyncio.Task | None = None
        self._vat_worker: asyncio.Task | None = None
        self._notification_lock = asyncio.Lock()
        self._metrica_lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(3)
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
        self._vat_worker = asyncio.create_task(VATPaymentLinkReplacement(self).run(), name='vat-payment-links')

    async def stop(self) -> None:
        if self._vat_worker:
            self._vat_worker.cancel()
            await asyncio.gather(self._vat_worker, return_exceptions=True)
            self._vat_worker = None
        if self._worker:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None

    async def show_packages(self, user_id: int) -> None:
        await self.db.cancel_purchase_session(user_id)
        rows = [[{'type': 'callback', 'text': package.label, 'payload': f'buy_package:{quantity}'}]
                for quantity, package in available_packages().items()]
        rows.append([{'type': 'callback', 'text': '🏠 Главное меню', 'payload': 'main_menu'}])
        user = await self.db.get_user(user_id)
        balance = int(user['balance']) if user is not None else 0
        message = (
            '🛒 **Купить генерации**\n\n'
            f'💳 Ваш текущий баланс: {balance} генераций'
        )
        attachments = keyboard(rows)
        try:
            token = await self._pricing_token()
            await self.max.send_image_token(user_id, token, message, attachments)
        except MaxDeliveryUncertainError:
            # The card may already be updated; never send a duplicate fallback.
            raise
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

    async def start_checkout(self, user_id: int, quantity: int, *, reminder_click_id: str | None = None) -> None:
        package = available_package(quantity)
        if package is None:
            await self.show_packages(user_id)
            return
        await self.db.cancel_purchase_session(user_id)
        await self.db.set_purchase_session(user_id, quantity, reminder_click_id=reminder_click_id)
        await self._create_order(user_id, package)

    async def resume_checkout(self, user_id: int) -> None:
        session = await self.db.purchase_session(user_id)
        package = available_package(int(session['generations'])) if session else None
        if package is None:
            await self.show_packages(user_id)
            return
        await self._create_order(user_id, package)

    async def _create_order(self, user_id: int, package: Any) -> None:
        order = await self.db.create_payment_order(
            user_id, None, package.rubles * 100, package.generations,
            expires_at=package.expires_at, choose_method=True,
        )
        if order is not None:
            await self.check_order(order['order_id'], user_id, create=True)
        elif not package.available():
            await self.show_packages(user_id)

    async def _fetch_and_apply(self, order: Any) -> Any:
        await self.db.touch_payment_check(order['order_id'])
        if order['checkout_method'] in banka.ORDER_METHODS:
            return await self._check_banka(order)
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

    async def _check_banka(self, order):
        if order['status'] not in {'creating', 'pending'}:
            return order
        order_id = order['order_id']
        if not order['payment_id'] and time.time() - order['created_at'] >= 23 * 3600:
            await self.db.mark_payment_creation_failed(order_id, review=True)
            await self._alert_admin(f'⚠️ BANKA BOT. Сверьте создание платежа {order_id}.')
            return await self.db.payment_order(order_id)
        payment_id, status, url = await banka.payment(self.client.session, self.banka_key, order)
        await self.db.apply_verified_payment(
            order_id, payment_id, status, url, None, admin_ids=self.admin_ids,
            metrica_enabled=self.metrica is not None, vk_enabled=bool(os.getenv('VK_ADS_PIXEL_ID')),
        )
        if status == 'review':
            await self._alert_admin(f'⚠️ BANKA BOT. Неполная оплата заказа {order_id}.')
        return await self.db.payment_order(order_id)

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
        confirmation = payment.get('confirmation')
        url = safe_confirmation_url(confirmation.get('confirmation_url') if isinstance(confirmation, dict) else None) or safe_confirmation_url(order['confirmation_url'])
        newly_credited = await self.db.apply_verified_payment(
            order['order_id'], payment_id, status, url, payment.get('receipt_registration'),
            admin_ids=self.admin_ids, metrica_enabled=self.metrica is not None,
            vk_enabled=bool(os.getenv("VK_ADS_PIXEL_ID")) and not self.client.test,
        )
        current = await self.db.payment_order(order['order_id'])
        if newly_credited and receipt_vat_code(order['created_at']) == 1 and receipt_vat_code(time.time()) == 7:
            await self._alert_admin(
                f"⚠️ Обнаружена оплата старой ссылки без НДС после перехода на 5%. "
                f"Заказ: {order['order_id']}. Проверьте дату расчёта и необходимость коррекции чека в ЮKassa. "
                'Оплата учтена, генерации начислены.'
            )
        if newly_credited and (other := await self.db.vat_other_paid_order(order['order_id'])):
            await self._alert_admin(
                f"⚠️ Оплачены обе ссылки при замене чека на НДС 5%. "
                f"Заказы: {order['order_id']} и {other['order_id']}. "
                'Обе оплаты учтены, пакеты начислены. Проверьте, требуется ли возврат одной оплаты.'
            )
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
        if order['status'] == 'choosing_method':
            await self._show_method_choice(order)
            return
        try:
            async with self._semaphore:
                order = await self._fetch_and_apply(order)
                replacement = await self.db.vat_replacement(order_id)
                if (replacement is not None and order['credited_at'] is None
                        and order['status'] in {'pending', 'canceled'}):
                    order_id = replacement['order_id']
                    order = await self._fetch_and_apply(replacement)
        except YooKassaError as exc:
            if create and 400 <= exc.status < 500 and exc.status != 429:
                await self.db.mark_payment_creation_failed(order_id)
            log.error('YooKassa order %s: %s', order_id, exc)
            await self.max.send_message(user_id, 'Не удалось подготовить или проверить оплату. '
                                        'Если вы уже оплатили, не платите повторно — проверка продолжится автоматически.',
                                        payment_keyboard(order_id))
            return
        except (aiohttp.ClientError, asyncio.TimeoutError, banka.BankaUnavailable):
            await self.max.send_message(user_id, 'Платёжный сервис временно недоступна. Не оплачивайте повторно: '
                                        'проверка продолжится автоматически.', payment_keyboard(order_id))
            return
        except ValueError:
            log.error('Payment verification mismatch; order=%s', order_id)
            await self._alert_admin(f'⚠️ Ошибка сверки платежа. Проверьте заказ {order_id} у платёжного провайдера.')
            await self.max.send_message(user_id, 'Не удалось подтвердить данные платежа. '
                                        'Не оплачивайте повторно, обратитесь к менеджеру.', payment_keyboard(order_id))
            return
        if order['credited_at'] is not None:
            await self._notify_orders()
            user = await self.db.get_user(user_id)
            await self.max.send_message(user_id, f"✅ Оплата подтверждена. Баланс: **{user['balance']}** генераций.", main_menu_keyboard())
        elif order['status'] == 'pending':
            label = f"{order['generations']} генераций — {order['amount_kopecks'] / 100:.2f} ₽"
            response = await self._send_checkout_message(user_id, f'**💳 {label}**\n\n'
                                        'Нажимая «Оплатить», вы соглашаетесь с '
                                        f'[Пользовательским соглашением]({AGREEMENT_URL}) и '
                                        f'[Политикой конфиденциальности]({PRIVACY_URL}).',
                                        payment_keyboard(order_id, order['confirmation_url'], via_banka=order['checkout_method'] in banka.ORDER_METHODS))
            await self.record_payment_link_message(order, response)
        elif order['status'] == 'waiting_for_capture':
            await self.max.send_message(user_id, 'Платёж обрабатывается. Подтверждение придёт автоматически.', payment_keyboard(order_id))
        elif order['status'] in {'canceled', 'failed'}:
            await self.max.send_message(user_id, 'Платёж отменён или не создан. Вы можете выбрать пакет заново.',
                                        keyboard([[{'type': 'callback', 'text': '🛒 Купить генерации', 'payload': 'buy_generations'}]]))
        else:
            await self.max.send_message(user_id, 'Платёж проверяется. Не оплачивайте повторно; обратитесь к менеджеру, если проверка затянется.', payment_keyboard(order_id))

    async def record_payment_link_message(self, order: Any, response: Any) -> None:
        body = response.get('body') if isinstance(response, dict) else None
        message_id = body.get('mid') if isinstance(body, dict) else None
        if isinstance(message_id, str) and message_id:
            try:
                await self.db.protect_message(message_id, int(order['user_id']),
                                              kind=f"payment_link:{order['order_id']}")
            except Exception:
                log.warning('Could not record checkout message; order=%s', order['order_id'])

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
        if order is None or order['checkout_method'] in banka.ORDER_METHODS:
            return
        async with self._semaphore:
            payment = await self.client.get_payment(payment_id)
            await self._apply(order, payment)
        await self._notify_orders()

    async def _notify_orders(self) -> None:
        async with self._notification_lock:
            for order in await self.db.payment_notifications():
                if not await self.db.claim_payment_delivery('user', order['order_id'], order['user_id']):
                    continue
                attempted = False
                try:
                    credited_generations = (
                        int(order['generations']) + int(order['promo_bonus_generations'])
                    )
                    text = (
                        '**🎉 Оплата прошла успешно!**\n\n'
                        f'Вам начислено **{credited_generations}** генераций. '
                        'Создайте открытку прямо сейчас!'
                    )
                    token = await self._gift_token()
                    attempted = True
                    response = await self.max.send_image_token(
                        order['user_id'], token,
                        text, main_menu_keyboard(),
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
                    await self.db.finish_payment_delivery('user', order['order_id'], order['user_id'], 'sent')
                    await self.db.mark_payment_notified(order['order_id'], 'sent')
                except Exception as exc:
                    await self._notification_failed('user', order, order['user_id'], exc, attempted)
            for order in await self.db.payment_admin_notifications():
                # Escape user-controlled fields; never include receipt email or secrets.
                def admin_safe(value: Any) -> str:
                    return re.sub(r'([\\`*_{}\[\]()<>#+.!|~-])', r'\\\1', str(value)).replace('\n', ' ').replace('\r', ' ')

                name = admin_safe(order['first_name'] or 'Без имени')
                source = admin_safe(order['acquisition_source'] or 'legacy')
                amount = f"{Decimal(order['amount_kopecks']) / 100:.2f}".replace('.', ',')
                bonus = int(order['promo_bonus_generations'])
                credited = int(order['generations']) + bonus
                promo_text = (
                    f"\nАкция: **+{bonus}**, всего начислено **{credited} генераций**"
                    if bonus else ''
                )
                text = (
                    '**💳 Новая оплата генераций!**\n\n'
                    f"Пользователь: {name}\nID: **{order['user_id']}**\n"
                    f"Пакет: **{order['generations']} генераций**{promo_text}\n"
                    f'Сумма: **{amount} ₽**\n'
                    f'Источник: {source}\n'
                    f"Заказ: {order['order_id']}\n\n"
                    '✅ Оплата подтверждена, генерации начислены.'
                )
                if int(order['admin_id']) in {7169743496, 1048917973}:
                    short_amount = f"{Decimal(order['amount_kopecks']) / 100:.2f}".rstrip('0').rstrip('.').replace('.', ',')
                    text = f'🥳 **Ура! Новая оплата** - {short_amount} ₽'
                if not await self.db.claim_payment_delivery('admin', order['order_id'], order['admin_id']):
                    continue
                try:
                    await self.max.send_message(order['admin_id'], text)
                    await self.db.finish_payment_delivery('admin', order['order_id'], order['admin_id'], 'sent')
                    await self.db.mark_payment_admin_notified(order['order_id'], order['admin_id'], 'sent')
                except Exception as exc:
                    await self._notification_failed('admin', order, order['admin_id'], exc, True)
            for order in await self.db.payment_partner_notifications():
                text = (
                    '**🤝 Покупка по вашей партнёрской ссылке!**\n\n'
                    f"Ссылка: **{partner_safe(order['link_name'])}**\n"
                    f"Куплено генераций: **{order['generations']}**\n"
                    f"Сумма оплаты: **{money(order['amount_kopecks'])}**\n"
                    f"Ваше вознаграждение ({order['rate_percent']}%): "
                    f"**{money(order['commission_kopecks'])}**\n\n"
                    'Покупка подтверждена ЮKassa, вознаграждение учтено в статистике.'
                )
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
                await self._fetch_and_apply(order)
            except YooKassaError as exc:
                if order['status'] == 'creating' and 400 <= exc.status < 500 and exc.status != 429:
                    await self.db.mark_payment_creation_failed(order['order_id'])
                log.warning('Payment reconciliation error: order=%s %s', order['order_id'], exc)
            except Exception:
                log.warning('Payment reconciliation failed: order=%s', order['order_id'])

    async def handle_banka_event(self, event_id, payment_id, order_id):
        order = await self.db.payment_order_by_provider_id(payment_id)
        if order is None:
            # Early events can beat the create response. Never use an incoming
            # payment ID to bind an unconfirmed local order.
            if isinstance(order_id, str) and len(order_id) == 36:
                local = await self.db.payment_order(order_id)
                if local is not None and local['checkout_method'] in banka.ORDER_METHODS and local['status'] == 'creating':
                    raise banka.BankaUnavailable('Waiting for payment ID')
            return
        if order['checkout_method'] not in banka.ORDER_METHODS or order['order_id'] != order_id:
            raise ValueError('Payment order mismatch')
        if await self.db.schedule_banka_check(event_id, order):
            self._payment_wakeup.set()

    async def _reconcile_loop(self) -> None:
        while True:
            self._payment_wakeup.clear()
            try:
                await asyncio.gather(*(self._reconcile_one(order) for order in await self.db.payments_to_reconcile()))
                await self._notify_orders()
                await self._send_metrica_payments()
            except Exception:
                log.exception('YooKassa reconciliation loop failed')
            try:
                await asyncio.wait_for(self._payment_wakeup.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass


    async def choose_method(self, order_id: str, user_id: int, method: str) -> None:
        if method not in banka.METHODS:
            await self.check_order(order_id, user_id)
            return
        if not self.banka_key:
            await self.max.send_message(user_id, 'Оплата временно недоступна. Попробуйте позже.')
            return
        order = await self.db.select_checkout_method(
            order_id, user_id, method, webhook=bool(os.getenv('BANKA_WEBHOOK_SECRET')),
        )
        if order is None:
            await self.max.send_message(user_id, 'Выбор оплаты устарел или недоступен. Выберите пакет заново.')
            await self.show_packages(user_id)
            return
        # The first choice is frozen in the database before any provider request.
        # Retries and competing button taps always use that same payment and method.
        await self.check_order(order_id, user_id, create=True)


    async def _show_method_choice(self, order: Any) -> None:
        if int(time.time()) - order['created_at'] >= 23 * 3600:
            await self.show_packages(order['user_id'])
            return
        await self._send_checkout_message(
            order['user_id'],
            f"**💳 {order['generations']} генераций — {order['amount_kopecks'] / 100:.2f} ₽**\n\n"
            'Выберите удобный способ оплаты 👇',
            keyboard([[{'type': 'callback', 'text': label,
                        'payload': f"pay_method:{order['order_id']}:{method}"}]
                      for method, label in (
                          ('banka_sbp', '🇷🇺 СБП'),
                          ('banka_card', '💳 Банковская карта'),
                      )]),
        )


    async def _notification_failed(self, kind, order, recipient, exc, attempted):
        # Known rejections can retry with backoff. A lost ACK is never resent.
        uncertain = isinstance(exc, MaxDeliveryUncertainError) or (attempted and not isinstance(exc, MaxAPIError))
        denied = isinstance(exc, MaxAPIError) and exc.status == 403
        status = 'uncertain' if uncertain else 'denied' if denied else 'pending'
        await self.db.finish_payment_delivery(kind, order['order_id'], recipient, status, type(exc).__name__)
        if uncertain or denied:
            if kind == 'user':
                await self.db.mark_payment_notified(order['order_id'], status)
            else:
                await self.db.mark_payment_admin_notified(order['order_id'], recipient, status)
        log.warning('Payment notification deferred kind=%s order=%s status=%s', kind, order['order_id'], status)

    async def _send_checkout_message(self, user_id, text, attachments=None):
        token = None
        if hasattr(self.max, 'callback_menu_edit_active') and not self.max.callback_menu_edit_active():
            message_id = await self.db.last_checkout_card(user_id)
            if message_id:
                token = self.max.begin_callback_menu_edit('', user_id, message_id)
        try:
            response = await self.max.send_message(user_id, text, attachments)
        finally:
            if token is not None:
                self.max.end_callback_menu_edit(token)
        body = response.get('body') if isinstance(response, dict) else None
        message_id = body.get('mid') if isinstance(body, dict) else None
        if isinstance(message_id, str):
            try:
                await self.db.remember_checkout_card(user_id, message_id)
            except Exception:
                log.warning('Could not remember checkout card')
        return response
