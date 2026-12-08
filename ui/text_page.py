# -*- coding: utf-8 -*-
"""استخراج النص ومراجعة مسودته وبيانات الاتصال من شاشة واحدة."""
import os
import sqlite3

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QFileDialog, QFrame, QPlainTextEdit, QApplication,
                               QMessageBox, QListWidgetItem, QTabWidget, QTableWidget,
                               QTableWidgetItem, QHeaderView, QInputDialog, QLineEdit)
from PySide6.QtGui import QIcon, QPixmap, QTextOption, QPainter, QColor, QFont
from PySide6.QtCore import Qt, QStandardPaths, QTimer
from core.text_contacts import ContactStore
from core.word_phones import norm as normalize_name
from .start_page import DropList, IMG_EXTS, image_thumbnail

_TEXT_EXTS = IMG_EXTS + ('.pdf',)      # استخراج النصوص يقبل الصور وملفات PDF


def _pdf_thumb():
    """مصغّرة بديلة لملف PDF (لا يرسمه QPixmap): بطاقة حمراء مكتوب عليها PDF."""
    pm = QPixmap(96, 96); pm.fill(Qt.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing); p.setPen(Qt.NoPen)
    p.setBrush(QColor('#C0392B'))
    p.drawRoundedRect(10, 10, 76, 76, 12, 12)
    f = QFont('Segoe UI'); f.setPixelSize(22); f.setBold(True)
    p.setFont(f); p.setPen(QColor('#FFFFFF'))
    p.drawText(pm.rect(), Qt.AlignCenter, 'PDF')
    p.end()
    return QIcon(pm)


def _rtl_text_option():
    opt = QTextOption()
    opt.setTextDirection(Qt.RightToLeft)
    opt.setAlignment(Qt.AlignRight)
    return opt


class TextPage(QWidget):
    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self); v.setContentsMargins(28, 18, 28, 14); v.setSpacing(10)

        card = QFrame(); card.setProperty('class', 'card')
        c = QVBoxLayout(card)
        self.images_list = DropList(exts=_TEXT_EXTS)
        self.images_list.filesDropped.connect(self.add_images)
        row = QHBoxLayout()
        self.btn_scan = QPushButton('مسح ضوئي')
        self.btn_scan.clicked.connect(self._scan)
        self.btn_pick = QPushButton('اختيار ملفات (صور/PDF)...')
        self.btn_pick.setObjectName('ghost')
        self.btn_pick.clicked.connect(self._pick)
        self.btn_delete = QPushButton('حذف المحددة')
        self.btn_delete.setObjectName('danger')
        self.btn_delete.clicked.connect(self._remove_selected)
        row.addWidget(self.btn_scan)
        row.addWidget(self.btn_pick)
        row.addWidget(self.btn_delete)
        row.addStretch(1)
        c.addWidget(self.images_list); c.addLayout(row)
        v.addWidget(card)

        h = QHBoxLayout(); h.addStretch(1)
        self.btn_go = QPushButton('استخراج النصوص'); self.btn_go.setObjectName('primary')
        self.btn_go.clicked.connect(self._start)
        h.addWidget(self.btn_go)
        self.btn_retry = QPushButton('إعادة محاولة الملفات المتبقية')
        self.btn_retry.clicked.connect(self._retry_remaining)
        h.addWidget(self.btn_retry)
        self.btn_clear = QPushButton('صور جديدة'); self.btn_clear.setObjectName('ghost')
        self.btn_clear.clicked.connect(self._reset)
        h.addWidget(self.btn_clear); h.addStretch(1)
        v.addLayout(h)

        self.lbl_status = QLabel(''); self.lbl_status.setAlignment(Qt.AlignCenter)
        self.lbl_status.setStyleSheet('color:#7d8587')
        self.lbl_status.setWordWrap(True)
        v.addWidget(self.lbl_status)

        bar = QHBoxLayout()
        self.btn_copy = QPushButton('نسخ الكل')
        self.btn_copy.clicked.connect(self._copy_all)
        self.btn_rewrite = QPushButton('إعادة صياغة')
        self.btn_rewrite.clicked.connect(self._rewrite)
        bar.addWidget(self.btn_copy)
        bar.addWidget(self.btn_rewrite)
        bar.addStretch(1)
        v.addLayout(bar)
        self.contacts = ContactStore()
        self.tabs = QTabWidget()
        self.txt = self._editor('النص المستخرج سيظهر هنا.')
        self.draft = self._editor('اضغط «إعادة صياغة» لإعداد مسودة الطلب.')
        self.draft.setReadOnly(False)
        self.contacts_tab = self._build_contacts_tab()
        self.tabs.addTab(self.txt, 'النص المستخرج')
        self.tabs.addTab(self.draft, 'المسودة')
        self.tabs.addTab(self.contacts_tab, 'قائمة الهواتف')
        v.addWidget(self.tabs, 1)

        self.worker = None
        self.rewrite_worker = None
        self.scan_worker = None
        self._contacts_result = None
        self._batch_images = ()
        self._batch_text = {}
        self._previous_read_count = 0
        self.images_list.changed.connect(self._files_changed)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.draft.textChanged.connect(self._refresh)
        self._secs = 0
        self._timer = QTimer(self); self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._refresh()

    @staticmethod
    def _editor(placeholder):
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setPlaceholderText(placeholder)
        editor.setLayoutDirection(Qt.RightToLeft)
        editor.document().setDefaultTextOption(_rtl_text_option())
        return editor

    def _build_contacts_tab(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.contact_search = QLineEdit()
        self.contact_search.setPlaceholderText('ابحث باسم صاحب الطلب')
        self.contact_search.setAccessibleName('البحث باسم صاحب الطلب')
        self.contact_search.setClearButtonEnabled(True)
        layout.addWidget(self.contact_search)
        self.lbl_contacts = QLabel()
        self.lbl_contacts.setWordWrap(True)
        layout.addWidget(self.lbl_contacts)
        self.contact_table = QTableWidget(0, 4)
        self.contact_table.setHorizontalHeaderLabels(['اسم صاحب الطلب', 'رقم الهاتف', 'الملف', 'الحالة'])
        self.contact_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.contact_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.contact_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = self.contact_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.contact_table.itemSelectionChanged.connect(self._refresh_contact_actions)
        layout.addWidget(self.contact_table)
        row = QHBoxLayout()
        self.btn_contact_copy = QPushButton('نسخ الرقم')
        self.btn_contact_copy.clicked.connect(self._copy_phone)
        self.btn_contact_edit = QPushButton('تعديل الاسم')
        self.btn_contact_edit.clicked.connect(self._edit_contact)
        self.btn_contacts_export = QPushButton('تصدير القائمة إلى Excel')
        self.btn_contacts_export.setEnabled(False)
        self.btn_contacts_export.clicked.connect(self._export_contacts)
        row.addWidget(self.btn_contact_copy)
        row.addWidget(self.btn_contact_edit)
        row.addStretch(1)
        row.addWidget(self.btn_contacts_export)
        layout.addLayout(row)
        self._contact_entries = []
        self.contact_search.textChanged.connect(self._filter_contacts)
        self._refresh_contact_actions()
        return panel

    def _tab_changed(self):
        if self.tabs.currentWidget() is self.contacts_tab:
            self._load_contacts()
        self._refresh()

    def _load_contacts(self):
        self.contact_table.setRowCount(0)
        try:
            self._contact_entries = [
                (normalize_name(entry.name).casefold(), entry) for entry in self.contacts.entries()
            ]
        except (OSError, sqlite3.Error):
            self._contact_entries = []
            self.contact_search.setEnabled(False)
            self.btn_contacts_export.setEnabled(False)
            self.lbl_contacts.setText('تعذّر فتح قائمة الهواتف المحفوظة على هذا الجهاز.')
            return
        self.contact_search.setEnabled(True)
        self.btn_contacts_export.setEnabled(bool(self._contact_entries))
        self._filter_contacts()

    def _filter_contacts(self):
        terms = normalize_name(self.contact_search.text()).casefold().split()
        entries = [entry for name, entry in self._contact_entries if all(term in name for term in terms)]
        pending = sum(entry.pending for entry in entries)
        if terms:
            label = f'عدد النتائج: {len(entries)}' if entries else 'لا توجد نتائج لهذا الاسم.'
        else:
            label = (f'{len(entries)} سجل، منها {pending} بحاجة لتحديد اسم.' if entries else
                     'ستظهر هنا أرقام الهواتف التي تُقرأ عند الاستخراج.')
        self.lbl_contacts.setText(label)
        self.contact_table.clearSelection()
        self.contact_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            values = (entry.name, entry.phone, entry.source, 'يحتاج مراجعة' if entry.pending else 'محفوظ')
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.UserRole, entry)
                elif column == 1:
                    item.setTextAlignment(Qt.AlignCenter)
                self.contact_table.setItem(row, column, item)

    def _selected_contact(self):
        rows = self.contact_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.contact_table.item(rows[0].row(), 0)
        return item.data(Qt.UserRole) if item else None

    def _refresh_contact_actions(self):
        selected = self._selected_contact() is not None
        self.btn_contact_copy.setEnabled(selected)
        self.btn_contact_edit.setEnabled(selected)

    def _copy_phone(self):
        entry = self._selected_contact()
        if entry:
            QApplication.clipboard().setText(entry.phone)
            self.lbl_contacts.setText('نُسخ رقم الهاتف.')

    def _edit_contact(self):
        entry = self._selected_contact()
        if entry is None:
            return
        name, accepted = QInputDialog.getText(self, 'اسم صاحب الطلب', 'الاسم', text=entry.name)
        if not accepted or not name.strip():
            return
        try:
            self.contacts.resolve(entry.id, name)
        except (OSError, sqlite3.Error):
            QMessageBox.warning(self, 'قائمة الهواتف', 'تعذّر حفظ اسم صاحب الطلب.')
        else:
            self._load_contacts()

    def _export_contacts(self):
        from core.excel_export import export_contacts

        dialog = QFileDialog(self, 'حفظ قائمة الهواتف')
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setNameFilter('Excel (*.xlsx)')
        dialog.setDefaultSuffix('xlsx')
        dialog.setDirectory(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation))
        dialog.selectFile('قائمة الهواتف.xlsx')
        if not dialog.exec():
            return
        path = dialog.selectedFiles()[0]
        if not path.lower().endswith('.xlsx'):
            QMessageBox.warning(self, 'قائمة الهواتف', 'اختر اسم ملف ينتهي بـ ‎.xlsx‎.')
            return
        try:
            entries = self.contacts.entries()
        except (OSError, sqlite3.Error):
            QMessageBox.warning(self, 'قائمة الهواتف', 'تعذّر فتح قائمة الهواتف المحفوظة.')
            return
        if not entries:
            self._load_contacts()
            return
        try:
            export_contacts(path, entries)
        except PermissionError:
            QMessageBox.warning(self, 'قائمة الهواتف', 'تعذّر الحفظ. أغلق الملف إن كان مفتوحًا أو اختر موقعًا آخر.')
        except OSError:
            QMessageBox.warning(self, 'قائمة الهواتف', 'تعذّر حفظ ملف Excel في الموقع المحدد.')
        else:
            self.lbl_contacts.setText(f'صُدّر {len(entries)} سجل إلى Excel.')

    # -- المسح الضوئي --
    def _scan(self):
        from .scan_worker import ScanWorker
        from core import config
        scanner_id = str(config.load_settings().get('scanner_device_id') or '').strip()
        if not scanner_id:
            QMessageBox.information(self, 'الماسح الضوئي',
                                    'اختر جهاز السكانر من الإعدادات ثم احفظ الاختيار قبل المسح.')
            return
        self.btn_scan.setEnabled(False)
        self.lbl_status.setText('جاري المسح الضوئي...')
        self.scan_worker = ScanWorker(scanner_id)
        self.scan_worker.finished.connect(self._refresh)
        self.scan_worker.progressed.connect(self.lbl_status.setText)
        self.scan_worker.scanned.connect(self._scan_done)
        self.scan_worker.failed.connect(self._scan_failed)
        self.scan_worker.start()
        self._refresh()

    def _scan_done(self, path):
        self.add_images([path])
        self.lbl_status.setText('تمت إضافة الصفحة الممسوحة ✓ — امسح المزيد أو استخرج النصوص')
        self.btn_scan.setEnabled(True)

    def _scan_failed(self, msg):
        from PySide6.QtWidgets import QMessageBox
        self.lbl_status.setText('')
        self.btn_scan.setEnabled(True)
        QMessageBox.warning(self, 'المسح الضوئي', msg)

    # -- الصور --
    def images(self):
        return [self.images_list.item(i).data(Qt.UserRole)
                for i in range(self.images_list.count())]

    def add_images(self, paths):
        paths_seen = set(self.images())
        pdf_icon = None
        for path in paths:
            if not path or path in paths_seen:
                continue
            paths_seen.add(path)
            if path.lower().endswith('.pdf'):
                if pdf_icon is None:
                    pdf_icon = _pdf_thumb()
                icon = pdf_icon
            else:
                icon = image_thumbnail(path)
            item = QListWidgetItem(icon, os.path.basename(path)[:16])
            item.setData(Qt.UserRole, path)
            self.images_list.addItem(item)
        self._files_changed()

    def _pick(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, 'اختر ملفات (صور أو PDF)', '',
            'صور و PDF (*.jpg *.jpeg *.png *.pdf);;كل الملفات (*.*)')
        self.add_images(paths)

    def _remove_selected(self):
        for it in self.images_list.selectedItems():
            self.images_list.takeItem(self.images_list.row(it))
        self._files_changed()

    def _files_changed(self):
        if self._batch_images and len(self._batch_text) < len(self._batch_images):
            if self._remaining_images():
                self.lbl_status.setText('يمكن متابعة الدفعة من «إعادة محاولة الملفات المتبقية».')
            elif tuple(self.images()) != self._batch_images:
                self.lbl_status.setText('تغيّرت قائمة الملفات. يمكنك بدء استخراج جديد.')
        self._refresh()

    def _reset(self):
        self._batch_images = ()
        self._batch_text = {}
        self.images_list.clear()
        self.txt.clear()
        self.draft.clear()
        self.tabs.setCurrentWidget(self.txt)
        self.lbl_status.setText('')
        self._refresh()

    def _remaining_images(self):
        if tuple(self.images()) != self._batch_images:
            return []
        return [path for path in self._batch_images if path not in self._batch_text]

    def _refresh(self):
        busy = self.busy()
        self.btn_go.setEnabled(bool(self.images()) and not busy)
        self.btn_scan.setEnabled(not busy)
        self.btn_pick.setEnabled(not busy)
        self.btn_delete.setEnabled(not busy)
        self.images_list.setEnabled(not busy)
        self.btn_clear.setEnabled(not busy)
        remaining = self._remaining_images()
        self.btn_retry.setVisible(bool(remaining) and self.worker is not None and not busy)
        self.btn_retry.setEnabled(bool(remaining) and not busy)
        editor = self.tabs.currentWidget()
        self.btn_copy.setEnabled(editor in (self.txt, self.draft) and bool(editor.toPlainText()))
        self.btn_rewrite.setEnabled(bool(self.txt.toPlainText().strip()) and not busy)

    # -- الاستخراج --
    def _start(self):
        if self.busy() or not self.images():
            return
        self._batch_images = tuple(self.images())
        self._batch_text = {}
        self.txt.clear()
        self.draft.clear()
        self.tabs.setCurrentWidget(self.txt)
        self._run_worker(self._batch_images)

    def _retry_remaining(self):
        remaining = self._remaining_images()
        if not self.busy() and remaining:
            self.tabs.setCurrentWidget(self.txt)
            self._run_worker(remaining)

    def _run_worker(self, paths):
        from .text_worker import TextWorker

        self._contacts_result = None
        self._previous_read_count = len(self._batch_text)
        self.worker = TextWorker(paths, self.contacts)
        self.worker.progressed.connect(self.lbl_status.setText)
        self.worker.results_ready.connect(self._remember_batch_text)
        self.worker.finished_ok.connect(self._done)
        self.worker.failed.connect(self._failed)
        self.worker.contacts_saved.connect(self._contacts_saved)
        self.worker.finished.connect(self._refresh)
        self._secs = 0
        self._timer.start()
        self.lbl_status.setText('جارٍ التحضير…')
        self.worker.start()
        self._refresh()

    def _remember_batch_text(self, read_text):
        self._batch_text.update(read_text)

    def _show_batch_text(self):
        from .text_worker import join_pages

        self.txt.setPlainText(join_pages([self._batch_text.get(path) for path in self._batch_images]))

    def _draft_update_message(self):
        if self._previous_read_count < len(self._batch_text) and self.draft.toPlainText():
            return ' أعد الصياغة لإدراج النص المضاف في المسودة.'
        return ''

    def _tick(self):
        self._secs += 1
        m, s = divmod(self._secs, 60)
        cur = self.lbl_status.text().split('  —  ')[0]
        self.lbl_status.setText(f'{cur}  —  الوقت المنقضي: {m}:{s:02d}')

    def _done(self, text):
        self._timer.stop()
        if self._batch_images:
            self._show_batch_text()
        else:
            self.txt.setPlainText(text)
        count, saved = self._contacts_result or (0, True)
        message = 'اكتمل الاستخراج'
        if not saved:
            message += '، وتعذّر حفظ الأرقام في قائمة الهواتف.'
        elif count:
            message += f'، وأُضيف {count} إلى قائمة الهواتف.'
        self.lbl_status.setText(message + self._draft_update_message())
        self._refresh()

    def _failed(self, err):
        self._timer.stop()
        err = err.replace('HTTP Error ', 'HTTP ')
        if self._batch_text:
            self._show_batch_text()
        if err == 'CANCELLED':
            message = 'توقف الاستخراج.'
        elif 'HTTP 429' in err:
            message = 'بلغت خدمة Gemini حدّ الطلبات مؤقتًا.'
        elif 'HTTP 503' in err:
            message = 'خدمة Gemini غير متاحة مؤقتًا (503).'
        elif any(marker in err for marker in ('ملف مفتاح API', 'مفتاح API واحد', 'الملف المختار')):
            message = err
        elif 'HTTP 401' in err or 'HTTP 403' in err:
            message = 'تحقّق من ملف مفتاح Gemini في إعدادات البرنامج.'
        elif 'نص فارغ' in err or 'نص غير مكتمل' in err:
            message = 'أعادت خدمة الاستخراج نصًا فارغًا أو لم تُرجع نص كل الصفحات.'
        elif any(marker in err for marker in ('URLError', 'getaddrinfo', 'ConnectionReset', 'TimeoutError')):
            message = 'انقطع الاتصال بخدمة Gemini أو انتهت مهلة انتظارها.'
        else:
            message = 'تعذّر استخراج النص من بعض الملفات.' if self._batch_text else 'تعذّر استخراج النص.'
        remaining = len(self._batch_images) - len(self._batch_text)
        if self._batch_text and remaining:
            message += f' بقي نص {len(self._batch_text)} من {len(self._batch_images)} ملف متاحًا.'
        if remaining:
            message += ' استخدم «إعادة محاولة الملفات المتبقية» للمتابعة.'
        if self._contacts_result == (0, False):
            message += ' تعذّر حفظ الأرقام المقروءة.'
        self.lbl_status.setText(message + self._draft_update_message())
        self._refresh()

    def _contacts_saved(self, count, saved):
        self._contacts_result = count, saved
        if self.tabs.currentWidget() is self.contacts_tab:
            self._load_contacts()

    def _rewrite(self):
        from .text_worker import RewriteWorker

        source = self.txt.toPlainText()
        if self.busy() or not source.strip():
            return
        self.rewrite_worker = RewriteWorker(source)
        self.rewrite_worker.progressed.connect(self.lbl_status.setText)
        self.rewrite_worker.finished_ok.connect(self._rewrite_done)
        self.rewrite_worker.failed.connect(self._rewrite_failed)
        self.rewrite_worker.finished.connect(self._refresh)
        self.lbl_status.setText('جارٍ إعداد المسودة…')
        self.rewrite_worker.start()
        self._refresh()

    def _rewrite_done(self, draft):
        self.draft.setPlainText(draft)
        self.tabs.setCurrentWidget(self.draft)
        self.lbl_status.setText('المسودة جاهزة للمراجعة والتعديل قبل الطباعة.')

    def _rewrite_failed(self, message):
        self.lbl_status.setText(message)
        QMessageBox.warning(self, 'إعادة صياغة', message)

    def _copy_all(self):
        editor = self.tabs.currentWidget()
        if editor in (self.txt, self.draft):
            QApplication.clipboard().setText(editor.toPlainText())
            self.lbl_status.setText('نُسخ النص كاملاً إلى الحافظة.')

    def busy(self):
        return any(worker is not None and worker.isRunning()
                   for worker in (self.worker, self.rewrite_worker, self.scan_worker))
