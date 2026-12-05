"""Durable first-purchase raffle; dates never depend on deployment/restart time."""
import time
from datetime import datetime, timezone

CONTEST_CODE = 'partners_2026_year_end'
STARTS_AT = int(datetime(2026, 11, 6, 22, 1, 23, tzinfo=timezone.utc).timestamp())
ENDS_AT = int(datetime(2026, 12, 31, 21, tzinfo=timezone.utc).timestamp())  # Exclusive.

SCHEMA = """
CREATE TABLE IF NOT EXISTS partner_contests (
    code TEXT PRIMARY KEY,
    starts_at INTEGER NOT NULL,
    ends_at INTEGER NOT NULL CHECK (ends_at > starts_at),
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_raffle_tickets (
    contest_code TEXT NOT NULL REFERENCES partner_contests(code),
    buyer_id INTEGER NOT NULL REFERENCES users(user_id),
    order_id TEXT NOT NULL REFERENCES payments(order_id),
    partner_id INTEGER NOT NULL REFERENCES users(user_id),
    link_code TEXT NOT NULL REFERENCES partner_links(code),
    first_purchase_at INTEGER NOT NULL,
    awarded_at INTEGER NOT NULL,
    PRIMARY KEY (contest_code,buyer_id),
    UNIQUE (contest_code,order_id)
);
CREATE INDEX IF NOT EXISTS partner_raffle_tickets_owner_idx
    ON partner_raffle_tickets(contest_code,partner_id,link_code);
"""


async def award_tickets(db, *, order_id: str | None = None) -> None:
    """Called inside the payment transaction, or at startup for an idempotent backfill.

    Use the durable first credit and direct commission attribution. Never turn a
    later purchase, a visit, or a recruiter's team commission into another ticket.
    """
    condition = ' AND f.order_id=?' if order_id is not None else ''
    params = (int(time.time()), CONTEST_CODE)
    if order_id is not None:
        params += (order_id,)
    await db.execute(
        """INSERT OR IGNORE INTO partner_raffle_tickets(
               contest_code,buyer_id,order_id,partner_id,link_code,first_purchase_at,awarded_at)
           SELECT contest.code,f.user_id,f.order_id,l.owner_id,c.link_code,f.created_at,?
           FROM first_purchase_orders f
           JOIN payments p ON p.order_id=f.order_id AND p.user_id=f.user_id
           JOIN partner_commissions c ON c.order_id=f.order_id AND c.user_id=f.user_id
           JOIN partner_links l ON l.code=c.link_code
           JOIN partner_contests contest ON contest.code=?
           WHERE p.credited_at IS NOT NULL AND p.status='succeeded'
             AND f.created_at>=contest.starts_at AND f.created_at<contest.ends_at
             AND l.owner_id!=f.user_id""" + condition,
        params,
    )


async def initialize_contest(db) -> None:
    await db.execute(
        'INSERT OR IGNORE INTO partner_contests(code,starts_at,ends_at,created_at) VALUES (?,?,?,?)',
        (CONTEST_CODE, STARTS_AT, ENDS_AT, int(time.time())),
    )
    row = await (await db.execute(
        'SELECT starts_at,ends_at FROM partner_contests WHERE code=?', (CONTEST_CODE,),
    )).fetchone()
    if (int(row['starts_at']), int(row['ends_at'])) != (STARTS_AT, ENDS_AT):
        raise RuntimeError('Partner contest dates differ from the durable configuration')
    await award_tickets(db)


def contest_description() -> str:
    status = 'завершён' if int(time.time()) >= ENDS_AT else 'до 31 декабря 2026 включительно'
    return (
        f'🎟 **Конкурс {status}**\n'
        'Период: 7 ноября — 31 декабря.\n'
        '1 пользователь с первой покупкой = 1 билет'
    )
