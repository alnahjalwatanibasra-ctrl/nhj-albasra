"""Read a completed requests workbook and paginate each agency for publication."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet


NAME_HEADERS = {
    "الاسم", "الإسم", "الاسم الكامل", "اسم صاحب الطلب", "اسم مقدم الطلب",
    "مَن يخصّه الطلب", "اسم المستفيد", "اسم الشخص", "name",
}
AGENCY_HEADERS = {
    "الوزارة", "اسم الوزارة", "الجهة", "الجهة المختصة", "الجهة المعنية",
    "الوزارة أو الجهة", "الوزارة / الجهة", "ministry", "agency",
}
_PREFERRED_SHEET = "الطلبات"


@dataclass(frozen=True)
class AnnouncementEntry:
    number: int
    name: str
    agency: str
    source_row: int


@dataclass(frozen=True)
class AnnouncementPage:
    agency: str
    entries: tuple[AnnouncementEntry, ...]


def _single_line(text: str) -> str:
    # Formatting marks copied into Excel should not affect grouping or wrap a cell.
    visible = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return " ".join(visible.split())


def _comparison_key(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", _single_line(text)).casefold()
    return "".join(c for c in normalized if c != "ـ" and unicodedata.category(c) not in {"Mn", "Me"})


def _heading_key(value: object) -> str:
    if not isinstance(value, str):
        return ""
    key = _comparison_key(value).translate(str.maketrans("أإآٱ", "اااا"))
    return "".join(c for c in key if c.isalnum())


def _find_headers(sheet: Worksheet) -> tuple[int, int, int, int | None] | None:
    name_keys = {_heading_key(text) for text in NAME_HEADERS}
    agency_keys = {_heading_key(text) for text in AGENCY_HEADERS}
    type_key = _heading_key("نوع المستهدف")
    for row_number, row in enumerate(sheet.iter_rows(max_row=30, values_only=True), 1):
        headings = [_heading_key(value) for value in row]
        names = [i for i, key in enumerate(headings) if key in name_keys]
        agencies = [i for i, key in enumerate(headings) if key in agency_keys]
        if not names or not agencies:
            continue
        if len(names) != 1 or len(agencies) != 1:
            raise ValueError(f"أعمدة الاسم أو الجهة غير واضحة في الصف {row_number} من ورقة «{sheet.title}».")
        type_column = next((index for index, key in enumerate(headings) if key == type_key), None)
        return row_number, names[0], agencies[0], type_column
    return None


def load_announcement_rows(
    workbook_path: str | Path,
    *,
    sheet_name: str | None = None,
) -> tuple[tuple[AnnouncementEntry, ...], int]:
    """Read named and incomplete rows in workbook order, and count unnamed general requests."""
    try:
        workbook = load_workbook(workbook_path, read_only=True, data_only=True, keep_links=False)
    except (BadZipFile, InvalidFileException, OSError) as exc:
        raise ValueError("تعذّرت قراءة ملف Excel. اختر ملفًا صالحًا بصيغة ‎.xlsx‎.") from exc

    with_workbook = []
    try:
        if sheet_name is not None:
            if sheet_name not in workbook.sheetnames:
                raise ValueError(f"ورقة «{sheet_name}» غير موجودة في ملف Excel.")
            candidates = [workbook[sheet_name]]
        elif _PREFERRED_SHEET in workbook.sheetnames:
            candidates = [workbook[_PREFERRED_SHEET]]
        else:
            candidates = [sheet for sheet in workbook.worksheets if sheet.sheet_state == "visible"]
        for candidate in candidates:
            header = _find_headers(candidate)
            if header is not None:
                with_workbook.append((candidate, header))
        if not with_workbook:
            raise ValueError("تعذّر العثور على عمود الاسم وعمود الوزارة أو الجهة في أعلى ورقة الطلبات.")
        if len(with_workbook) > 1:
            titles = "، ".join(sheet.title for sheet, _ in with_workbook)
            raise ValueError(f"يحتوي الملف على أكثر من ورقة طلبات. حدّد الورقة المطلوبة من «{titles}».")

        sheet, (header_row, name_column, agency_column, type_column) = with_workbook[0]
        general_key = _heading_key("طلب عام")
        entries = []
        skipped_general = 0
        for row_number, row in enumerate(sheet.iter_rows(min_row=header_row + 1), header_row + 1):
            if all(cell.value is None or (isinstance(cell.value, str) and not _single_line(cell.value)) for cell in row):
                continue
            name = _cell_text(row[name_column])
            agency = _cell_text(row[agency_column])
            if not name and type_column is not None and _heading_key(_cell_text(row[type_column])) == general_key:
                skipped_general += 1
                continue
            entries.append(AnnouncementEntry(0, name, agency, row_number))
        if not entries and not skipped_general:
            raise ValueError(f"لا توجد سجلات في ورقة «{sheet.title}».")
        return tuple(entries), skipped_general
    finally:
        workbook.close()


def _cell_text(cell) -> str:
    return _single_line(cell.value) if isinstance(cell.value, str) and cell.data_type != "e" else ""


def load_announcement_pages(
    workbook_path: str | Path,
    rows_per_page: int = 20,
    *,
    sheet_name: str | None = None,
) -> tuple[AnnouncementPage, ...]:
    """Create pages for complete rows in first-seen agency order with a continuous serial."""
    if type(rows_per_page) is not int or rows_per_page < 1:
        raise ValueError("سعة القائمة يجب أن تكون عددًا صحيحًا موجبًا.")
    entries, _ = load_announcement_rows(workbook_path, sheet_name=sheet_name)
    groups: dict[str, list[AnnouncementEntry]] = {}
    for entry in entries:
        if entry.name and (key := _comparison_key(entry.agency)):
            groups.setdefault(key, []).append(entry)

    pages = []
    number = 1
    for group in groups.values():
        display_agency = group[0].agency
        for start in range(0, len(group), rows_per_page):
            entries = tuple(
                AnnouncementEntry(number + offset, entry.name, display_agency, entry.source_row)
                for offset, entry in enumerate(group[start:start + rows_per_page])
            )
            pages.append(AnnouncementPage(display_agency, entries))
            number += len(entries)
    return tuple(pages)
