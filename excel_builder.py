"""Build an Excel report from a validated plan and locally processed rows."""
from __future__ import annotations

import io
import re
import sys
import zipfile
from collections import Counter
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path

import inspector_registry

DEPS = Path(__file__).with_name(".xlsx-deps")
if DEPS.is_dir():
    sys.path.insert(0, str(DEPS))
try:
    import openpyxl
    from openpyxl.chart import BarChart, Reference
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
except ImportError:
    openpyxl = None

MAX_ROWS = 5_000
MAX_COLUMNS = 60
MAX_REQUEST = 2_500
SOURCES = {"blank": "Шаблон с нуля", "file": "Из файла Excel", "objects": "Мои объекты", "checks": "Мои проверки"}


class ExcelError(ValueError):
    pass


def read_book(data: bytes) -> dict[str, list[list]]:
    stream = io.BytesIO(data)
    try:
        with zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if (len(entries) > 400 or sum(entry.file_size for entry in entries) > 24 * 1024**2
                    or any(entry.filename.lower().endswith("vbaproject.bin") for entry in entries)):
                raise ExcelError("Пришлите компактный XLSX без макросов.")
        book = openpyxl.load_workbook(stream, read_only=True, data_only=True, keep_links=False)
    except ExcelError:
        raise
    except Exception:
        raise ExcelError("Не удалось прочитать файл. Пришлите обычный XLSX без пароля.") from None
    sheets = {}
    total = 0
    try:
        if len(book.worksheets) > 12:
            raise ExcelError("Можно обработать до 12 листов. Скопируйте нужные листы в отдельный файл.")
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            if (sheet.max_column or 0) > MAX_COLUMNS or (sheet.max_row or 0) > MAX_ROWS + 1:
                raise ExcelError(f"В таблице должно быть до {MAX_ROWS} строк данных и {MAX_COLUMNS} столбцов.")
            sheet.reset_dimensions()
            values = list(sheet.iter_rows(max_row=(MAX_ROWS + 2), max_col=(MAX_COLUMNS + 1), values_only=True))
            if not values:
                continue
            if any(row[-1] is not None for row in values) or len(values) > MAX_ROWS + 1:
                raise ExcelError(f"В таблице должно быть до {MAX_ROWS} строк данных и {MAX_COLUMNS} столбцов.")
            width = max((i + 1 for row in values for i, value in enumerate(row) if value is not None), default=0)
            if not width:
                continue
            rows = [list(row[:width]) for row in values if any(value is not None for value in row)]
            headers = []
            for i, value in enumerate(rows[0], 1):
                name = str(value).strip()[:100] if value is not None else f"Столбец {i}"
                while name in headers:
                    name = f"{name} ({i})"
                headers.append(name)
            total += len(rows) - 1
            if total > MAX_ROWS:
                raise ExcelError(f"Во всех листах вместе должно быть до {MAX_ROWS} строк данных.")
            sheets[sheet.title] = [headers, *rows[1:]]
    finally:
        book.close()
    if not sheets:
        raise ExcelError("В файле нет заполненных видимых листов.")
    return sheets


def find_column(name: str, headers: list[str]) -> str:
    name = name.strip(' «»"')
    key = normalized(name)
    key = {
        "фамилии": "фамилия", "сроку": "срок", "статусу": "статус",
        "инспектору": "инспекторам", "объекту": "объектам", "подразделению": "подразделениям",
        "организации": "организация", "адресу": "адрес", "дате": "дата",
    }.get(key, key)
    exact = [header for header in headers if normalized(header) == key]
    aliases = {
        "фамилия": ("фио", "сотрудник", "исполнитель", "инспектор"),
        "фио": ("сотрудник", "фамилия", "исполнитель", "инспектор"),
        "срок": ("плановый срок проверки", "срок исполнения", "срок проверки"),
        "даты с–по": ("плановый срок проверки",),
        "статус": ("статус строительства", "состояние"),
        "подразделениям": ("подразделение", "отдел", "управление"),
        "инспекторам": ("инспектор",),
        "объектам": ("объект",),
        "статусам": ("статус", "состояние", "статус строительства"),
    }
    if exact:
        return exact[0]
    matches = [header for header in headers if normalized(header) in aliases.get(key, ())]
    if not matches and key:
        matches = [header for header in headers if normalized(header).startswith(key)]
    if len(matches) != 1:
        choices = ", ".join(matches or headers)
        raise ExcelError(f"Уточните столбец «{name}». Доступные названия — {choices[:500]}.")
    return matches[0]


def names(text: str) -> list[str]:
    return [value.strip(' «»"')[:100] for value in re.split(r",|\s+и\s+", text) if value.strip(' «»"')]


def period_in(text: str, today: date) -> inspector_registry.Period | None:
    if explicit := inspector_registry.dated_window(text):
        return explicit
    for month, (label, genitive) in enumerate(zip(inspector_registry.MONTHS, inspector_registry.MONTHS_GENITIVE)):
        match = re.search(rf"\b(?:{label.casefold()}|{genitive}|{genitive[:-1]}е)\b(?:\s+(20\d{{2}}))?", normalized(text))
        if match:
            return inspector_registry.periods("month", int(match[1]) if match[1] else today.year)[month]
    if match := re.search(r"\b(20\d{2})\s+год\b", text):
        return inspector_registry.periods("year", int(match[1]))[0]
    return None


def make_plan(source: str, request: str, catalog: dict[str, list[str]], previous: dict | None, today: date) -> dict:
    plan = deepcopy(previous) if previous else {"title": SOURCES[source]}
    handled = False
    sheet = plan.get("sheet")
    if catalog:
        if match := re.search(r'(?:с листа|лист)\s+[«"]([^»"]+)[»"]', request, re.I):
            sheet = next((name for name in catalog if normalized(name) == normalized(match[1])), None)
            if sheet is None:
                raise ExcelError(f"Листы в файле — {', '.join(catalog)[:500]}. Напишите точное имя в кавычках.")
            plan.pop("columns", None)
            plan.pop("sort", None)
            plan.pop("filters", None)
            plan.pop("group", None)
            plan.pop("overdue", None)
            handled = True
        if not sheet and len(catalog) > 1:
            raise ExcelError(f"Выберите лист — {', '.join(catalog)[:500]}. Допишите имя листа в кавычках, например лист «План».")
        sheet = sheet or next(iter(catalog))
        plan["sheet"] = sheet
    headers = catalog.get(sheet, [])
    if match := re.search(r'(?:назови|название)\s+[«"]([^»"]+)[»"]', request, re.I):
        plan["title"] = match[1][:120]
        handled = True
    if match := re.search(r'(?:нужны|столбцы\s*[:]|колонки\s*[:]|с (?:колонками|столбцами))\s*([^.;\n]+)', request, re.I):
        labels = names(re.split(r"\s+и\s+(?:добавь|сделай|отсортируй|сгруппируй|подсвети)\b", match[1], maxsplit=1, flags=re.I)[0])
        plan["columns"] = [{"label": label, "source": find_column(label, headers) if source != "blank" else None}
                           for label in labels]
        handled = True
    if "columns" not in plan:
        if source != "blank":
            plan["columns"] = [{"label": name, "source": name} for name in headers]
        elif re.search(r"журнал\s+выезд", request, re.I):
            plan["title"] = "Журнал выездов"
            plan["columns"] = [{"label": name} for name in ("Дата", "Объект", "Адрес", "Инспектор", "Цель выезда", "Статус", "Примечание")]
        elif re.search(r"журнал\s+провер", request, re.I):
            plan["title"] = "Журнал проверок"
            plan["columns"] = [{"label": name} for name in ("Объект", "Адрес", "Инспектор", "Дата с", "Дата по", "Статус", "Примечание")]
        elif re.search(r"поручени", request, re.I):
            plan["title"] = "Контроль поручений"
            plan["columns"] = [{"label": name} for name in ("Поручение", "Ответственный", "Срок", "Статус", "Результат")]
        else:
            raise ExcelError("Перечислите заголовки через запятую. Например: «Столбцы: дата, объект, инспектор, статус».")
    if match := re.search(r'(?:добавь|добавить)\s+(?:пустой\s+)?(?:столбец|колонку)\s+[«"]([^»"]+)[»"]', request, re.I):
        label = match[1].strip()[:100]
        if label and not any(normalized(label) == normalized(col["label"]) for col in plan["columns"]):
            plan["columns"].append({"label": label})
        handled = True
    if not 1 <= len(plan["columns"]) <= MAX_COLUMNS or len({normalized(col["label"]) for col in plan["columns"]}) != len(plan["columns"]):
        raise ExcelError("Укажите до 60 столбцов с разными названиями.")
    if match := re.search(r'(?:сортируй|отсортируй|сортировка)\s+по\s+([^,.;\n]+)', request, re.I):
        label = re.split(r'\s+(?:от [аяа-я]|по возрастанию|по убыванию|и |сначала )', match[1], maxsplit=1, flags=re.I)[0]
        if not headers:
            raise ExcelError("В пустом шаблоне пока нет строк для сортировки.")
        plan["sort"] = {"column": find_column(label, headers),
                        "descending": bool(re.search(r"убыванию|от я до а|от новых", request, re.I))}
        if normalized(label) in {"фамилия", "фамилии"}:
            plan["sort"]["surname"] = True
        handled = True
    if re.search(r"сними фильтр|сбрось фильтр|убери фильтр", request, re.I):
        plan.pop("filters", None)
        handled = True
    if match := re.search(r'где\s+[«"]?([^«»"=;\n]+?)[»"]?\s*(=|содержит)\s*[«"]([^»"]+)[»"]', request, re.I):
        if not headers:
            raise ExcelError("В пустом шаблоне пока нет строк для отбора.")
        plan["filters"] = [{"column": find_column(match[1], headers), "value": match[3].strip(),
                            "operator": "equals" if match[2] == "=" else "contains"}]
        handled = True
    elif re.search(r"\bгде\b|только\s+(?:строки|проверки|объекты)", request, re.I):
        raise ExcelError('Укажите условие в виде «где Статус = "В работе"» или «где Объект содержит "Школа"».')
    if match := re.search(r'(?:сгруппируй|сводка|сводку|диаграмму|диаграмма)\s+по\s+([^,.;\n]+)', request, re.I):
        label = re.split(r"\s+и\s+", match[1], maxsplit=1)[0]
        plan["group"] = find_column(label, headers)
        handled = True
    if re.search(r"диаграмм", request, re.I):
        if not plan.get("group"):
            raise ExcelError("Укажите столбец для диаграммы. Например «Диаграмма по статусам».")
        plan["chart"] = True
        handled = True
    if re.search(r"выпадающ", request, re.I):
        label = find_column("статус", [column["label"] for column in plan["columns"]])
        choices = re.search(r'(?:статусы|значения)\s*:\s*([^.;\n]+)', request, re.I)
        for column in plan["columns"]:
            if column["label"] == label:
                column["choices"] = names(choices[1])[:20] if choices else ["Запланировано", "В работе", "Выполнено", "Отменено"]
        handled = True
    if re.search(r"просроч|просрочк", request, re.I):
        if re.search(r"только\s+просроч|где\s+просроч", request, re.I):
            raise ExcelError("Можно подсветить просроченные строки. Напишите «Подсвети просрочку».")
        available = headers or [col["label"] for col in plan["columns"]]
        due = find_column("срок", available)
        try:
            status = find_column("статус", available)
        except ExcelError:
            status = None
        plan["overdue"] = {"due": due, "status": status, "done": ["Выполнено", "Закрыто", "Завершено", "Отменено"]}
        handled = True
    if source == "checks":
        if period := period_in(request, today):
            if (period.end - period.start).days > 366:
                raise ExcelError("Выберите период не длиннее года.")
            plan.update(start=period.start.isoformat(), end=period.end.isoformat())
            handled = True
        elif not plan.get("start"):
            raise ExcelError("Укажите период проверок, например «Март 2027» или «01.03.2027–15.03.2027».")
    if previous and not handled:
        raise ExcelError('Укажите правку. Например «Добавь столбец "Примечание"» или «Отсортируй по сроку».')
    return plan


def normalized(value) -> str:
    return str(value if value is not None else "").strip().casefold().replace("ё", "е")


def sort_key(value):
    if isinstance(value, (datetime, date)):
        return 0, value.isoformat()
    if isinstance(value, (int, float)):
        return 1, value
    text = normalized(value)
    if day := as_date(text):
        return 0, day.isoformat()
    return 2, text


def literal(cell, value) -> None:
    if isinstance(value, str):
        value = openpyxl.cell.cell.ILLEGAL_CHARACTERS_RE.sub("", value)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"
    if isinstance(value, date):
        cell.number_format = "DD.MM.YYYY"
    cell.alignment = Alignment(vertical="center", wrap_text=True)


def style_table(sheet, width: int) -> None:
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    sheet.auto_filter.ref = f"A1:{get_column_letter(width)}{sheet.max_row}"
    sheet.row_dimensions[1].height = 30
    for cell in sheet[1]:
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
        cell.fill = PatternFill("solid", fgColor="185C56")
    for col in range(1, width + 1):
        col_letter = get_column_letter(col)
        longest = max((len(str(sheet.cell(i, col).value or "")) for i in range(1, min(sheet.max_row, 180) + 1)), default=0)
        sheet.column_dimensions[col_letter].width = max(14, min(55, longest + 3))


def write_report(path: Path, plan: dict, source: list[list] | None, today: date, note: str = "") -> int:
    headers = source[0] if source else []
    rows = [dict(zip(headers, row)) for row in source[1:]] if source else []
    for item in plan.get("filters", []):
        expected = normalized(item["value"])
        key = item["column"]
        if item["operator"] == "equals":
            rows = [row for row in rows if normalized(row[key]) == expected]
        else:
            rows = [row for row in rows if expected in normalized(row[key])]
    if sort := plan.get("sort"):
        key = sort["column"]
        populated = [row for row in rows if normalized(row[key])]
        empty = [row for row in rows if not normalized(row[key])]
        rows = sorted(populated, key=lambda row: sort_key(str(row[key]).split()[0] if sort.get('surname') else row[key]), reverse=sort.get("descending", False)) + empty
    if len(rows) > MAX_ROWS:
        raise ExcelError("В отчёте больше 5 000 строк. Уточните период или условия отбора.")
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Таблица"
    lists = None
    overdue = plan.get("overdue")
    for i, column in enumerate(plan["columns"], 1):
        literal(sheet.cell(1, i), column["label"])
        key = column.get("source")
        for r, row in enumerate(rows, 2):
            cell = sheet.cell(r, i)
            literal(cell, row.get(key))
            if r % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="EDF6F4")
            if overdue:
                due = as_date(row.get(overdue["due"]))
                if due and due < today and normalized(row.get(overdue.get("status"))) not in {
                    normalized(value) for value in overdue.get("done", [])
                }:
                    cell.fill = PatternFill("solid", fgColor="FCE2E2")
        if choices := column.get("choices"):
            if lists is None:
                lists = book.create_sheet("Списки")
                lists.sheet_state = "hidden"
            letter = get_column_letter(i)
            for index, value in enumerate(choices, 1):
                literal(lists.cell(index, i), value)
            name = f"StatusList{i}"
            book.defined_names.add(openpyxl.workbook.defined_name.DefinedName(
                name, attr_text=f"'Списки'!${letter}$1:${letter}${len(choices)}",
            ))
            validation = DataValidation(type="list", formula1=f"={name}", allow_blank=True, showErrorMessage=True)
            sheet.add_data_validation(validation)
            validation.add(f"{letter}2:{letter}{max(sheet.max_row + 50, 201)}")
    style_table(sheet, len(plan["columns"]))
    if overdue and not source:
        labels = [column["label"] for column in plan["columns"]]
        due = get_column_letter(labels.index(overdue["due"]) + 1)
        checks = [f"ISNUMBER(${due}2)", f"${due}2<TODAY()"]
        if overdue.get("status"):
            status = get_column_letter(labels.index(overdue["status"]) + 1)
            for value in overdue.get("done", []):
                quoted = value.replace('"', '""')
                checks.append(f'${status}2<>"{quoted}"')
        sheet.conditional_formatting.add(f"A2:{get_column_letter(len(labels))}201", FormulaRule(
            formula=[f"AND({','.join(checks)})"], fill=PatternFill("solid", fgColor="FCE2E2"),
        ))
    summary = book.create_sheet("Сводка", 1)
    for r, values in enumerate(([plan["title"], "Значение"], ["Строк в отчёте", len(rows)]), 1):
        for i, value in enumerate(values, 1):
            literal(summary.cell(r, i), value)
    if note:
        literal(summary.cell(3, 1), note)
    if group := plan.get("group"):
        counts = Counter(str(row[group]) if normalized(row[group]) else "Без значения" for row in rows)
        literal(summary.cell(5, 1), group)
        literal(summary.cell(5, 2), "Количество")
        for r, (label, count) in enumerate(counts.most_common(), 6):
            literal(summary.cell(r, 1), label)
            literal(summary.cell(r, 2), count)
        if plan.get("chart") and counts:
            chart = BarChart()
            chart.title = f"По полю «{group}»"
            bottom = min(summary.max_row, 20)
            chart.add_data(Reference(summary, min_col=2, min_row=5, max_row=bottom), titles_from_data=True)
            chart.set_categories(Reference(summary, min_col=1, min_row=6, max_row=bottom))
            summary.add_chart(chart, "D5")
    style_table(summary, 2)
    book.save(path)
    return len(rows)


def as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            try:
                return date.fromisoformat(value)
            except ValueError:
                return None
        period = inspector_registry.dated_window(value)
        if period:
            return period.end
    return None
