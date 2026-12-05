"""Compact visit history and a unified read path for exact source statistics."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_post_visit_history (
    post_code TEXT NOT NULL, user_id INTEGER NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_channel_post_visit_history_code
ON channel_post_visit_history(post_code,created_at,user_id);
CREATE VIEW IF NOT EXISTS channel_post_visit_report AS
SELECT post_code,user_id,created_at FROM channel_post_visits
UNION ALL SELECT post_code,user_id,created_at FROM channel_post_visit_history;

CREATE TABLE IF NOT EXISTS campaign_visit_history (
    campaign_code TEXT NOT NULL, user_id INTEGER NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_campaign_visit_history_code
ON campaign_visit_history(campaign_code,created_at,user_id);
CREATE VIEW IF NOT EXISTS campaign_visit_report AS
SELECT campaign_code,user_id,created_at FROM campaign_visits
UNION ALL SELECT campaign_code,user_id,created_at FROM campaign_visit_history;

CREATE TABLE IF NOT EXISTS partner_visit_history (
    link_code TEXT NOT NULL, user_id INTEGER NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_partner_visit_history_code
ON partner_visit_history(link_code,created_at,user_id);
CREATE VIEW IF NOT EXISTS partner_visit_report AS
SELECT link_code,user_id,created_at FROM partner_visits
UNION ALL SELECT link_code,user_id,created_at FROM partner_visit_history;

CREATE TABLE IF NOT EXISTS source_visit_daily (
    source_type TEXT NOT NULL,
    source_code TEXT NOT NULL,
    visit_day TEXT NOT NULL,
    visits INTEGER NOT NULL,
    unique_users INTEGER NOT NULL,
    PRIMARY KEY(source_type,source_code,visit_day)
);
"""
