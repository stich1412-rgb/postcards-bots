"""VK Ads offline purchases. No customer identity or media leaves the server."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import time
from collections import deque
from decimal import Decimal
from urllib.parse import quote

import aiohttp
from aiohttp import web

PIXEL_ID = os.getenv('VK_ADS_PIXEL_ID', '3830472')
GOAL = 'purchase'
TRACKER = 'https://top-fwz1.mail.ru/tracker'
BOT_URL = 'https://max.ru/se14274224_1_bot?start=vk_'
ORIGINS = frozenset({
    'https://otkrytkiai.click', 'https://www.otkrytkiai.click',
    'https://artizone.site', 'https://www.artizone.site',
})
# Application retention, not a promise about the VK campaign attribution window.
RETENTION = 90 * 86400
CLICK_RE = re.compile(r'[A-Za-z0-9_-]{10,1024}\Z')
TOKEN_RE = re.compile(r'vk_([a-f0-9]{32})\Z')
USERID_RE = re.compile(r'[a-f0-9]{32}\Z')
FALLBACK_RE = re.compile(r'vku_([a-f0-9]{32})(?:_([0-9]{1,32}))?\Z')
CLIENT_RE = re.compile(r'[0-9]{1,32}\Z')
log = logging.getLogger(__name__)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS vk_ad_visits (
    token TEXT PRIMARY KEY, click_hash TEXT NOT NULL UNIQUE, rb_clickid TEXT NOT NULL,
    metrica_client_id TEXT, created_at INTEGER NOT NULL, bound_user_id INTEGER
);
CREATE TABLE IF NOT EXISTS vk_visit_identities (
    token TEXT PRIMARY KEY REFERENCES vk_ad_visits(token), vk_userid TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS vk_ad_visits_created ON vk_ad_visits(created_at);
CREATE TABLE IF NOT EXISTS vk_ad_users (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    token TEXT NOT NULL REFERENCES vk_ad_visits(token), clicked_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS vk_order_attribution (
    order_id TEXT PRIMARY KEY REFERENCES payments(order_id),
    token TEXT NOT NULL REFERENCES vk_ad_visits(token)
);
CREATE TABLE IF NOT EXISTS vk_purchase_events (
    order_id TEXT PRIMARY KEY REFERENCES payments(order_id), rb_clickid TEXT NOT NULL,
    amount_kopecks INTEGER NOT NULL, created_at INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    next_at INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL, error_type TEXT
);
CREATE INDEX IF NOT EXISTS vk_purchase_ready ON vk_purchase_events(state,next_at);
CREATE TABLE IF NOT EXISTS vk_start_events (
    token TEXT PRIMARY KEY REFERENCES vk_ad_visits(token),
    user_id INTEGER NOT NULL REFERENCES users(user_id), rb_clickid TEXT NOT NULL,
    created_at INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, next_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL, error_type TEXT
);
CREATE INDEX IF NOT EXISTS vk_start_ready ON vk_start_events(state,next_at);
CREATE TABLE IF NOT EXISTS vk_utm_catalog (
    plan_id BIGINT NOT NULL, group_id BIGINT NOT NULL UNIQUE, banner_id BIGINT PRIMARY KEY,
    utm_campaign TEXT NOT NULL, utm_content TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS vk_visit_utm (
    token TEXT PRIMARY KEY REFERENCES vk_ad_visits(token),
    utm_source TEXT NOT NULL, utm_medium TEXT NOT NULL, utm_campaign TEXT NOT NULL,
    utm_content TEXT NOT NULL, utm_term TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS vk_visit_utm_content ON vk_visit_utm(utm_content);
'''


async def create_visit(db, click: str, client_id: str = '', vk_userid: str = '', *,
                       utm=None, landing_id='') -> str:
    fields = ('utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term')
    tags = None
    if isinstance(utm, dict):
        values = tuple(utm.get(k, '') for k in fields)
        if (all(isinstance(v, str) and re.fullmatch(r'[a-zA-Z0-9._~-]{0,160}', v) for v in values)
                and values[0] == 'vk' and values[1] and values[2] and values[3]):
            tags = values
    local_only = (click == '' and not vk_userid and tags is not None
                  and isinstance(landing_id, str) and USERID_RE.fullmatch(landing_id))
    if not isinstance(vk_userid, str) or (vk_userid and not USERID_RE.fullmatch(vk_userid)):
        raise ValueError('invalid_userid')
    if not isinstance(click, str) or (not CLICK_RE.fullmatch(click) and not (click == '' and vk_userid) and not local_only):
        raise ValueError('invalid_click')
    if not isinstance(client_id, str) or (client_id and not CLIENT_RE.fullmatch(client_id)):
        raise ValueError('invalid_client')
    digest = hashlib.sha256(('landing:' + landing_id if local_only else click or 'userid:' + vk_userid).encode()).hexdigest()
    now = int(time.time())
    async with db._lock:
        conn = db._db()
        await conn.execute('BEGIN IMMEDIATE')
        try:
            await conn.execute('INSERT OR IGNORE INTO vk_ad_visits '
                               '(token,click_hash,rb_clickid,metrica_client_id,created_at) VALUES(?,?,?,?,?)',
                               (secrets.token_hex(16), digest, click, client_id or None, now))
            row = await (await conn.execute('SELECT token,created_at FROM vk_ad_visits WHERE click_hash=?', (digest,))).fetchone()
            if row['created_at'] < now - RETENTION:
                raise ValueError('expired_click')
            if tags:
                # The first valid tag set wins. Never attach a new label to an old bound visit.
                await conn.execute('''INSERT OR IGNORE INTO vk_visit_utm
                    (token,utm_source,utm_medium,utm_campaign,utm_content,utm_term)
                    SELECT token,?,?,?,?,? FROM vk_ad_visits
                    WHERE token=? AND bound_user_id IS NULL''', (*tags, row['token']))
            # A late Yandex client ID can fill the visit before the user starts MAX.
            if client_id:
                await conn.execute('UPDATE vk_ad_visits SET metrica_client_id=? '
                                   'WHERE token=? AND metrica_client_id IS NULL AND bound_user_id IS NULL',
                                   (client_id, row['token']))
            if vk_userid:
                await conn.execute('INSERT OR IGNORE INTO vk_visit_identities(token,vk_userid) VALUES(?,?)',
                                   (row['token'], vk_userid))
            await conn.commit()
            return row['token']
        except BaseException:
            await conn.rollback()
            raise


async def resolve_start(db, payload, user_id: int):
    # A saved browser pixel identity survives an unavailable registration API.
    fallback = FALLBACK_RE.fullmatch(payload) if isinstance(payload, str) else None
    if fallback:
        try:
            token = await create_visit(db, '', fallback[2] or '', fallback[1])
        except ValueError:
            return None
        payload = 'vk_' + token
    match = TOKEN_RE.fullmatch(payload) if isinstance(payload, str) else None
    if not match:
        return None
    async with db._lock:
        row = await (await db._db().execute('SELECT * FROM vk_ad_visits WHERE token=? AND created_at>=?',
                                          (match[1], int(time.time()) - RETENTION))).fetchone()
    if row and row['bound_user_id'] in (None, user_id):
        return dict(row)
    return None


async def bind_start(db, visit, user_id: int):
    if not visit:
        return
    async with db._lock:
        conn = db._db()
        await conn.execute('BEGIN IMMEDIATE')
        try:
            claimed = await conn.execute('UPDATE vk_ad_visits SET bound_user_id=? WHERE token=? '
                                         'AND (bound_user_id IS NULL OR bound_user_id=?) AND created_at>=?',
                                         (user_id, visit['token'], user_id, int(time.time()) - RETENTION))
            if claimed.rowcount:
                await conn.execute('''INSERT INTO vk_ad_users(user_id,token,clicked_at) VALUES(?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET token=excluded.token,clicked_at=excluded.clicked_at
                    WHERE excluded.clicked_at>=vk_ad_users.clicked_at''',
                    (user_id, visit['token'], visit['created_at']))
                # The MAX start handler, not a page view, reaches this point.
                # A click token can produce at most one confirmed start event.
                now = int(time.time())
                await conn.execute('''INSERT OR IGNORE INTO vk_start_events
                    (token,user_id,rb_clickid,created_at,updated_at)
                    SELECT token,?,rb_clickid,?,? FROM vk_ad_visits
                    WHERE token=? AND bound_user_id=? AND created_at>=?''',
                    (user_id, now, now, visit['token'], user_id, now - RETENTION))
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise


async def snapshot_order(conn, order_id: str, user_id: int, now: int):
    """Called inside the payment-order transaction, so later clicks cannot reassign it."""
    await conn.execute('''INSERT OR IGNORE INTO vk_order_attribution(order_id,token)
        SELECT ?,token FROM vk_ad_users WHERE user_id=? AND clicked_at>=?''',
        (order_id, user_id, now - RETENTION))


async def queue_purchase(conn, order_id: str, now: int):
    """Called only inside the verified, non-test successful credit transaction."""
    await conn.execute('''INSERT OR IGNORE INTO vk_purchase_events
        (order_id,rb_clickid,amount_kopecks,created_at,updated_at)
        SELECT p.order_id,v.rb_clickid,p.amount_kopecks,?,?
        FROM payments p JOIN vk_order_attribution a ON a.order_id=p.order_id
        JOIN vk_ad_visits v ON v.token=a.token
        WHERE p.order_id=? AND p.status='succeeded' AND p.credited_at IS NOT NULL
        AND v.created_at>=?''', (now, now, order_id, now - RETENTION))


def tracker_url(event, goal: str = GOAL) -> str:
    click = event['rb_clickid']
    if goal not in {'purchase', 'bot_start'}:
        raise ValueError('invalid_vk_event')
    if CLICK_RE.fullmatch(click):
        identity = 'rb_clickid=' + quote(click, safe='')
    elif click == '' and USERID_RE.fullmatch(event.get('vk_userid', '')):
        identity = 'userid=' + event['vk_userid']
    else:
        raise ValueError('invalid_vk_event')
    if goal == 'bot_start':
        return f'{TRACKER}?id={PIXEL_ID};e=RG%3A/bot_start;{identity}'
    amount = int(event['amount_kopecks'])
    if amount <= 0:
        raise ValueError('invalid_vk_event')
    value = f'{Decimal(amount) / 100:.2f}'
    return f'{TRACKER}?id={PIXEL_ID};e=RG%3A{value}/{GOAL};{identity}'


class VKAds:
    def __init__(self, db, session):
        self.db, self.session = db, session
        self._task = None
        self._admissions = deque()
        self._dispatch_lock = asyncio.Lock()

    async def start(self):
        async with self.db._lock:
            # No VK event_id deduplication is documented. A lost acknowledgement
            # is not automatically retried and cannot create a second conversion.
            await self.db._db().execute("UPDATE vk_purchase_events SET state='uncertain',error_type='restart_during_send' WHERE state='sending'")
            await self.db._db().execute("UPDATE vk_start_events SET state='uncertain',error_type='restart_during_send' WHERE state='sending'")
            await self.db._db().commit()
        self._task = asyncio.create_task(self._loop(), name='vk-purchases')

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def add_routes(self, app):
        app.router.add_post('/ads/vk/visit', self.visit_handler)
        app.router.add_options('/ads/vk/visit', self.visit_options)

    @staticmethod
    def cors(request):
        origin = request.headers.get('Origin', '')
        if origin not in ORIGINS:
            raise web.HTTPForbidden()
        return {'Access-Control-Allow-Origin': origin, 'Vary': 'Origin',
                'Cache-Control': 'no-store', 'Access-Control-Allow-Methods': 'POST, OPTIONS',
                'Access-Control-Allow-Headers': 'Content-Type'}

    async def visit_options(self, request):
        return web.Response(status=204, headers=self.cors(request))

    async def visit_handler(self, request):
        headers = self.cors(request)
        now = time.monotonic()
        while self._admissions and self._admissions[0] < now - 60:
            self._admissions.popleft()
        if len(self._admissions) >= 1200:
            return web.json_response({'error': 'rate_limit'}, status=429, headers=headers)
        self._admissions.append(now)
        if request.content_length and request.content_length > 4096:
            return web.json_response({'error': 'too_large'}, status=413, headers=headers)
        try:
            raw = bytearray()
            async for chunk in request.content.iter_chunked(1024):
                raw.extend(chunk)
                if len(raw) > 4096:
                    return web.json_response({'error': 'too_large'}, status=413, headers=headers)
            import json
            data = json.loads(raw)
            if not isinstance(data, dict) or set(data) - {'rb_clickid', 'metrica_client_id', 'vk_userid', 'source', 'utm', 'landing_id'}:
                raise ValueError('invalid_request')
            if not data.get('rb_clickid') and data.get('source') != 'vk':
                raise ValueError('missing_vk_source')
            token = await create_visit(self.db, data.get('rb_clickid', ''),
                                       data.get('metrica_client_id', ''), data.get('vk_userid', ''),
                                       utm=data.get('utm'), landing_id=data.get('landing_id', ''))
        except (ValueError, TypeError, UnicodeError):
            return web.json_response({'error': 'invalid_request'}, status=400, headers=headers)
        return web.json_response({'start': 'vk_' + token, 'bot_url': BOT_URL + token}, headers=headers)

    async def dispatch_one(self, goal='purchase'):
        # SQL identifiers are chosen only from this fixed server-side map.
        table, key = {'purchase': ('vk_purchase_events', 'order_id'),
                      'bot_start': ('vk_start_events', 'token')}[goal]
        async with self._dispatch_lock:
            now = int(time.time())
            async with self.db._lock:
                conn = self.db._db()
                row = await (await conn.execute(f"SELECT * FROM {table} WHERE state='pending' AND next_at<=? ORDER BY created_at,{key} LIMIT 1", (now,))).fetchone()
                if not row:
                    return False
                claimed = await conn.execute(f"UPDATE {table} SET state='sending',attempts=attempts+1,updated_at=? WHERE {key}=? AND state='pending'",
                                             (now, row[key]))
                await conn.commit()
                if not claimed.rowcount:
                    return False
                event = dict(row)
                if not event['rb_clickid']:
                    if goal == 'purchase':
                        identity = await (await conn.execute('SELECT i.vk_userid FROM vk_visit_identities i '
                            'JOIN vk_order_attribution a ON a.token=i.token WHERE a.order_id=?', (event[key],))).fetchone()
                    else:
                        identity = await (await conn.execute('SELECT vk_userid FROM vk_visit_identities WHERE token=?',
                                                              (event[key],))).fetchone()
                    event['vk_userid'] = identity['vk_userid'] if identity else ''
                if not event['rb_clickid'] and not event.get('vk_userid'):
                    # Local UTM attribution only. Never invent a VK identity or submit a fake event.
                    await conn.execute(f"UPDATE {table} SET state='local_only',updated_at=? WHERE {key}=?",
                                       (now, event[key]))
                    await conn.commit()
                    return True
            state, error, retry = 'uncertain', None, 0
            try:
                url = tracker_url(event, goal)
                async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=12), allow_redirects=False) as response:
                    if response.status in (200, 204):
                        state = 'sent'
                    elif response.status == 429:
                        state, error, retry = 'pending', 'HTTP429', 60
                    elif 400 <= response.status < 500:
                        state, error = 'failed', 'HTTP' + str(response.status)
                    else:
                        error = 'HTTP' + str(response.status)
            except aiohttp.ClientConnectorError:
                state, error, retry = 'pending', 'connection_not_established', 30
            except ValueError:
                state, error = 'failed', 'invalid_event'
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                error = type(exc).__name__
            if state == 'pending' and event['attempts'] >= 4:
                state = 'failed'
            async with self.db._lock:
                await self.db._db().execute(f'UPDATE {table} SET state=?,error_type=?,next_at=?,updated_at=? WHERE {key}=?',
                                           (state, error, int(time.time()) + retry, int(time.time()), event[key]))
                await self.db._db().commit()
            if state in {'failed', 'uncertain'}:
                log.warning('VK conversion goal=%s state=%s error_type=%s', goal, state, error)
            return True

    async def _loop(self):
        while True:
            try:
                sent = await self.dispatch_one()
                started = await self.dispatch_one('bot_start')
                sent = sent or started
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('VK purchase worker error_type=%s', type(exc).__name__)
                sent = False
            await asyncio.sleep(0.1 if sent else 5)
