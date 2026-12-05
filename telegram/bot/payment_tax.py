"""Receipt VAT policy; package prices always include any applicable tax."""
from datetime import datetime
import time
from zoneinfo import ZoneInfo


VAT_5_START_AT = int(datetime(2026, 11, 1, tzinfo=ZoneInfo('Europe/Moscow')).timestamp())


def receipt_vat_code(created_at: float) -> int:
    # YooKassa: 1 = no VAT, 7 = VAT 5% for the existing full_payment receipt.
    # Use the persisted order timestamp so retries retain the identical receipt
    # and idempotence key even when they cross the changeover or a restart.
    return 7 if created_at >= VAT_5_START_AT else 1


def purchase_tax_text() -> str:
    if receipt_vat_code(time.time()) == 7:
        return 'В стоимость включён НДС 5%.'
    return 'НДС не облагается.'
