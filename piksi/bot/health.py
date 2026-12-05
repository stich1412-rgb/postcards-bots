"""Operational readiness without user data or external API traffic."""
from __future__ import annotations

import asyncio
import time

import aiohttp


class HealthMonitor:
    def __init__(self, service, client, webhook_workers, *, probe_timeout: float = 2.0):
        self.service = service
        self.client = client
        self.webhook_workers = webhook_workers
        self.probe_timeout = probe_timeout
        self._scheduler_cache = None
        self._scheduler_checked_at = 0.0
        self._scheduler_lock = asyncio.Lock()

    async def _scheduler(self) -> dict:
        url = getattr(self.client, '_limiter_url', '')
        if not url:
            return {'configured': False, 'available': True}
        async with self._scheduler_lock:
            now = time.monotonic()
            if self._scheduler_cache is not None and now - self._scheduler_checked_at < 5:
                return self._scheduler_cache
            try:
                async with self.client.session.get(
                    url + '/health', timeout=aiohttp.ClientTimeout(total=self.probe_timeout),
                ) as response:
                    body = await response.json()
                    available = response.status == 200 and body.get('status') == 'ok'
                buckets = body.get('buckets', []) if available else []
                result = {'configured': True, 'available': available,
                          'waiting': sum(sum(b.get('waiting', {}).values()) for b in buckets),
                          'interactive_wait_p95_ms': max((b.get('interactive_wait_p95_ms', 0) for b in buckets), default=0)}
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, AttributeError):
                result = {'configured': True, 'available': False}
            self._scheduler_cache = result
            self._scheduler_checked_at = time.monotonic()
            return result

    async def _generation_stats(self) -> dict:
        # Do not interrupt a transaction on the shared connection: wait for its
        # write lock before issuing this read-only query.
        async with self.service.db._lock:
            row = await (await self.service.db._db().execute(
                """SELECT COUNT(*) AS total, MIN(created_at) AS oldest,
                          SUM(CASE WHEN created_at<? THEN 1 ELSE 0 END) AS stale
                   FROM generations WHERE status='processing'""",
                (int(time.time()) - 1200,),
            )).fetchone()
        return {'processing': int(row['total']),
                'oldest_age_s': max(0, int(time.time()) - int(row['oldest'])) if row['oldest'] else 0,
                'stale_over_20m': int(row['stale'] or 0)}

    async def _receipt_stats(self) -> dict:
        inflight = set(getattr(self.service, '_inflight_generations', ()))
        receipts = await asyncio.to_thread(self.service.db.generation_receipts.pending)
        # Snapshot shared task dictionaries only on the event loop; include jobs
        # that were active on either side of the asynchronous file read.
        inflight.update(getattr(self.service, '_inflight_generations', ()))
        waiting = [r for r in receipts if r['generation_id'] not in inflight]
        now = int(time.time())
        intent = [r for r in waiting if r.get('state', 'accepted') == 'intent']
        refunds = [r for r in waiting if r.get('state') == 'refund']
        oldest = max((now - int(r.get('failed_at', r.get('delivered_at', now))) for r in waiting), default=0)
        return {'pending': len(waiting), 'unconfirmed': len(intent),
                'refunds': len(refunds),
                'memory_refunds': len(set(getattr(self.service, '_unsettled_failures', {})) - inflight),
                'memory_deliveries': len(set(getattr(self.service, '_unsettled_deliveries', {})) - inflight),
                'oldest_age_s': max(0, oldest)}

    async def snapshot(self) -> dict:
        service = self.service
        generation_workers = getattr(service, '_generation_workers', [])
        expected = getattr(service, '_generation_concurrency', len(generation_workers))
        alive = sum(not task.done() for task in generation_workers)
        webhook_alive = sum(not task.done() for task in self.webhook_workers)
        issues = []
        if alive < expected:
            issues.append('generation_workers_missing')
        if webhook_alive < len(self.webhook_workers):
            issues.append('webhook_workers_missing')
        scheduler = await self._scheduler()
        if not scheduler['available']:
            issues.append('max_scheduler_unavailable')
        try:
            generation_stats = await asyncio.wait_for(self._generation_stats(), self.probe_timeout)
            if generation_stats['stale_over_20m']:
                issues.append('stale_generations')
        except Exception:
            generation_stats = {'available': False}
            issues.append('generation_database_unavailable')
        try:
            receipt_stats = await asyncio.wait_for(self._receipt_stats(), self.probe_timeout)
            if receipt_stats['unconfirmed']:
                issues.append('unconfirmed_deliveries')
            if receipt_stats['pending'] and receipt_stats['oldest_age_s'] > 90:
                issues.append('settlement_delayed')
            if receipt_stats['memory_refunds'] or receipt_stats['memory_deliveries']:
                issues.append('settlement_pending')
        except Exception:
            receipt_stats = {'available': False}
            issues.append('receipt_storage_unavailable')
        wait_state = getattr(self.client, 'scheduler_wait_state', lambda: {})()
        if wait_state.get('active_waits', 0) and wait_state.get('longest_wait_s', 0) > 30:
            issues.append('max_scheduler_wait_delayed')
        return {'status': 'degraded' if issues else 'ok', 'issues': issues,
                'workers': {'generation_alive': alive, 'generation_expected': expected,
                            'webhook_alive': webhook_alive, 'webhook_expected': len(self.webhook_workers)},
                'max_scheduler': {**scheduler, **wait_state},
                'generation_work': generation_stats, 'settlements': receipt_stats}
