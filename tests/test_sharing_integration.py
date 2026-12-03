# -*- coding: utf-8 -*-
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from ui.app import create_app
from ui.main_window import MainWindow


def test_home_has_sharing_card_and_opens(qtbot=None):
    create_app([])
    w = MainWindow()
    assert hasattr(w.home_page, 'card_share')
    w._open_feature('share')
    assert w.stack.currentWidget() is w.sharing_page
    w.close()


def test_waiting_for_sharing_service_leaves_other_pages_available(monkeypatch, tmp_path):
    from threading import Event
    from unittest.mock import Mock
    from core.sharing.service import ShareService

    starting = Event()
    release = Event()
    service = ShareService(str(tmp_path), lambda: 'مكتب أ')
    service.stop = Mock()

    def start_service(window, config):
        starting.set()
        assert release.wait(2)
        return service

    monkeypatch.setattr(MainWindow, '_make_share_service', start_service)
    monkeypatch.setattr(MainWindow, '_maybe_restore_session', lambda window: None)
    monkeypatch.setattr(MainWindow, '_silent_update_check', lambda window: None)
    app = create_app([])
    window = MainWindow()
    try:
        assert starting.wait(1)
        assert window.stack.currentWidget() is window.home_page
        window._open_feature('share')
        placeholder = window.sharing_page
        assert window.stack.currentWidget() is placeholder

        window._open_feature('text')
        assert window.stack.currentWidget() is window.text_page
        release.set()
        assert window._share_result.result(timeout=1) is service
        window._finish_sharing_page()
        assert window.sharing_page is placeholder
        assert window.stack.currentWidget() is window.text_page

        window.show()
        window._open_feature('share')
        app.processEvents()
        assert window.sharing_page is not placeholder
        assert window.stack.currentWidget() is window.sharing_page
        assert window.sharing_page._timer.isActive()
        window._go_home()
        app.processEvents()
        assert not window.sharing_page._timer.isActive()
    finally:
        release.set()
        window.close()
    service.stop.assert_called_once()
