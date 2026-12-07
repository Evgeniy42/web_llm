"""Генератор синтетического отчёта по расходам компании (1000 строк).

Создаёт рядом со скриптом rand_company_expenses.xlsx со случайными расходами:
категории, подразделения, контрагенты, суммы с НДС, способы оплаты.

Запуск: python gen_expenses.py [число строк, по умолчанию 1000]
"""

import random
import sys
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

ROWS = 1000
OUT_PATH = Path(__file__).resolve().parent / "docs/rand_company_expenses.xlsx"

CATEGORIES = [
    "Аренда", "Зарплата", "Налоги", "Маркетинг", "Офисные расходы",
    "Командировки", "IT-инфраструктура", "Обучение", "Транспорт", "Связь",
]
DEPARTMENTS = [
    "Отдел продаж", "Бухгалтерия", "IT-отдел", "HR", "Производство",
    "Маркетинг", "Логистика", "Администрация",
]
CONTRACTORS = [
    "ООО «Офис-Центр»", "ООО «Телеком-Связь»", "ООО «БайтСофт»",
    "АО «ЭнергоСбыт»", "ООО «Гардиан Страхование»", "ООО «Полиграфия+»",
    "ИП Громов С.П.", "ООО «АвиаТур»", "ООО «Чистый офис»",
    "АО «ТрансЛогистика»", "ООО «Облако.ру»", "ООО «Кадры Профи»",
]
PAY_METHODS = ["Безналичный расчёт", "Корпоративная карта", "Наличные"]
COMMENTS = [
    "", "", "",  # чаще всего без комментария
    "Ежемесячный платёж", "По счёту", "Аванс", "Окончательный расчёт",
    "Срочный заказ", "По договору №{n}", "Аренда за {month}",
    "Закупка расходников", "Оплата подписки", "{n}% предоплата",
]
MONTHS = [
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
]

START = date(2025, 1, 1)
END = date(2026, 11, 30)
RANGE_DAYS = (END - START).days

HEADERS = [
    "№ документа", "Дата", "Категория расхода", "Подразделение",
    "Контрагент", "Сумма без НДС, руб", "НДС 20%, руб",
    "Итого с НДС, руб", "Способ оплаты", "Комментарий",
]


def random_date(rng: random.Random) -> date:
    return START + timedelta(days=rng.randrange(RANGE_DAYS))


def generate(rows: int, out_path: Path = OUT_PATH) -> None:
    rng = random.Random()
    wb = Workbook()
    ws = wb.active
    ws.title = "Расходы"

    header_font = Font(bold=True)
    for col, title in enumerate(HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(col)].width = max(14, len(title) + 2)

    for i in range(rows):
        doc_date = random_date(rng)
        net = rng.randrange(5, 800) * 1000
        vat = round(net * 0.2, 2)
        comment = rng.choice(COMMENTS).format(n=rng.randrange(10, 90), month=rng.choice(MONTHS))

        row = i + 2
        values = [
            f"EXP-{doc_date.year}-{i + 1:05d}",
            doc_date,
            rng.choice(CATEGORIES),
            rng.choice(DEPARTMENTS),
            rng.choice(CONTRACTORS),
            net,
            vat,
            net + vat,
            rng.choice(PAY_METHODS),
            comment,
        ]
        for col, value in enumerate(values, start=1):
            ws.cell(row=row, column=col, value=value)
        ws.cell(row=row, column=2).number_format = "DD.MM.YYYY"
        for col in (6, 7, 8):
            ws.cell(row=row, column=col).number_format = "#,##0.00"

    ws.freeze_panes = "A2"
    wb.save(out_path)
    print(f"Готово: {out_path} ({rows} строк)")


if __name__ == "__main__":
    rows = int(sys.argv[1]) if len(sys.argv) > 1 else ROWS
    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT_PATH
    generate(rows, out_path)
