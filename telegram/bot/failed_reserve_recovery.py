"""Reconcile only definitely rejected reserves with stale provisional markers."""
import json
import re
from .delivery_receipts import delivery_receipt_exists, receipt_io
from .image_jobs import ImageJobs
from .generation_recovery import persist_failure_intent, refund_failed_generation

PROVISIONAL = 'OpenAI reserve submission in flight; no confirmed result'
REJECTED = {400, 401, 403, 404, 413, 422, 429}

def _definitely_rejected(path, gid):
    if not re.fullmatch(r'[a-f0-9]{32}', gid):
        return False
    root=path.parent
    folder=root/'openai_image_fallback'/('image-'+gid)
    try:
        journal=json.loads((folder/'attempt.json').read_text())
        job=ImageJobs(root/'image-jobs').get(gid) or {}
    except (OSError, ValueError):
        return False
    return (journal.get('state')=='failed' and type(journal.get('http_status')) is int
            and journal['http_status'] in REJECTED and journal.get('provider')=='openai'
            and job.get('phase')=='failed' and bool(job.get('provider_task_id'))
            and journal.get('primary_task_id')==job['provider_task_id']
            and not (folder/'result.png').exists()
            and not delivery_receipt_exists(path,'image',gid))

async def reconcile_failed_reserves(db):
    async with db._lock:
        rows=await (await db._db().execute(
            "SELECT generation_id FROM generation_delivery_uncertain WHERE kind='image' AND reason=?",
            (PROVISIONAL,))).fetchall()
    completed=0
    for row in rows:
        gid=row['generation_id']
        if not await receipt_io(_definitely_rejected,db.path,gid):
            continue
        error='Primary task failed and OpenAI reserve explicitly rejected; no result delivered'
        # A crash after deleting the obsolete marker must retain native refund intent.
        await persist_failure_intent(db.path,'image',gid,error)
        async with db._lock:
            conn=db._db()
            try:
                await conn.execute('BEGIN IMMEDIATE')
                state=await (await conn.execute(
                    "SELECT status FROM generations WHERE generation_id=?",(gid,))).fetchone()
                if state is None or state['status']!='processing':
                    await conn.rollback();continue
                await conn.execute(
                    "DELETE FROM generation_delivery_uncertain WHERE kind='image' AND generation_id=? AND reason=?",
                    (gid,PROVISIONAL))
                await conn.commit()
            except BaseException:
                await conn.rollback();raise
        if await refund_failed_generation(db,'image',gid,error):
            completed+=1
    return completed
