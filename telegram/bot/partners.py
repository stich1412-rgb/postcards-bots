from __future__ import annotations

import re
from urllib.parse import urlencode

from .keyboards import SUPPORT_URL, keyboard

PARTNER_RE = re.compile(r'^partner_([a-f0-9]{16})$', re.IGNORECASE)
PARTNER_RECRUIT_RE = re.compile(r'^partnerteam_([a-f0-9]{16})$', re.IGNORECASE)


def partner_code(payload) -> str | None:
    match = PARTNER_RE.fullmatch(payload.strip()) if isinstance(payload, str) else None
    return match.group(1).lower() if match else None


def partner_recruit_code(payload) -> str | None:
    match = PARTNER_RECRUIT_RE.fullmatch(payload.strip()) if isinstance(payload, str) else None
    return match.group(1).lower() if match else None


def money(kopecks: int) -> str:
    # PostgreSQL may return aggregate values as Decimal while SQLite returns int.
    # Monetary columns are stored in whole kopecks, so normalise before applying
    # integer-only format specifiers.
    kopecks = int(kopecks or 0)
    return f'{kopecks // 100},{kopecks % 100:02d} ₽'


def safe(text: str) -> str:
    return re.sub(r'([\\`*_{}\[\]()<>#+.!|~-])', r'\\\1', text)


def report(
    stats: dict,
    earnings_label: str = 'Ваш заработок',
    *,
    show_revenue: bool = True,
    show_earnings: bool = True,
) -> str:
    text = (
        f"Открыли бот: **{stats['opened']}** пользователей\n"
        f"Новых привлечённых: **{stats['attracted']}**\n"
        f"Покупателей: **{stats['buyers']}**\n"
        f"Успешных оплат: **{stats['paid_orders']}**"
    )
    if show_revenue:
        text += f"\nСумма оплат: **{money(stats['revenue_kopecks'])}**"
    if show_earnings:
        text += f"\n{earnings_label}: **{money(stats['earnings_kopecks'])}**"
    return text


class PartnerProgram:
    def __init__(self, db, max_client):
        self.db = db
        self.max = max_client

    async def _require_access(self, user_id: int) -> bool:
        if await self.db.has_partner_access(user_id):
            return True
        await self.db.cancel_partner_link_session(user_id)
        await self.max.send_message(
            user_id,
            '🤝 Партнёрская программа доступна всем пользователям Telegram. '
            'Сначала откройте бот командой /start, затем вернитесь в этот раздел.',
            keyboard([[{'type': 'callback', 'text': '↩️ Меню', 'payload': 'main_menu'}]]),
        )
        return False

    async def link_url(self, code: str) -> str | None:
        username = (await self.max.me()).get('username')
        return f'https://t.me/{username}?start=partner_{code}' if username else None

    async def recruit_link_url(self, code: str) -> str | None:
        username = (await self.max.me()).get('username')
        return f'https://t.me/{username}?start=partnerteam_{code}' if username else None

    async def admin_report(self, user_id: int, admin_ids, page: int = 0, owner_id: int | None = None) -> None:
        if user_id not in admin_ids:
            await self.max.send_message(user_id, 'Команда доступна только администратору.')
            return
        active = await self.db.active_partner_stats()
        if owner_id is not None:
            owner = next((item for item in active if item['owner_id'] == owner_id), None)
            if owner is None:
                await self.max.send_message(user_id, 'Партнёр не найден или по его ссылкам ещё нет переходов.')
                return
            total, links = await self.db.partner_stats(owner_id)
            team = await self.db.partner_team_stats(owner_id)
            payout = await self.db.partner_payout_stats(owner_id)
            title = f"**🤝 Партнёр: {safe(' '.join((owner['first_name'] or 'Без имени').split())[:60])}**\nID: **{owner_id}**\n\n"
            text = title + report(total, 'Вознаграждение партнёра')
            text += (
                '\n\n**Приглашение партнёров:**\n'
                f"Закреплено партнёров: **{team['recruited']}**\n"
                f"Активных партнёров: **{team['active_partners']}**\n"
                f"Доход от партнёров (5%): **{money(team['earnings_kopecks'])}**"
            )
            text += (
                '\n\n**Расчёты с партнёром:**\n'
                f"Всего заработано: **{money(payout['earnings_kopecks'])}**\n"
                f"Выплачено: **{money(payout['paid_kopecks'])}**\n"
                f"Доступно к выводу: **{money(payout['available_kopecks'])}**"
            )
            text += '\n\n**Статистика ссылок:**\n'
            # Split safely even when a partner has all 50 named links.
            for link in links:
                if not (link['opened'] or link['attracted'] or link['paid_orders']):
                    continue
                block = '\n**🔗 ' + safe(link['name']) + '**\n' + report(link, 'Вознаграждение') + '\n'
                if len(text) + len(block) > 3500:
                    await self.max.send_message(user_id, text)
                    text = title + '**Статистика ссылок — продолжение:**\n'
                text += block
            text += ('\nНачисления по ссылкам указаны за всё время; выплаты показаны '
                     'отдельно в блоке расчётов.')
            await self.max.send_message(user_id, text,
                keyboard([[{'type':'callback','text':'🔄 Обновить','payload':f'partner_admin:owner:{owner_id}'}],
                          [{'type':'callback','text':'↩️ Все партнёры','payload':'partner_admin:page:0'}]]))
            return
        if not active:
            await self.max.send_message(user_id, '**🤝 Статистика партнёров**\n\nПо партнёрским ссылкам пока нет переходов.')
            return
        page = min(max(page, 0), (len(active)-1)//5)
        selected = active[page*5:(page+1)*5]
        text = f'**🤝 Статистика партнёров**\n\nПартнёров с переходами: **{len(active)}**. Страница {page+1}/{(len(active)-1)//5+1}.\n'
        rows = []
        for item in selected:
            name = ' '.join((item['first_name'] or 'Без имени').split())[:60]
            text += f"\n**{safe(name)}** · ID: **{item['owner_id']}**\n"
            text += report(item, 'Вознаграждение партнёра')
            text += f"\nЗапусков по ссылкам: {item['starts']} · Ссылок создано: {item['links_count']}\n"
            rows.append([{'type':'callback','text':'🔎 ' + name[:35] + f" ({item['owner_id']})",
                          'payload':f"partner_admin:owner:{item['owner_id']}"}])
        nav = []
        if page:
            nav.append({'type':'callback','text':'⬅️','payload':f'partner_admin:page:{page-1}'})
        if (page+1)*5 < len(active):
            nav.append({'type':'callback','text':'➡️','payload':f'partner_admin:page:{page+1}'})
        if nav:
            rows.append(nav)
        rows.append([{'type':'callback','text':'🔄 Обновить','payload':f'partner_admin:page:{page}'}])
        text += '\nВыберите партнёра для разбивки по ссылкам. Вознаграждение — за всё время, без вычета выплат.'
        await self.max.send_message(user_id, text, keyboard(rows))

    async def overview(self, user_id: int, page: int = 0) -> None:
        if not await self._require_access(user_id):
            return
        total, links = await self.db.partner_stats(user_id)
        if not links:
            await self.db.create_partner_link(user_id, 'Основная')
            total, links = await self.db.partner_stats(user_id)
        primary = next((link for link in links if link['name'].casefold() == 'основная'), links[0])
        payout = await self.db.partner_payout_stats(user_id)
        page = min(max(page, 0), (len(links) - 1) // 10)
        rows = [[{'type':'callback','text':'➕ Создать ссылку','payload':'partner:new'}],
                [{'type':'callback','text':'🖼 Готовый пост','payload':'partner:get'}],
                [{'type':'callback','text':'👥 Приглашение партнёров','payload':'partner:team'}],
                [{'type':'callback','text':'💸 Запросить вывод','payload':'partner:withdraw'}],
                [{'type':'link','text':'Креативы','url':'https://t.me/+I3wkQQpdNco4Yzg8'},
                 {'type':'link','text':'Канал MaxLead','url':'https://t.me/+i7NR6LdfvtMzYjM0'}]]
        rows.extend([[{'type':'callback','text':'🔗 ' + item['name'][:45],
                       'payload':'partner:link:' + item['code']}] for item in links[page*10:(page+1)*10]])
        nav = []
        if page > 0:
            nav.append({'type':'callback','text':'⬅️','payload':f'partner:page:{page-1}'})
        if (page + 1) * 10 < len(links):
            nav.append({'type':'callback','text':'➡️','payload':f'partner:page:{page+1}'})
        if nav:
            rows.append(nav)
        rows.append([{'type':'callback','text':'↩️ Меню','payload':'main_menu'}])
        url = await self.link_url(primary['code'])
        await self.max.send_message(user_id,
            '🤝 **Партнёрская программа**\n\n'
            'Получайте **70%** от оплат пакетов на 3 и 15 генераций и **50%** '
            'от оплат пакетов на 25 и 50 генераций!\n\n'
            'Вознаграждение начисляется за первую и третью успешные покупки '
            'привлечённого пользователя.\n\n'
            + report(total, show_revenue=False, show_earnings=False) + '\n'
            + f"Ваш заработок: **{money(payout['earnings_kopecks'])}**\n"
            + f"Выплачено: **{money(payout['paid_kopecks'])}**\n"
            + f"Доступно к выводу: **{money(payout['available_kopecks'])}**\n\n"
            + ('**Основная ссылка:**\n' + url if url else 'Ссылка временно недоступна.')
            + f'\n\n**Ваши ссылки — страница {page+1}/{(len(links)-1)//10+1}:**\n'
            'Выберите ссылку ниже, чтобы увидеть её статистику. Можно создать до 50 ссылок.\n'
            'Чтобы получить готовый пост со своей ссылкой, отправьте `/get название_ссылки`.\n'
            'Заработок показан за всё время; выполненные выплаты учтены отдельно.',
            keyboard(rows), disable_link_preview=True)

    async def post_help(self, user_id: int) -> None:
        if not await self._require_access(user_id):
            return
        await self.max.send_message(
            user_id,
            '**🖼 Готовый пост для рекламы**\n\n'
            'Отправьте команду с названием ссылки, например:\n'
            '`/get moy_kreativ2`\n\n'
            'Я создам новую картинку «До/После» и готовый пост. '
            'Именная ссылка появится в вашем партнёрском кабинете; '
            'переходы и покупки будут учитываться по ней. '
            'Повторное название использует существующую ссылку.',
            keyboard([[{'type': 'callback', 'text': '↩️ Партнёрская программа', 'payload': 'partner'}]]),
        )

    async def team(self, user_id: int) -> None:
        if not await self._require_access(user_id):
            return
        link = await self.db.create_partner_recruit_link(user_id)
        stats = await self.db.partner_team_stats(user_id)
        url = await self.recruit_link_url(link['code'])
        rows = []
        if url:
            rows.append([{
                'type': 'link',
                'text': '📤 Пригласить партнёра',
                'url': 'https://t.me/share/url?' + urlencode({
                    'url': url,
                    'text': '🤝 Зарабатывайте на открытках по фото: партнёрская программа с выплатой до 70%!'
                }),
            }])
        rows.extend([
            [{'type':'callback','text':'🔄 Обновить статистику','payload':'partner:team'}],
            [{'type':'callback','text':'💸 Запросить вывод','payload':'partner:withdraw'}],
            [{'type':'callback','text':'↩️ Партнёрская программа','payload':'partner'}],
        ])
        text = (
            '**👥 Приглашение партнёров**\n\n'
            'Получайте **5% от партнёрского дохода** каждого приглашённого партнёра. '
            'Приглашённый партнёр продолжает получать своё вознаграждение полностью — ваш бонус '
            'начисляется дополнительно.\n\n'
            'Ваш доход составляет **5% от фактически начисленного ему вознаграждения**.\n\n'
            '**Ваша статистика:**\n'
            f"• Открыли ссылку: **{stats['opened']}**\n"
            f"• Закреплено партнёров: **{stats['recruited']}**\n"
            f"• Активных партнёров: **{stats['active_partners']}**\n"
            f"• Оплат у их клиентов: **{stats['paid_orders']}**\n"
            f"• Доход приглашённых партнёров: **{money(stats['recruited_earnings_kopecks'])}**\n"
            f"• Ваш доход (5%): **{money(stats['earnings_kopecks'])}**\n\n"
            + ('**Ссылка для приглашения партнёров:**\n' + url if url else 'Ссылка временно недоступна.')
            + '\n\nПартнёр закрепляется за первой ссылкой до создания собственной партнёрской ссылки. '
            'Самоприглашения не учитываются.'
        )
        await self.max.send_message(user_id, text, keyboard(rows), disable_link_preview=True)

    async def detail(self, user_id: int, code: str) -> None:
        if not await self._require_access(user_id):
            return
        _, links = await self.db.partner_stats(user_id)
        item = next((item for item in links if item['code'] == code), None)
        if item is None:
            await self.max.send_message(user_id, 'Ссылка не найдена или принадлежит другому пользователю.')
            return
        url = await self.link_url(code)
        rows = []
        if url:
            rows.append([{'type':'link','text':'📤 Поделиться ссылкой',
                          'url':'https://t.me/share/url?' + urlencode({'url': url, 'text':'🎨 Создайте открытку по своему фото!'})}])
        rows.extend([
            [{'type':'callback','text':'🔄 Обновить статистику','payload':'partner:link:' + code}],
            [{'type':'callback','text':'💸 Запросить вывод','payload':'partner:withdraw'}],
            [{'type':'callback','text':'↩️ Все ссылки','payload':'partner'}]])
        await self.max.send_message(user_id,
            f"**🔗 {safe(item['name'])}**\n\n" + (url or 'Ссылка временно недоступна.')
            + '\n\n' + report(item, show_revenue=False)
            + '\n\nОткрытия — уникальные пользователи этой ссылки. Оплаты и заработок относятся только к новым пользователям, закреплённым за ней.',
            keyboard(rows), disable_link_preview=True)

    async def begin_create(self, user_id: int) -> None:
        if not await self._require_access(user_id):
            return
        await self.db.cancel_purchase_session(user_id)
        await self.db.set_partner_link_session(user_id)
        await self.max.send_message(user_id,
            '**➕ Новая партнёрская ссылка**\n\n'
            'Отправьте название (до 60 символов), например «Канал о праздниках». '
            'У каждой ссылки будет отдельная статистика. Повторное название откроет существующую ссылку.',
            keyboard([[{'type':'callback','text':'↩️ Отмена','payload':'partner'}]]))

    async def accept_name(self, user_id: int, text: str) -> bool:
        if not await self.db.partner_link_session(user_id):
            return False
        if not await self._require_access(user_id):
            return True
        try:
            item = await self.db.create_partner_link(user_id, text)
        except ValueError as exc:
            await self.max.send_message(user_id, str(exc))
            return True
        await self.db.cancel_partner_link_session(user_id)
        await self.detail(user_id, item['code'])
        return True

    async def withdraw(self, user_id: int) -> None:
        if not await self._require_access(user_id):
            return
        total, _ = await self.db.partner_stats(user_id)
        team = await self.db.partner_team_stats(user_id)
        payout = await self.db.partner_payout_stats(user_id)
        direct = int(total['earnings_kopecks'])
        team_income = int(team['earnings_kopecks'])
        await self.max.send_message(user_id,
            '**💸 Запросить вывод**\n\n'
            f"Вознаграждение за клиентов: **{money(direct)}**\n"
            f"Доход от приглашённых партнёров (5%): **{money(team_income)}**\n"
            f"Всего заработано: **{money(direct + team_income)}**\n"
            f"Выплачено: **{money(payout['paid_kopecks'])}**\n"
            f"Доступно к выводу: **{money(payout['available_kopecks'])}**.\n\n"
            f'Для вывода напишите [в техподдержку]({SUPPORT_URL}) и укажите ваш ID: **{user_id}**.\n'
            'Специалист поддержки проверит доступную сумму и согласует с вами реквизиты для выплаты. '
            'Нажатие кнопки не списывает заработок и не выполняет автоматический перевод.',
            keyboard([[{'type':'link','text':'✍️ Написать в техподдержку','url':SUPPORT_URL}],
                      [{'type':'callback','text':'↩️ Партнёрская программа','payload':'partner'}]]),
            disable_link_preview=True)
