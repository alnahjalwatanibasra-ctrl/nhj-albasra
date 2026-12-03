# -*- coding: utf-8 -*-
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from ui.app import create_app
from ui import worker


def test_worker_emits_finished(monkeypatch):
    app = create_app([])
    fake = {'headers': ['رقم الكتاب'], 'rows': [], 'colors': {}, 'matched': [],
            'row_pages': [], 'names': []}
    def fake_run(*a, **k):
        cb = k.get('progress')
        if cb:
            cb('تجريب')
        return fake
    monkeypatch.setattr(worker.pipeline, 'run', fake_run)
    w = worker.ExtractWorker(images=['x.jpg'], reference='r.xlsx',
                             prev_register=None, word_folder=None)
    done = {}
    w.finished_ok.connect(lambda res: done.setdefault('res', res))
    w.run()          # تشغيل متزامن في الاختبار (بلا خيط)
    assert done['res']['headers'] == ['رقم الكتاب']
    assert done['res']['phone_suggestions'] == []


def test_worker_emits_cancelled(monkeypatch):
    app = create_app([])
    def boom(*a, **k):
        raise worker.pipeline.CancelledError()
    monkeypatch.setattr(worker.pipeline, 'run', boom)
    w = worker.ExtractWorker(images=['x.jpg'], reference='r.xlsx')
    got = []
    w.failed.connect(got.append)
    w.run()
    assert got == ['CANCELLED']


def test_retired_register_worker_cannot_add_a_phone_to_the_new_review(monkeypatch):
    from concurrent.futures import Future
    from PySide6.QtCore import QThread, Signal
    from ui.main_window import MainWindow

    class Worker(QThread):
        progressed = Signal(str)
        finished_ok = Signal(dict)
        phones_ready = Signal(list)
        failed = Signal(str)

        def __init__(self, images, *args):
            super().__init__()
            self.images = images

        def start(self):
            pass

        def stop(self):
            pass

    def isolated_share(window):
        window._share_result = Future()
        window._share_result.cancel()

    app = create_app([])
    monkeypatch.setattr(worker, 'ExtractWorker', Worker)
    monkeypatch.setattr(MainWindow, '_maybe_restore_session', lambda self: None)
    monkeypatch.setattr(MainWindow, '_silent_update_check', lambda self: None)
    monkeypatch.setattr(MainWindow, '_start_share_service', isolated_share)
    window = MainWindow()
    paths = {'reference': None, 'prev_register': None, 'word_folder': None}
    window._start_extract(['first.png'], paths)
    old = window.worker
    window._start_extract(['second.png'], paths)
    current = window.worker
    window.stack.setCurrentWidget(window.review_page)
    window.review_page.table.setRowCount(1)
    seen = []
    monkeypatch.setattr(window.review_page, 'set_phone_suggestions', seen.append)
    old.phones_ready.emit([{'row': 0, 'phone': '07700000000'}])
    current.phones_ready.emit([{'row': 0, 'phone': '07800000000'}, {'row': 5, 'phone': '07900000000'}])
    assert seen == [[{'row': 0, 'phone': '07800000000'}]]
    window.progress_page.stop_clock()
    window.close()


def test_scanner_worker_initializes_com_for_each_request(monkeypatch):
    import sys
    from types import SimpleNamespace
    from ui import scan_worker

    if sys.platform != 'win32':
        pytest.skip('WIA is Windows-only')

    calls = []
    monkeypatch.setitem(sys.modules, 'pythoncom', SimpleNamespace(
        CoInitialize=lambda: calls.append('init'),
        CoUninitialize=lambda: calls.append('done'),
    ))
    monkeypatch.setattr(scan_worker.scanner, 'scan_to_file',
                        lambda **kwargs: calls.append('scan') or 'sample.png')
    app = create_app([])
    for _ in range(2):
        scan_worker.ScanWorker().run()
    assert calls == ['init', 'scan', 'done', 'init', 'scan', 'done']
