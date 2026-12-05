"""Authenticated Directika credits for Piksi; no general admin or bot-control API."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time
from pathlib import Path
from aiohttp import web
from .keyboards import return_to_main_menu_keyboard

log=logging.getLogger(__name__)
SECRET_FILE=Path('/run/secrets/piksi-support')
GRANT_ID=re.compile(r'crm:[a-f0-9]{32}')


class SupportGateway:
    def __init__(self,service,secret_file=SECRET_FILE):
        self.service=service;self.db=service.db;self.secret_file=Path(secret_file)

    async def initialize(self):
        async with self.db._lock:
            db=self.db._db()
            await db.execute('''CREATE TABLE IF NOT EXISTS support_credit_notifications(
                grant_id TEXT PRIMARY KEY,user_id BIGINT NOT NULL,amount BIGINT NOT NULL,
                state TEXT NOT NULL,updated_at BIGINT NOT NULL,message_id TEXT)''')
            # A lost MAX acknowledgement must never duplicate a notification.
            await db.execute("UPDATE support_credit_notifications SET state='uncertain' WHERE state='sending'")
            await db.commit()

    def authenticate(self,request):
        secret=self.secret_file.read_text().strip() if self.secret_file.is_file() else ''
        if len(secret)<32:raise web.HTTPServiceUnavailable()
        received=request.headers.get('Authorization','')
        if not hmac.compare_digest(received.encode(),'Bearer '.encode()+secret.encode()):raise web.HTTPUnauthorized()

    async def health(self,request):
        self.authenticate(request)
        return web.json_response({'product':'piksi','support_credit_version':1,'ready':True})

    async def credits(self,request):
        self.authenticate(request)
        if request.content_length is not None and request.content_length>4096:raise web.HTTPRequestEntityTooLarge(max_size=4096,actual_size=request.content_length)
        try:
            raw=await request.read()
            if len(raw)>4096:raise ValueError()
            p=json.loads(raw)
            if (not isinstance(p,dict) or set(p)!={'grant_id','user_id','amount','product'}
                or p['product']!='piksi' or not isinstance(p['grant_id'],str) or not GRANT_ID.fullmatch(p['grant_id'])
                or type(p['user_id']) is not int or not 0<p['user_id']<2**63
                or type(p['amount']) is not int or not 1<=p['amount']<=100000):raise ValueError()
        except (ValueError,TypeError):raise web.HTTPBadRequest() from None
        try:
            result=await self.db.grant_generations(p['grant_id'],p['user_id'],p['amount'])
        except RuntimeError:
            return web.json_response({'product':'piksi','status':'grant_conflict'},status=409)
        if result is None:return web.json_response({'product':'piksi','status':'user_not_found'},status=404)
        async with self.db._lock:
            db=self.db._db()
            await db.execute("INSERT INTO support_credit_notifications(grant_id,user_id,amount,state,updated_at) VALUES(?,?,?,'pending',?) ON CONFLICT(grant_id) DO NOTHING",
                             (p['grant_id'],p['user_id'],p['amount'],int(time.time())))
            await db.commit()
        await self.notify(p['grant_id'])
        async with self.db._lock:
            row=await (await self.db._db().execute('SELECT state,message_id FROM support_credit_notifications WHERE grant_id=?',(p['grant_id'],))).fetchone()
        return web.json_response({'product':'piksi',**result,'notification_sent':row['state']=='sent','notification_max_message_id':row['message_id']})

    async def notify(self,grant_id):
        async with self.db._lock:
            db=self.db._db()
            row=await (await db.execute('SELECT * FROM support_credit_notifications WHERE grant_id=?',(grant_id,))).fetchone()
            if not row or row['state']!='pending':return
            changed=await db.execute("UPDATE support_credit_notifications SET state='sending',updated_at=? WHERE grant_id=? AND state='pending'",(int(time.time()),grant_id))
            await db.commit()
            if changed.rowcount!=1:return
        state='uncertain';mid=None
        try:
            result=await self.service.max.send_message(int(row['user_id']),
                'Поддержка начислила вам '+str(row['amount'])+' генераций в Пикси. Можно попробовать ещё раз.',
                return_to_main_menu_keyboard())
            mid=str(((result or {}).get('message') or {}).get('body',{}).get('mid') or '') or None
            state='sent'
        except Exception as exc:
            log.warning('Support credit notification not confirmed: %s',type(exc).__name__)
        async with self.db._lock:
            await self.db._db().execute('UPDATE support_credit_notifications SET state=?,message_id=?,updated_at=? WHERE grant_id=?',(state,mid,int(time.time()),grant_id))
            await self.db._db().commit()

    async def worker(self):
        while True:
            try:
                async with self.db._lock:
                    row=await (await self.db._db().execute("SELECT grant_id FROM support_credit_notifications WHERE state='pending' ORDER BY updated_at LIMIT 1")).fetchone()
                if row:await self.notify(row['grant_id'])
            except asyncio.CancelledError:raise
            except Exception as exc:log.warning('Support notification worker: %s',type(exc).__name__)
            await asyncio.sleep(5)
