from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite
from . import vk_ads
from .generation_receipts import GenerationReceipts
from .delivery_recovery_db import DELIVERY_RECOVERY_SCHEMA, DeliveryRecoveryDatabaseMixin
from .payment_rollover import SCHEMA as PAYMENT_ROLLOVER_SCHEMA
from .partner_db import PartnerDatabaseMixin
from .partner_contest import SCHEMA as PARTNER_CONTEST_SCHEMA, initialize_contest, award_tickets
from .chud_db import CHUD_SCHEMA, ChudDatabaseMixin
from .kras_db import KRAS_SCHEMA, KrasDatabaseMixin
from .kras20261005_db import KRAS_20261005_SCHEMA, Kras20261005DatabaseMixin
from .oct08_db import OCT08_SCHEMA, Oct08DatabaseMixin
from .ideas_bonus_db import IDEAS_BONUS_SCHEMA, IdeasBonusDatabaseMixin
from .bonus_hub_db import BONUS_HUB_SCHEMA, BonusHubDatabaseMixin
from .ugolok_db import UGOLOK_SCHEMA, UgolokDatabaseMixin
from .prompts_db import PROMPTS_SCHEMA, PromptsDatabaseMixin
from .channel_posts_db import CHANNEL_POST_SCHEMA, ChannelPostsDatabaseMixin
from .music_channel_bonus import SUBSCRIPTION_REWARD_SCHEMA, SubscriptionRewardDatabaseMixin


# Orders without a saved rate were created under the previous tariff rules.
LEGACY_PARTNER_COMMISSION_RATES = {10: 70, 25: 50, 30: 50, 50: 50, 60: 50}
PARTNER_COMMISSION_RATES = {**LEGACY_PARTNER_COMMISSION_RATES, 3: 70, 4: 70, 5: 70, 15: 50}
PARTNER_PURCHASE_RATE_CUTOFF = int(os.getenv("PARTNER_PURCHASE_RATE_CUTOFF", "0"))
PARTNER_PURCHASE_RATES = {1: 100, 3: 80}
RETENTION_DOUBLE_EXPIRES_AT = 1790629200  # 2026-09-29 00:00:00 Europe/Moscow.
WEBHOOK_MAX_ATTEMPTS = 8
STARTUP_BONUS_GENERATIONS = 2
log = logging.getLogger(__name__)


def partner_commission_rate(generations: int) -> int:
    """Return the direct partner commission rate for a purchased package."""
    return PARTNER_COMMISSION_RATES.get(int(generations), 70)


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    first_name TEXT,
    username TEXT,
    balance INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
    subscription_bonus_claimed INTEGER NOT NULL DEFAULT 0,
    free_bonus_balance INTEGER NOT NULL DEFAULT 0,
    manual_bonus_balance INTEGER NOT NULL DEFAULT 0,
    first_bonus_used_at INTEGER,
    referral_trial_claimed INTEGER NOT NULL DEFAULT 0,
    startup_bonus_claimed INTEGER NOT NULL DEFAULT 0,
    subscribed_at INTEGER,
    referred_by INTEGER,
    state TEXT,
    selected_theme TEXT,
    custom_description TEXT,
    pending_photo_url TEXT,
    pending_photo_created_at INTEGER,
    acquisition_source TEXT NOT NULL DEFAULT 'organic',
    metrica_client_id TEXT,
    receipt_email TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    FOREIGN KEY (referred_by) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS marketing_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    unsubscribed_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS marketing_unsubscribe_clicks (
    event_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_marketing_unsubscribe_clicks_time
ON marketing_unsubscribe_clicks(created_at);

CREATE TABLE IF NOT EXISTS reminder_statistics_metadata (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS campaigns (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS campaign_visits (
    event_key TEXT PRIMARY KEY,
    campaign_code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (campaign_code) REFERENCES campaigns(code),
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE INDEX IF NOT EXISTS idx_campaign_visits_campaign
ON campaign_visits(campaign_code, user_id);

CREATE TABLE IF NOT EXISTS referrals (
    referred_id INTEGER PRIMARY KEY,
    referrer_id INTEGER NOT NULL,
    awarded_at INTEGER,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (referred_id) REFERENCES users(user_id),
    FOREIGN KEY (referrer_id) REFERENCES users(user_id)
);

CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_id);

CREATE TABLE IF NOT EXISTS generations (
    generation_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    theme TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('processing', 'succeeded', 'failed')),
    error TEXT,
    used_free_bonus INTEGER NOT NULL DEFAULT 0,
    used_manual_bonus INTEGER NOT NULL DEFAULT 0,
    cost INTEGER NOT NULL DEFAULT 1 CHECK(cost >= 1),
    created_at INTEGER NOT NULL,
    completed_at INTEGER,
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE INDEX IF NOT EXISTS idx_generations_user ON generations(user_id);
CREATE INDEX IF NOT EXISTS idx_generations_processing_created
ON generations(created_at, generation_id) WHERE status='processing';

CREATE TABLE IF NOT EXISTS safety_audit_events (
    event_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    generation_id TEXT,
    stage TEXT NOT NULL,
    event TEXT NOT NULL,
    categories TEXT NOT NULL,
    model TEXT,
    task_id TEXT,
    error_code TEXT,
    message_id TEXT,
    policy_version TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_safety_audit_generation
ON safety_audit_events(generation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_safety_audit_task
ON safety_audit_events(task_id);
CREATE INDEX IF NOT EXISTS idx_safety_audit_created
ON safety_audit_events(created_at);

CREATE TABLE IF NOT EXISTS free_result_reminders (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    generation_id TEXT NOT NULL UNIQUE REFERENCES generations(generation_id),
    theme TEXT NOT NULL,
    due_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','sending','sent','skipped','unavailable','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    claimed_at INTEGER,
    sent_at INTEGER,
    last_error TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_free_result_reminders_due
ON free_result_reminders(status, due_at);

CREATE TABLE IF NOT EXISTS video_generations (
    video_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    duration INTEGER NOT NULL CHECK(duration BETWEEN 6 AND 15),
    resolution TEXT NOT NULL DEFAULT '480p' CHECK(resolution IN ('480p','720p')),
    audio INTEGER NOT NULL CHECK(audio IN (0,1)),
    cost INTEGER NOT NULL CHECK(cost > 0),
    used_free_bonus INTEGER NOT NULL DEFAULT 0,
    used_manual_bonus INTEGER NOT NULL DEFAULT 0,
    photo_url TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued','processing','succeeded','failed')),
    provider_task_id TEXT,
    prompt TEXT NOT NULL DEFAULT '',
    output_url TEXT,
    provider_credits INTEGER,
    error TEXT,
    created_at INTEGER NOT NULL,
    started_at INTEGER,
    completed_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_video_generations_status
ON video_generations(status, created_at);
CREATE INDEX IF NOT EXISTS idx_video_generations_user
ON video_generations(user_id, created_at);

CREATE TABLE IF NOT EXISTS group_photo_inputs (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    position INTEGER NOT NULL CHECK(position BETWEEN 1 AND 4),
    photo_url TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, position)
);

CREATE TABLE IF NOT EXISTS photosession_input_batches (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    fingerprint TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_events (
    event_key TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    user_id INTEGER,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_updates (
    fingerprint TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK(status IN ('processing', 'done')),
    claimed_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS webhook_inbox (
    event_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','processing')),
    received_at INTEGER NOT NULL,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_webhook_inbox_ready
ON webhook_inbox(status, next_attempt_at, received_at);
-- Claiming the oldest pending update must not sort the entire growing inbox.
CREATE INDEX IF NOT EXISTS idx_webhook_inbox_pending_order
ON webhook_inbox(received_at, event_key) WHERE status='pending';
CREATE INDEX IF NOT EXISTS idx_webhook_inbox_user
ON webhook_inbox(user_id, received_at);

CREATE TABLE IF NOT EXISTS webhook_dead_letters (
    event_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    payload TEXT NOT NULL,
    received_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL,
    quarantined_at INTEGER NOT NULL,
    last_error TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_webhook_dead_letters_time
ON webhook_dead_letters(quarantined_at);

CREATE TABLE IF NOT EXISTS max_asset_cache (
    asset_key TEXT PRIMARY KEY,
    token TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS user_menu_messages (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    message_id TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS protected_messages (
    message_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    kind TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_protected_messages_user
ON protected_messages(user_id, created_at);

CREATE TABLE IF NOT EXISTS purchase_sessions (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    generations INTEGER NOT NULL,
    accepted_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    order_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    generations INTEGER NOT NULL CHECK(generations > 0),
    amount_kopecks INTEGER NOT NULL CHECK(amount_kopecks > 0),
    email TEXT,
    accepted_at INTEGER NOT NULL,
    payment_id TEXT UNIQUE,
    confirmation_url TEXT,
    status TEXT NOT NULL DEFAULT 'creating',
    receipt_status TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    last_checked_at INTEGER NOT NULL DEFAULT 0,
    credited_at INTEGER,
    notified_at INTEGER,
    notification_status TEXT,
    receipt_alerted_at INTEGER,
    partner_rate_percent INTEGER CHECK(partner_rate_percent BETWEEN 0 AND 100),
    checkout_method TEXT
);
CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status, last_checked_at);
CREATE TABLE IF NOT EXISTS banka_webhook_events (
    event_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    received_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payments_user_credited ON payments(user_id, credited_at);
CREATE TABLE IF NOT EXISTS first_purchase_orders (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    order_id TEXT NOT NULL UNIQUE REFERENCES payments(order_id),
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS payment_metrica_events (
    order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    created_at INTEGER NOT NULL,
    last_attempt_at INTEGER NOT NULL DEFAULT 0,
    sent_at INTEGER
);
CREATE TABLE IF NOT EXISTS payment_admin_notifications (
    order_id TEXT NOT NULL REFERENCES payments(order_id),
    admin_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    notified_at INTEGER,
    PRIMARY KEY(order_id, admin_id)
);
CREATE TABLE IF NOT EXISTS retention_double_offer_recipients (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    eligible_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS retention_double_offer_orders (
    order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    base_generations INTEGER NOT NULL CHECK(base_generations > 0),
    bonus_generations INTEGER NOT NULL CHECK(bonus_generations > 0),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_retention_double_offer_orders_user
ON retention_double_offer_orders(user_id,created_at);
CREATE TABLE IF NOT EXISTS partner_links (
    code TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(user_id),
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    is_creative INTEGER NOT NULL DEFAULT 0,
    UNIQUE(owner_id,name_key)
);
CREATE TABLE IF NOT EXISTS partner_access (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    opened_by INTEGER NOT NULL,
    opened_at INTEGER NOT NULL,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_users (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    link_code TEXT NOT NULL REFERENCES partner_links(code),
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_daily_generation_bonuses (
    partner_id INTEGER NOT NULL REFERENCES users(user_id),
    bonus_date TEXT NOT NULL,
    attracted_7d INTEGER NOT NULL,
    amount INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    notified_at INTEGER,
    notification_status TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY(partner_id, bonus_date)
);
CREATE INDEX IF NOT EXISTS idx_partner_daily_generation_bonuses_created
ON partner_daily_generation_bonuses(created_at);
CREATE TABLE IF NOT EXISTS partner_visits (
    event_key TEXT PRIMARY KEY,
    link_code TEXT NOT NULL REFERENCES partner_links(code),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_partner_visits_link ON partner_visits(link_code,user_id);
CREATE TABLE IF NOT EXISTS partner_commissions (
    order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    link_code TEXT NOT NULL REFERENCES partner_links(code),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    amount_kopecks INTEGER NOT NULL,
    rate_percent INTEGER NOT NULL,
    commission_kopecks INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_partner_commissions_link ON partner_commissions(link_code);
CREATE TABLE IF NOT EXISTS payment_partner_notifications (
    order_id TEXT PRIMARY KEY REFERENCES partner_commissions(order_id),
    partner_id INTEGER NOT NULL REFERENCES users(user_id),
    status TEXT NOT NULL DEFAULT 'pending',
    notified_at INTEGER
);
CREATE TABLE IF NOT EXISTS partner_link_sessions (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_recruit_links (
    code TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL UNIQUE REFERENCES users(user_id),
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_recruit_visits (
    event_key TEXT PRIMARY KEY,
    link_code TEXT NOT NULL REFERENCES partner_recruit_links(code),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_partner_recruit_visits_link
ON partner_recruit_visits(link_code,user_id);
CREATE TABLE IF NOT EXISTS partner_recruits (
    recruited_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    recruiter_id INTEGER NOT NULL REFERENCES users(user_id),
    link_code TEXT NOT NULL REFERENCES partner_recruit_links(code),
    created_at INTEGER NOT NULL,
    CHECK(recruited_id!=recruiter_id)
);
CREATE INDEX IF NOT EXISTS idx_partner_recruits_recruiter
ON partner_recruits(recruiter_id);
CREATE TABLE IF NOT EXISTS partner_team_commissions (
    order_id TEXT PRIMARY KEY REFERENCES partner_commissions(order_id),
    recruiter_id INTEGER NOT NULL REFERENCES users(user_id),
    recruited_partner_id INTEGER NOT NULL REFERENCES users(user_id),
    base_commission_kopecks INTEGER NOT NULL,
    rate_percent INTEGER NOT NULL,
    commission_kopecks INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_partner_team_commissions_recruiter
ON partner_team_commissions(recruiter_id);
CREATE TABLE IF NOT EXISTS partner_payouts (
    payout_id TEXT PRIMARY KEY,
    partner_id INTEGER NOT NULL REFERENCES users(user_id),
    admin_id INTEGER NOT NULL REFERENCES users(user_id),
    amount_kopecks INTEGER NOT NULL CHECK(amount_kopecks > 0),
    earnings_before_kopecks INTEGER NOT NULL,
    paid_before_kopecks INTEGER NOT NULL,
    paid_after_kopecks INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_partner_payouts_partner
ON partner_payouts(partner_id,created_at);

CREATE TABLE IF NOT EXISTS bonus_campaigns (
    campaign_id TEXT PRIMARY KEY,
    amount INTEGER NOT NULL,
    recipients INTEGER NOT NULL,
    credited_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bonus_campaign_recipients (
    campaign_id TEXT NOT NULL REFERENCES bonus_campaigns(campaign_id),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    balance_before INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    PRIMARY KEY(campaign_id,user_id)
);
CREATE TABLE IF NOT EXISTS manual_generation_grants (
    grant_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    amount INTEGER NOT NULL,
    balance_before INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_get_daily_usage (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    usage_date TEXT NOT NULL,
    used_count INTEGER NOT NULL CHECK(used_count BETWEEN 1 AND 10),
    PRIMARY KEY(user_id, usage_date)
);
CREATE TABLE IF NOT EXISTS partner_creative_daily_usage (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    usage_date TEXT NOT NULL,
    used_count INTEGER NOT NULL CHECK(used_count BETWEEN 1 AND 50),
    PRIMARY KEY(user_id, usage_date)
);
CREATE TABLE IF NOT EXISTS photo_dislike_claims (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    claim_key TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK(amount IN (1, 5)),
    created_at INTEGER NOT NULL,
    last_attempt_at INTEGER NOT NULL DEFAULT 0,
    notified_at INTEGER,
    PRIMARY KEY(user_id, claim_key)
);
"""

SCHEMA += CHUD_SCHEMA
SCHEMA += KRAS_SCHEMA
SCHEMA += KRAS_20261005_SCHEMA
SCHEMA += OCT08_SCHEMA
SCHEMA += IDEAS_BONUS_SCHEMA
SCHEMA += BONUS_HUB_SCHEMA
SCHEMA += UGOLOK_SCHEMA
SCHEMA += PROMPTS_SCHEMA
SCHEMA += CHANNEL_POST_SCHEMA
SCHEMA += SUBSCRIPTION_REWARD_SCHEMA
SCHEMA += vk_ads.SCHEMA
SCHEMA += DELIVERY_RECOVERY_SCHEMA
SCHEMA += PAYMENT_ROLLOVER_SCHEMA
SCHEMA += PARTNER_CONTEST_SCHEMA


@dataclass(frozen=True)
class SubscriptionResult:
    bonus_granted: bool
    referral_awarded: bool
    balance: int


class Database(
    DeliveryRecoveryDatabaseMixin,
    SubscriptionRewardDatabaseMixin,
    ChannelPostsDatabaseMixin,
    PartnerDatabaseMixin,
    ChudDatabaseMixin,
    KrasDatabaseMixin,
    Kras20261005DatabaseMixin,
    Oct08DatabaseMixin,
    IdeasBonusDatabaseMixin,
    BonusHubDatabaseMixin,
    UgolokDatabaseMixin,
    PromptsDatabaseMixin,
):
    is_postgres = False

    def __init__(self, path: Path):
        self.path = path
        self.generation_receipts = GenerationReceipts(path)
        self.conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(SCHEMA)
        try:
            await self.conn.execute('BEGIN IMMEDIATE')
            link_columns = {
                row['name'] for row in await (
                    await self.conn.execute('PRAGMA table_info(partner_links)')
                ).fetchall()
            }
            if 'is_creative' not in link_columns:
                await self.conn.execute(
                    'ALTER TABLE partner_links ADD COLUMN is_creative INTEGER NOT NULL DEFAULT 0'
                )
            payment_columns = {
                row['name'] for row in await (
                    await self.conn.execute('PRAGMA table_info(payments)')
                ).fetchall()
            }
            if 'partner_rate_percent' not in payment_columns:
                await self.conn.execute(
                    'ALTER TABLE payments ADD COLUMN partner_rate_percent INTEGER '
                    'CHECK(partner_rate_percent BETWEEN 0 AND 100)'
                )
            if 'checkout_method' not in payment_columns:
                await self.conn.execute('ALTER TABLE payments ADD COLUMN checkout_method TEXT')
            channel_post_columns = {
                str(row['name']) for row in await (
                    await self.conn.execute('PRAGMA table_info(channel_posts)')
                ).fetchall()
            }
            if 'channel_url' not in channel_post_columns:
                await self.conn.execute(
                    'ALTER TABLE channel_posts ADD COLUMN channel_url TEXT'
                )
            user_columns = {
                str(row["name"])
                for row in await (await self.conn.execute("PRAGMA table_info(users)")).fetchall()
            }
            manual_backfill_needed = 'manual_bonus_balance' not in user_columns
            if manual_backfill_needed:
                await self.conn.execute(
                    'ALTER TABLE users ADD COLUMN manual_bonus_balance INTEGER NOT NULL DEFAULT 0'
                )
            if "acquisition_source" not in user_columns:
                await self.conn.execute(
                    "ALTER TABLE users ADD COLUMN acquisition_source TEXT NOT NULL DEFAULT 'legacy'"
                )
            if "metrica_client_id" not in user_columns:
                await self.conn.execute("ALTER TABLE users ADD COLUMN metrica_client_id TEXT")
            if "receipt_email" not in user_columns:
                await self.conn.execute("ALTER TABLE users ADD COLUMN receipt_email TEXT")
                await self.conn.execute(
                    """UPDATE users SET receipt_email=(
                           SELECT email FROM payments
                           WHERE payments.user_id=users.user_id AND email IS NOT NULL
                           ORDER BY created_at DESC LIMIT 1)
                       WHERE receipt_email IS NULL"""
                )
            if "pending_photo_url" not in user_columns:
                await self.conn.execute("ALTER TABLE users ADD COLUMN pending_photo_url TEXT")
            if "pending_photo_created_at" not in user_columns:
                await self.conn.execute(
                    "ALTER TABLE users ADD COLUMN pending_photo_created_at INTEGER"
                )
            if "free_bonus_balance" not in user_columns:
                await self.conn.execute("ALTER TABLE users ADD COLUMN free_bonus_balance INTEGER NOT NULL DEFAULT 0")
                await self.conn.execute("ALTER TABLE users ADD COLUMN first_bonus_used_at INTEGER")
                await self.conn.execute("ALTER TABLE users ADD COLUMN referral_trial_claimed INTEGER NOT NULL DEFAULT 0")
                # Old balances have no credit-source ledger. Only recover documented gifts,
                # conservatively subtracting all successful historical generations.
                await self.conn.execute("""UPDATE users SET free_bonus_balance=MIN(balance, MAX(0,
                    subscription_bonus_claimed - (SELECT COUNT(*) FROM generations g
                    WHERE g.user_id=users.user_id AND g.status='succeeded')))""")
                tables = {r['name'] for r in await (await self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
                if 'bonus_campaign_recipients' in tables:
                    await self.conn.execute("""UPDATE users SET free_bonus_balance=MIN(balance, MAX(0,
                        subscription_bonus_claimed + COALESCE((SELECT SUM(c.amount)
                        FROM bonus_campaign_recipients r JOIN bonus_campaigns c USING(campaign_id)
                        WHERE r.user_id=users.user_id),0) - (SELECT COUNT(*) FROM generations g
                        WHERE g.user_id=users.user_id AND g.status='succeeded')))""")
                await self.conn.execute("""UPDATE users SET first_bonus_used_at=(SELECT MIN(completed_at)
                    FROM generations g WHERE g.user_id=users.user_id AND g.status='succeeded')
                    WHERE EXISTS(SELECT 1 FROM generations g WHERE g.user_id=users.user_id AND g.status='succeeded')""")
            generation_columns = {r['name'] for r in await (await self.conn.execute("PRAGMA table_info(generations)")).fetchall()}
            if 'used_free_bonus' not in generation_columns:
                await self.conn.execute("ALTER TABLE generations ADD COLUMN used_free_bonus INTEGER NOT NULL DEFAULT 0")
            if 'cost' not in generation_columns:
                await self.conn.execute("ALTER TABLE generations ADD COLUMN cost INTEGER NOT NULL DEFAULT 1")
            if 'used_manual_bonus' not in generation_columns:
                await self.conn.execute(
                    'ALTER TABLE generations ADD COLUMN used_manual_bonus INTEGER NOT NULL DEFAULT 0'
                )
            if 'startup_bonus_claimed' not in user_columns:
                await self.conn.execute('ALTER TABLE users ADD COLUMN startup_bonus_claimed INTEGER NOT NULL DEFAULT 0')
                await self.conn.execute('UPDATE users SET startup_bonus_claimed=1 WHERE referral_trial_claimed=1')
            video_columns = {
                str(row["name"])
                for row in await (
                    await self.conn.execute("PRAGMA table_info(video_generations)")
                ).fetchall()
            }
            if "prompt" not in video_columns:
                await self.conn.execute(
                    "ALTER TABLE video_generations ADD COLUMN prompt TEXT NOT NULL DEFAULT ''"
                )
            if "resolution" not in video_columns:
                await self.conn.execute(
                    "ALTER TABLE video_generations ADD COLUMN resolution TEXT NOT NULL DEFAULT '480p'"
                )
            if 'used_manual_bonus' not in video_columns:
                await self.conn.execute(
                    'ALTER TABLE video_generations ADD COLUMN used_manual_bonus INTEGER NOT NULL DEFAULT 0'
                )
            await self._backfill_first_purchase_orders()
            await initialize_contest(self.conn)
            await self.conn.commit()
        except BaseException:
            await self.conn.rollback()
            raise
        await self.recover_photo_dislike_notifications()
        await self.recover_interrupted_generations()
        if manual_backfill_needed:
            await self._backfill_manual_bonus_balances()

    async def _backfill_manual_bonus_balances(self) -> None:
        """Conservative lower bound for old grants mixed into free bonuses.

        Before this column existed, all free sources shared one bucket. Assume
        every free debit after a manual grant spent manual units first. This may
        undercount manual credits, but cannot unlock unrelated referral gifts.
        """
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                events = await (await db.execute(
                    """SELECT user_id,created_at,0 AS event_order,amount AS delta
                         FROM manual_generation_grants
                       UNION ALL
                       SELECT user_id,created_at,1 AS event_order,-used_free_bonus AS delta
                         FROM generations
                        WHERE status IN ('processing','succeeded') AND used_free_bonus>0
                          AND user_id IN (SELECT user_id FROM manual_generation_grants)
                       UNION ALL
                       SELECT user_id,created_at,1 AS event_order,-used_free_bonus AS delta
                         FROM video_generations
                        WHERE status IN ('queued','processing','succeeded') AND used_free_bonus>0
                          AND user_id IN (SELECT user_id FROM manual_generation_grants)
                       ORDER BY user_id,created_at,event_order"""
                )).fetchall()
                balances: dict[int, int] = {}
                grant_users: set[int] = set()
                for event in events:
                    user_id = int(event['user_id'])
                    if int(event['event_order']) == 0:
                        grant_users.add(user_id)
                    if user_id in grant_users:
                        balances[user_id] = max(
                            0, balances.get(user_id, 0) + int(event['delta'])
                        )
                for user_id, remaining in balances.items():
                    await db.execute(
                        """UPDATE users SET manual_bonus_balance=CASE
                             WHEN free_bonus_balance<? THEN free_bonus_balance ELSE ? END
                             WHERE user_id=?""",
                        (remaining, remaining, user_id),
                    )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def _backfill_first_purchase_orders(self) -> None:
        """Mark historical buyers so a later order cannot become a first-purchase goal."""
        await self._db().execute(
            """INSERT OR IGNORE INTO first_purchase_orders(user_id,order_id,created_at)
               SELECT p.user_id,p.order_id,p.credited_at FROM payments p
               WHERE p.credited_at IS NOT NULL
                 AND NOT EXISTS (
                     SELECT 1 FROM payments earlier
                     WHERE earlier.user_id=p.user_id
                       AND earlier.credited_at IS NOT NULL
                       AND (earlier.credited_at < p.credited_at
                            OR (earlier.credited_at=p.credited_at
                                AND earlier.order_id < p.order_id))
                 )"""
        )

    async def recover_interrupted_generations(self) -> None:
        # MAX may have accepted an image just before bookkeeping failed. Settle
        # those deliveries first, before returning credits for interrupted work.
        await self.recover_delivered_generations()
        await self.recover_failed_generations()
        # Pending MAX photo URLs survive a restart, but an already running generation job
        # cannot resume. Unconfirmed delivery attempts need reconciliation, so
        # only refund jobs that have no persistent delivery intent.
        pending_ids = [r['generation_id'] for r in self.generation_receipts.pending()]
        interrupted_where = "status='processing'"
        if pending_ids:
            interrupted_where += ' AND generation_id NOT IN (' + ','.join('?' for _ in pending_ids) + ')'
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                interrupted = await (
                    await db.execute(
                        f"""SELECT user_id, SUM(cost) AS amount, SUM(used_free_bonus) AS bonus_amount,
                                  SUM(used_manual_bonus) AS manual_amount FROM generations
                           WHERE {interrupted_where} GROUP BY user_id""", tuple(pending_ids),
                    )
                ).fetchall()
                for row in interrupted:
                    await db.execute(
                        """UPDATE users SET balance=balance+?, free_bonus_balance=free_bonus_balance+?,
                               manual_bonus_balance=manual_bonus_balance+?,updated_at=? WHERE user_id=?""",
                        (int(row["amount"]), int(row['bonus_amount']),
                         int(row['manual_amount']), int(time.time()), int(row["user_id"])),
                    )
                await db.execute(
                    f"""UPDATE generations SET status='failed', error='Interrupted by process restart',
                       completed_at=? WHERE {interrupted_where}""",
                    (int(time.time()), *pending_ids),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    def prepare_generation_delivery(
        self, generation_id: str, *, free_reminder_due_at: int
    ) -> None:
        # If neither the file volume nor accounting can record MAX's response,
        # this prior intent still prevents an incorrect automatic refund.
        self.generation_receipts.save(
            generation_id, delivered_at=int(time.time()),
            free_reminder_due_at=free_reminder_due_at, state='intent',
        )

    def cancel_generation_delivery(self, generation_id: str) -> None:
        """Only for a definite rejection/no send; never for unknown outcomes."""
        self.generation_receipts.discard(generation_id)

    def record_generation_delivery(
        self, generation_id: str, *, free_reminder_due_at: int
    ) -> None:
        # Deliberately synchronous: no cancellation point between MAX's accepted
        # response and a durable receipt on the persistent data volume.
        self.generation_receipts.save(
            generation_id, delivered_at=int(time.time()),
            free_reminder_due_at=free_reminder_due_at,
        )

    def record_generation_failure(self, generation_id: str, *, error_code: str) -> bool:
        """Persist a definite pre-delivery failure before attempting its refund."""
        return self.generation_receipts.save_failure(
            generation_id, failed_at=int(time.time()), error_code=error_code,
        )

    def _discard_generation_receipt(self, generation_id: str) -> None:
        try:
            self.generation_receipts.discard(generation_id)
        except OSError:
            # Accounting is already committed. Keeping a stale receipt is safe;
            # the idempotent recovery pass can remove it later.
            log.exception("Could not remove settled generation receipt %s", generation_id)

    async def recover_delivered_generations(
        self, *, exclude_generation_ids: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        receipts = {r['generation_id']: r for r in self.generation_receipts.pending()}
        rows = await (await self._db().execute(
            """SELECT DISTINCT g.generation_id FROM generations g
               JOIN safety_audit_events a ON a.generation_id=g.generation_id
               WHERE g.status='processing' AND a.event='delivery_accepted'"""
        )).fetchall()
        generation_ids = {gid for gid, r in receipts.items()
                          if r.get('state', 'accepted') == 'accepted'}
        generation_ids |= {str(r['generation_id']) for r in rows}
        generation_ids -= exclude_generation_ids
        for generation_id in generation_ids:
            receipt = receipts.get(generation_id)
            await self.complete_generation(
                generation_id, True,
                free_reminder_due_at=(int(receipt['free_reminder_due_at'])
                                      if receipt and 'free_reminder_due_at' in receipt else None),
            )

    async def recover_failed_generations(
        self, *, exclude_generation_ids: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        """Retry definite failures idempotently without refunding unknown sends."""
        for receipt in self.generation_receipts.pending():
            generation_id = receipt['generation_id']
            if (receipt.get('state') == 'refund'
                    and generation_id not in exclude_generation_ids):
                await self.complete_generation(
                    generation_id, False, receipt['error_code'],
                )

    async def close(self) -> None:
        report_conn = getattr(self, 'report_conn', None)
        if report_conn is not None:
            try:
                await report_conn.close()
            except Exception:
                pass
        if self.conn is not None:
            await self.conn.close()

    def _report_db(self):
        """Connection for statistics and report queries.

        Heavy read-only reports must not occupy the single connection that
        serves webhooks and payments. PostgreSQL gets a second, read-only
        connection with a statement timeout; SQLite and any failure of that
        connection fall back to the main one, which is the old behaviour.
        """
        report_conn = getattr(self, 'report_conn', None)
        if report_conn is None:
            return self._db()
        raw = getattr(report_conn, 'connection', None)
        if getattr(raw, 'closed', False) or getattr(raw, 'broken', False):
            return self._db()
        return report_conn

    def _db(self) -> aiosqlite.Connection:
        if self.conn is None:
            raise RuntimeError("Database is not connected")
        return self.conn

    async def backup_to(self, destination: Path) -> None:
        """Create a consistent SQLite snapshot, including committed WAL changes."""
        destination.parent.mkdir(parents=True, exist_ok=True)

        def create_backup() -> None:
            source = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()

        async with self._lock:
            await asyncio.to_thread(create_backup)

    async def claim_update(self, fingerprint: str) -> bool:
        now = int(time.time())
        stale_before = now - 600
        async with self._lock:
            db = self._db()
            cursor = await db.execute(
                """INSERT INTO processed_updates(fingerprint, status, claimed_at)
                   VALUES (?, 'processing', ?)
                   ON CONFLICT(fingerprint) DO UPDATE
                   SET status='processing', claimed_at=excluded.claimed_at
                   WHERE processed_updates.status!='done'
                     AND processed_updates.claimed_at<?""",
                (fingerprint, now, stale_before),
            )
            await db.commit()
            return cursor.rowcount == 1

    async def finish_update(self, fingerprint: str, success: bool) -> None:
        async with self._lock:
            db = self._db()
            if success:
                await db.execute(
                    "UPDATE processed_updates SET status='done' WHERE fingerprint=?",
                    (fingerprint,),
                )
            else:
                await db.execute(
                    "DELETE FROM processed_updates WHERE fingerprint=?", (fingerprint,)
                )
            await db.commit()

    async def processed_update_status(self, fingerprint: str) -> str | None:
        async with self._lock:
            row = await (await self._db().execute(
                "SELECT status FROM processed_updates WHERE fingerprint=?",
                (fingerprint,),
            )).fetchone()
            return str(row["status"]) if row else None

    async def enqueue_webhook_update(
        self, fingerprint: str, user_id: int, update: dict[str, Any],
        *, max_pending_for_user: int | None = None,
    ) -> bool:
        """Commit the event before acknowledging MAX; duplicate deliveries are harmless."""
        payload = json.dumps(update, ensure_ascii=False, separators=(",", ":"))
        async with self._lock:
            db = self._db()
            if max_pending_for_user is not None:
                row = await (await db.execute(
                    "SELECT COUNT(*) AS n FROM webhook_inbox WHERE user_id=?",
                    (user_id,),
                )).fetchone()
                if int(row["n"]) >= max_pending_for_user:
                    return False
            cursor = await db.execute(
                """INSERT INTO webhook_inbox
                   (event_key,user_id,payload,status,received_at)
                   SELECT ?,?,?, 'pending', ?
                   WHERE NOT EXISTS (SELECT 1 FROM processed_updates
                                     WHERE fingerprint=? AND status='done')
                     AND NOT EXISTS (SELECT 1 FROM webhook_dead_letters WHERE event_key=?)
                   ON CONFLICT(event_key) DO NOTHING""",
                (fingerprint, user_id, payload, time.time_ns(), fingerprint, fingerprint),
            )
            await db.commit()
            return cursor.rowcount == 1

    async def recover_webhook_inbox(self, *, exclude_event_keys=()) -> int:
        """Recover ownerless claims; callers may pass the live local owner set."""
        async with self._lock:
            db = self._db()
            # Snapshot under the same lock as claim_webhook_update, never before
            # waiting for it. Otherwise a newly claimed active event could reset.
            excluded = tuple(exclude_event_keys)
            condition = (' AND event_key NOT IN (' + ','.join('?' for _ in excluded) + ')'
                         if excluded else '')
            cursor = await db.execute(
                "UPDATE webhook_inbox SET status='pending', next_attempt_at=0 "
                "WHERE status='processing'" + condition, excluded,
            )
            await db.commit()
            return cursor.rowcount

    async def claim_webhook_update(self, *, exclude_event_keys=()) -> dict[str, Any] | None:
        now = int(time.time())
        async with self._lock:
            db = self._db()
            excluded = tuple(exclude_event_keys)
            condition = (' AND w.event_key NOT IN (' + ','.join('?' for _ in excluded) + ')'
                         if excluded else '')
            row = await (await db.execute(
                """SELECT w.event_key,w.payload,w.attempts FROM webhook_inbox w
                   WHERE w.status='pending' AND w.next_attempt_at<=?""" + condition + """
                     AND NOT EXISTS (
                       SELECT 1 FROM webhook_inbox earlier
                       WHERE earlier.user_id=w.user_id
                         AND (earlier.received_at<w.received_at OR
                              (earlier.received_at=w.received_at AND
                               earlier.event_key<w.event_key))
                         AND earlier.status IN ('pending','processing'))
                   ORDER BY w.received_at,w.event_key LIMIT 1""",
                (now, *excluded),
            )).fetchone()
            if row is None:
                return None
            await db.execute(
                "UPDATE webhook_inbox SET status='processing',attempts=attempts+1 "
                "WHERE event_key=?",
                (row["event_key"],),
            )
            await db.commit()
            return {"event_key": row["event_key"], "payload": row["payload"],
                    "attempts": int(row["attempts"]) + 1}

    async def finish_webhook_update(
        self, fingerprint: str, *, retry_delay: int | None = None,
        error: str | None = None, count_failure: bool = True,
    ) -> bool:
        """Finish/retry, or atomically quarantine a poison event and unblock its user.

        Returns True when the event is (or was already) moved to dead letters. Waiting for
        a pre-restart processing claim is not a failed handling attempt.
        """
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                quarantined = False
                if retry_delay is None:
                    await db.execute("DELETE FROM webhook_inbox WHERE event_key=?", (fingerprint,))
                else:
                    row = await (await db.execute(
                        "SELECT attempts FROM webhook_inbox WHERE event_key=?", (fingerprint,)
                    )).fetchone()
                    if row is None:
                        # A quarantine commit may succeed while its response is
                        # lost. Let its original owner release the admission guard.
                        quarantined = await (await db.execute(
                            'SELECT 1 FROM webhook_dead_letters WHERE event_key=?',
                            (fingerprint,),
                        )).fetchone() is not None
                    elif count_failure and int(row['attempts']) >= WEBHOOK_MAX_ATTEMPTS:
                        await db.execute(
                            """INSERT OR IGNORE INTO webhook_dead_letters
                               (event_key,user_id,payload,received_at,attempts,quarantined_at,last_error)
                               SELECT event_key,user_id,payload,received_at,attempts,?,?
                               FROM webhook_inbox WHERE event_key=?""",
                            (int(time.time()), (error or 'UnknownError')[:240], fingerprint),
                        )
                        await db.execute("DELETE FROM webhook_inbox WHERE event_key=?", (fingerprint,))
                        quarantined = True
                    else:
                        await db.execute(
                            """UPDATE webhook_inbox SET status='pending',next_attempt_at=?,
                               last_error=?,attempts=CASE WHEN ?=0 AND attempts>0
                                   THEN attempts-1 ELSE attempts END WHERE event_key=?""",
                            (int(time.time()) + retry_delay, (error or '')[:240],
                             int(count_failure), fingerprint),
                        )
                await db.commit()
                return quarantined
            except BaseException:
                await db.rollback()
                raise

    async def webhook_inbox_stats(self) -> dict[str, int]:
        async with self._lock:
            row = await (await self._db().execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending,
                          SUM(CASE WHEN status='processing' THEN 1 ELSE 0 END) AS processing,
                          MIN(received_at) AS oldest
                   FROM webhook_inbox"""
            )).fetchone()
        return {
            "total": int(row["total"] or 0),
            "pending": int(row["pending"] or 0),
            "processing": int(row["processing"] or 0),
            "oldest_age_s": max(0, int((time.time_ns() - int(row["oldest"])) / 1e9))
            if row["oldest"] is not None else 0,
        }

    async def webhook_dead_letter_stats(self) -> dict[str, int]:
        async with self._lock:
            row = await (await self._db().execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN quarantined_at>=? THEN 1 ELSE 0 END) AS recent
                   FROM webhook_dead_letters""", (int(time.time()) - 86400,)
            )).fetchone()
        return {'total': int(row['total']), 'last_24h': int(row['recent'] or 0)}

    async def upsert_user(
        self,
        user_id: int,
        first_name: str | None = None,
        username: str | None = None,
        referred_by: int | None = None,
        acquisition_source: str = "organic",
        metrica_client_id: str | None = None,
        *, partner_code: str | None = None, referral_trial_bonus: bool = False,
        startup_bonus: bool = False,
    ) -> bool:
        now = int(time.time())
        if referred_by == user_id:
            referred_by = None
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                existing = await (
                    await db.execute(
                        "SELECT referred_by FROM users WHERE user_id=?", (user_id,)
                    )
                ).fetchone()
                valid_referrer: int | None = None
                partner = None
                if partner_code is not None and existing is None:
                    partner = await (await db.execute(
                        """SELECT l.code FROM partner_links l
                           JOIN partner_access a ON a.user_id=l.owner_id
                          WHERE l.code=? AND l.owner_id!=?""",
                        (partner_code, user_id),
                    )).fetchone()
                if partner is not None:
                    acquisition_source = 'partner:' + partner['code']
                    referred_by = None
                elif acquisition_source.startswith('partner:'):
                    acquisition_source = 'organic'
                if referred_by is not None:
                    referrer = await (
                        await db.execute(
                            "SELECT 1 FROM users WHERE user_id=?", (referred_by,)
                        )
                    ).fetchone()
                    # A referral belongs only to a genuinely new user. Existing users cannot
                    # attach themselves to a referrer later or swap referral ownership.
                    if referrer and existing is None:
                        valid_referrer = referred_by
                await db.execute(
                    """INSERT INTO users(
                           user_id, first_name, username, referred_by,
                           acquisition_source, metrica_client_id, created_at, updated_at
                       )
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(user_id) DO UPDATE SET
                           first_name=COALESCE(excluded.first_name, users.first_name),
                           username=COALESCE(excluded.username, users.username),
                           referred_by=COALESCE(users.referred_by, excluded.referred_by),
                           metrica_client_id=COALESCE(users.metrica_client_id, excluded.metrica_client_id),
                           updated_at=excluded.updated_at""",
                    (
                        user_id,
                        first_name,
                        username,
                        valid_referrer,
                        acquisition_source,
                        metrica_client_id,
                        now,
                        now,
                    ),
                )
                if valid_referrer is not None:
                    current = await (
                        await db.execute(
                            "SELECT referred_by FROM users WHERE user_id=?", (user_id,)
                        )
                    ).fetchone()
                    if current and current["referred_by"] == valid_referrer:
                        await db.execute(
                            """INSERT OR IGNORE INTO referrals(referred_id, referrer_id, created_at)
                               VALUES (?, ?, ?)""",
                            (user_id, valid_referrer, now),
                        )
                if partner is not None:
                    await db.execute(
                        'INSERT INTO partner_users(user_id,link_code,created_at) VALUES (?,?,?)',
                        (user_id, partner['code'], now),
                    )
                if existing is None and (startup_bonus or (valid_referrer is not None and referral_trial_bonus)):
                    bonus = STARTUP_BONUS_GENERATIONS if startup_bonus else 1
                    await db.execute("""UPDATE users SET balance=balance+?,
                        free_bonus_balance=free_bonus_balance+?, startup_bonus_claimed=1,
                        referral_trial_claimed=?
                        WHERE user_id=? AND startup_bonus_claimed=0""",
                        (bonus, bonus, int(valid_referrer is not None), user_id))
                await db.commit()
                return existing is None
            except BaseException:
                await db.rollback()
                raise

    async def record_start(self, event_key: str, user_id: int) -> bool:
        async with self._lock:
            cursor = await self._db().execute(
                "INSERT OR IGNORE INTO bot_events(event_key, event_type, user_id, created_at) VALUES (?, 'start', ?, ?)",
                (event_key, user_id, int(time.time())),
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def grant_generations(
        self, grant_id: str, user_id: int, amount: int
    ) -> dict[str, int | bool] | None:
        """Credit a manual admin grant once and keep an auditable balance snapshot."""
        if amount <= 0:
            raise ValueError("Grant amount must be positive")
        now = int(time.time())
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                existing = await (
                    await db.execute(
                        """SELECT user_id,amount,balance_before,balance_after
                           FROM manual_generation_grants WHERE grant_id=?""",
                        (grant_id,),
                    )
                ).fetchone()
                if existing is not None:
                    if int(existing["user_id"]) != user_id or int(existing["amount"]) != amount:
                        raise RuntimeError("Manual grant ID was reused with different data")
                    await db.commit()
                    return {
                        "balance_before": int(existing["balance_before"]),
                        "balance_after": int(existing["balance_after"]),
                        "applied": False,
                    }
                user = await (
                    await db.execute(
                        "SELECT balance FROM users WHERE user_id=?", (user_id,)
                    )
                ).fetchone()
                if user is None:
                    await db.rollback()
                    return None
                before = int(user["balance"])
                after = before + amount
                await db.execute(
                    """INSERT INTO manual_generation_grants(
                           grant_id,user_id,amount,balance_before,balance_after,created_at
                       ) VALUES (?,?,?,?,?,?)""",
                    (grant_id, user_id, amount, before, after, now),
                )
                await db.execute(
                    """UPDATE users SET balance=?,free_bonus_balance=free_bonus_balance+?,
                       manual_bonus_balance=manual_bonus_balance+?,
                       updated_at=? WHERE user_id=?""",
                    (after, amount, amount, now, user_id),
                )
                await db.commit()
                return {
                    "balance_before": before,
                    "balance_after": after,
                    "applied": True,
                }
            except BaseException:
                await db.rollback()
                raise

    async def reserve_partner_get(self, user_id: int, usage_date: str) -> bool:
        """Atomically reserve one of ten daily /get requests (Moscow date)."""
        return await self._reserve_partner_daily_usage(user_id, usage_date, creative=False)

    async def reserve_partner_creative(self, user_id: int, usage_date: str) -> bool:
        return await self._reserve_partner_daily_usage(user_id, usage_date, creative=True)

    async def _reserve_partner_daily_usage(self, user_id: int, usage_date: str, *, creative: bool) -> bool:
        table = 'partner_creative_daily_usage' if creative else 'partner_get_daily_usage'
        limit = 50 if creative else 10
        async with self._lock:
            db = self._db()
            cursor = await db.execute(
                f"""INSERT INTO {table}(user_id,usage_date,used_count)
                   VALUES (?,?,1)
                   ON CONFLICT(user_id,usage_date) DO UPDATE
                   SET used_count={table}.used_count+1
                   WHERE {table}.used_count<?""",
                (user_id, usage_date, limit),
            )
            await db.commit()
            return cursor.rowcount == 1

    async def release_partner_creative(self, user_id: int, usage_date: str) -> None:
        """Return one daily slot when no delivery was attempted or MAX rejected it."""
        async with self._lock:
            db = self._db()
            removed = await db.execute(
                """DELETE FROM partner_creative_daily_usage
                   WHERE user_id=? AND usage_date=? AND used_count=1""",
                (user_id, usage_date),
            )
            if removed.rowcount != 1:
                await db.execute(
                    """UPDATE partner_creative_daily_usage SET used_count=used_count-1
                       WHERE user_id=? AND usage_date=? AND used_count>1""",
                    (user_id, usage_date),
                )
            await db.commit()

    async def claim_photo_dislike(self, user_id: int) -> dict[str, Any] | None:
        """Grant a free first-use credit or one paid-user credit per latest paid order."""
        now = int(time.time())
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                user = await (await db.execute(
                    "SELECT 1 FROM users WHERE user_id=?", (user_id,)
                )).fetchone()
                if user is None:
                    await db.rollback()
                    return None
                payment = await (await db.execute(
                    """SELECT order_id FROM payments
                       WHERE user_id=? AND credited_at IS NOT NULL
                       ORDER BY credited_at DESC, created_at DESC, order_id DESC LIMIT 1""",
                    (user_id,),
                )).fetchone()
                claim_key = str(payment["order_id"]) if payment else "free"
                amount = 5 if payment else 1
                cursor = await db.execute(
                    """INSERT OR IGNORE INTO photo_dislike_claims(
                           user_id,claim_key,amount,created_at) VALUES (?,?,?,?)""",
                    (user_id, claim_key, amount, now),
                )
                if cursor.rowcount != 1:
                    existing = await (await db.execute(
                        """SELECT c.amount,c.notified_at,n.state AS notification_state
                           FROM photo_dislike_claims c
                           LEFT JOIN photo_dislike_notification_deliveries n
                             ON n.user_id=c.user_id AND n.claim_key=c.claim_key
                           WHERE c.user_id=? AND c.claim_key=?""",
                        (user_id, claim_key),
                    )).fetchone()
                    await db.commit()
                    if (existing is None or existing["notified_at"] is not None
                            or existing['notification_state'] is not None):
                        return None
                    return {"claim_key": claim_key, "amount": int(existing["amount"])}
                await db.execute(
                    """UPDATE users SET balance=balance+?,
                       free_bonus_balance=free_bonus_balance+?,
                       manual_bonus_balance=manual_bonus_balance+?,updated_at=?
                       WHERE user_id=?""",
                    (amount, amount, amount if payment else 0, now, user_id),
                )
                await db.commit()
                return {"claim_key": claim_key, "amount": amount}
            except BaseException:
                await db.rollback()
                raise

    async def pending_photo_dislike_notifications(self) -> list[dict[str, Any]]:
        rows = await (await self._db().execute(
            """SELECT c.user_id,c.claim_key,c.amount FROM photo_dislike_claims c
               LEFT JOIN photo_dislike_notification_deliveries n
                 ON n.user_id=c.user_id AND n.claim_key=c.claim_key
               WHERE c.notified_at IS NULL AND c.created_at<=?
                 AND c.last_attempt_at<=? AND (n.state IS NULL OR n.state='retry')
               ORDER BY c.created_at LIMIT 50""",
            (int(time.time()) - 15, int(time.time()) - 300),
        )).fetchall()
        return [dict(row) for row in rows]

    async def mark_photo_dislike_notification_attempt(
        self, user_id: int, claim_key: str
    ) -> bool:
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                now = int(time.time())
                claimed = await db.execute(
                    """INSERT INTO photo_dislike_notification_deliveries
                       (user_id,claim_key,state,attempted_at)
                       SELECT user_id,claim_key,'sending',? FROM photo_dislike_claims
                       WHERE user_id=? AND claim_key=? AND notified_at IS NULL
                       ON CONFLICT(user_id,claim_key) DO UPDATE
                         SET state='sending',attempted_at=excluded.attempted_at,
                             finished_at=NULL,error_code=NULL
                       WHERE photo_dislike_notification_deliveries.state='retry'
                         AND photo_dislike_notification_deliveries.attempted_at<=?""",
                    (now, user_id, claim_key, now - 300),
                )
                if claimed.rowcount != 1:
                    await db.rollback()
                    return False
                await db.execute(
                    'UPDATE photo_dislike_claims SET last_attempt_at=? '
                    'WHERE user_id=? AND claim_key=?', (now, user_id, claim_key),
                )
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def mark_photo_dislike_notified(self, user_id: int, claim_key: str) -> None:
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                now = int(time.time())
                await db.execute(
                    'UPDATE photo_dislike_claims SET notified_at=? '
                    'WHERE user_id=? AND claim_key=? AND notified_at IS NULL',
                    (now, user_id, claim_key),
                )
                await db.execute(
                    "UPDATE photo_dislike_notification_deliveries SET state='sent',finished_at=? "
                    "WHERE user_id=? AND claim_key=? AND state='sending'", (now, user_id, claim_key),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def tariff_conversion_stats(self, cutoff_at: int) -> dict[str, int]:
        """Compare first-purchase conversion for user cohorts around a cutoff."""
        row = await (await self._report_db().execute(
            """WITH first_purchases AS (
                   SELECT user_id,MIN(credited_at) AS first_purchase_at
                     FROM payments
                    WHERE credited_at IS NOT NULL
                    GROUP BY user_id
               )
               SELECT
                   SUM(CASE WHEN u.created_at<? THEN 1 ELSE 0 END)
                       AS before_users,
                   SUM(CASE WHEN u.created_at<?
                              AND f.first_purchase_at<? THEN 1 ELSE 0 END)
                       AS before_first_buyers,
                   SUM(CASE WHEN u.created_at>=? THEN 1 ELSE 0 END)
                       AS after_users,
                   SUM(CASE WHEN u.created_at>=?
                              AND f.first_purchase_at IS NOT NULL THEN 1 ELSE 0 END)
                       AS after_first_buyers
                 FROM users u
                 LEFT JOIN first_purchases f ON f.user_id=u.user_id""",
            (cutoff_at, cutoff_at, cutoff_at, cutoff_at, cutoff_at),
        )).fetchone()
        return {key: int(row[key] or 0) for key in row.keys()}

    async def confirm_subscription(self, user_id: int) -> SubscriptionResult:
        now = int(time.time())
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                row = await (
                    await db.execute(
                        "SELECT balance, subscription_bonus_claimed FROM users WHERE user_id=?",
                        (user_id,),
                    )
                ).fetchone()
                if row is None:
                    raise RuntimeError("Unknown user")

                bonus_granted = not bool(row["subscription_bonus_claimed"])
                if bonus_granted:
                    await db.execute(
                        """UPDATE users
                           SET balance=balance+1, free_bonus_balance=free_bonus_balance+1, subscription_bonus_claimed=1,
                               subscribed_at=COALESCE(subscribed_at, ?), updated_at=?
                           WHERE user_id=?""",
                        (now, now, user_id),
                    )
                else:
                    await db.execute(
                        "UPDATE users SET subscribed_at=COALESCE(subscribed_at, ?), updated_at=? WHERE user_id=?",
                        (now, now, user_id),
                    )

                referral_awarded = False

                balance_row = await (
                    await db.execute("SELECT balance FROM users WHERE user_id=?", (user_id,))
                ).fetchone()
                await db.commit()
                return SubscriptionResult(
                    bonus_granted=bonus_granted,
                    referral_awarded=referral_awarded,
                    balance=int(balance_row["balance"]),
                )
            except BaseException:
                await db.rollback()
                raise

    async def get_user(self, user_id: int) -> Any | None:
        return await (
            await self._db().execute("SELECT * FROM users WHERE user_id=?", (user_id,))
        ).fetchone()

    async def set_state(
        self,
        user_id: int,
        state: str | None,
        theme: str | None = None,
        custom_description: str | None = None,
    ) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE users SET state=?, selected_theme=?, custom_description=?,
                   pending_photo_url=NULL, pending_photo_created_at=NULL, updated_at=?
                   WHERE user_id=?""",
                (state, theme, custom_description, int(time.time()), user_id),
            )
            await self._db().execute(
                "DELETE FROM group_photo_inputs WHERE user_id=?", (user_id,)
            )
            await self._db().execute(
                'DELETE FROM photosession_input_batches WHERE user_id=?', (user_id,)
            )
            await self._db().commit()

    async def set_pending_photo(self, user_id: int, photo_url: str) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE users
                   SET state='awaiting_subscription_after_photo', pending_photo_url=?,
                       pending_photo_created_at=?, updated_at=?
                   WHERE user_id=?""",
                (photo_url, int(time.time()), int(time.time()), user_id),
            )
            await self._db().execute(
                "DELETE FROM group_photo_inputs WHERE user_id=?", (user_id,)
            )
            await self._db().execute(
                'DELETE FROM photosession_input_batches WHERE user_id=?', (user_id,)
            )
            await self._db().commit()

    async def restore_pending_photosession(self, user_id: int, photo_url: str) -> None:
        """Restore a rejected reservation without clearing any draft references."""
        async with self._lock:
            await self._db().execute(
                """UPDATE users SET state='awaiting_subscription_after_photo',
                   pending_photo_url=?, pending_photo_created_at=?, updated_at=?
                   WHERE user_id=? AND selected_theme='photosession'""",
                (photo_url, int(time.time()), int(time.time()), user_id),
            )
            await self._db().commit()

    async def set_photosession_photo_before_description(
        self, user_id: int, photo_url: str
    ) -> bool:
        """Save a photosession identity photo without advancing past description."""
        now = int(time.time())
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE users
                   SET pending_photo_url=?, pending_photo_created_at=?, updated_at=?
                   WHERE user_id=?
                     AND state='awaiting_photosession_description'
                     AND selected_theme='photosession'""",
                (photo_url, now, now, user_id),
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def set_photosession_description_after_photo(
        self, user_id: int, description: str
    ) -> bool:
        """Attach the description to a previously saved photosession photo."""
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE users
                   SET state='awaiting_subscription_after_photo',
                       custom_description=?, updated_at=?
                   WHERE user_id=?
                     AND state='awaiting_photosession_description'
                     AND selected_theme='photosession'
                     AND pending_photo_url IS NOT NULL""",
                (description[:4000], int(time.time()), user_id),
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def group_photo_urls(self, user_id: int) -> list[str]:
        rows = await (
            await self._db().execute(
                "SELECT photo_url FROM group_photo_inputs WHERE user_id=? ORDER BY position",
                (user_id,),
            )
        ).fetchall()
        return [str(row["photo_url"]) for row in rows]

    @staticmethod
    def _photosession_batch_fingerprint(photo_urls: list[str]) -> str:
        return hashlib.sha256(json.dumps(
            photo_urls, ensure_ascii=False, separators=(',', ':'),
        ).encode()).hexdigest()

    async def _photosession_photo_urls(self, db: Any, user_id: int) -> list[str]:
        rows = await (await db.execute(
            'SELECT photo_url FROM group_photo_inputs WHERE user_id=? ORDER BY position',
            (user_id,),
        )).fetchall()
        urls = [str(row['photo_url']) for row in rows]
        if not urls:
            user = await (await db.execute(
                'SELECT pending_photo_url FROM users WHERE user_id=?', (user_id,),
            )).fetchone()
            return [str(user['pending_photo_url'])] if user and user['pending_photo_url'] else []
        marker = await (await db.execute(
            'SELECT fingerprint FROM photosession_input_batches WHERE user_id=?',
            (user_id,),
        )).fetchone()
        if (1 <= len(urls) <= 4 and marker is not None
                and marker['fingerprint'] == self._photosession_batch_fingerprint(urls)):
            return urls
        # Old collections may combine separate messages. Their first photo is
        # safe to use alone; only a verified single-message batch may stay joint.
        return urls[:1]

    async def photosession_photo_urls(self, user_id: int) -> list[str]:
        """Read a single-message batch, falling back safely for an old draft."""
        async with self._lock:
            return await self._photosession_photo_urls(self._db(), user_id)

    async def _replace_photosession_rows(
        self, db: Any, user_id: int, photo_urls: list[str], now: int,
    ) -> None:
        await db.execute('DELETE FROM group_photo_inputs WHERE user_id=?', (user_id,))
        for position, url in enumerate(photo_urls, start=1):
            await db.execute(
                'INSERT INTO group_photo_inputs(user_id,position,photo_url,created_at) '
                'VALUES (?,?,?,?)', (user_id, position, url, now),
            )
        await db.execute(
            'INSERT INTO photosession_input_batches(user_id,fingerprint) VALUES (?,?) '
            'ON CONFLICT(user_id) DO UPDATE SET fingerprint=excluded.fingerprint',
            (user_id, self._photosession_batch_fingerprint(photo_urls)),
        )

    async def replace_photosession_inputs(self, user_id: int, photo_urls: list[str]) -> bool:
        """Atomically replace the draft with 1–4 photos from one user message."""
        if not photo_urls or any(not isinstance(url, str) or not url for url in photo_urls):
            return False
        urls = list(dict.fromkeys(photo_urls))
        if not 1 <= len(urls) <= 4:
            return False
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                now = int(time.time())
                cursor = await db.execute(
                    """UPDATE users SET pending_photo_url=NULL, pending_photo_created_at=NULL,
                       state=CASE WHEN state='awaiting_photo' THEN 'awaiting_photosession_photos'
                                  ELSE state END, updated_at=?
                       WHERE user_id=? AND selected_theme='photosession'
                         AND state IN ('awaiting_photosession_description',
                                       'awaiting_photosession_photos','awaiting_photo')""",
                    (now, user_id),
                )
                if cursor.rowcount != 1:
                    await db.rollback()
                    return False
                await self._replace_photosession_rows(db, user_id, urls, now)
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def migrate_legacy_group_draft(self, user_id: int) -> None:
        """Move unfinished old UI flows; never alter already reserved generations."""
        async with self._lock:
            await self._db().execute(
                """UPDATE users SET selected_theme='photosession', state=CASE
                     WHEN state='awaiting_group_description' THEN 'awaiting_photosession_description'
                     WHEN state='awaiting_group_photos' THEN 'awaiting_photosession_photos'
                     ELSE state END
                   WHERE user_id=? AND selected_theme='group_photo'
                   AND state IN ('awaiting_group_description','awaiting_group_photos',
                                 'awaiting_subscription_after_photo')""", (user_id,),
            )
            await self._db().commit()

    async def set_photosession_description(self, user_id: int, description: str) -> bool:
        """Keep all uploaded references while advancing the unified creation flow."""
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE users SET state='awaiting_photosession_photos',
                   custom_description=?, updated_at=? WHERE user_id=?
                   AND selected_theme='photosession'
                   AND state IN ('awaiting_photosession_description','awaiting_photosession_photos','awaiting_photo')""",
                (description[:4000], int(time.time()), user_id),
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def prepare_photosession_references(self, user_id: int) -> bool:
        """Freeze the selected references before the idempotent credit reservation.

        All new creations use the ordinary one-credit photosession accounting.
        """
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                urls = await self._photosession_photo_urls(db, user_id)
                if not 1 <= len(urls) <= 4:
                    await db.rollback()
                    return False
                now = int(time.time())
                cursor = await db.execute(
                    """UPDATE users SET state='awaiting_subscription_after_photo',
                       selected_theme=?, pending_photo_url=?, pending_photo_created_at=?, updated_at=?
                       WHERE user_id=? AND selected_theme='photosession'
                       AND state='awaiting_photosession_photos' AND custom_description IS NOT NULL""",
                    ('photosession', urls[0], now, now, user_id),
                )
                if cursor.rowcount != 1:
                    await db.rollback()
                    return False
                await self._replace_photosession_rows(db, user_id, urls, now)
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def add_group_photo_inputs(
        self, user_id: int, photo_urls: list[str], *, maximum: int = 4
    ) -> tuple[int, int, bool]:
        clean_urls = [url for url in photo_urls if url]
        async with self._lock:
            db = self._db()
            rows = await (
                await db.execute(
                    "SELECT position, photo_url FROM group_photo_inputs WHERE user_id=? ORDER BY position",
                    (user_id,),
                )
            ).fetchall()
            existing = {str(row["photo_url"]) for row in rows}
            count = len(rows)
            new_urls = list(dict.fromkeys(url for url in clean_urls if url not in existing))
            if count + len(new_urls) > maximum:
                return count, 0, True
            added = 0
            now = int(time.time())
            for url in new_urls:
                count += 1
                added += 1
                await db.execute(
                    "INSERT INTO group_photo_inputs(user_id, position, photo_url, created_at) VALUES (?, ?, ?, ?)",
                    (user_id, count, url, now),
                )
            await db.commit()
            return count, added, False

    async def set_pending_group_photo(self, user_id: int) -> bool:
        async with self._lock:
            db = self._db()
            rows = await (
                await db.execute(
                    "SELECT photo_url FROM group_photo_inputs WHERE user_id=? ORDER BY position",
                    (user_id,),
                )
            ).fetchall()
            if len(rows) < 2:
                return False
            now = int(time.time())
            await db.execute(
                """UPDATE users SET state='awaiting_subscription_after_photo',
                   pending_photo_url=?, pending_photo_created_at=?, updated_at=?
                   WHERE user_id=?""",
                (str(rows[0]["photo_url"]), now, now, user_id),
            )
            await db.commit()
            return True

    async def clear_group_photo_inputs(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute(
                "DELETE FROM group_photo_inputs WHERE user_id=?", (user_id,)
            )
            await self._db().execute(
                'DELETE FROM photosession_input_batches WHERE user_id=?', (user_id,)
            )
            await self._db().commit()

    async def clear_pending_photo(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE users SET pending_photo_url=NULL, pending_photo_created_at=NULL,
                   updated_at=? WHERE user_id=?""",
                (int(time.time()), user_id),
            )
            await self._db().execute(
                "DELETE FROM group_photo_inputs WHERE user_id=?", (user_id,)
            )
            await self._db().execute(
                'DELETE FROM photosession_input_batches WHERE user_id=?', (user_id,)
            )
            await self._db().commit()

    async def count_theme_generations(self, user_id: int, theme: str) -> int:
        async with self._lock:
            row = await (await self._db().execute(
                "SELECT COUNT(*) AS total FROM generations WHERE user_id=? AND theme=?",
                (user_id, theme),
            )).fetchone()
            return int(row["total"])

    async def reserve_generation(self, user_id: int, theme: str, *, cost: int = 1) -> str | None:
        if theme == 'group_photo':
            if cost not in (1, 2):
                raise ValueError('Joint photo costs one or two generations')
        elif cost != 1:
            raise ValueError('Standard photo costs one generation')
        generation_id = uuid.uuid4().hex
        now = int(time.time())
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                user = await (await db.execute(
                    """SELECT balance,free_bonus_balance,manual_bonus_balance
                         FROM users WHERE user_id=?""", (user_id,)
                )).fetchone()
                if user is None:
                    await db.rollback()
                    return None
                free = int(user['free_bonus_balance'])
                manual = int(user['manual_bonus_balance'])
                if theme == 'group_photo':
                    paid = max(0, int(user['balance']) - free)
                    used_manual_bonus = max(0, cost - paid)
                    used_free_bonus = used_manual_bonus
                    if manual < used_manual_bonus:
                        await db.rollback()
                        return None
                    cursor = await db.execute(
                        """UPDATE users SET balance=balance-?, state=NULL,
                           free_bonus_balance=free_bonus_balance-?,
                           manual_bonus_balance=manual_bonus_balance-?,
                           pending_photo_url=NULL, pending_photo_created_at=NULL,
                           updated_at=?
                           WHERE user_id=? AND balance>=? AND manual_bonus_balance>=?""",
                        (cost, used_manual_bonus, used_manual_bonus, now,
                         user_id, cost, used_manual_bonus),
                    )
                else:
                    used_free_bonus = int(free > 0)
                    # Spend ordinary bonus credits first, preserving manual grants
                    # for the joint-photo category whenever possible.
                    used_manual_bonus = int(free > 0 and free <= manual)
                    cursor = await db.execute(
                        """UPDATE users SET balance=balance-1, state=NULL,
                           free_bonus_balance=CASE WHEN free_bonus_balance>0
                               THEN free_bonus_balance-1 ELSE 0 END,
                           manual_bonus_balance=manual_bonus_balance-?,
                           pending_photo_url=NULL, pending_photo_created_at=NULL, updated_at=?
                           WHERE user_id=? AND balance > 0""",
                        (used_manual_bonus, now, user_id),
                    )
                if cursor.rowcount != 1:
                    await db.rollback()
                    return None
                await db.execute(
                    """INSERT INTO generations(generation_id, user_id, theme, status,
                       created_at, used_free_bonus, used_manual_bonus, cost)
                       VALUES (?, ?, ?, 'processing', ?, ?, ?, ?)""",
                    (generation_id, user_id, theme, now, used_free_bonus,
                     used_manual_bonus, cost),
                )
                await db.commit()
                return generation_id
            except BaseException:
                await db.rollback()
                raise

    async def retire_removed_features(self) -> dict[str, int]:
        """Retire animation without changing reminders, balances or job history."""
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                active = await (await db.execute(
                    "SELECT 1 FROM video_generations WHERE status IN ('queued','processing') LIMIT 1"
                )).fetchone()
                if active:
                    raise RuntimeError("Cannot retire animation while video jobs are active")
                states = await db.execute(
                    """UPDATE users SET state=NULL, selected_theme=NULL,
                           custom_description=NULL, pending_photo_url=NULL,
                           pending_photo_created_at=NULL, updated_at=?
                       WHERE selected_theme='animate_photo'
                          OR state IN ('awaiting_video_duration','awaiting_video_quality',
                                       'awaiting_video_sound','awaiting_video_photo',
                                       'awaiting_video_description')""",
                    (int(time.time()),),
                )
                await db.commit()
                return {'animation_states_cleared': states.rowcount}
            except BaseException:
                await db.rollback()
                raise

    async def initialize_reminder_statistics(self) -> None:
        async with self._lock:
            await self._db().execute(
                '''INSERT INTO reminder_statistics_metadata(key,value)
                   VALUES ('click_tracking_started_at',?) ON CONFLICT(key) DO NOTHING''',
                (int(time.time()),),
            )
            await self._db().commit()

    async def is_marketing_allowed(self, user_id: int) -> bool:
        """Keep honoring historical preferences after opt-out controls were retired."""
        row = await (await self._db().execute(
            '''SELECT 1 FROM users u WHERE u.user_id=?
               AND NOT EXISTS (SELECT 1 FROM marketing_preferences mp WHERE mp.user_id=u.user_id)''',
            (int(user_id),),
        )).fetchone()
        return row is not None

    async def reminders_enabled(self) -> bool:
        row = await (await self._db().execute(
            "SELECT value FROM reminder_statistics_metadata WHERE key='reminders_enabled'"
        )).fetchone()
        return row is None or int(row['value']) == 1

    async def is_reminder_allowed(self, user_id: int) -> bool:
        return await self.reminders_enabled() and await self.is_marketing_allowed(user_id)

    async def set_reminders_enabled(self, enabled: bool) -> int:
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                await db.execute(
                    """INSERT INTO reminder_statistics_metadata(key,value)
                       VALUES ('reminders_enabled',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                    (int(enabled),),
                )
                cancelled = 0
                if not enabled:
                    cursor = await db.execute(
                        """UPDATE free_result_reminders
                           SET status='skipped',claimed_at=NULL,last_error='paused_by_owner_20261025'
                           WHERE status IN ('pending','sending')"""
                    )
                    cancelled = cursor.rowcount
                await db.commit()
                return cancelled
            except BaseException:
                await db.rollback()
                raise

    async def reminder_statistics(self, day_start: int, day_end: int) -> dict[str, Any]:
        db = self._report_db()
        statuses = await (await db.execute(
            'SELECT status,COUNT(*) AS n FROM free_result_reminders GROUP BY status'
        )).fetchall()
        preferences = await (await db.execute(
            '''SELECT COUNT(*) AS users,
                      COALESCE(SUM(CASE WHEN unsubscribed_at>=? AND unsubscribed_at<? THEN 1 ELSE 0 END),0) AS today
               FROM marketing_preferences''', (int(day_start), int(day_end)),
        )).fetchone()
        clicks = await (await db.execute(
            '''SELECT COUNT(*) AS clicks,COUNT(DISTINCT user_id) AS users,
                      COALESCE(SUM(CASE WHEN created_at>=? AND created_at<? THEN 1 ELSE 0 END),0) AS today
               FROM marketing_unsubscribe_clicks''', (int(day_start), int(day_end)),
        )).fetchone()
        sent_today = await (await db.execute(
            '''SELECT COUNT(*) AS n FROM free_result_reminders
               WHERE status='sent' AND sent_at>=? AND sent_at<?''',
            (int(day_start), int(day_end)),
        )).fetchone()
        started = await (await db.execute(
            "SELECT value FROM reminder_statistics_metadata WHERE key='click_tracking_started_at'"
        )).fetchone()
        return {
            'enabled': await self.reminders_enabled(),
            'statuses': {str(r['status']): int(r['n']) for r in statuses},
            'sent_today': int(sent_today['n']),
            'opted_out_users': int(preferences['users']),
            'opted_out_today': int(preferences['today']),
            'clicks': int(clicks['clicks']), 'clicks_today': int(clicks['today']),
            'repeat_clicks': int(clicks['clicks']) - int(clicks['users']),
            'tracking_started_at': int(started['value']) if started else None,
        }

    async def has_processing_generation(self, user_id: int) -> bool:
        row = await (
            await self._db().execute(
                "SELECT 1 FROM generations WHERE user_id=? AND status='processing' LIMIT 1",
                (user_id,),
            )
        ).fetchone()
        return row is not None


    async def claim_due_free_result_reminders(
        self,
        now: int,
        *,
        limit: int = 25,
        stale_seconds: int = 15 * 60,
    ) -> list[dict[str, Any]]:
        """Claim due reminders so delivery survives restarts without duplicates."""
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                if not await self.reminders_enabled():
                    await db.rollback()
                    return []
                await db.execute(
                    """UPDATE free_result_reminders
                          SET status='failed', claimed_at=NULL, last_error='delivery_outcome_unknown'
                        WHERE status='sending'
                          AND claimed_at IS NOT NULL
                          AND claimed_at<?""",
                    (int(now) - int(stale_seconds),),
                )
                rows = await (
                    await db.execute(
                        """SELECT user_id,generation_id,theme,due_at,attempts
                             FROM free_result_reminders
                            WHERE status='pending' AND due_at<=?
                              AND NOT EXISTS (SELECT 1 FROM marketing_preferences mp
                                  WHERE mp.user_id=free_result_reminders.user_id)
                            ORDER BY due_at,user_id
                            LIMIT ?""",
                        (int(now), max(1, min(int(limit), 100))),
                    )
                ).fetchall()
                claimed: list[dict[str, Any]] = []
                for row in rows:
                    cursor = await db.execute(
                        """UPDATE free_result_reminders
                              SET status='sending',attempts=attempts+1,claimed_at=?
                            WHERE user_id=? AND status='pending'""",
                        (int(now), row['user_id']),
                    )
                    if cursor.rowcount == 1:
                        claimed.append(
                            {
                                'user_id': int(row['user_id']),
                                'generation_id': str(row['generation_id']),
                                'theme': str(row['theme']),
                                'due_at': int(row['due_at']),
                                'attempts': int(row['attempts']) + 1,
                            }
                        )
                await db.commit()
                return claimed
            except BaseException:
                await db.rollback()
                raise

    async def free_result_reminder_eligible(self, user_id: int) -> bool:
        row = await (
            await self._db().execute(
                """SELECT 1
                     FROM users u
                    WHERE u.user_id=? AND u.balance=0
                      AND NOT EXISTS (SELECT 1 FROM reminder_statistics_metadata
                                      WHERE key='reminders_enabled' AND value=0)
                      AND NOT EXISTS (SELECT 1 FROM marketing_preferences mp WHERE mp.user_id=u.user_id)
                      AND NOT EXISTS (
                          SELECT 1 FROM payments p
                           WHERE p.user_id=u.user_id
                             AND p.credited_at IS NOT NULL
                      )
                    LIMIT 1""",
                (int(user_id),),
            )
        ).fetchone()
        return row is not None

    async def finish_free_result_reminder(
        self,
        user_id: int,
        status: str,
        error: str | None = None,
    ) -> None:
        if status not in {'sent', 'skipped', 'unavailable', 'failed'}:
            raise ValueError('Invalid reminder status')
        now = int(time.time())
        async with self._lock:
            await self._db().execute(
                """UPDATE free_result_reminders
                      SET status=?,claimed_at=NULL,last_error=?,
                          sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END
                    WHERE user_id=? AND status='sending'""",
                (status, error[:500] if error else None, status, now, int(user_id)),
            )
            await self._db().commit()

    async def retry_free_result_reminder(
        self,
        user_id: int,
        due_at: int,
        error: str,
    ) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE free_result_reminders
                      SET status='pending',due_at=?,claimed_at=NULL,last_error=?
                    WHERE user_id=? AND status='sending'""",
                (int(due_at), error[:500], int(user_id)),
            )
            await self._db().commit()

    async def complete_video_generation(
        self,
        video_id: str,
        success: bool,
        *,
        output_url: str | None = None,
        provider_credits: int | None = None,
        error: str | None = None,
    ) -> int | None:
        now = int(time.time())
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                row = await (await db.execute(
                    """SELECT user_id,status,cost,used_free_bonus,used_manual_bonus
                         FROM video_generations WHERE video_id=?""",
                    (video_id,),
                )).fetchone()
                if row is None or row['status'] not in {'queued', 'processing'}:
                    await db.rollback()
                    return None
                status = 'succeeded' if success else 'failed'
                await db.execute(
                    """UPDATE video_generations
                          SET status=?,output_url=?,provider_credits=?,error=?,completed_at=?
                        WHERE video_id=?""",
                    (
                        status, output_url, provider_credits,
                        error[:500] if error else None, now, video_id,
                    ),
                )
                referrer_id = None
                if success and int(row['used_free_bonus']) > int(row['used_manual_bonus']):
                    first = await db.execute(
                        """UPDATE users SET first_bonus_used_at=?
                            WHERE user_id=? AND first_bonus_used_at IS NULL""",
                        (now, row['user_id']),
                    )
                    if first.rowcount == 1:
                        referral = await (await db.execute(
                            """SELECT referrer_id FROM referrals
                                WHERE referred_id=? AND awarded_at IS NULL""",
                            (row['user_id'],),
                        )).fetchone()
                        if referral:
                            await db.execute(
                                """UPDATE referrals SET awarded_at=?
                                    WHERE referred_id=? AND awarded_at IS NULL""",
                                (now, row['user_id']),
                            )
                            referrer_id = int(referral['referrer_id'])
                            await db.execute(
                                """UPDATE users
                                      SET balance=balance+1,
                                          free_bonus_balance=free_bonus_balance+1,
                                          updated_at=?
                                    WHERE user_id=?""",
                                (now, referrer_id),
                            )
                if not success:
                    await db.execute(
                        """UPDATE users
                              SET balance=balance+?,
                                  free_bonus_balance=free_bonus_balance+?,
                                  manual_bonus_balance=manual_bonus_balance+?,
                                  updated_at=?
                            WHERE user_id=?""",
                        (
                            int(row['cost']), int(row['used_free_bonus']),
                            int(row['used_manual_bonus']), now, row['user_id'],
                        ),
                    )
                await db.commit()
                return referrer_id
            except BaseException:
                await db.rollback()
                raise


    async def record_safety_event(
        self, *, user_id: int, generation_id: str | None, stage: str, event: str,
        categories: tuple[str, ...], model: str | None, task_id: str | None,
        error_code: str | None, message_id: str | None, policy_version: str,
    ) -> None:
        """Only structured, bounded metadata; automatically expire it after 30 days."""
        import re
        values = [stage, event, policy_version, *categories]
        values.extend(v for v in (generation_id, model, task_id, error_code, message_id)
                      if v is not None)
        if any(not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9_:./-]{1,160}', v)
               or '://' in v for v in values):
            raise ValueError('Invalid safety audit metadata')
        now = int(time.time())
        async with self._lock:
            db = self._db()
            cleanup = now - getattr(self, '_safety_audit_cleanup_at', 0) >= 3600
            try:
                await db.execute('BEGIN IMMEDIATE')
                if cleanup:
                    await db.execute('DELETE FROM safety_audit_events WHERE created_at<?',
                                     (now - 30 * 86400,))
                await db.execute(
                    """INSERT INTO safety_audit_events
                       (event_id,user_id,generation_id,stage,event,categories,model,
                        task_id,error_code,message_id,policy_version,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (uuid.uuid4().hex, int(user_id), generation_id, stage, event,
                     json.dumps(list(categories)), model, task_id, error_code,
                     message_id, policy_version, now),
                )
                await db.commit()
                if cleanup:
                    self._safety_audit_cleanup_at = now
            except BaseException:
                await db.rollback()
                raise

    async def complete_generation(
        self,
        generation_id: str,
        success: bool,
        error: str | None = None,
        *,
        free_reminder_due_at: int | None = None,
    ) -> int | None:
        now = int(time.time())
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                row = await (
                    await db.execute(
                        """SELECT user_id, theme, status, used_free_bonus,
                                  used_manual_bonus, cost FROM generations WHERE generation_id=?""",
                        (generation_id,),
                    )
                ).fetchone()
                if row is None or row["status"] != "processing":
                    await db.rollback()
                    if row is not None and row['status'] in {'succeeded', 'failed'}:
                        self._discard_generation_receipt(generation_id)
                    return None
                if not success:
                    receipt = self.generation_receipts.get(generation_id)
                    accepted = await (await db.execute(
                        """SELECT 1 FROM safety_audit_events
                           WHERE generation_id=? AND event='delivery_accepted' LIMIT 1""",
                        (generation_id,),
                    )).fetchone()
                    if accepted is not None or (receipt is not None and
                                               receipt.get('state', 'accepted') == 'accepted'):
                        # A shutdown/refund path must never reverse a delivery.
                        success, error = True, None
                        if receipt is not None and 'free_reminder_due_at' in receipt:
                            free_reminder_due_at = int(receipt['free_reminder_due_at'])
                    elif receipt is not None and receipt.get('state') != 'refund':
                        # MAX may have accepted a request whose response was
                        # lost. Keep the debit unresolved until reconciliation.
                        await db.rollback()
                        return None
                status = "succeeded" if success else "failed"
                await db.execute(
                    """UPDATE generations SET status=?, error=?, completed_at=?
                       WHERE generation_id=?""",
                    (status, error[:500] if error else None, now, generation_id),
                )
                referrer_id = None
                if success and int(row['used_free_bonus']) > int(row['used_manual_bonus']):
                    if free_reminder_due_at is not None:
                        await db.execute(
                            """INSERT INTO free_result_reminders(
                                   user_id,generation_id,theme,due_at,created_at
                               ) SELECT ?,?,?,?,?
                                 WHERE NOT EXISTS (SELECT 1 FROM marketing_preferences WHERE user_id=?)
                                   AND NOT EXISTS (SELECT 1 FROM reminder_statistics_metadata
                                                   WHERE key='reminders_enabled' AND value=0)
                               ON CONFLICT(user_id) DO NOTHING""",
                            (row['user_id'], generation_id, row['theme'],
                             int(free_reminder_due_at), now, row['user_id']),
                        )
                    first = await db.execute("UPDATE users SET first_bonus_used_at=? WHERE user_id=? AND first_bonus_used_at IS NULL", (now,row['user_id']))
                    if first.rowcount == 1:
                        referral = await (await db.execute("SELECT referrer_id FROM referrals WHERE referred_id=? AND awarded_at IS NULL", (row['user_id'],))).fetchone()
                        if referral:
                            await db.execute("UPDATE referrals SET awarded_at=? WHERE referred_id=? AND awarded_at IS NULL", (now,row['user_id']))
                            referrer_id = int(referral['referrer_id'])
                            await db.execute("UPDATE users SET balance=balance+1, free_bonus_balance=free_bonus_balance+1, updated_at=? WHERE user_id=?", (now,referrer_id))
                if not success:
                    await db.execute(
                        """UPDATE users SET balance=balance+?,
                           free_bonus_balance=free_bonus_balance+?,
                           manual_bonus_balance=manual_bonus_balance+?,updated_at=?
                           WHERE user_id=?""",
                        (row['cost'], row['used_free_bonus'], row['used_manual_bonus'],
                         now, row["user_id"]),
                    )
                await db.commit()
                self._discard_generation_receipt(generation_id)
                return referrer_id
            except BaseException:
                await db.rollback()
                raise


    async def referral_stats(self, user_id: int) -> tuple[int, int]:
        row = await (
            await self._report_db().execute(
                """SELECT COUNT(*) AS invited,
                          COALESCE(SUM(CASE WHEN awarded_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS awarded
                   FROM referrals WHERE referrer_id=?""",
                (user_id,),
            )
        ).fetchone()
        return int(row["invited"]), int(row["awarded"])

    async def subscribed_user_ids(self) -> list[int]:
        rows = await (
            await self._db().execute(
                "SELECT user_id FROM users WHERE subscribed_at IS NOT NULL ORDER BY user_id"
            )
        ).fetchall()
        return [int(row["user_id"]) for row in rows]

    async def create_campaign(self, name: str) -> tuple[str, str]:
        normalized_name = " ".join(name.split())[:80]
        if not normalized_name:
            raise ValueError("Campaign name cannot be empty")
        name_key = normalized_name.casefold()
        code = hashlib.sha256(name_key.encode("utf-8")).hexdigest()[:16]
        async with self._lock:
            db = self._db()
            await db.execute(
                """INSERT OR IGNORE INTO campaigns(code, name, name_key, created_at)
                   VALUES (?, ?, ?, ?)""",
                (code, normalized_name, name_key, int(time.time())),
            )
            await db.commit()
            row = await (
                await db.execute(
                    "SELECT code, name FROM campaigns WHERE name_key=?", (name_key,)
                )
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to create campaign")
        return str(row["code"]), str(row["name"])

    async def create_random_mom_campaign(self) -> tuple[str, str]:
        """Create a fresh five-digit campaign label, never reuse an old one."""
        async with self._lock:
            db = self._db()
            for _ in range(100):
                name = f"mom_{secrets.randbelow(90000) + 10000}"
                name_key = name.casefold()
                existing = await (
                    await db.execute(
                        "SELECT code FROM campaigns WHERE name_key=?", (name_key,)
                    )
                ).fetchone()
                if existing is not None:
                    continue
                code = hashlib.sha256(name_key.encode("utf-8")).hexdigest()[:16]
                await db.execute(
                    """INSERT OR IGNORE INTO campaigns(code, name, name_key, created_at)
                       VALUES (?, ?, ?, ?)""",
                    (code, name, name_key, int(time.time())),
                )
                await db.commit()
                created = await (
                    await db.execute(
                        "SELECT code FROM campaigns WHERE name_key=?", (name_key,)
                    )
                ).fetchone()
                if created is not None:
                    return str(created["code"]), name
        raise RuntimeError("Could not allocate a new mom campaign label")

    async def record_campaign_visit(
        self, event_key: str, user_id: int, campaign_code: str
    ) -> bool:
        async with self._lock:
            cursor = await self._db().execute(
                """INSERT OR IGNORE INTO campaign_visits(
                       event_key, campaign_code, user_id, created_at
                   )
                   SELECT ?, code, ?, ? FROM campaigns WHERE code=?""",
                (event_key, user_id, int(time.time()), campaign_code),
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def campaign_stats(self, limit: int = 20) -> list[dict[str, int | str]]:
        rows = await (
            await self._report_db().execute(
                """WITH visitors AS (
                       SELECT campaign_code, user_id, MIN(created_at) AS first_visit
                       FROM campaign_visits
                       GROUP BY campaign_code, user_id
                   ), visit_counts AS (
                       SELECT campaign_code, COUNT(*) AS starts
                       FROM campaign_visits
                       GROUP BY campaign_code
                   )
                   SELECT c.code, c.name, c.created_at,
                          COUNT(visitors.user_id) AS users,
                          COALESCE(SUM(CASE
                              WHEN u.subscribed_at IS NOT NULL
                               AND u.subscribed_at >= visitors.first_visit THEN 1 ELSE 0 END), 0)
                              AS subscribed,
                          COALESCE(MAX(visit_counts.starts), 0) AS starts
                   FROM campaigns c
                   LEFT JOIN visitors ON visitors.campaign_code=c.code
                   LEFT JOIN users u ON u.user_id=visitors.user_id
                   LEFT JOIN visit_counts ON visit_counts.campaign_code=c.code
                   GROUP BY c.code, c.name, c.created_at
                   ORDER BY c.created_at DESC, c.name
                   LIMIT ?""",
                (max(1, min(limit, 100)),),
            )
        ).fetchall()
        return [
            {
                "code": str(row["code"]),
                "name": str(row["name"]),
                "created_at": int(row["created_at"]),
                "users": int(row["users"]),
                "subscribed": int(row["subscribed"]),
                "starts": int(row["starts"]),
            }
            for row in rows
        ]

    async def cached_asset_token(self, asset_key: str) -> str | None:
        row = await (await self._db().execute(
            'SELECT token FROM max_asset_cache WHERE asset_key=?', (asset_key,)
        )).fetchone()
        return str(row['token']) if row else None

    async def cache_asset_token(self, asset_key: str, token: str) -> None:
        async with self._lock:
            await self._db().execute(
                """INSERT INTO max_asset_cache(asset_key,token,updated_at) VALUES (?,?,?)
                   ON CONFLICT(asset_key) DO UPDATE SET
                       token=excluded.token,updated_at=excluded.updated_at""",
                (asset_key, token, int(time.time())),
            )
            await self._db().commit()

    async def last_menu_message_id(self, user_id: int) -> str | None:
        row = await (await self._db().execute(
            'SELECT message_id FROM user_menu_messages WHERE user_id=?', (user_id,)
        )).fetchone()
        return str(row['message_id']) if row else None

    async def save_menu_message_id(self, user_id: int, message_id: str) -> None:
        async with self._lock:
            await self._db().execute(
                """INSERT INTO user_menu_messages(user_id,message_id,updated_at)
                   VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                   message_id=excluded.message_id,updated_at=excluded.updated_at""",
                (user_id, message_id, int(time.time())),
            )
            await self._db().commit()

    async def protect_message(
        self, message_id: str, user_id: int, kind: str = "generated_result"
    ) -> None:
        """Persist messages that navigation cleanup must never delete."""
        async with self._lock:
            await self._db().execute(
                """INSERT INTO protected_messages(message_id,user_id,kind,created_at)
                   VALUES (?,?,?,?) ON CONFLICT(message_id) DO NOTHING""",
                (message_id, user_id, kind, int(time.time())),
            )
            await self._db().commit()

    async def is_message_protected(self, message_id: str, user_id: int) -> bool:
        row = await (await self._db().execute(
            """SELECT 1 FROM protected_messages
               WHERE message_id=? AND user_id=? LIMIT 1""",
            (message_id, user_id),
        )).fetchone()
        return row is not None

    async def payment_source_stats(self) -> list[dict[str, int | str]]:
        # First-touch attribution is stored on users and never changes on repeat
        # starts. Joining visits would count the same payment in multiple channels.
        rows = await (await self._report_db().execute(
            """WITH sources AS (
                   SELECT acquisition_source AS source FROM users
                   UNION SELECT 'campaign:' || code FROM campaigns
               ), paid AS (
                   SELECT * FROM payments WHERE credited_at IS NOT NULL
               ), generated AS (
                   SELECT DISTINCT user_id FROM generations WHERE status='succeeded'
               )
               SELECT s.source, c.name AS campaign_name, l.name AS partner_name, l.owner_id,
                      COUNT(DISTINCT u.user_id) AS attracted_users,
                      COUNT(DISTINCT g.user_id) AS generated_users,
                      COUNT(p.order_id) AS paid_orders,
                      COUNT(DISTINCT p.user_id) AS paying_users,
                      COALESCE(SUM(p.generations), 0) AS paid_generations,
                      COALESCE(SUM(p.amount_kopecks), 0) AS revenue_kopecks
               FROM sources s
               LEFT JOIN campaigns c ON s.source='campaign:' || c.code
               LEFT JOIN partner_links l ON s.source='partner:' || l.code
               LEFT JOIN users u ON u.acquisition_source=s.source
               LEFT JOIN generated g ON g.user_id=u.user_id
               LEFT JOIN paid p ON p.user_id=u.user_id
               GROUP BY s.source, c.name, l.name, l.owner_id
               ORDER BY revenue_kopecks DESC, s.source"""
        )).fetchall()
        labels = {
            'yandex_direct': 'Яндекс.Директ', 'site': 'Переходы с сайта',
            'channel_ideas': 'Идеи фотосессий',
            'organic': 'Органические / без метки', 'referral': 'Реферальная программа',
            'legacy': 'Ранее привлечённые / источник неизвестен',
        }
        return [
            {
                'source': str(row['source']),
                'name': str(row['campaign_name'] or
                            (f"Партнёр {row['owner_id']} / {row['partner_name']}" if row['partner_name'] else None)
                            or labels.get(row['source'], row['source'])),
                **{key: int(row[key]) for key in (
                    'attracted_users', 'generated_users', 'paid_orders', 'paying_users',
                    'paid_generations', 'revenue_kopecks'
                )},
            }
            for row in rows
        ]

    async def admin_payment_source_stats(self) -> list[dict[str, int | str]]:
        """Return first-touch source totals with all links of a partner combined."""
        rows = await (await self._report_db().execute(
            """WITH attributed_users AS (
                   SELECT u.user_id,
                          CASE WHEN l.owner_id IS NOT NULL
                               THEN 'partner:owner:' || l.owner_id
                               ELSE u.acquisition_source END AS source
                   FROM users u
                   LEFT JOIN partner_links l
                     ON u.acquisition_source='partner:' || l.code
               ), partner_owners AS (
                   SELECT DISTINCT owner_id FROM partner_links
               ), sources AS (
                   SELECT source FROM attributed_users
                   UNION SELECT 'campaign:' || code FROM campaigns
                   UNION SELECT 'partner:owner:' || owner_id FROM partner_owners
               ), paid AS (
                   SELECT * FROM payments WHERE credited_at IS NOT NULL
               ), generated AS (
                   SELECT DISTINCT user_id FROM generations WHERE status='succeeded'
               )
               SELECT s.source, c.name AS campaign_name,
                      l.owner_id, owner.first_name AS partner_first_name,
                      owner.username AS partner_username,
                      COUNT(DISTINCT u.user_id) AS attracted_users,
                      COUNT(DISTINCT g.user_id) AS generated_users,
                      COUNT(p.order_id) AS paid_orders,
                      COUNT(DISTINCT p.user_id) AS paying_users,
                      COALESCE(SUM(p.generations), 0) AS paid_generations,
                      COALESCE(SUM(p.amount_kopecks), 0) AS revenue_kopecks
               FROM sources s
               LEFT JOIN campaigns c ON s.source='campaign:' || c.code
               LEFT JOIN partner_owners l
                 ON s.source='partner:owner:' || l.owner_id
               LEFT JOIN users owner ON owner.user_id=l.owner_id
               LEFT JOIN attributed_users u ON u.source=s.source
               LEFT JOIN generated g ON g.user_id=u.user_id
               LEFT JOIN paid p ON p.user_id=u.user_id
               GROUP BY s.source, c.name, l.owner_id,
                        owner.first_name, owner.username
               ORDER BY revenue_kopecks DESC, s.source"""
        )).fetchall()
        labels = {
            'yandex_direct': 'Яндекс.Директ', 'site': 'Переходы с сайта',
            'channel_ideas': 'Идеи фотосессий',
            'organic': 'Органические / без метки', 'referral': 'Реферальная программа',
            'legacy': 'Ранее привлечённые / источник неизвестен',
        }
        result = []
        for row in rows:
            owner_id = row['owner_id']
            partner_name = row['partner_first_name'] or row['partner_username']
            if owner_id is not None:
                name = f"Партнёр {owner_id}"
                if partner_name:
                    name += f" / {' '.join(str(partner_name).split())[:60]}"
            else:
                name = str(row['campaign_name'] or labels.get(row['source'], row['source']))
            result.append({
                'source': str(row['source']),
                'name': name,
                **{key: int(row[key]) for key in (
                    'attracted_users', 'generated_users', 'paid_orders', 'paying_users',
                    'paid_generations', 'revenue_kopecks'
                )},
            })
        return result

    async def payment_daily_stats(self) -> list[dict[str, int | str]]:
        """Users, purchases, and partner economics by Moscow calendar day."""
        date_expression = (
            "to_char(to_timestamp({column}) AT TIME ZONE 'Europe/Moscow', 'YYYY-MM-DD')"
            if self.is_postgres else "date({column}, 'unixepoch', '+3 hours')"
        )
        rows = await (await self._report_db().execute(
            """WITH new_users AS (
                   SELECT {created_day} AS day,
                          COUNT(*) AS count
                   FROM users
                   GROUP BY day
               ), daily_payments AS (
                   SELECT {paid_day} AS day,
                          COUNT(*) AS paid_orders,
                          COUNT(DISTINCT user_id) AS paying_users,
                          COALESCE(SUM(generations), 0) AS paid_generations,
                          COALESCE(SUM(amount_kopecks), 0) AS revenue_kopecks
                   FROM payments
                   WHERE credited_at IS NOT NULL
                   GROUP BY day
               ), partner_payments AS (
                   SELECT {partner_paid_day} AS day,
                          COUNT(*) AS partner_paid_orders,
                          COALESCE(SUM(p.amount_kopecks), 0)
                              AS partner_revenue_kopecks,
                          COALESCE(SUM(c.commission_kopecks), 0)
                              AS partner_commission_kopecks
                   FROM payments p
                   JOIN partner_commissions c ON c.order_id=p.order_id
                   WHERE p.credited_at IS NOT NULL
                   GROUP BY day
               ), partner_bonus_generations AS (
                   SELECT {partner_generation_day} AS day,
                          COUNT(*) AS partner_bonus_generations
                   FROM generations g
                   JOIN partner_users u ON u.user_id=g.user_id
                   WHERE g.status='succeeded'
                     AND g.used_free_bonus=1
                     AND g.completed_at IS NOT NULL
                   GROUP BY day
               ), days AS (
                   SELECT day FROM new_users
                   UNION SELECT day FROM daily_payments
                   UNION SELECT day FROM partner_payments
                   UNION SELECT day FROM partner_bonus_generations
               )
               SELECT days.day,
                      COALESCE(new_users.count, 0) AS new_users,
                      COALESCE(daily_payments.paid_orders, 0) AS paid_orders,
                      COALESCE(daily_payments.paying_users, 0) AS paying_users,
                      COALESCE(daily_payments.paid_generations, 0) AS paid_generations,
                      COALESCE(daily_payments.revenue_kopecks, 0) AS revenue_kopecks,
                      COALESCE(partner_payments.partner_paid_orders, 0)
                          AS partner_paid_orders,
                      COALESCE(partner_payments.partner_revenue_kopecks, 0)
                          AS partner_revenue_kopecks,
                      COALESCE(partner_payments.partner_commission_kopecks, 0)
                          AS partner_commission_kopecks,
                      COALESCE(partner_bonus_generations.partner_bonus_generations, 0)
                          AS partner_bonus_generations
               FROM days
               LEFT JOIN new_users ON new_users.day=days.day
               LEFT JOIN daily_payments ON daily_payments.day=days.day
               LEFT JOIN partner_payments ON partner_payments.day=days.day
               LEFT JOIN partner_bonus_generations
                      ON partner_bonus_generations.day=days.day
               ORDER BY days.day DESC""".format(
                   created_day=date_expression.format(column='created_at'),
                   paid_day=date_expression.format(column='credited_at'),
                   partner_paid_day=date_expression.format(column='p.credited_at'),
                   partner_generation_day=date_expression.format(column='g.completed_at'),
               )
        )).fetchall()
        result = []
        for row in rows:
            values = {
                'date': str(row['day']),
                **{key: int(row[key]) for key in (
                    'new_users', 'paid_orders', 'paying_users', 'paid_generations',
                    'revenue_kopecks', 'partner_paid_orders',
                    'partner_revenue_kopecks', 'partner_bonus_generations',
                )},
            }
            partner_revenue = values['partner_revenue_kopecks']
            partner_commission = int(row['partner_commission_kopecks'])
            values['partner_commission_kopecks'] = partner_commission
            bonus_cost = values['partner_bonus_generations'] * 200
            values['partner_bonus_cost_kopecks'] = bonus_cost
            values['partner_net_profit_kopecks'] = (
                (partner_revenue * 893 + 500) // 1000
                - partner_commission
                - bonus_cost
            )
            result.append(values)
        return result

    async def payment_customer_stats(self) -> dict[str, int]:
        """Buyer count and orders after each buyer's first successful purchase."""
        row = await (await self._report_db().execute(
            """WITH ranked AS (
                   SELECT user_id, amount_kopecks,
                          ROW_NUMBER() OVER (
                              PARTITION BY user_id
                              ORDER BY credited_at, order_id
                          ) AS purchase_number
                   FROM payments
                   WHERE credited_at IS NOT NULL
               )
               SELECT COUNT(DISTINCT user_id) AS unique_customers,
                      COALESCE(SUM(CASE WHEN purchase_number > 1 THEN 1 ELSE 0 END), 0)
                          AS repeat_sales,
                      COALESCE(SUM(CASE WHEN purchase_number > 1
                                        THEN amount_kopecks ELSE 0 END), 0)
                          AS repeat_revenue_kopecks
               FROM ranked"""
        )).fetchone()
        return {
            key: int(row[key])
            for key in (
                'unique_customers', 'repeat_sales', 'repeat_revenue_kopecks'
            )
        }

    async def payment_package_stats(
        self,
    ) -> tuple[dict[str, int], list[dict[str, int]]]:
        """Successful purchases overall and by exact historical package."""
        overall = await (await self._db().execute(
            """WITH ranked AS (
                   SELECT user_id,
                          ROW_NUMBER() OVER (
                              PARTITION BY user_id
                              ORDER BY credited_at,order_id
                          ) AS purchase_number
                   FROM payments WHERE credited_at IS NOT NULL
               )
               SELECT COUNT(*) AS paid_orders,
                      COUNT(DISTINCT user_id) AS unique_customers,
                      COALESCE(SUM(CASE WHEN purchase_number>1 THEN 1 ELSE 0 END),0)
                          AS repeat_orders
               FROM ranked"""
        )).fetchone()
        rows = await (await self._db().execute(
            """WITH ranked AS (
                   SELECT user_id,generations,amount_kopecks,
                          ROW_NUMBER() OVER (
                              PARTITION BY user_id,generations,amount_kopecks
                              ORDER BY credited_at,order_id
                          ) AS package_purchase_number
                   FROM payments WHERE credited_at IS NOT NULL
               )
               SELECT generations,amount_kopecks,
                      COUNT(*) AS paid_orders,
                      COUNT(DISTINCT user_id) AS unique_customers,
                      COALESCE(SUM(CASE WHEN package_purchase_number>1
                                        THEN 1 ELSE 0 END),0) AS repeat_orders
               FROM ranked
               GROUP BY generations,amount_kopecks
               ORDER BY amount_kopecks,generations"""
        )).fetchall()
        keys = ('paid_orders', 'unique_customers', 'repeat_orders')
        return (
            {key: int(overall[key]) for key in keys},
            [
                {key: int(row[key]) for key in (
                    'generations', 'amount_kopecks', *keys
                )}
                for row in rows
            ],
        )

    async def payment_top_customers(self) -> list[dict[str, int]]:
        """Ten buyers with the highest total successful payments, before fees."""
        rows = await (await self._report_db().execute(
            """SELECT user_id,
                      COUNT(*) AS paid_orders,
                      SUM(generations) AS paid_generations,
                      SUM(amount_kopecks) AS revenue_kopecks
               FROM payments
               WHERE credited_at IS NOT NULL
               GROUP BY user_id
               ORDER BY revenue_kopecks DESC, paid_orders DESC, user_id ASC
               LIMIT 10"""
        )).fetchall()
        return [
            {key: int(row[key]) for key in (
                'user_id', 'paid_orders', 'paid_generations', 'revenue_kopecks'
            )}
            for row in rows
        ]

    async def category_stats(self) -> list[dict[str, int | str]]:
        rows = await (await self._report_db().execute(
            """WITH all_generations AS (
                   SELECT theme,user_id,status FROM generations
                   UNION ALL
                   SELECT 'animate_photo' AS theme,user_id,status FROM video_generations
               )
               SELECT theme, COUNT(*) AS requests,
                      COUNT(DISTINCT user_id) AS users,
                      SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS succeeded,
                      SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
                      SUM(CASE WHEN status IN ('queued','processing') THEN 1 ELSE 0 END) AS processing
               FROM all_generations GROUP BY theme
               ORDER BY requests DESC, theme ASC"""
        )).fetchall()
        return [
            {
                "theme": str(row["theme"]),
                **{key: int(row[key]) for key in (
                    "requests", "users", "succeeded", "failed", "processing"
                )},
            }
            for row in rows
        ]

    async def admin_stats(self) -> dict[str, int]:
        db = self._report_db()
        queries = {
            "users": "SELECT COUNT(*) FROM users",
            "starts": "SELECT COUNT(*) FROM bot_events WHERE event_type='start'",
            "direct_users": "SELECT COUNT(*) FROM users WHERE acquisition_source='yandex_direct'",
            "direct_starts": """SELECT COUNT(*) FROM bot_events e
                                JOIN users u ON u.user_id=e.user_id
                                WHERE e.event_type='start'
                                  AND u.acquisition_source='yandex_direct'""",
            "subscribed": "SELECT COUNT(*) FROM users WHERE subscribed_at IS NOT NULL",
            "direct_subscribed": """SELECT COUNT(*) FROM users
                                    WHERE subscribed_at IS NOT NULL
                                      AND acquisition_source='yandex_direct'""",
            "referrals": "SELECT COUNT(*) FROM referrals",
            "awarded_referrals": "SELECT COUNT(*) FROM referrals WHERE awarded_at IS NOT NULL",
            "generation_requests": "SELECT COUNT(*) FROM generations",
            "generation_users": """SELECT COUNT(DISTINCT user_id) FROM generations
                                   WHERE status='succeeded'""",
            "generations": "SELECT COUNT(*) FROM generations WHERE status='succeeded'",
            "failed_generations": "SELECT COUNT(*) FROM generations WHERE status='failed'",
            "processing_generations": "SELECT COUNT(*) FROM generations WHERE status='processing'",
            "paid_orders": "SELECT COUNT(*) FROM payments WHERE credited_at IS NOT NULL",
            "paying_users": "SELECT COUNT(DISTINCT user_id) FROM payments WHERE credited_at IS NOT NULL",
            "paid_generations": "SELECT COALESCE(SUM(generations), 0) FROM payments WHERE credited_at IS NOT NULL",
            "payment_revenue_kopecks": "SELECT COALESCE(SUM(amount_kopecks), 0) FROM payments WHERE credited_at IS NOT NULL",
            "pending_payments": "SELECT COUNT(*) FROM payments WHERE status IN ('creating', 'pending', 'waiting_for_capture')",
        }
        result: dict[str, int] = {}
        for key, query in queries.items():
            row = await (await db.execute(query)).fetchone()
            result[key] = int(row[0])
        return result

    async def balance_totals(self) -> dict[str, int]:
        """Current paid and free generation balances across all users."""
        row = await (await self._report_db().execute(
            """SELECT
                       COALESCE(SUM(CASE
                           WHEN balance > free_bonus_balance
                           THEN balance - free_bonus_balance
                           ELSE 0
                       END), 0) AS paid_balance,
                       COALESCE(SUM(free_bonus_balance), 0) AS free_balance,
                       COALESCE(SUM(balance), 0) AS total_balance
                 FROM users"""
        )).fetchone()
        payments = await (await self._report_db().execute(
            """SELECT COUNT(DISTINCT user_id) AS paying_users,
                      COALESCE(SUM(amount_kopecks), 0) AS revenue_kopecks
                 FROM payments
                WHERE credited_at IS NOT NULL"""
        )).fetchone()
        paying_users = int(payments["paying_users"])
        revenue_kopecks = int(payments["revenue_kopecks"])
        return {
            "paid_balance": int(row["paid_balance"]),
            "free_balance": int(row["free_balance"]),
            "total_balance": int(row["total_balance"]),
            "paying_users": paying_users,
            "revenue_kopecks": revenue_kopecks,
            "ltv_kopecks": (
                round(revenue_kopecks / paying_users) if paying_users else 0
            ),
        }

    async def set_purchase_session(self, user_id: int, generations: int) -> None:
        async with self._lock:
            await self._db().execute(
                """INSERT INTO purchase_sessions(user_id,generations,accepted_at)
                   VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                   generations=excluded.generations,accepted_at=excluded.accepted_at""",
                (user_id, generations, int(time.time())),
            )
            await self._db().commit()

    async def purchase_session(self, user_id: int) -> aiosqlite.Row | None:
        return await (await self._db().execute(
            "SELECT * FROM purchase_sessions WHERE user_id=? AND accepted_at>?",
            (user_id, int(time.time()) - 3600),
        )).fetchone()

    async def cancel_purchase_session(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute("DELETE FROM purchase_sessions WHERE user_id=?", (user_id,))
            await self._db().commit()

    async def saved_receipt_email(self, user_id: int) -> str | None:
        row = await (await self._db().execute(
            "SELECT receipt_email FROM users WHERE user_id=?", (user_id,)
        )).fetchone()
        if row is None or not row['receipt_email']:
            return None
        return str(row['receipt_email'])

    async def save_receipt_email(self, user_id: int, email: str) -> None:
        async with self._lock:
            await self._db().execute(
                "UPDATE users SET receipt_email=?,updated_at=? WHERE user_id=?",
                (email, int(time.time()), user_id),
            )
            await self._db().commit()

    async def create_payment_order(
        self, user_id: int, email: str, amount_kopecks: int, generations: int,
        *, expires_at: int | None = None, choose_method: bool = False,
    ) -> aiosqlite.Row | None:
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                session = await (await db.execute(
                    "SELECT * FROM purchase_sessions WHERE user_id=?", (user_id,)
                )).fetchone()
                if (session is None or int(session['generations']) != generations
                        or (expires_at is not None and int(time.time()) >= expires_at)
                        or int(session['accepted_at']) <= int(time.time()) - 3600):
                    await db.rollback()
                    return None
                order_id = str(uuid.uuid4())
                now = int(time.time())
                await db.execute(
                    """INSERT INTO payments(order_id,user_id,generations,amount_kopecks,email,
                       accepted_at,created_at,updated_at,partner_rate_percent,status)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (order_id,user_id,generations,amount_kopecks,email,session['accepted_at'],now,now,
                     partner_commission_rate(generations),
                     'choosing_method' if choose_method else 'creating'),
                )
                await vk_ads.snapshot_order(db, order_id, user_id, now)
                await db.execute("DELETE FROM purchase_sessions WHERE user_id=?", (user_id,))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return await self.payment_order(order_id)

    async def select_checkout_method(self, order_id: str, user_id: int, method: str):
        """Freeze the provider of an order that waits for the buyer's choice (once)."""
        if method not in {'yookassa', 'sbp', 'banka_sbp', 'banka_sbp_webhook'}:
            return None
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                result = await db.execute(
                    """UPDATE payments SET checkout_method=?,status='creating',updated_at=?,
                           last_checked_at=0
                       WHERE order_id=? AND user_id=? AND status='choosing_method'
                         AND payment_id IS NULL AND created_at>?""",
                    (method, int(time.time()), order_id, user_id, int(time.time()) - 3600),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return await self.payment_order(order_id) if result.rowcount == 1 else None

    async def expire_unchosen_payments(self) -> None:
        """Close orders whose buyer never picked a payment method; drop their email."""
        async with self._lock:
            await self._db().execute(
                "UPDATE payments SET status='canceled',email=NULL,updated_at=? "
                "WHERE status='choosing_method' AND created_at<=?",
                (int(time.time()), int(time.time()) - 3600),
            )
            await self._db().commit()

    async def fallback_checkout_method(self, order_id: str) -> bool:
        """Move an order whose BANKA payment could not be created to YooKassa SBP.

        Only before any provider payment is bound to the order: a BANKA payment that
        may exist after an unanswered request was never shown to the buyer.
        """
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                result = await db.execute(
                    """UPDATE payments SET checkout_method='sbp',updated_at=?,last_checked_at=0
                       WHERE order_id=? AND status='creating' AND payment_id IS NULL
                         AND credited_at IS NULL
                         AND checkout_method IN ('banka_sbp','banka_sbp_webhook')""",
                    (int(time.time()), order_id),
                )
                await db.commit()
                return result.rowcount == 1
            except BaseException:
                await db.rollback()
                raise

    async def defer_payment_check(self, order_id: str, delay: int) -> None:
        """Space out background polls of a pending payment; a webhook resets it.

        The reconcile query takes rows whose last check is older than 30 seconds,
        so a last check placed in the future postpones the next poll.
        """
        async with self._lock:
            await self._db().execute(
                "UPDATE payments SET last_checked_at=? WHERE order_id=? AND status='pending'",
                (int(time.time()) + max(int(delay) - 30, 0), order_id),
            )
            await self._db().commit()

    async def schedule_banka_check(self, event_id: str, order) -> bool:
        """Persist a webhook once and make its order due for an authenticated check."""
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                result = await db.execute(
                    "INSERT INTO banka_webhook_events(event_id,order_id,received_at) "
                    "VALUES (?,?,?) ON CONFLICT(event_id) DO NOTHING",
                    (event_id, order['order_id'], int(time.time())),
                )
                fresh = result.rowcount == 1
                if fresh:
                    await db.execute(
                        "UPDATE payments SET last_checked_at=0 "
                        "WHERE order_id=? AND payment_id=? AND status='pending' "
                        "AND credited_at IS NULL",
                        (order['order_id'], order['payment_id']),
                    )
                await db.commit()
                return fresh
            except BaseException:
                await db.rollback()
                raise

    async def payment_order(self, order_id: str) -> aiosqlite.Row | None:
        return await (await self._db().execute(
            "SELECT * FROM payments WHERE order_id=?", (order_id,)
        )).fetchone()

    async def payment_order_by_provider_id(self, payment_id: str) -> aiosqlite.Row | None:
        return await (await self._db().execute(
            "SELECT * FROM payments WHERE payment_id=?", (payment_id,)
        )).fetchone()

    async def has_successful_payment(self, user_id: int) -> bool:
        row = await (await self._db().execute(
            "SELECT 1 FROM payments WHERE user_id=? AND credited_at IS NOT NULL LIMIT 1",
            (user_id,),
        )).fetchone()
        return row is not None

    async def apply_verified_payment(
        self, order_id: str, payment_id: str, status: str,
        confirmation_url: str | None, receipt_status: str | None,
        *, admin_ids: frozenset[int] = frozenset(), metrica_enabled: bool = False,
        vk_enabled: bool = False,
    ) -> bool:
        """Caller verifies amount, recipient, metadata, paid and test flags via provider API."""
        async with self._lock:
            db = self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                order = await (await db.execute(
                    "SELECT * FROM payments WHERE order_id=?", (order_id,)
                )).fetchone()
                if order is None or (order['payment_id'] and order['payment_id'] != payment_id):
                    raise ValueError("Payment does not match local order")
                now = int(time.time())
                credit = status == 'succeeded' and order['credited_at'] is None
                final_status = 'succeeded' if order['credited_at'] is not None else status
                await db.execute(
                    """UPDATE payments SET payment_id=?,status=?,
                       confirmation_url=COALESCE(?,confirmation_url),email=NULL,
                       receipt_status=COALESCE(?,receipt_status),updated_at=?,last_checked_at=?
                       WHERE order_id=?""",
                    (payment_id,final_status,confirmation_url,receipt_status,now,now,order_id),
                )
                if credit:
                    previous_purchases = await (await db.execute(
                        "SELECT COUNT(*) AS purchase_count FROM payments "
                        "WHERE user_id=? AND credited_at IS NOT NULL",
                        (order['user_id'],),
                    )).fetchone()
                    # Only the first and third successful purchases earn a
                    # partner commission. Count before crediting this order so
                    # retries and concurrent payment confirmations stay safe.
                    purchase_number = int(previous_purchases['purchase_count']) + 1
                    partner_reward_rate = PARTNER_PURCHASE_RATES.get(purchase_number)
                    retention_eligible = await (await db.execute(
                        "SELECT 1 FROM retention_double_offer_recipients WHERE user_id=?",
                        (order['user_id'],),
                    )).fetchone()
                    retention_bonus = (
                        int(order['generations'])
                        if retention_eligible is not None and now < RETENTION_DOUBLE_EXPIRES_AT
                        else 0
                    )
                    credited_generations = int(order['generations']) + retention_bonus
                    commission_rate = partner_reward_rate
                    if not PARTNER_PURCHASE_RATE_CUTOFF or int(order['created_at']) < PARTNER_PURCHASE_RATE_CUTOFF:
                        # Keep the terms of invoices issued before the rollout.
                        commission_rate = (
                            int(order['partner_rate_percent'])
                            if order['partner_rate_percent'] is not None else
                            LEGACY_PARTNER_COMMISSION_RATES.get(int(order['generations']), 70)
                        )
                    await db.execute(
                        "UPDATE users SET balance=balance+?,updated_at=? WHERE user_id=?",
                        (credited_generations,now,order['user_id']),
                    )
                    await db.execute("UPDATE payments SET credited_at=? WHERE order_id=?", (now,order_id))
                    if vk_enabled:
                        await vk_ads.queue_purchase(db, order_id, now)
                    first_purchase = await db.execute(
                        """INSERT OR IGNORE INTO first_purchase_orders(user_id,order_id,created_at)
                           VALUES (?,?,?)""",
                        (order['user_id'], order_id, now),
                    )
                    if retention_bonus:
                        await db.execute(
                            """INSERT INTO retention_double_offer_orders(
                                   order_id,user_id,base_generations,bonus_generations,created_at)
                               VALUES (?,?,?,?,?)""",
                            (order_id, order['user_id'], order['generations'], retention_bonus, now),
                        )
                    if metrica_enabled and first_purchase.rowcount == 1:
                        await db.execute(
                            'INSERT INTO payment_metrica_events(order_id,created_at) VALUES (?,?)',
                            (order_id, now),
                        )
                    await db.executemany(
                        "INSERT INTO payment_admin_notifications(order_id,admin_id) VALUES (?,?)",
                        [(order_id, admin_id) for admin_id in admin_ids],
                    )
                    if not retention_bonus and partner_reward_rate is not None:
                        await db.execute(
                            """INSERT INTO partner_commissions(
                                   order_id,link_code,user_id,amount_kopecks,rate_percent,commission_kopecks,created_at)
                               SELECT ?,link_code,user_id,?,?,?,? FROM partner_users WHERE user_id=?""",
                            (order_id, order['amount_kopecks'], commission_rate,
                             (int(order['amount_kopecks']) * commission_rate + 50) // 100,
                             now, order['user_id']),
                        )
                        await db.execute(
                            """INSERT INTO payment_partner_notifications(order_id,partner_id)
                               SELECT c.order_id,l.owner_id FROM partner_commissions c
                               JOIN partner_links l ON l.code=c.link_code
                               WHERE c.order_id=?""",
                            (order_id,),
                        )
                        await db.execute(
                            """INSERT INTO partner_team_commissions(
                                   order_id,recruiter_id,recruited_partner_id,
                                   base_commission_kopecks,rate_percent,commission_kopecks,created_at)
                               SELECT c.order_id,r.recruiter_id,l.owner_id,
                                      c.commission_kopecks,5,
                                      (c.commission_kopecks*5+50)/100,?
                               FROM partner_commissions c
                               JOIN partner_links l ON l.code=c.link_code
                               JOIN partner_recruits r ON r.recruited_id=l.owner_id
                               WHERE c.order_id=?""",
                            (now, order_id),
                        )
                    await award_tickets(db, order_id=order_id)
                await db.commit()
                return credit
            except BaseException:
                await db.rollback()
                raise

    async def mark_payment_creation_failed(self, order_id: str, *, review: bool = False) -> None:
        async with self._lock:
            await self._db().execute(
                "UPDATE payments SET status=?,email=NULL,updated_at=? WHERE order_id=? AND payment_id IS NULL",
                ('review' if review else 'failed', int(time.time()), order_id),
            )
            await self._db().commit()

    async def touch_payment_check(self, order_id: str) -> None:
        async with self._lock:
            await self._db().execute(
                "UPDATE payments SET last_checked_at=? WHERE order_id=?", (int(time.time()),order_id)
            )
            await self._db().commit()

    async def payments_to_reconcile(self) -> list[aiosqlite.Row]:
        now = int(time.time())
        return await (await self._db().execute(
            """SELECT * FROM payments WHERE
               (status IN ('creating','pending','waiting_for_capture') OR
                (status='succeeded' AND receipt_status='pending' AND receipt_alerted_at IS NULL))
               AND last_checked_at<? ORDER BY last_checked_at,created_at LIMIT 50""",
            (now - 30,),
        )).fetchall()

    async def payment_notifications(self) -> list[aiosqlite.Row]:
        return await (await self._db().execute(
            """SELECT p.*,COALESCE(r.bonus_generations,0) AS promo_bonus_generations
               FROM payments p
               LEFT JOIN retention_double_offer_orders r ON r.order_id=p.order_id
               WHERE p.credited_at IS NOT NULL AND p.notified_at IS NULL LIMIT 50"""
        )).fetchall()

    async def pending_payment_metrica_events(self) -> list[aiosqlite.Row]:
        return await (await self._db().execute(
            """SELECT e.order_id, p.user_id, p.generations, p.amount_kopecks,
                      u.metrica_client_id, u.acquisition_source
               FROM payment_metrica_events e
               JOIN payments p ON p.order_id=e.order_id
               JOIN users u ON u.user_id=p.user_id
               JOIN first_purchase_orders first
                 ON first.user_id=p.user_id AND first.order_id=p.order_id
               WHERE e.sent_at IS NULL AND e.last_attempt_at <= ?
                 AND p.credited_at IS NOT NULL
               ORDER BY e.created_at, e.order_id LIMIT 50""",
            (int(time.time()) - 30,),
        )).fetchall()

    async def mark_payment_metrica_attempt(self, order_id: str, *, sent: bool) -> None:
        now = int(time.time())
        async with self._lock:
            await self._db().execute(
                """UPDATE payment_metrica_events
                   SET last_attempt_at=?, sent_at=CASE WHEN ?=1 THEN ? ELSE sent_at END
                   WHERE order_id=? AND sent_at IS NULL""",
                (now, int(sent), now, order_id),
            )
            await self._db().commit()

    async def mark_payment_notified(self, order_id: str, status: str) -> None:
        async with self._lock:
            await self._db().execute(
                "UPDATE payments SET notified_at=?,notification_status=? WHERE order_id=?",
                (int(time.time()), status, order_id),
            )
            await self._db().commit()

    async def payment_admin_notifications(self) -> list[aiosqlite.Row]:
        return await (await self._db().execute(
            """SELECT p.*, n.admin_id, u.first_name, u.acquisition_source,
                      COALESCE(r.bonus_generations,0) AS promo_bonus_generations
               FROM payment_admin_notifications n
               JOIN payments p ON p.order_id=n.order_id
               JOIN users u ON u.user_id=p.user_id
               LEFT JOIN retention_double_offer_orders r ON r.order_id=p.order_id
               WHERE n.status='pending' AND p.credited_at IS NOT NULL
               ORDER BY p.credited_at,n.admin_id LIMIT 50"""
        )).fetchall()

    async def mark_payment_admin_notified(self, order_id: str, admin_id: int, status: str) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE payment_admin_notifications SET status=?,notified_at=?
                   WHERE order_id=? AND admin_id=?""",
                (status, int(time.time()), order_id, admin_id),
            )
            await self._db().commit()

    async def payment_partner_notifications(self) -> list[aiosqlite.Row]:
        return await (await self._db().execute(
            """SELECT n.order_id,n.partner_id,l.name AS link_name,
                      c.amount_kopecks,c.rate_percent,c.commission_kopecks,p.generations
               FROM payment_partner_notifications n
               JOIN partner_commissions c ON c.order_id=n.order_id
               JOIN partner_links l ON l.code=c.link_code
               JOIN payments p ON p.order_id=n.order_id
               WHERE n.status='pending' AND p.credited_at IS NOT NULL
               ORDER BY p.credited_at,n.order_id LIMIT 50"""
        )).fetchall()

    async def mark_payment_partner_notified(self, order_id: str, status: str) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE payment_partner_notifications SET status=?,notified_at=?
                   WHERE order_id=? AND status='pending'""",
                (status, int(time.time()), order_id),
            )
            await self._db().commit()

    async def mark_receipt_alerted(self, order_id: str) -> None:
        async with self._lock:
            await self._db().execute(
                "UPDATE payments SET receipt_alerted_at=? WHERE order_id=?", (int(time.time()),order_id)
            )
            await self._db().commit()


class PostgresDatabase(Database):
    """Use PostgreSQL while preserving the database methods used by the bot."""

    is_postgres = True

    def __init__(self, path: Path, dsn: str):
        super().__init__(path)
        self.dsn = dsn

    async def connect(self, *, initialize: bool = True, recover: bool = True) -> None:
        from .postgres_db import PgCompatConnection, compatible_row, postgres_schema
        import psycopg

        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = await psycopg.AsyncConnection.connect(
            self.dsn, autocommit=True, row_factory=compatible_row,
        )
        self.conn = PgCompatConnection(connection)
        self.report_conn = None
        try:
            report_connection = await psycopg.AsyncConnection.connect(
                self.dsn, autocommit=True, row_factory=compatible_row, connect_timeout=10,
                application_name='bot-reports',
                options='-c statement_timeout=30000 -c default_transaction_read_only=on',
            )
            self.report_conn = PgCompatConnection(report_connection)
        except Exception as exc:
            # Reports then share the main connection exactly as before.
            import logging
            logging.getLogger(__name__).warning(
                'Report connection unavailable, using the main one: %s', type(exc).__name__)
        manual_backfill_needed = False
        if initialize:
            column = await self.conn.execute(
                """SELECT 1 FROM information_schema.columns
                     WHERE table_schema=current_schema() AND table_name='users'
                       AND column_name='manual_bonus_balance'"""
            )
            manual_backfill_needed = await column.fetchone() is None
            for statement in postgres_schema(SCHEMA):
                await self.conn.execute(statement)
            await self.conn.execute(
                'ALTER TABLE partner_links ADD COLUMN IF NOT EXISTS is_creative BIGINT NOT NULL DEFAULT 0'
            )
            await self.conn.execute(
                'ALTER TABLE payments ADD COLUMN IF NOT EXISTS partner_rate_percent BIGINT '
                'CHECK(partner_rate_percent BETWEEN 0 AND 100)'
            )
            await self.conn.execute(
                'ALTER TABLE payments ADD COLUMN IF NOT EXISTS checkout_method TEXT'
            )
            await self.conn.execute(
                'ALTER TABLE channel_posts ADD COLUMN IF NOT EXISTS channel_url TEXT'
            )
            await self.conn.execute(
                "ALTER TABLE generations ADD COLUMN IF NOT EXISTS cost BIGINT NOT NULL DEFAULT 1"
            )
            await self.conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS receipt_email TEXT"
            )
            await self.conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS manual_bonus_balance BIGINT NOT NULL DEFAULT 0"
            )
            await self.conn.execute(
                "ALTER TABLE generations ADD COLUMN IF NOT EXISTS used_manual_bonus BIGINT NOT NULL DEFAULT 0"
            )
            await self.conn.execute(
                "ALTER TABLE video_generations ADD COLUMN IF NOT EXISTS used_manual_bonus BIGINT NOT NULL DEFAULT 0"
            )
            await self.conn.execute(
                "ALTER TABLE video_generations ADD COLUMN IF NOT EXISTS "
                "prompt TEXT NOT NULL DEFAULT ''"
            )
            await self.conn.execute(
                "ALTER TABLE video_generations ADD COLUMN IF NOT EXISTS "
                "resolution TEXT NOT NULL DEFAULT '480p'"
            )
            await self.conn.execute(
                """UPDATE users SET receipt_email=(
                       SELECT email FROM payments
                       WHERE payments.user_id=users.user_id AND email IS NOT NULL
                       ORDER BY created_at DESC LIMIT 1)
                   WHERE receipt_email IS NULL"""
            )
            await self._backfill_first_purchase_orders()
            await initialize_contest(self.conn)
        if recover:
            await self.recover_photo_dislike_notifications()
            await self.recover_interrupted_generations()
        if manual_backfill_needed:
            await self._backfill_manual_bonus_balances()

    async def backup_to(self, destination: Path) -> None:
        from .postgres_db import postgres_dump
        destination.parent.mkdir(parents=True, exist_ok=True)
        await postgres_dump(self.dsn, destination)
