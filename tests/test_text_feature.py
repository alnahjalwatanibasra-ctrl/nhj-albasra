# -*- coding: utf-8 -*-
"""ميزة «استخراج النصوص» + الشاشة الرئيسية والتنقل."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from ui.app import create_app
from ui.main_window import MainWindow
from ui.text_worker import join_pages, TextWorker
from core import config, gemini_ocr


def test_join_pages_single_and_multi():
    assert join_pages(['نص وحيد']) == 'نص وحيد'
    out = join_pages(['أول', 'ثانٍ', 'ثالث'])
    assert '——— الصفحة 2 ———' in out and '——— الصفحة 3 ———' in out
    assert out.startswith('أول') and out.endswith('ثالث')


def test_home_is_first_and_navigates():
    app = create_app([])
    win = MainWindow()
    assert win.stack.currentWidget() is win.home_page
    win.home_page.featureRequested.emit('text')
    assert win.stack.currentWidget() is win.text_page
    win._go_home()
    assert win.stack.currentWidget() is win.home_page
    win.home_page.featureRequested.emit('sadir')
    assert win.stack.currentWidget() is win.start_page


def test_home_button_visibility():
    app = create_app([])
    win = MainWindow()
    assert not win.btn_home.isVisibleTo(win)
    win._open_feature('text')
    assert win.btn_home.isVisibleTo(win)


def test_text_page_flow(tmp_path):
    app = create_app([])
    win = MainWindow()
    page = win.text_page
    assert not page.btn_go.isEnabled()
    img = tmp_path / 'a.jpg'; img.write_text('x')
    page.add_images([str(img)])
    assert page.btn_go.isEnabled()
    page._done('نص مستخرج')
    assert page.txt.toPlainText() == 'نص مستخرج'
    assert page.btn_copy.isEnabled()
    page._copy_all()
    from PySide6.QtWidgets import QApplication
    assert QApplication.clipboard().text() == 'نص مستخرج'


def test_extract_text_image_plain(monkeypatch, tmp_path):
    gemini_ocr.reset_dead_models()
    img = tmp_path / 'a.jpg'; img.write_bytes(b'x')
    monkeypatch.setattr(gemini_ocr, '_call',
                        lambda k, m, d, timeout=300, prompt=None, mime='application/json',
                        thinking=None, data_mime='image/jpeg': 'سطر أول\nسطر ثانٍ')
    res = gemini_ocr.extract_text_image('k', str(img), ['m1'])
    assert res['text'] == 'سطر أول\nسطر ثانٍ'
    assert res['model'] == 'm1'


def test_extract_text_image_pdf_uses_pdf_mime(monkeypatch, tmp_path):
    """ملف PDF يُرسل بنوع application/pdf (لا يمرّ عبر تهيئة الصور)."""
    gemini_ocr.reset_dead_models()
    pdf = tmp_path / 'doc.pdf'; pdf.write_bytes(b'%PDF-1.4 content')
    seen = {}

    def fake_call(k, m, d, timeout=300, prompt=None, mime='application/json',
                  thinking=None, data_mime='image/jpeg'):
        seen['mime'] = data_mime
        seen['data'] = d
        return 'نص من PDF'

    monkeypatch.setattr(gemini_ocr, '_call', fake_call)
    res = gemini_ocr.extract_text_image('k', str(pdf), ['m1'])
    assert res['text'] == 'نص من PDF'
    assert seen['mime'] == 'application/pdf'
    assert seen['data'] == b'%PDF-1.4 content'


def test_text_worker_end_to_end(monkeypatch, tmp_path):
    app = create_app([])
    imgs = []
    for n in ('a.jpg', 'b.jpg'):
        p = tmp_path / n; p.write_bytes(b'x'); imgs.append(str(p))
    monkeypatch.setattr(gemini_ocr, 'extract_text_image',
                        lambda k, img, m, progress=None:
                        {'text': 'نص ' + os.path.basename(img), 'model': 'm'})
    monkeypatch.setattr(config, 'get_key', lambda settings: 'test-key')
    w = TextWorker(imgs)
    got = {}
    w.finished_ok.connect(lambda t: got.setdefault('t', t))
    w.run()
    assert 'نص a.jpg' in got['t'] and 'نص b.jpg' in got['t']
    assert '——— الصفحة 2 ———' in got['t']


def test_text_page_saves_contacts_and_copies_draft(monkeypatch, tmp_path):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from core.text_contacts import ContactStore
    from ui import text_worker
    from ui.text_page import TextPage

    app = create_app([])
    page = TextPage()
    database = tmp_path / 'contacts.sqlite3'
    page.contacts = ContactStore(database)
    document = 'اسم صاحب الطلب: سامر فاضل كريم\nرقم الهاتف: 07800000000'
    draft = 'م/ نقل خدمات\nيطلب سامر فاضل كريم نقل خدماته.'
    monkeypatch.setattr(text_worker.config, 'get_key', lambda settings: 'test-key')
    monkeypatch.setattr(gemini_ocr, 'extract_text_image',
                        lambda *args, **kwargs: {'text': document})
    monkeypatch.setattr(text_worker, 'rewrite_text', lambda *args, **kwargs: draft)

    def wait_for(worker):
        deadline = time.monotonic() + 5
        while worker.isRunning() and time.monotonic() < deadline:
            app.processEvents()
            worker.wait(10)
        assert not worker.isRunning()
        app.processEvents()

    image = tmp_path / 'synthetic.jpg'
    image.touch()
    page.add_images([str(image)])
    page.btn_go.click()
    wait_for(page.worker)
    assert page.txt.toPlainText() == document
    assert page.btn_rewrite.isEnabled()
    page.btn_rewrite.click()
    wait_for(page.rewrite_worker)
    assert page.tabs.currentWidget() is page.draft
    page.btn_copy.click()
    assert QApplication.clipboard().text() == draft
    assert page.txt.toPlainText() == document

    reopened = TextPage()
    reopened.contacts = ContactStore(database)
    reopened.contacts.capture([('second.pdf', 'اسم صاحب الطلب: أحمد جاسم علي\nرقم الهاتف: 07700000000')])
    reopened.tabs.setCurrentWidget(reopened.contacts_tab)
    assert reopened.contact_table.rowCount() == 2
    reopened.contact_search.setText('احمد')
    assert reopened.contact_table.rowCount() == 1
    assert reopened.contact_table.item(0, 1).text() == '07700000000'
    reopened.contact_search.setText('غير موجود')
    assert reopened.contact_table.rowCount() == 0
    reopened.contact_search.setText('فاضل')
    assert reopened.contact_table.rowCount() == 1
    assert reopened.contact_table.item(0, 0).text() == 'سامر فاضل كريم'
    reopened.resize(900, 600)
    reopened.show()
    app.processEvents()
    table = reopened.contact_table
    cell = table.visualItemRect(table.item(0, 0))
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
    assert reopened.btn_contact_copy.isEnabled()
    reopened.btn_contact_copy.click()
    assert QApplication.clipboard().text() == '07800000000'
    reopened.close()


def test_partial_extraction_keeps_text_and_retries_only_remaining(monkeypatch, tmp_path):
    from collections import Counter

    from core.text_contacts import ContactStore
    from ui.text_page import TextPage

    app = create_app([])
    page = TextPage()
    page.contacts = ContactStore(tmp_path / 'contacts.db')
    monkeypatch.setattr(config, 'get_key', lambda settings: 'test-key')
    filenames = ['first.png', 'second.png', 'third.png']
    paths = [tmp_path / name for name in filenames]
    for path in paths:
        path.touch()
    calls = Counter()

    def extract(key, path, models, progress=None):
        name = os.path.basename(path)
        calls[name] += 1
        if name == 'second.png' and calls[name] == 1:
            raise RuntimeError('HTTP 503')
        return {'text': name}

    monkeypatch.setattr(gemini_ocr, 'extract_text_image', extract)
    page.add_images([str(path) for path in paths])
    page.btn_go.click()
    assert page.worker.wait(5000)
    app.processEvents()
    partial = page.txt.toPlainText()
    assert partial.startswith('first.png')
    assert partial.endswith('third.png')
    assert 'الصفحة 2' not in partial and 'الصفحة 3' in partial
    assert '503' in page.lbl_status.text()
    assert page.btn_retry.isEnabled()
    assert page.btn_rewrite.isEnabled()

    page.draft.setPlainText('مسودة سابقة')
    added_path = tmp_path / 'another.png'
    added_path.touch()
    page.add_images([str(added_path)])
    assert not page.btn_retry.isEnabled()
    page.images_list.item(3).setSelected(True)
    page._remove_selected()
    assert page.btn_retry.isEnabled()

    page.btn_retry.click()
    assert page.worker.wait(5000)
    app.processEvents()
    assert calls == {'first.png': 1, 'second.png': 2, 'third.png': 1}
    assert page.txt.toPlainText() == join_pages(filenames)
    assert page.draft.toPlainText() == 'مسودة سابقة'
    assert 'أعد الصياغة' in page.lbl_status.text()
    assert not page.btn_retry.isEnabled()
    page.close()


def test_total_extraction_failure_explains_error_and_keeps_retry(monkeypatch, tmp_path):
    from urllib.error import HTTPError

    from core.text_contacts import ContactStore
    from ui.text_page import TextPage

    app = create_app([])
    page = TextPage()
    page.contacts = ContactStore(tmp_path / 'contacts.db')
    monkeypatch.setattr(config, 'get_key', lambda settings: 'test-key')

    def fail_extract(*args, **kwargs):
        raise HTTPError('https://example.invalid', 503, 'Unavailable', {}, None)

    monkeypatch.setattr(gemini_ocr, 'extract_text_image', fail_extract)
    image = tmp_path / 'unread.png'
    image.touch()
    page.add_images([str(image)])
    page.btn_go.click()
    assert page.worker.wait(5000)
    app.processEvents()
    assert not page.txt.toPlainText()
    assert 'غير متاحة مؤقتًا' in page.lbl_status.text()
    assert page.btn_retry.isEnabled()
    assert not page.btn_rewrite.isEnabled()
    page.close()
