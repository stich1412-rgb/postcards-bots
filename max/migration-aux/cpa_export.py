#!/usr/bin/env python3
"""Read-only exporter for the two independent bots on bot.wildglade.site.

Run song mode on the host against its Docker volume; run postcard mode inside
the postcard bot container (where DATABASE_URL and psycopg are available).
No email, photo, prompt, token or customer name is exported.
"""

import argparse
import json
import os
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta

MOSCOW = timezone(timedelta(hours=3))
# Before this first recorded bonus debit (2026-09-19 01:20 MSK), historical
# generations have no reliable credit-origin flag. Keep them unclassified.
LEGACY_IMAGE_CUTOFF = 1789770037


def day(ts):
    return datetime.fromtimestamp(float(ts), MOSCOW).date().isoformat()


def aggregate(project, users, payments, generations, partners, orders):
    bucket = defaultdict(lambda: {"users": 0, "orders": 0, "revenue": 0,
                                  "commissions": 0, "excluded_commissions": 0,
                                  "generations": 0,
                                  "images": 0, "paid_images": 0, "bonus_images": 0,
                                  "legacy_images": 0,
                                  "songs": 0, "demos": 0, "videos": 0})
    for user in users:
        key = (day(user["created_at"]), str(user["source"] or "organic"), str(user["partner_id"] or ""))
        bucket[key]["users"] += 1
    for payment in payments:
        key = (day(payment["paid_at"]), str(payment["source"] or "organic"), str(payment["partner_id"] or ""))
        bucket[key]["orders"] += 1
        bucket[key]["revenue"] += int(payment["amount"])
        bucket[key]["commissions"] += int(payment["commissions"] or 0)
        bucket[key]["excluded_commissions"] += int(payment.get("excluded_commissions") or 0)
    for generation in generations:
        key = (day(generation["created_at"]), str(generation["source"] or "organic"), str(generation["partner_id"] or ""))
        kind = str(generation["kind"])
        if kind not in ("paid_images", "bonus_images", "legacy_images",
                        "songs", "demos", "videos"):
            raise ValueError("Unknown generation kind")
        bucket[key]["generations"] += 1
        bucket[key][kind] += 1
        if kind in ("paid_images", "bonus_images", "legacy_images"):
            bucket[key]["images"] += 1
    daily = [{"day": d, "source": s, "partner_id": p, **values}
             for (d, s, p), values in sorted(bucket.items())]
    return {"project": project, "generated_at": int(time.time()), "daily": daily,
            "partners": partners, "orders": orders}


def song(path):
    uri = "file:" + os.path.abspath(path) + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        users = [dict(r) for r in db.execute("""SELECT created AS created_at,first_source AS source,
            partner_id FROM users""")]
        payments = [dict(r) for r in db.execute("""SELECT o.id,o.user_id,o.amount,
            COALESCE(l.created,o.created) AS paid_at,COALESCE(o.source,u.first_source) AS source,
            u.partner_id,COALESCE(pc.earned,0)+COALESCE(tc.earned,0) AS commissions,
            CASE WHEN pc.partner_id=5486300 THEN COALESCE(pc.earned,0) ELSE 0 END+
            CASE WHEN tc.mentor_id=5486300 THEN COALESCE(tc.earned,0) ELSE 0 END
            AS excluded_commissions
            FROM orders o JOIN users u ON u.id=o.user_id
            LEFT JOIN ledger l ON l.id='payment:'||o.payment_id AND l.reason='payment_paid'
            LEFT JOIN partner_commissions pc ON pc.order_id=o.id
            LEFT JOIN partner_team_commissions tc ON tc.order_id=o.id
            WHERE o.state='paid'""")]
        generations = [dict(r) for r in db.execute("""SELECT j.created AS created_at,
            u.first_source AS source,u.partner_id,'songs' AS kind
            FROM jobs j JOIN drafts d ON d.id=j.draft_id
            JOIN users u ON u.id=d.user_id WHERE j.kind='music' AND j.state='done'
            AND NOT EXISTS(SELECT 1 FROM free_previews fp WHERE fp.job_id=j.id)""")]
        # A preview uses the same music provider request as a full song. When
        # purchased later, its job changes kind to music; the original preview
        # remains in free_previews and must not be charged a second time.
        generations += [dict(r) for r in db.execute("""SELECT j.created AS created_at,
            u.first_source AS source,u.partner_id,'demos' AS kind
            FROM jobs j JOIN drafts d ON d.id=j.draft_id
            JOIN users u ON u.id=d.user_id
            LEFT JOIN free_previews fp ON fp.job_id=j.id
            WHERE (j.kind='preview' AND j.state IN ('previewed','expired'))
               OR (j.kind='music' AND fp.job_id IS NOT NULL
                   AND j.remote_id IS NOT NULL AND j.audio_url IS NOT NULL)""")]
        generations += [dict(r) for r in db.execute("""SELECT COALESCE(p.delivered_at,p.paid_at,p.created) AS created_at,
            u.first_source AS source,u.partner_id,'videos' AS kind
            FROM video_projects p JOIN users u ON u.id=p.user_id
            WHERE p.paid_at IS NOT NULL AND (p.video_token IS NOT NULL OR p.delivered_at IS NOT NULL)""")]
        partner_rows = [dict(r) for r in db.execute("""SELECT u.id,COALESCE(u.name,'') AS name,
            (SELECT COUNT(*) FROM users x WHERE x.partner_id=u.id) AS attracted,
            (SELECT COUNT(*) FROM partner_commissions c WHERE c.partner_id=u.id) AS paid_orders,
            (SELECT COALESCE(SUM(c.paid_amount),0) FROM partner_commissions c WHERE c.partner_id=u.id) AS revenue,
            (SELECT COALESCE(SUM(c.earned),0) FROM partner_commissions c WHERE c.partner_id=u.id)+
            (SELECT COALESCE(SUM(c.earned),0) FROM partner_team_commissions c WHERE c.mentor_id=u.id) AS commission,
            (SELECT COALESCE(SUM(p.amount),0) FROM partner_payouts p WHERE p.partner_id=u.id) AS payouts
            FROM users u WHERE EXISTS(SELECT 1 FROM partner_links l WHERE l.partner_id=u.id)
            OR EXISTS(SELECT 1 FROM partner_commissions c WHERE c.partner_id=u.id)
            OR EXISTS(SELECT 1 FROM partner_team_commissions t WHERE t.mentor_id=u.id)""")]
        order_rows = [dict(r) for r in db.execute("""SELECT o.id,o.user_id,o.created AS created_at,
            o.amount,o.songs,o.product,o.state,COALESCE(o.source,u.first_source) AS source,
            u.partner_id,o.draft_id,v.state AS video_state,j.state AS song_state
            FROM orders o JOIN users u ON u.id=o.user_id
            LEFT JOIN video_projects v ON v.id=o.video_project_id
            LEFT JOIN jobs j ON j.draft_id=o.draft_id AND j.kind='music'
            ORDER BY o.created DESC LIMIT 20000""")]
    orders = []
    for row in order_rows:
        state = row["state"]
        status = ("canceled" if state == "canceled" else
                  "delivered" if state == "paid" and
                  (row["song_state"] == "done" or row["video_state"] == "done") else
                  "paid" if state == "paid" else "ordered")
        orders.append({"id": row["id"], "user_id": row["user_id"],
                       "created_at": row["created_at"], "created_day": day(row["created_at"]),
                       "amount": row["amount"], "songs": row["songs"],
                       "product": row["product"], "status": status,
                       "payment_state": state, "delivery_linked": bool(row["draft_id"]),
                       "source": row["source"], "partner_id": row["partner_id"]})
    return aggregate("song", users, payments, generations, partner_rows, orders)


def postcard():
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        db.execute("SET default_transaction_read_only=on")
        users = db.execute("""SELECT created_at,acquisition_source AS source,
            (SELECT l.owner_id FROM partner_users pu JOIN partner_links l ON l.code=pu.link_code
             WHERE pu.user_id=u.user_id) AS partner_id FROM users u""").fetchall()
        payments = db.execute("""SELECT p.amount_kopecks AS amount,p.credited_at AS paid_at,
            u.acquisition_source AS source,l.owner_id AS partner_id,
            COALESCE(pc.commission_kopecks,0)+COALESCE(tc.commission_kopecks,0) AS commissions,
            CASE WHEN l.owner_id=5486300 THEN COALESCE(pc.commission_kopecks,0) ELSE 0 END+
            CASE WHEN tc.recruiter_id=5486300 THEN COALESCE(tc.commission_kopecks,0) ELSE 0 END
            AS excluded_commissions
            FROM payments p JOIN users u ON u.user_id=p.user_id
            LEFT JOIN partner_commissions pc ON pc.order_id=p.order_id
            LEFT JOIN partner_links l ON l.code=pc.link_code
            LEFT JOIN partner_team_commissions tc ON tc.order_id=p.order_id
            WHERE p.credited_at IS NOT NULL""").fetchall()
        generations = db.execute(f"""SELECT g.completed_at AS created_at,u.acquisition_source AS source,
            l.owner_id AS partner_id,
            CASE WHEN g.created_at<{LEGACY_IMAGE_CUTOFF} THEN 'legacy_images'
                 WHEN COALESCE(g.used_free_bonus,0)>=COALESCE(g.cost,1)
                 THEN 'bonus_images' ELSE 'paid_images' END AS kind
            FROM generations g JOIN users u ON u.user_id=g.user_id
            LEFT JOIN partner_users pu ON pu.user_id=u.user_id
            LEFT JOIN partner_links l ON l.code=pu.link_code
            WHERE g.status='succeeded' AND g.completed_at IS NOT NULL""").fetchall()
        partners = db.execute("""SELECT u.user_id AS id,COALESCE(u.first_name,'') AS name,
            (SELECT COUNT(*) FROM partner_users pu JOIN partner_links l ON l.code=pu.link_code
             WHERE l.owner_id=u.user_id) AS attracted,
            (SELECT COUNT(*) FROM partner_commissions c JOIN partner_links l ON l.code=c.link_code
             WHERE l.owner_id=u.user_id) AS paid_orders,
            (SELECT COALESCE(SUM(c.amount_kopecks),0) FROM partner_commissions c
             JOIN partner_links l ON l.code=c.link_code WHERE l.owner_id=u.user_id) AS revenue,
            (SELECT COALESCE(SUM(c.commission_kopecks),0) FROM partner_commissions c
             JOIN partner_links l ON l.code=c.link_code WHERE l.owner_id=u.user_id)+
            (SELECT COALESCE(SUM(t.commission_kopecks),0) FROM partner_team_commissions t
             WHERE t.recruiter_id=u.user_id) AS commission,
            (SELECT COALESCE(SUM(p.amount_kopecks),0) FROM partner_payouts p
             WHERE p.partner_id=u.user_id) AS payouts
            FROM users u WHERE EXISTS(SELECT 1 FROM partner_links l WHERE l.owner_id=u.user_id)
            OR EXISTS(SELECT 1 FROM partner_team_commissions t WHERE t.recruiter_id=u.user_id)""").fetchall()
    partner_rows = []
    for row in partners:
        partner_rows.append({**row, **{key: int(row[key] or 0) for key in
            ("id", "attracted", "paid_orders", "revenue", "commission", "payouts")}})
    return aggregate("postcard", users, payments, generations, partner_rows, [])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("project", choices=("song", "postcard"))
    parser.add_argument("--song-db", default="/var/lib/docker/volumes/moyapesnya-ai_bot-data/_data/bot.sqlite3")
    args = parser.parse_args()
    print(json.dumps(song(args.song_db) if args.project == "song" else postcard(),
                     ensure_ascii=False, separators=(",", ":")))
