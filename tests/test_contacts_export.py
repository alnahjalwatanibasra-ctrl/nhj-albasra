from pathlib import Path

import openpyxl
import pytest
from PySide6.QtWidgets import QFileDialog

from core.excel_export import export_contacts
from core.text_contacts import ContactEntry, ContactStore
from ui.app import create_app
from ui.text_page import TextPage


def test_contact_tab_exports_all_saved_rows_despite_search(tmp_path, monkeypatch):
    app = create_app([])
    page = TextPage()
    page.contacts = ContactStore(tmp_path / 'contacts.sqlite3')
    page.tabs.setCurrentWidget(page.contacts_tab)
    assert not page.btn_contacts_export.isEnabled()
    page.contacts.capture([
        ('أول.pdf', 'اسم صاحب الطلب: أحمد جاسم علي\nالهاتف: 07700000000'),
        ('ثاني.pdf', 'اسم صاحب الطلب: سامر فاضل كريم\nالهاتف: 07800000000'),
        ('ثالث.pdf', 'الهاتف: 07900000000'),
    ])
    page._load_contacts()
    page.contact_search.setText('أحمد')
    assert page.contact_table.rowCount() == 1
    assert page.btn_contacts_export.isEnabled()
    path = tmp_path / 'قائمة الهواتف.xlsx'

    def accept_save(dialog):
        assert dialog.acceptMode() == QFileDialog.AcceptMode.AcceptSave
        assert dialog.defaultSuffix() == 'xlsx'
        return 1

    monkeypatch.setattr(QFileDialog, 'exec', accept_save)
    monkeypatch.setattr(QFileDialog, 'selectedFiles', lambda self: [str(path)])
    page.btn_contacts_export.click()
    with path.open('rb') as source:
        workbook = openpyxl.load_workbook(source)
        sheet = workbook.active
        assert sheet.sheet_view.rightToLeft and sheet.freeze_panes == 'A2'
        assert sheet.tables['PhoneContacts'].ref == 'A1:D4'
        assert list(sheet.values) == [
            ('اسم صاحب الطلب', 'رقم الهاتف', 'الملف', 'الحالة'),
            (None, '07900000000', 'ثالث.pdf', 'يحتاج مراجعة'),
            ('سامر فاضل كريم', '07800000000', 'ثاني.pdf', 'محفوظ'),
            ('أحمد جاسم علي', '07700000000', 'أول.pdf', 'محفوظ'),
        ]
        assert all(cell.data_type == 's' and cell.number_format == '@' for cell in sheet['B'][1:])
        workbook.close()
    assert '3' in page.lbl_contacts.text()
    page.close()
    app.processEvents()


def test_export_keeps_formula_like_fields_as_literal_text(tmp_path):
    path = tmp_path / 'contacts.xlsx'
    entry = ContactEntry(1, '=1+2', '07700000000', '=1+3')
    export_contacts(path, [entry])
    with path.open('rb') as source:
        workbook = openpyxl.load_workbook(source, data_only=False)
        sheet = workbook.active
        assert (sheet['A2'].value, sheet['C2'].value) == (entry.name, entry.source)
        assert sheet['A2'].data_type == sheet['C2'].data_type == 's'
        workbook.close()


def test_export_failure_keeps_existing_file_and_removes_temporary_path(tmp_path, monkeypatch):
    path = tmp_path / 'contacts.xlsx'
    path.write_bytes(b'previous contents')

    def fail_save(self, filename):
        Path(filename).write_bytes(b'interrupted export')
        raise OSError('interrupted export')

    monkeypatch.setattr(openpyxl.Workbook, 'save', fail_save)
    with pytest.raises(OSError, match='interrupted export'):
        export_contacts(path, [ContactEntry(1, 'اسم افتراضي', '07700000000', 'مصدر.pdf')])
    assert path.read_bytes() == b'previous contents'
    assert list(tmp_path.iterdir()) == [path]
