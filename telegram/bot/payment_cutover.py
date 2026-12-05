"""One-time VAT changeover, with durable replacement orders and notifications."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from .max_client import MaxAPIError
from .payment_tax import VAT_5_START_AT

if TYPE_CHECKING:
    from .yookassa import PaymentService

log = logging.getLogger(__name__)


class VATPaymentLinkReplacement:
    def __init__(self, payments: PaymentService):
        self.payments = payments

    async def run_once(self) -> None:
        from .yookassa import valid_email

        if time.time() < VAT_5_START_AT:
            return
        service = self.payments
        for order in await service.db.vat_replacement_candidates(VAT_5_START_AT):
            try:
                async with service._semaphore:
                    # Query the provider; never infer expiry from a local one-hour timer.
                    payment = await service.client.get_payment(order['payment_id'])
                    await service._apply(order, payment)
                    if (payment['status'] != 'pending' or payment.get('paid') is not False
                            or payment.get('suspended_until')):
                        continue
                    email = await service.db.saved_receipt_email(order['user_id'])
                    if not email or not valid_email(email):
                        log.warning('VAT replacement needs receipt email; order=%s', order['order_id'])
                        continue
                    await service.db.create_vat_replacement(order['order_id'], email, VAT_5_START_AT)
            except Exception:
                log.exception('VAT replacement preparation failed; order=%s', order['order_id'])
        for replacement in await service.db.vat_replacements_to_notify():
            try:
                async with service._semaphore:
                    await self._notify(replacement)
            except MaxAPIError as exc:
                if exc.status == 403:
                    await service.db.mark_vat_replacement_notified(replacement['original_order_id'], 'denied')
                else:
                    log.warning('VAT replacement delivery will retry; order=%s', replacement['original_order_id'])
            except Exception:
                log.exception('VAT replacement will retry; order=%s', replacement['original_order_id'])

    async def _notify(self, replacement) -> None:
        from .yookassa import payment_keyboard

        service = self.payments
        original_id = replacement['original_order_id']
        if await self._original_is_processing(original_id):
            await service.db.mark_vat_replacement_notified(original_id, 'suppressed')
            return
        order = await service.db.payment_order(replacement['replacement_order_id'])
        order = await service._fetch_and_apply(order)
        # Creation retries use the same persisted replacement UUID and VAT snapshot.
        if order['status'] != 'pending' or order['credited_at'] is not None:
            await service.db.mark_vat_replacement_notified(original_id, 'suppressed')
            return
        if not order['confirmation_url']:
            raise ValueError('Replacement payment has no confirmation URL')
        # The original may have settled while the new link was being prepared.
        if await self._original_is_processing(original_id):
            await service.db.mark_vat_replacement_notified(original_id, 'suppressed')
            return
        text = (f"**💳 Обновлена ссылка на оплату: {order['generations']} генераций**\n\n"
                f"Сумма прежняя — **{order['amount_kopecks'] / 100:.2f} ₽**, включая НДС 5%.\n"
                'Для оплаты используйте новую ссылку ниже. Старую ссылку не оплачивайте. '
                'Если вы уже оплатили, повторно платить не нужно: проверка продолжится автоматически.')
        buttons = payment_keyboard(order['order_id'], order['confirmation_url'])
        # Update every checkout message recorded since installation. If Telegram no
        # longer permits an edit, the fresh message still provides the new link.
        for message_id in await service.db.payment_link_message_ids(original_id):
            try:
                await service.max.edit_message(message_id, text, buttons)
            except Exception:
                log.info('Old payment message could not be edited; order=%s', original_id)
        response = await service.max.send_message(order['user_id'], text, buttons)
        await service.record_payment_link_message(order, response)
        await service.db.mark_vat_replacement_notified(original_id, 'sent')
        log.info('VAT payment link replaced; original=%s replacement=%s', original_id, order['order_id'])

    async def _original_is_processing(self, original_id: str) -> bool:
        service = self.payments
        original = await service.db.payment_order(original_id)
        payment = await service.client.get_payment(original['payment_id'])
        await service._apply(original, payment)
        current = await service.db.payment_order(original_id)
        return (current['credited_at'] is not None or payment['status'] == 'waiting_for_capture'
                or payment.get('paid') is True or bool(payment.get('suspended_until')))

    async def run(self) -> None:
        log.info('VAT link replacement scheduled for 2026-11-01 00:00 Europe/Moscow')
        await asyncio.sleep(max(0, VAT_5_START_AT - time.time()))
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception('VAT link replacement sweep failed; retrying')
            # Keep retrying durable work after API outages or a container restart.
            await asyncio.sleep(15)
