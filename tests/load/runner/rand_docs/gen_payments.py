"""Генератор синтетического отчёта об оплатах от клиентов (1000 строк).

Создаёт рядом со скриптом rand_client_payments.xlsx со случайными платежами:
даты, клиенты, договоры, назначения, суммы, способы и статусы оплаты.

Запуск: python gen_payments.py [число строк, по умолчанию 1000]
"""

import random
import sys
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

ROWS = 1000
OUT_PATH = Path(__file__).resolve().parent / "docs/rand_client_payments.xlsx"

CLIENTS = [
    "ООО «Альфа-Пром»", "ООО «Бета Трейд»", "АО «Гамма Логистик»",
    "ИП Смирнов А.В.", "ООО «Дельта Снаб»", "ООО «Евразия Ритейл»",
    "АО «Жемчуг»", "ООО «Заря Нефтесервис»", "ООО «Импульс»",
    "ООО «Квант Строй»", "ООО «Лидер Фуд»", "АО «Мега Полис»",
    "ИП Орлова М.С.", "ООО «Норд Вест»", "ООО «Оптима Групп»",
]
PURPOSES = [
    "Оплата по договору оказания услуг", "Аванс по договору поставки",
    "Оплата лицензий ПО", "Оплата техподдержки за квартал",
    "Оплата по счёту за оборудование", "Возврат товаров (зачёт)",
    "Оплата консалтинговых услуг", "Предоплата по рамочному договору",
    "Окончательный расчёт по акту", "Оплата абонентского договора",
]
PAY_METHODS = ["Безналичный расчёт", "Оплата картой", "Наличные", "Аккредитив"]
STATUSES = ["Оплачен", "Оплачен", "Оплачен", "Ожидает оплаты", "Просрочен"]

START = date(2025, 1, 1)
END = date(2026, 11, 30)
RANGE_DAYS = (END - START).days

HEADERS = [
    "№ платежа", "Дата оплаты", "Клиент", "№ договора", "Назначение платежа",
    "Сумма, руб", "Способ оплаты", "Статус",
]


def random_date(rng: random.Random) -> date:
    return START + timedelta(days=rng.randrange(RANGE_DAYS))


def generate(rows: int, out_path: Path = OUT_PATH) -> None:
    rng = random.Random()
    wb = Workbook()
    ws = wb.active
    ws.title = "Оплаты"

    header_font = Font(bold=True)
    for col, title in enumerate(HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(col)].width = max(14, len(title) + 2)

    for i in range(rows):
        paid_date = random_date(rng)
        row = i + 2
        values = [
            f"PAY-{paid_date.year}-{i + 1:05d}",
            paid_date,
            rng.choice(CLIENTS),
            f"DOG-{paid_date.year}-{rng.randrange(1, 400):03d}",
            rng.choice(PURPOSES),
            rng.randrange(10, 900) * 1000,
            rng.choice(PAY_METHODS),
            rng.choice(STATUSES),
        ]
        for col, value in enumerate(values, start=1):
            ws.cell(row=row, column=col, value=value)
        ws.cell(row=row, column=2).number_format = "DD.MM.YYYY"
        ws.cell(row=row, column=6).number_format = "#,##0.00"

    ws.freeze_panes = "A2"
    wb.save(out_path)
    print(f"Готово: {out_path} ({rows} строк)")


if __name__ == "__main__":
    rows = int(sys.argv[1]) if len(sys.argv) > 1 else ROWS
    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT_PATH
    generate(rows, out_path)
