"""Publication preview and manual review within the archive desktop app."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QDate, QLocale, Qt, QTimer
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QDateEdit, QFileDialog, QHeaderView, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QSizePolicy, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core.announcement_data import load_announcement_rows
from ..core.fixed_fields import export_pages, paginate, preview_page


_STYLE = """
QWidget { font-family: "Noor"; color: #1b3632; font-size: 10pt; }
QLabel#title { font-size: 19pt; font-weight: 700; color: #134e47; }
QLabel#count { font-weight: 600; }
QLabel#paper { background: #dde9e6; border: 1px solid #c8dbd5; border-radius: 6px; }
QPushButton, QDateEdit { background: white; padding: 6px 12px; border: 1px solid #b1cbc4;
                        border-radius: 5px; }
QPushButton:hover { background: #def0ec; }
QPushButton:disabled { color: #697e79; background: #e6eeec; }
QPushButton#export:enabled { background: #176c60; color: white; font-weight: 600; }
QTableWidget, QListWidget { background: white; border: 1px solid #c8dbd5; }
QHeaderView::section { background: #e2efec; padding: 5px; border: 0; font-weight: 600; }
"""


class ImagePreview(QLabel):
    def __init__(self):
        super().__init__("اختر ملف Excel لعرض القوائم")
        self.setObjectName("paper")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(230, 290)
        self.picture = None

    def display(self, image):
        self.picture = QPixmap.fromImage(image) if image is not None else None
        self._scale()

    def _scale(self):
        if self.picture is None:
            self.setText("اختر ملف Excel لعرض القوائم")
            return
        self.setPixmap(self.picture.scaled(
            self.contentsRect().size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._scale()


class AnnouncementPreview(QWidget):
    def __init__(self, layout):
        super().__init__()
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setStyleSheet(_STYLE)
        self.layout_definition = layout
        self.entries = ()
        self.skipped_general = 0
        self.pages = ()
        self.page_index = 0
        self.issue_count = 0
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(180)
        self._refresh_timer.timeout.connect(self.refresh)

        columns = QVBoxLayout(self)
        title = QLabel("قوائم النشر")
        title.setObjectName("title")
        columns.addWidget(title)

        controls = QHBoxLayout()
        workbook_button = QPushButton("اختيار ملف Excel النهائي")
        workbook_button.clicked.connect(self.choose_workbook)
        controls.addWidget(workbook_button)
        self.workbook_label = QLabel("لم يُختَر ملف")
        self.workbook_label.setTextFormat(Qt.TextFormat.PlainText)
        controls.addWidget(self.workbook_label, 1)
        controls.addWidget(QLabel("تاريخ الإعلان"))
        self.date = QDateEdit(QDate.currentDate())
        self.date.setLocale(QLocale(QLocale.Language.English))
        self.date.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.date.setDisplayFormat("dd/MM/yyyy")
        self.date.setCalendarPopup(True)
        self.date.dateChanged.connect(self._schedule_refresh)
        controls.addWidget(self.date)
        self.export_button = QPushButton("حفظ صور PNG")
        self.export_button.setObjectName("export")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.choose_export_folder)
        controls.addWidget(self.export_button)
        columns.addLayout(controls)

        splitter = QSplitter()
        review = QWidget()
        review_layout = QVBoxLayout(review)
        review_layout.setContentsMargins(0, 0, 0, 0)
        review_layout.addWidget(QLabel("انقر مرتين على الاسم أو الجهة لتعديلها، وحدّد السجلات المطلوبة للنشر."))
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("إدراج", "صف Excel", "الاسم", "الجهة"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(3, 156)
        self.table.itemChanged.connect(self._schedule_refresh)
        review_layout.addWidget(self.table, 1)
        self.count = QLabel()
        self.count.setObjectName("count")
        review_layout.addWidget(self.count)
        self.issues = QListWidget()
        self.issues.setMaximumHeight(130)
        self.issues.itemActivated.connect(self._go_to_issue)
        review_layout.addWidget(self.issues)
        self.issues.hide()
        splitter.addWidget(review)

        canvas = QWidget()
        canvas_layout = QVBoxLayout(canvas)
        canvas_layout.setContentsMargins(0, 0, 0, 0)
        self.picture = ImagePreview()
        canvas_layout.addWidget(self.picture, 1)
        navigation = QHBoxLayout()
        self.previous = QPushButton("السابقة")
        self.previous.clicked.connect(lambda: self._change_page(-1))
        navigation.addWidget(self.previous)
        self.page_label = QLabel()
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        navigation.addWidget(self.page_label, 1)
        self.following = QPushButton("التالية")
        self.following.clicked.connect(lambda: self._change_page(1))
        navigation.addWidget(self.following)
        canvas_layout.addLayout(navigation)
        splitter.addWidget(canvas)
        splitter.setSizes([530, 680])
        columns.addWidget(splitter, 1)
        self.export_status = QLabel()
        self.export_status.setTextFormat(Qt.TextFormat.PlainText)
        self.export_status.setWordWrap(True)
        self.export_status.hide()
        columns.addWidget(self.export_status)
        self._show_page()

    def _alert(self, message):
        QMessageBox.warning(self, "معاينة القوائم", str(message))

    def choose_workbook(self):
        filename, _ = QFileDialog.getOpenFileName(self, "اختيار ملف الطلبات", "", "Excel (*.xlsx)")
        if filename:
            try:
                self.open_workbook(filename)
            except (ValueError, OSError) as error:
                self._alert(error)

    def open_workbook(self, filename):
        self.entries, self.skipped_general = load_announcement_rows(filename)
        self.export_status.hide()
        self.workbook_label.setText(Path(filename).name)
        self.workbook_label.setToolTip(str(filename))
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(self.entries))
            for index, entry in enumerate(self.entries):
                include = QTableWidgetItem()
                include.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
                                 | Qt.ItemFlag.ItemIsSelectable)
                include.setCheckState(Qt.CheckState.Checked if entry.name and entry.agency else Qt.CheckState.Unchecked)
                self.table.setItem(index, 0, include)
                for column, value in ((1, str(entry.source_row)), (2, entry.name), (3, entry.agency)):
                    item = QTableWidgetItem(value)
                    if column == 1:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip(value)
                    self.table.setItem(index, column, item)
        finally:
            self.table.blockSignals(False)
        self.page_index = 0
        self.refresh()

    def _date_label(self):
        date = self.date.date()
        return f"{date.day()}/{date.month()}/{date.year()}"

    def _schedule_refresh(self, *_):
        self.export_status.hide()
        self.export_button.setEnabled(False)
        self._refresh_timer.start()

    def refresh(self):
        self._refresh_timer.stop()
        self.issue_count = 0
        self.issues.clear()
        chosen, incomplete = [], []
        pending = set()
        row_lookup = {entry.source_row: i for i, entry in enumerate(self.entries)}
        for index, entry in enumerate(self.entries):
            name = self.table.item(index, 2).text().strip()
            agency = self.table.item(index, 3).text().strip()
            included = self.table.item(index, 0).checkState() == Qt.CheckState.Checked
            if not (name and agency):
                pending.add(index)
                if included:
                    incomplete.append((index, f"الصف {entry.source_row} في Excel. أكمل الاسم والجهة أو أزل علامة الإدراج."))
            elif included:
                chosen.append(replace(entry, name=name, agency=agency))
        self.pages = paginate(chosen, self.layout_definition.rows_per_page,
                              separate_agencies=self.layout_definition.separate_agencies)
        self.page_index = min(self.page_index, max(0, len(self.pages) - 1))
        for index, message in incomplete:
            self._add_issue(message, None, index)
        bad_rows = set(pending)
        current_image = None
        for page_index, page in enumerate(self.pages):
            image, findings = preview_page(self.layout_definition, page, self._date_label())
            if page_index == self.page_index:
                current_image = image
            page_rows = {entry.number: row_lookup[entry.source_row] for entry in page.entries}
            for overflow in findings:
                table_row = page_rows.get(overflow.number)
                if table_row is not None:
                    bad_rows.add(table_row)
                self._add_issue(f"الصورة {page_index+1} · {overflow.message}", page_index, table_row)
        self.table.blockSignals(True)
        try:
            for index in range(len(self.entries)):
                self.table.item(index, 2).setBackground(
                    QColor("#ffe2ce") if index in bad_rows else QColor("#ffffff")
                )
        finally:
            self.table.blockSignals(False)
        self.issues.setVisible(self.issue_count > 0)
        counts = []
        if self.entries or self.skipped_general:
            counts.append(f"{len(chosen)} سجل للنشر · {len(self.pages)} صورة")
        if pending:
            counts.append(f"{len(pending)} صف يحتاج إكمال الاسم أو الجهة")
        if self.skipped_general:
            counts.append(f"{self.skipped_general} طلب عام بلا اسم")
        if self.issue_count:
            counts.append(f"{self.issue_count} تنبيه قبل الحفظ. انقر مرتين على التنبيه للانتقال إلى السجل.")
        self.count.setText(" · ".join(counts))
        self.export_button.setEnabled(bool(self.pages) and not self.issue_count)
        self._show_page(current_image)

    def _add_issue(self, message, page_index, row_index):
        entry = QListWidgetItem(message)
        entry.setToolTip(message)
        entry.setData(Qt.ItemDataRole.UserRole, (page_index, row_index))
        self.issues.addItem(entry)
        self.issue_count += 1

    def _go_to_issue(self, item):
        page_index, row_index = item.data(Qt.ItemDataRole.UserRole)
        if page_index is not None:
            self.page_index = page_index
            self._show_page()
        if row_index is not None:
            cell = self.table.item(row_index, 2)
            self.table.setCurrentItem(cell)
            self.table.scrollToItem(cell)
            self.table.setFocus()

    def _change_page(self, delta):
        self.page_index += delta
        self._show_page()

    def _show_page(self, image=None):
        self.previous.setEnabled(self.page_index > 0)
        self.following.setEnabled(self.page_index + 1 < len(self.pages))
        if not self.pages:
            self.page_label.clear()
            self.picture.display(None)
            return
        page = self.pages[self.page_index]
        if image is None:
            image, _ = preview_page(self.layout_definition, page, self._date_label())
        self.picture.display(image)
        heading = page.agency or "الطلبات المنجزة"
        self.page_label.setText(f"{heading} · {self.page_index+1} / {len(self.pages)}")

    def choose_export_folder(self):
        self.refresh()
        if not self.export_button.isEnabled():
            return
        folder = QFileDialog.getExistingDirectory(self, "اختيار مجلد حفظ الصور")
        if folder:
            try:
                paths = export_pages(self.layout_definition, self.pages, self._date_label(), folder)
            except (ValueError, OSError) as error:
                self._alert(error)
            else:
                self.export_status.setText(f"حُفظت {len(paths)} صورة في {folder}")
                self.export_status.show()
