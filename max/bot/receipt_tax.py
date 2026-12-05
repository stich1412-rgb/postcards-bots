"""Receipt VAT policy; gross service prices remain unchanged."""
from datetime import datetime
from zoneinfo import ZoneInfo

# YooKassa code 7 is VAT 5% for the existing full_payment/service receipt.
# https://yookassa.ru/developers/payment-acceptance/receipts/54fz/yoomoney/parameters-values
VAT5_START = int(datetime(2026, 11, 1, tzinfo=ZoneInfo('Europe/Moscow')).timestamp())


def receipt_vat_code(timestamp: float) -> int:
    return 7 if timestamp >= VAT5_START else 1
