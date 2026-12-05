"""Admin-only workbook for published channel templates."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


MOSCOW = ZoneInfo('Europe/Moscow')
HEADERS = ('Ссылка', 'Опубликован (МСК)', 'Переходы', 'Генерации')


def create_channel_posts_workbook(rows: list[dict[str, Any]], path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Шаблоны'
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = 'A2'
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.fill = PatternFill('solid', fgColor='213A58')
        cell.font = Font(color='FFFFFF', bold=True)
        cell.alignment = Alignment(vertical='center')
    sheet.row_dimensions[1].height = 24
    for row in rows:
        code = str(row['code'])
        link = row.get('channel_url') or (
            f'https://max.ru/se14274224_1_bot?start=post_{code}'
        )
        published_at = row.get('published_at')
        published = (
            datetime.fromtimestamp(int(published_at), MOSCOW).replace(tzinfo=None)
            if published_at is not None else None
        )
        sheet.append((link, published, int(row['visits']), int(row['generations'])))
        link_cell = sheet.cell(sheet.max_row, 1)
        link_cell.hyperlink = link
        link_cell.style = 'Hyperlink'
        sheet.cell(sheet.max_row, 2).number_format = 'dd.mm.yyyy hh:mm'
        for column in (3, 4):
            sheet.cell(sheet.max_row, column).number_format = '#,##0'
    widths = (67, 22, 16, 18)
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.auto_filter.ref = f'A1:D{max(2, sheet.max_row)}'
    workbook.save(path)
