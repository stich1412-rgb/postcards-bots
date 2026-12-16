"""Partner links and reports; writes use the main database lock."""
import time
import uuid

from .partner_raffle import RAFFLE_START, RAFFLE_END


class PartnerDatabaseMixin:
    async def has_partner_access(self, user_id: int) -> bool:
        row = await (await self._read_db().execute(
            'SELECT 1 FROM partner_access WHERE user_id=?', (user_id,)
        )).fetchone()
        return row is not None

    async def open_partner_access(self, user_id: int, admin_id: int) -> str:
        """Grant access once; return created, existing, or missing."""
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                user = await (await db.execute(
                    'SELECT 1 FROM users WHERE user_id=?', (user_id,)
                )).fetchone()
                if user is None:
                    await db.commit()
                    return 'missing'
                existing = await (await db.execute(
                    'SELECT 1 FROM partner_access WHERE user_id=?', (user_id,)
                )).fetchone()
                if existing is not None:
                    await db.commit()
                    return 'existing'
                await db.execute(
                    """INSERT INTO partner_access(user_id,opened_by,opened_at,source)
                       VALUES (?,?,?,'admin')""",
                    (user_id, admin_id, int(time.time())),
                )
                await db.commit()
                return 'created'
            except BaseException:
                await db.rollback()
                raise

    async def open_partner_link_access(
        self, user_id: int, recruit_code: str | None = None
    ) -> bool:
        """Open self-service access without changing existing grants or recruiters."""
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                opened_by, source = user_id, 'public_link'
                if recruit_code is not None:
                    link = await (await db.execute(
                        """SELECT l.owner_id FROM partner_recruit_links l
                           JOIN partner_access a ON a.user_id=l.owner_id
                           WHERE l.code=?""", (recruit_code,),
                    )).fetchone()
                    if link is None:
                        await db.commit()
                        return False
                    opened_by, source = link['owner_id'], 'recruit_link'
                await db.execute(
                    """INSERT OR IGNORE INTO partner_access(user_id,opened_by,opened_at,source)
                       SELECT user_id,?,?,? FROM users WHERE user_id=?""",
                    (opened_by, int(time.time()), source, user_id),
                )
                allowed = await (await db.execute(
                    'SELECT 1 FROM partner_access WHERE user_id=?', (user_id,),
                )).fetchone() is not None
                await db.commit()
                return allowed
            except BaseException:
                await db.rollback()
                raise

    async def grant_daily_partner_generation_bonuses(
        self,
        bonus_date: str,
        cutoff_at: int,
        *,
        amount: int = 5,
        threshold: int = 100,
    ) -> list[dict]:
        """Grant a once-per-day bonus to partners above the rolling 7-day threshold."""
        if amount <= 0:
            raise ValueError('Partner daily bonus must be positive')
        now = int(time.time())
        granted: list[dict] = []
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                qualifying = await (await db.execute(
                    """SELECT l.owner_id AS partner_id,
                              COUNT(DISTINCT pu.user_id) AS attracted_7d
                         FROM partner_users pu
                         JOIN partner_links l ON l.code=pu.link_code
                         JOIN partner_access a ON a.user_id=l.owner_id
                        WHERE pu.created_at>=?
                        GROUP BY l.owner_id
                       HAVING COUNT(DISTINCT pu.user_id)>?
                        ORDER BY l.owner_id""",
                    (cutoff_at, threshold),
                )).fetchall()
                for row in qualifying:
                    partner_id = int(row['partner_id'])
                    attracted_7d = int(row['attracted_7d'])
                    existing = await (await db.execute(
                        """SELECT 1 FROM partner_daily_generation_bonuses
                            WHERE partner_id=? AND bonus_date=?""",
                        (partner_id, bonus_date),
                    )).fetchone()
                    if existing is not None:
                        continue
                    await db.execute(
                        """INSERT INTO partner_daily_generation_bonuses(
                               partner_id,bonus_date,attracted_7d,amount,created_at
                           ) VALUES (?,?,?,?,?)""",
                        (partner_id, bonus_date, attracted_7d, amount, now),
                    )
                    await db.execute(
                        """UPDATE users
                              SET balance=balance+?,
                                  free_bonus_balance=free_bonus_balance+?,
                                  updated_at=?
                            WHERE user_id=?""",
                        (amount, amount, now, partner_id),
                    )
                    balance_row = await (await db.execute(
                        'SELECT balance FROM users WHERE user_id=?', (partner_id,)
                    )).fetchone()
                    granted.append({
                        'partner_id': partner_id,
                        'attracted_7d': attracted_7d,
                        'amount': amount,
                        'balance': int(balance_row['balance']),
                    })
                await db.commit()
                return granted
            except BaseException:
                await db.rollback()
                raise

    async def pending_partner_daily_bonus_notifications(self) -> list[dict]:
        rows = await (await self._read_db().execute(
            """SELECT b.partner_id,b.bonus_date,b.attracted_7d,b.amount,u.balance
                 FROM partner_daily_generation_bonuses b
                 JOIN users u ON u.user_id=b.partner_id
                WHERE b.notification_status='pending'
                ORDER BY b.created_at,b.partner_id"""
        )).fetchall()
        return [dict(row) for row in rows]

    async def mark_partner_daily_bonus_notified(
        self, partner_id: int, bonus_date: str, status: str
    ) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE partner_daily_generation_bonuses
                      SET notification_status=?,notified_at=?
                    WHERE partner_id=? AND bonus_date=?""",
                (status, int(time.time()), partner_id, bonus_date),
            )
            await self._db().commit()

    async def partner_payout_stats(self, partner_id: int) -> dict[str, int]:
        row = await (await self._report_db().execute(
            """SELECT
                   (SELECT COALESCE(SUM(c.commission_kopecks),0)
                      FROM partner_commissions c
                      JOIN partner_links l ON l.code=c.link_code
                     WHERE l.owner_id=?) AS direct_earnings_kopecks,
                   (SELECT COALESCE(SUM(c.commission_kopecks),0)
                      FROM partner_team_commissions c
                     WHERE c.recruiter_id=?) AS team_earnings_kopecks,
                   (SELECT COALESCE(SUM(p.amount_kopecks),0)
                      FROM partner_payouts p
                     WHERE p.partner_id=?) AS paid_kopecks""",
            (partner_id, partner_id, partner_id),
        )).fetchone()
        direct = int(row['direct_earnings_kopecks'] or 0)
        team = int(row['team_earnings_kopecks'] or 0)
        paid = int(row['paid_kopecks'] or 0)
        earned = direct + team
        return {
            'direct_earnings_kopecks': direct,
            'team_earnings_kopecks': team,
            'earnings_kopecks': earned,
            'paid_kopecks': paid,
            'available_kopecks': max(0, earned - paid),
        }

    async def record_partner_payout(
        self,
        payout_id: str,
        partner_id: int,
        admin_id: int,
        amount_kopecks: int,
    ) -> dict[str, int | bool | str] | None:
        """Record a completed manual payout once and enforce the available balance."""
        if amount_kopecks <= 0:
            raise ValueError('Payout amount must be positive')
        now = int(time.time())
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                existing = await (await db.execute(
                    """SELECT partner_id,admin_id,amount_kopecks,
                              earnings_before_kopecks,paid_before_kopecks,paid_after_kopecks
                         FROM partner_payouts WHERE payout_id=?""",
                    (payout_id,),
                )).fetchone()
                if existing is not None:
                    if (int(existing['partner_id']) != partner_id
                            or int(existing['admin_id']) != admin_id
                            or int(existing['amount_kopecks']) != amount_kopecks):
                        raise RuntimeError('Partner payout ID was reused with different data')
                    await db.commit()
                    earnings = int(existing['earnings_before_kopecks'])
                    paid_before = int(existing['paid_before_kopecks'])
                    paid_after = int(existing['paid_after_kopecks'])
                    return {
                        'status': 'recorded', 'applied': False,
                        'earnings_kopecks': earnings,
                        'paid_before_kopecks': paid_before,
                        'paid_after_kopecks': paid_after,
                        'available_before_kopecks': max(0, earnings - paid_before),
                        'available_after_kopecks': max(0, earnings - paid_after),
                    }

                user = await (await db.execute(
                    'SELECT 1 FROM users WHERE user_id=?', (partner_id,)
                )).fetchone()
                if user is None:
                    await db.rollback()
                    return None

                earnings_row = await (await db.execute(
                    """SELECT
                           (SELECT COALESCE(SUM(c.commission_kopecks),0)
                              FROM partner_commissions c
                              JOIN partner_links l ON l.code=c.link_code
                             WHERE l.owner_id=?)
                         + (SELECT COALESCE(SUM(c.commission_kopecks),0)
                              FROM partner_team_commissions c
                             WHERE c.recruiter_id=?) AS earnings_kopecks""",
                    (partner_id, partner_id),
                )).fetchone()
                earnings = int(earnings_row['earnings_kopecks'] or 0)
                paid_before = int((await (await db.execute(
                    'SELECT COALESCE(SUM(amount_kopecks),0) FROM partner_payouts WHERE partner_id=?',
                    (partner_id,),
                )).fetchone())[0] or 0)
                available_before = max(0, earnings - paid_before)
                if amount_kopecks > available_before:
                    await db.rollback()
                    return {
                        'status': 'insufficient', 'applied': False,
                        'earnings_kopecks': earnings,
                        'paid_before_kopecks': paid_before,
                        'paid_after_kopecks': paid_before,
                        'available_before_kopecks': available_before,
                        'available_after_kopecks': available_before,
                    }

                paid_after = paid_before + amount_kopecks
                await db.execute(
                    """INSERT INTO partner_payouts(
                           payout_id,partner_id,admin_id,amount_kopecks,
                           earnings_before_kopecks,paid_before_kopecks,
                           paid_after_kopecks,created_at
                       ) VALUES (?,?,?,?,?,?,?,?)""",
                    (payout_id, partner_id, admin_id, amount_kopecks,
                     earnings, paid_before, paid_after, now),
                )
                await db.commit()
                return {
                    'status': 'recorded', 'applied': True,
                    'earnings_kopecks': earnings,
                    'paid_before_kopecks': paid_before,
                    'paid_after_kopecks': paid_after,
                    'available_before_kopecks': available_before,
                    'available_after_kopecks': max(0, earnings - paid_after),
                }
            except BaseException:
                await db.rollback()
                raise

    async def active_partner_stats(self) -> list[dict]:
        attribution = (
            'partner_attraction_report' if self.is_postgres
            else '(SELECT link_code, created_at, 1 AS attracted FROM partner_users)'
        )
        rows = await (await self._report_db().execute(
            f"""WITH visits AS (
                   SELECT l.owner_id,COUNT(DISTINCT v.user_id) AS opened,COUNT(*) AS starts
                   FROM partner_visit_report v JOIN partner_links l ON l.code=v.link_code GROUP BY l.owner_id
               ), members AS (
                   SELECT l.owner_id,SUM(u.attracted) AS attracted FROM {attribution} u
                   JOIN partner_links l ON l.code=u.link_code GROUP BY l.owner_id
               ), payments AS (
                   SELECT l.owner_id,COUNT(*) AS paid_orders,COUNT(DISTINCT c.user_id) AS buyers,
                          SUM(c.amount_kopecks) AS revenue_kopecks,SUM(c.commission_kopecks) AS earnings_kopecks
                   FROM partner_commissions c JOIN partner_links l ON l.code=c.link_code GROUP BY l.owner_id
               ), links AS (
                   SELECT owner_id,COUNT(*) AS links_count FROM partner_links GROUP BY owner_id
               )
               SELECT v.owner_id,u.first_name,u.username,v.opened,v.starts,l.links_count,
                      COALESCE(m.attracted,0) AS attracted,COALESCE(p.paid_orders,0) AS paid_orders,
                      COALESCE(p.buyers,0) AS buyers,COALESCE(p.revenue_kopecks,0) AS revenue_kopecks,
                      COALESCE(p.earnings_kopecks,0) AS earnings_kopecks
               FROM visits v JOIN users u ON u.user_id=v.owner_id
               JOIN links l ON l.owner_id=v.owner_id
               LEFT JOIN members m ON m.owner_id=v.owner_id LEFT JOIN payments p ON p.owner_id=v.owner_id
               ORDER BY revenue_kopecks DESC,v.opened DESC,v.owner_id"""
        )).fetchall()
        return [dict(row) for row in rows]

    async def create_partner_link(self, owner_id: int, name: str, *, creative: bool = False):
        name = ' '.join(name.split())
        if not name or len(name) > 60:
            raise ValueError('Название должно содержать от 1 до 60 символов.')
        async with self._lock:
            db = self._db()
            allowed = await (await db.execute(
                'SELECT 1 FROM partner_access WHERE user_id=?', (owner_id,)
            )).fetchone()
            if allowed is None:
                raise PermissionError('Партнёрская программа доступна только по приглашению.')
            existing = await (await db.execute(
                'SELECT * FROM partner_links WHERE owner_id=? AND name_key=?', (owner_id, name.casefold())
            )).fetchone()
            if existing is not None:
                return existing
            if not creative:
                count = (await (await db.execute(
                    'SELECT COUNT(*) FROM partner_links WHERE owner_id=? AND is_creative=0', (owner_id,)
                )).fetchone())[0]
                if count >= 50:
                    raise ValueError('Можно создать до 50 ссылок. Используйте одну из существующих.')
            code = uuid.uuid4().hex[:16]
            await db.execute(
                'INSERT INTO partner_links(code,owner_id,name,name_key,created_at,is_creative) VALUES (?,?,?,?,?,?)',
                (code, owner_id, name, name.casefold(), int(time.time()), int(creative)),
            )
            await db.commit()
            return await (await db.execute('SELECT * FROM partner_links WHERE code=?', (code,))).fetchone()

    async def record_partner_visit(self, event_key: str, user_id: int, code: str) -> None:
        async with self._lock:
            await self._db().execute(
                """INSERT OR IGNORE INTO partner_visits(event_key,link_code,user_id,created_at)
                   SELECT ?,l.code,?,? FROM partner_links l
                   JOIN partner_access a ON a.user_id=l.owner_id
                   WHERE l.code=? AND l.owner_id!=?""",
                (event_key, user_id, int(time.time()), code, user_id),
            )
            await self._db().commit()

    async def partner_raffle_tickets(self, owner_id: int) -> dict[str, int]:
        """One ticket per native first purchase; independent of report periods.

        The first-order and commission rows are committed atomically with credit.
        Using that order's commission preserves attribution at payment time.
        """
        rows = await (await self._report_db().execute(
            """SELECT c.link_code,COUNT(*) AS tickets
               FROM partner_links l
               JOIN partner_commissions c ON c.link_code=l.code
               JOIN first_purchase_orders f ON f.order_id=c.order_id AND f.user_id=c.user_id
               JOIN payments p ON p.order_id=f.order_id AND p.user_id=f.user_id
               WHERE l.owner_id=? AND c.user_id<>l.owner_id
                 AND p.credited_at>=? AND p.credited_at<? AND p.amount_kopecks>0
               GROUP BY c.link_code""",
            (owner_id, RAFFLE_START, RAFFLE_END),
        )).fetchall()
        return {row['link_code']: int(row['tickets']) for row in rows}

    async def partner_stats(self, owner_id: int, since: int = 0) -> tuple[dict, list[dict]]:
        attribution = (
            'partner_attraction_report' if self.is_postgres
            else '(SELECT link_code, created_at, 1 AS attracted FROM partner_users)'
        )
        rows = await (await self._report_db().execute(
            f"""WITH visits AS (
                   SELECT link_code,COUNT(DISTINCT user_id) AS opened FROM partner_visit_report
                   WHERE created_at>=? GROUP BY link_code
               ), members AS (
                   SELECT a.link_code,SUM(a.attracted) AS attracted FROM {attribution} a
                   JOIN partner_links l ON l.code=a.link_code
                   WHERE a.created_at>=? AND l.owner_id=? GROUP BY a.link_code
               ), payments AS (
                   SELECT link_code,COUNT(*) AS paid_orders,COUNT(DISTINCT user_id) AS buyers,
                          SUM(amount_kopecks) AS revenue_kopecks,SUM(commission_kopecks) AS earnings_kopecks
                   FROM partner_commissions WHERE created_at>=? GROUP BY link_code
               )
               SELECT l.code,l.name,COALESCE(v.opened,0) AS opened,COALESCE(m.attracted,0) AS attracted,
                      COALESCE(p.paid_orders,0) AS paid_orders,COALESCE(p.buyers,0) AS buyers,
                      COALESCE(p.revenue_kopecks,0) AS revenue_kopecks,COALESCE(p.earnings_kopecks,0) AS earnings_kopecks
               FROM partner_links l LEFT JOIN visits v ON v.link_code=l.code
               LEFT JOIN members m ON m.link_code=l.code LEFT JOIN payments p ON p.link_code=l.code
               WHERE l.owner_id=? ORDER BY l.created_at,l.code""", (since, since, owner_id, since, owner_id)
        )).fetchall()
        links = [dict(row) for row in rows]
        tickets = await self.partner_raffle_tickets(owner_id)
        for link in links:
            link['raffle_tickets'] = tickets.get(link['code'], 0)
        total = {key: sum(int(link[key]) for link in links) for key in
                 ('attracted','paid_orders','buyers','revenue_kopecks','earnings_kopecks','raffle_tickets')}
        total['opened'] = (await (await self._report_db().execute(
            """SELECT COUNT(DISTINCT v.user_id) FROM partner_visit_report v
               JOIN partner_links l ON l.code=v.link_code WHERE l.owner_id=? AND v.created_at>=?""", (owner_id, since)
        )).fetchone())[0]
        return total, links

    async def set_partner_link_session(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute(
                """INSERT INTO partner_link_sessions(user_id,created_at) VALUES (?,?)
                   ON CONFLICT(user_id) DO UPDATE SET created_at=excluded.created_at""",
                (user_id, int(time.time())),
            )
            await self._db().commit()

    async def partner_link_session(self, user_id: int) -> bool:
        return await (await self._read_db().execute(
            'SELECT 1 FROM partner_link_sessions WHERE user_id=? AND created_at>?',
            (user_id, int(time.time()) - 900),
        )).fetchone() is not None

    async def cancel_partner_link_session(self, user_id: int) -> None:
        async with self._lock:
            await self._db().execute('DELETE FROM partner_link_sessions WHERE user_id=?', (user_id,))
            await self._db().commit()

    async def create_partner_recruit_link(self, owner_id: int):
        """Return the owner's stable link for recruiting other partners."""
        async with self._lock:
            db = self._db()
            allowed = await (await db.execute(
                'SELECT 1 FROM partner_access WHERE user_id=?', (owner_id,)
            )).fetchone()
            if allowed is None:
                raise PermissionError('Партнёрская программа доступна только по приглашению.')
            existing = await (await db.execute(
                'SELECT * FROM partner_recruit_links WHERE owner_id=?', (owner_id,)
            )).fetchone()
            if existing is not None:
                return existing
            for _ in range(3):
                code = uuid.uuid4().hex[:16]
                await db.execute(
                    """INSERT OR IGNORE INTO partner_recruit_links(code,owner_id,created_at)
                       VALUES (?,?,?)""",
                    (code, owner_id, int(time.time())),
                )
                await db.commit()
                created = await (await db.execute(
                    'SELECT * FROM partner_recruit_links WHERE owner_id=?', (owner_id,)
                )).fetchone()
                if created is not None:
                    return created
            raise RuntimeError('Could not create partner recruitment link')

    async def record_partner_recruit_visit(
        self, event_key: str, user_id: int, code: str
    ) -> bool:
        """Record an opening and attach an inactive partner to the first valid recruiter."""
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                link = await (await db.execute(
                    """SELECT l.code,l.owner_id FROM partner_recruit_links l
                       JOIN partner_access a ON a.user_id=l.owner_id
                       WHERE l.code=? AND l.owner_id!=?""",
                    (code, user_id),
                )).fetchone()
                if link is None:
                    await db.commit()
                    return False
                now = int(time.time())
                await db.execute(
                    """INSERT OR IGNORE INTO partner_recruit_visits(
                           event_key,link_code,user_id,created_at) VALUES (?,?,?,?)""",
                    (event_key, code, user_id, now),
                )
                # First recruiter wins. Partners that already created a promotion
                # link cannot be attached retroactively to somebody else's team.
                await db.execute(
                    """INSERT OR IGNORE INTO partner_recruits(
                           recruited_id,recruiter_id,link_code,created_at)
                       SELECT ?,owner_id,code,? FROM partner_recruit_links l
                       WHERE l.code=? AND l.owner_id!=?
                         AND NOT EXISTS(
                           SELECT 1 FROM partner_links p WHERE p.owner_id=?
                         )""",
                    (user_id, now, code, user_id, user_id),
                )
                recruited = await (await db.execute(
                    """SELECT 1 FROM partner_recruits
                       WHERE recruited_id=? AND link_code=?""",
                    (user_id, code),
                )).fetchone() is not None
                await db.commit()
                return recruited
            except BaseException:
                await db.rollback()
                raise

    async def partner_team_stats(self, recruiter_id: int, since: int = 0) -> dict[str, int]:
        row = await (await self._report_db().execute(
            """SELECT
                   (SELECT COUNT(DISTINCT v.user_id)
                      FROM partner_recruit_visits v
                      JOIN partner_recruit_links l ON l.code=v.link_code
                     WHERE l.owner_id=? AND v.created_at>=?) AS opened,
                   (SELECT COUNT(*) FROM partner_recruits r
                     WHERE r.recruiter_id=? AND r.created_at>=?) AS recruited,
                   (SELECT COUNT(*) FROM partner_recruits r
                     WHERE r.recruiter_id=? AND EXISTS(
                       SELECT 1 FROM partner_links l WHERE l.owner_id=r.recruited_id
                     ) AND r.created_at>=?) AS active_partners,
                   (SELECT COUNT(*) FROM partner_team_commissions c
                     WHERE c.recruiter_id=? AND c.created_at>=?) AS paid_orders,
                   (SELECT COALESCE(SUM(c.base_commission_kopecks),0)
                      FROM partner_team_commissions c
                     WHERE c.recruiter_id=? AND c.created_at>=?) AS recruited_earnings_kopecks,
                   (SELECT COALESCE(SUM(c.commission_kopecks),0)
                      FROM partner_team_commissions c
                     WHERE c.recruiter_id=? AND c.created_at>=?) AS earnings_kopecks""",
            (recruiter_id, since) * 6,
        )).fetchone()
        return {key: int(row[key] or 0) for key in row.keys()}
