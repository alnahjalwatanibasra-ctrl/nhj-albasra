"""Place Excel text in configured template fields at fixed dimensions and font sizes."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPainterPath, QPen

from .announcement_data import AnnouncementPage, _comparison_key, load_announcement_pages


DEFAULT_LAYOUT = Path(__file__).resolve().parent.parent / "assets" / "publication" / "layout.json"
FIELD_LABELS = {"agency": "الجهة", "date": "التاريخ", "name": "الاسم", "number": "التسلسل"}


def display_agency(agency):
    match = re.match(r"^وزارة\s+([^\s،,;؛/()–—-]+)", agency)
    return f"وزارة {match[1]}" if match else agency


def _outline(family, pixels, text):
    font = QFont(family)
    font.setPixelSize(pixels)
    path = QPainterPath()
    path.addText(0, 0, font, text)
    return path


@dataclass(frozen=True)
class Field:
    rect: QRectF
    family: str
    pixels: int
    color: QColor
    horizontal: str
    vertical: str
    padding: tuple[float, float]
    line_gap: float
    wrap: bool


@dataclass(frozen=True)
class Layout:
    background: QImage
    headers: dict[str, Field]
    rows: tuple[dict[str, Field], ...]

    @property
    def rows_per_page(self):
        return len(self.rows)

    @property
    def separate_agencies(self):
        return "agency" in self.headers


@dataclass(frozen=True)
class Overflow:
    field: str
    number: int | None
    text: str
    message: str


def load_template(path=DEFAULT_LAYOUT):
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("القالب يجب أن يكون كائن JSON.")
        image = QImage(str(path.parent / data["background"]))
        if image.isNull() or (image.width(), image.height()) != (data["width"], data["height"]):
            raise ValueError("خلفية القالب مفقودة أو مقاسها مختلف عن المقاس المحدد.")
        families = {}
        base_style = {"font": data["font"], **data["style"]}

        def field(rect, local_style):
            if (not rect.isValid() or rect.left() < 0 or rect.top() < 0
                    or rect.right() > image.width() or rect.bottom() > image.height()):
                raise ValueError("يوجد مستطيل خارج حدود التصميم.")
            style = base_style | local_style
            font_path = path.parent / style["font"]
            if font_path not in families:
                font_id = QFontDatabase.addApplicationFont(str(font_path))
                names = QFontDatabase.applicationFontFamilies(font_id)
                if not names:
                    raise ValueError(f"تعذّر تحميل الخط «{font_path.name}».")
                families[font_path] = names[0]
            pixels = style["pixels"]
            color = QColor(style["color"])
            horizontal, vertical = style["horizontal"], style["vertical"]
            px, py = style["padding"]
            gap = style["line_gap"]
            if (type(pixels) is not int or pixels < 1 or not color.isValid()
                    or horizontal not in {"left", "center", "right"}
                    or vertical not in {"top", "center", "bottom"}
                    or not all(math.isfinite(x) and x >= 0 for x in (px, py, gap))
                    or 2 * px >= rect.width() or 2 * py >= rect.height()
                    or type(style["wrap"]) is not bool):
                raise ValueError("إعدادات الخط أو المحاذاة أو الهوامش غير صالحة.")
            return Field(rect, families[font_path], pixels, color, horizontal, vertical, (px, py), gap, style["wrap"])

        def rect_of(numbers):
            if len(numbers) != 4 or not all(math.isfinite(n) for n in numbers):
                raise ValueError("إحداثيات المستطيل غير صالحة.")
            return QRectF(*numbers)

        header = data["header"]
        header_keys = ("date", "agency") if "agency" in header else ("date",)
        headers = {key: field(rect_of(header[key]["rect"]), header[key]) for key in header_keys}
        table = data["table"]
        rows = []
        for top, bottom in table["row_bounds"]:
            row = {}
            for key in ("agency", "name", "number"):
                column = table["columns"][key]
                left, right = column["x_bounds"]
                row[key] = field(rect_of((left, top, right - left, bottom - top)), column)
            rows.append(row)
        if not rows:
            raise ValueError("عرّف صفًا واحدًا على الأقل في القالب.")
        return Layout(image.convertToFormat(QImage.Format.Format_RGB32), headers, tuple(rows))
    except (OSError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as error:
        raise ValueError(f"تعذّرت قراءة تعريف القالب «{path.name}».") from error


def load_entries(workbook, layout):
    entries = (entry for page in load_announcement_pages(workbook, layout.rows_per_page) for entry in page.entries)
    return tuple(sorted(entries, key=lambda entry: entry.source_row))


def paginate(entries, rows_per_page, *, separate_agencies=False):
    if rows_per_page < 1:
        raise ValueError("سعة القائمة يجب أن تكون عددًا صحيحًا موجبًا.")
    groups = {}
    for entry in sorted(entries, key=lambda entry: entry.source_row):
        agency = _comparison_key(entry.agency if separate_agencies else display_agency(entry.agency))
        groups.setdefault(agency, []).append(entry)
    sections = ((group[0].agency, group) for group in groups.values()) if separate_agencies else [("", [entry for group in groups.values() for entry in group])]
    pages = []
    number = 1
    for agency, group in sections:
        for start in range(0, len(group), rows_per_page):
            page = []
            for entry in group[start:start + rows_per_page]:
                page.append(replace(entry, number=number))
                number += 1
            pages.append(AnnouncementPage(agency, tuple(page)))
    return tuple(pages)


def _fit_text(field, text):
    px, py = field.padding
    bounds = field.rect.adjusted(px, py, -px, -py)
    words = text.split()
    if not words:
        return None

    def outline(line):
        return _outline(field.family, field.pixels, line)

    one = outline(" ".join(words))
    lines = [one]
    if one.boundingRect().width() > bounds.width():
        if not field.wrap:
            return None
        lines = []
        current = ""
        for word in words:
            candidate = f"{current} {word}" if current else word
            if outline(candidate).boundingRect().width() <= bounds.width():
                current = candidate
                continue
            if not current or outline(word).boundingRect().width() > bounds.width():
                return None
            lines.append(outline(current))
            current = word
        lines.append(outline(current))
    boxes = [line.boundingRect() for line in lines]
    height = sum(box.height() for box in boxes) + field.line_gap * (len(boxes) - 1)
    if height > bounds.height():
        return None
    vertical_space = bounds.height() - height
    y = bounds.top() + vertical_space * {"top": 0, "center": 0.5, "bottom": 1}[field.vertical]
    path = QPainterPath()
    for line, box in zip(lines, boxes):
        horizontal_space = bounds.width() - box.width()
        x = bounds.left() + horizontal_space * {"left": 0, "center": 0.5, "right": 1}[field.horizontal]
        path.addPath(line.translated(x - box.left(), y - box.top()))
        y += box.height() + field.line_gap
    return path


def preview_page(layout, page, date_label):
    if len(page.entries) > layout.rows_per_page:
        raise ValueError("تجاوزت القائمة سعة القالب.")
    fields = [(layout.headers["date"], "date", None, date_label)]
    if layout.separate_agencies:
        fields.append((layout.headers["agency"], "agency", None, display_agency(page.agency)))
    for row, entry in zip(layout.rows, page.entries):
        fields.extend((row[key], key, entry.number, text)
                      for key, text in (("agency", display_agency(entry.agency)),
                                        ("name", entry.name), ("number", str(entry.number))))
    image = layout.background.copy()
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    issues = []
    try:
        for field, key, number, text in fields:
            fitted = _fit_text(field, text)
            if fitted is None:
                label = FIELD_LABELS[key]
                reason = "فارغة" if not text.strip() else "لا تتّسع للنص بحجم الخط المحدد"
                location = f" في السجل {number}" if number is not None else " في الترويسة"
                issues.append(Overflow(label, number, text, f"خانة {label}{location} {reason}."))
                painter.setPen(QPen(QColor("#c22b3e"), 3))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(field.rect.adjusted(2, 2, -2, -2))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(field.color)
                painter.drawPath(fitted)
    finally:
        painter.end()
    return image, tuple(issues)


def export_pages(layout, pages, date_label, output_dir):
    pages = tuple(pages)
    if not pages:
        raise ValueError("أدرج سجلًا واحدًا على الأقل للتصدير.")
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    destinations = tuple(output / f"قائمة-{index:02}.png" for index in range(1, len(pages) + 1))
    if any(destination.exists() for destination in destinations):
        raise ValueError("يوجد تصدير سابق بهذا الاسم. اختر مجلدًا آخر.")
    with TemporaryDirectory(prefix=".preview-", dir=output) as temp:
        for page, destination in zip(pages, destinations):
            picture, issues = preview_page(layout, page, date_label)
            if issues:
                raise ValueError(issues[0].message + " راجع النص يدويًا قبل التصدير.")
            if not picture.save(str(Path(temp) / destination.name), "PNG"):
                raise OSError(f"تعذّر حفظ «{destination.name}».")
        written = []
        try:
            for destination in destinations:
                if destination.exists():
                    raise FileExistsError(f"الملف «{destination.name}» موجود بالفعل.")
                (Path(temp) / destination.name).rename(destination)
                written.append(destination)
        except OSError:
            for destination in written:
                destination.unlink(missing_ok=True)
            raise
    return destinations
