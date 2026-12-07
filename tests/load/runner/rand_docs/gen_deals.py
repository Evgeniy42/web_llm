"""Генератор синтетического отчёта по сделкам (1000 строк).

Создаёт рядом со скриптом rand_deals_report.xlsx со случайными сделками:
клиенты, менеджеры, продукты, стадии воронки, суммы, вероятности.

Запуск: python gen_deals.py [число строк, по умолчанию 1000]
"""

import random
import sys
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

ROWS = 1000
OUT_PATH = Path(__file__).resolve().parent / "docs/rand_deals_report.xlsx"

CLIENTS = [
    "ООО «Альфа-Пром»", "ООО «Бета Трейд»", "АО «Гамма Логистик»",
    "ИП Смирнов А.В.", "ООО «Дельта Снаб»", "ООО «Евразия Ритейл»",
    "АО «Жемчуг»", "ООО «Заря Нефтесервис»", "ООО «Импульс»",
    "ООО «Квант Строй»", "ООО «Лидер Фуд»", "АО «Мега Полис»",
    "ИП Орлова М.С.", "ООО «Норд Вест»", "ООО «Оптима Групп»",
]
MANAGERS = [
    "Иванова Екатерина", "Петров Дмитрий", "Сидорова Анна", "Козлов Максим",
    "Морозова Ольга", "Волков Артём", "Новикова Дарья", "Фёдоров Игорь",
    "Кузнецова Марина", "Соколов Павел",
]
PRODUCTS = [
    "CRM-система", "1С:ERP", "Серверное оборудование", "Облачное хранилище",
    "Лицензии Office", "Консалтинговый проект", "Техподдержка (год)",
    "Корпоративный сайт", "Модуль интеграции", "Аудит ИБ",
]
STAGES = [
    "Первичный контакт", "Квалификация", "Коммерческое предложение",
    "Переговоры", "Счёт выставлен", "Оплачено", "Проиграно",
]

START = date(2025, 1, 1)
END = date(2026, 11, 30)
RANGE_DAYS = (END - START).days

HEADERS = [
    "№ сделки", "Дата создания", "Клиент", "Менеджер", "Продукт/услуга",
    "Стадия", "Сумма сделки, руб", "Вероятность закрытия, %",
    "Плановая дата закрытия", "Комиссия менеджера, руб",
]


def random_date(rng: random.Random) -> date:
    return START + timedelta(days=rng.randrange(RANGE_DAYS))


def generate(rows: int, out_path: Path = OUT_PATH) -> None:
    rng = random.Random()
    wb = Workbook()
    ws = wb.active
    ws.title = "Сделки"

    header_font = Font(bold=True)
    for col, title in enumerate(HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(col)].width = max(14, len(title) + 2)

    for i in range(rows):
        created = random_date(rng)
        stage = rng.choice(STAGES)
        amount = rng.randrange(50, 5000) * 1000
        probability = {"Оплачено": 100, "Проиграно": 0}.get(
            stage, rng.randrange(10, 95, 5)
        )
        planned_close = created + timedelta(days=rng.randrange(7, 120))
        commission = round(amount * 0.03, 2) if stage == "Оплачено" else 0.0

        row = i + 2
        values = [
            f"SD-{created.year}-{i + 1:05d}",
            created,
            rng.choice(CLIENTS),
            rng.choice(MANAGERS),
            rng.choice(PRODUCTS),
            stage,
            amount,
            probability,
            planned_close,
            commission,
        ]
        for col, value in enumerate(values, start=1):
            ws.cell(row=row, column=col, value=value)
        ws.cell(row=row, column=2).number_format = "DD.MM.YYYY"
        ws.cell(row=row, column=7).number_format = "#,##0.00"
        ws.cell(row=row, column=9).number_format = "DD.MM.YYYY"
        ws.cell(row=row, column=10).number_format = "#,##0.00"

    ws.freeze_panes = "A2"
    wb.save(out_path)
    print(f"Готово: {out_path} ({rows} строк)")


if __name__ == "__main__":
    rows = int(sys.argv[1]) if len(sys.argv) > 1 else ROWS
    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT_PATH
    generate(rows, out_path)
