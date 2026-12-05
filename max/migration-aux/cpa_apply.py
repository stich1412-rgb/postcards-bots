import re

def validate_records(payload):
    rows = payload.get("payouts") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) > 20_000:
        raise ValueError("invalid_payout_export")
    result = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid_payout_record")
        if (type(row.get("id")) is not int or row["id"] <= 0
                or row["id"] in seen or row.get("project") not in ("song", "postcard", "piksi")
                or type(row.get("amount_kopecks")) is not int or row["amount_kopecks"] <= 0
                or type(row.get("created_at")) is not int or row["created_at"] <= 0
                or not re.fullmatch(r"\d{1,20}", str(row.get("partner_id") or ""))
                or not re.fullmatch(r"\d{1,20}", str(row.get("admin_id") or ""))
                or not re.fullmatch(r"[0-9a-f-]{36}", str(row.get("action_key") or ""))):
            raise ValueError("invalid_payout_record")
        seen.add(row["id"])
        result.append(row)
    return sorted(result, key=lambda row: row["id"])

import json
import os
import sys
import psycopg


raw = sys.stdin.buffer.read(5_000_001)
if len(raw) > 5_000_000:
    raise SystemExit(2)
records = validate_records({'payouts': json.loads(raw)})
if not all(row['project'] == 'postcard' for row in records):
    raise SystemExit(2)

applied = 0
skipped = 0
with psycopg.connect(os.environ['DATABASE_URL']) as db:
    with db.transaction():
        # Block concurrent bot-side reads while checking and writing balances.
        db.execute('LOCK TABLE partner_payouts IN ACCESS EXCLUSIVE MODE')
        for row in records:
            payout_id = 'cpa:' + str(row['id']) + ':postcard'
            partner = int(row['partner_id'])
            admin = int(row['admin_id'])
            amount = row['amount_kopecks']
            existing = db.execute(
                'SELECT partner_id,admin_id,amount_kopecks FROM partner_payouts WHERE payout_id=%s',
                (payout_id,),
            ).fetchone()
            if existing:
                if tuple(map(int, existing)) != (partner, admin, amount):
                    raise RuntimeError('postcard_payout_id_conflict')
                skipped += 1
                continue
            if not db.execute('SELECT 1 FROM users WHERE user_id=%s', (partner,)).fetchone():
                raise RuntimeError('postcard_partner_missing')
            if not db.execute('SELECT 1 FROM users WHERE user_id=%s', (admin,)).fetchone():
                raise RuntimeError('postcard_admin_missing')
            direct = db.execute(
                'SELECT COALESCE(SUM(c.commission_kopecks),0) FROM partner_commissions c '
                'JOIN partner_links l ON l.code=c.link_code WHERE l.owner_id=%s',
                (partner,),
            ).fetchone()[0]
            team = db.execute(
                'SELECT COALESCE(SUM(commission_kopecks),0) '
                'FROM partner_team_commissions WHERE recruiter_id=%s',
                (partner,),
            ).fetchone()[0]
            paid_before = db.execute(
                'SELECT COALESCE(SUM(amount_kopecks),0) FROM partner_payouts WHERE partner_id=%s',
                (partner,),
            ).fetchone()[0]
            earnings = int(direct or 0) + int(team or 0)
            paid_before = int(paid_before or 0)
            if amount > max(0, earnings - paid_before):
                raise RuntimeError('postcard_insufficient_balance')
            db.execute(
                'INSERT INTO partner_payouts '
                '(payout_id,partner_id,admin_id,amount_kopecks,earnings_before_kopecks,'
                'paid_before_kopecks,paid_after_kopecks,created_at) '
                'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                (payout_id, partner, admin, amount, earnings, paid_before,
                 paid_before + amount, row['created_at']),
            )
            applied += 1
print(json.dumps({'applied': applied, 'skipped': skipped}))
