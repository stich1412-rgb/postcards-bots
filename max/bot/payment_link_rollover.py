"""Keep both provider payments reconcilable when refreshing a fiscal checkout."""
import time
import uuid

from .receipt_tax import VAT5_START

SCHEMA = """
CREATE TABLE IF NOT EXISTS payment_checkout_messages (
    order_id TEXT NOT NULL REFERENCES payments(order_id),
    message_id TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    created_at INTEGER NOT NULL,
    PRIMARY KEY(order_id,message_id)
);
CREATE TABLE IF NOT EXISTS payment_receipt_contacts (
    order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    email TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payment_link_replacements (
    original_order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    replacement_order_id TEXT NOT NULL UNIQUE REFERENCES payments(order_id),
    created_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'prepared',
    updated_at INTEGER NOT NULL,
    last_error TEXT
);
"""


async def remember_message(db, order_id, user_id, message_id):
    if not message_id:
        return
    async with db._lock:
        await db._db().execute(
            "INSERT OR IGNORE INTO payment_checkout_messages"
            "(order_id,message_id,user_id,created_at) VALUES (?,?,?,?)",
            (order_id,message_id,user_id,int(time.time())),
        )
        await db._db().commit()


async def replacement_order(db, order_id):
    return await (await db._db().execute(
        "SELECT p.* FROM payment_link_replacements r JOIN payments p "
        "ON p.order_id=r.replacement_order_id WHERE r.original_order_id=?",
        (order_id,),
    )).fetchone()


async def create_replacement(db, order_id, email, now):
    """Caller first verifies the original is still unpaid using YooKassa GET.

    No overwriting IDs, fabricated purchase sessions, or changes to the agreed
    package. A stable new internal ID also makes provider POST retries safe.
    """
    if now < VAT5_START:
        raise ValueError('Fiscal checkout refresh is not active yet')
    if not email or len(email)>254 or '\n' in email or '\r' in email:
        raise ValueError('Original receipt contact is required')
    async with db._lock:
        conn=db._db()
        try:
            await conn.execute('BEGIN IMMEDIATE')
            existing=await replacement_order(db,order_id)
            if existing is not None:
                await conn.commit()
                return existing
            old=await db.payment_order(order_id)
            if (old is None or old['status']!='pending' or old['credited_at'] is not None
                    or not old['payment_id'] or old['receipt_vat_code']==7):
                await conn.rollback()
                return None
            new_id=str(uuid.uuid5(uuid.NAMESPACE_URL,
                'postcards:vat5-20261101:'+str(order_id)))
            await conn.execute(
                """INSERT INTO payments(order_id,user_id,generations,amount_kopecks,
                   email,accepted_at,created_at,updated_at,receipt_vat_code)
                   VALUES (?,?,?,?,?,?,?,?,7)""",
                (new_id,old['user_id'],old['generations'],old['amount_kopecks'],
                 email,old['accepted_at'],now,now),
            )
            await conn.execute(
                'INSERT INTO payment_receipt_contacts(order_id,email) VALUES (?,?)',
                (new_id,email),
            )
            for table,column in (('reminder_order_attribution','click_id'),
                                  ('vk_order_attribution','token')):
                await conn.execute(
                    f'INSERT INTO {table}(order_id,{column}) '
                    f'SELECT ?,{column} FROM {table} WHERE order_id=?', (new_id,order_id),
                )
            await conn.execute(
                'INSERT INTO payment_link_replacements(original_order_id,'
                'replacement_order_id,created_at,updated_at) VALUES (?,?,?,?)',
                (order_id,new_id,now,now),
            )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return await db.payment_order(new_id)


async def mark_refresh(db, order_id, status, error=None):
    async with db._lock:
        await db._db().execute(
            'UPDATE payment_link_replacements SET status=?,updated_at=?,last_error=? '
            'WHERE original_order_id=?', (status,int(time.time()),error,order_id),
        )
        await db._db().commit()
