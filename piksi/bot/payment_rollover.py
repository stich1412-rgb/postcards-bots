"""Historical VAT-transition tables retained after retirement on 2026-11-01.

No background jobs, invoice reissues, message tracking, or delivery retries.
Original/replacement payments and unknown outcomes remain available for audit.
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS payment_checkout_messages (
    message_id TEXT NOT NULL,
    order_id TEXT NOT NULL REFERENCES payments(order_id),
    created_at INTEGER NOT NULL,
    PRIMARY KEY(order_id,message_id)
);
CREATE TABLE IF NOT EXISTS payment_vat_reissues (
    original_order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    replacement_order_id TEXT NOT NULL UNIQUE REFERENCES payments(order_id),
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK(state IN ('pending','sending','sent','unknown','skipped')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
"""
