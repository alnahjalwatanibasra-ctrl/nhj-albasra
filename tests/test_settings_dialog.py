# -*- coding: utf-8 -*-
import os
import json
import pytest
from core import config
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from ui.app import create_app
from ui.dialogs.replacements_dialog import ReplacementsDialog
from ui.dialogs.settings_dialog import SettingsDialog


def test_replacements_roundtrip():
    app = create_app([])
    dlg = ReplacementsDialog({'رضخي': 'وظيفي'})
    assert dlg.values() == {'رضخي': 'وظيفي'}
    dlg.add_row('تخديم', 'تخصيص')
    assert dlg.values()['تخديم'] == 'تخصيص'


def test_settings_selects_key_file_and_saves_only_the_path(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog

    app = create_app([])
    key_file = tmp_path / 'external.txt'
    value = 'AIza' + 'a' * 35
    key_file.write_text(value, encoding='utf-8-sig')
    settings_path = tmp_path / 'settings.json'
    monkeypatch.setattr(config, 'SETTINGS_PATH', str(settings_path))
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(key_file), ''))
    settings = {'gemini_key': 'legacy-secret', 'gemini_models': ['m1']}

    dlg = SettingsDialog(settings)
    dlg._change_key()
    assert dlg.lbl_key.text() == 'external.txt'
    assert 'key_file' not in settings
    dlg._save()

    disk = settings_path.read_text(encoding='utf-8')
    assert json.loads(disk)['key_file'] == str(key_file)
    assert value not in disk and 'legacy-secret' not in disk
    assert config.get_key() == value
    replacement = 'AIza' + 'b' * 35
    key_file.write_text(replacement, encoding='utf-8')
    assert config.get_key() == replacement
    key_file.write_text('sk-proj-dummy-test-key', encoding='utf-8')
    with pytest.raises(config.KeyFileError, match='Gemini'):
        config.get_key()
    key_file.unlink()
    with pytest.raises(config.KeyFileError):
        config.get_key()


def test_settings_has_device_name_field():
    app = create_app([])
    dlg = SettingsDialog({'device_name': 'مكتب أ', 'gemini_models': ['m1'],
                          'vocab_in_prompt': True, 'subject_replacements': {}})
    assert dlg.txt_device.text() == 'مكتب أ'


def test_advanced_hidden_until_revealed():
    app = create_app([])
    dlg = SettingsDialog({'gemini_models': ['m1'], 'vocab_in_prompt': True,
                          'subject_replacements': {}})
    dlg.show()  # isVisible() يتطلب أن يكون النافذة الأعلى معروضة، وإلا فهو False دائماً
    assert dlg.adv.isVisible() is False
    dlg._reveal_advanced()
    assert dlg.adv.isVisible() is True


def test_archive_card_opens_in_the_same_window_with_shared_key(monkeypatch, tmp_path):
    from ui.main_window import MainWindow
    from arjif_archive.core import config as archive_config
    from arjif_archive.ui import main_window as archive_ui

    app = create_app([])
    settings = dict(config.DEFAULTS)
    monkeypatch.setattr(config, 'load_settings', lambda: settings)
    monkeypatch.setattr(MainWindow, '_silent_update_check', lambda self: None)
    monkeypatch.setattr(archive_config, 'APPDATA', tmp_path)
    monkeypatch.setattr(archive_config, 'CONFIG_PATH', tmp_path / 'archive.json')
    monkeypatch.setattr(archive_ui, 'DB_PATH', tmp_path / 'arjif_v2.db')
    monkeypatch.setattr(archive_ui, 'CACHE_DIR', tmp_path / 'cache')
    monkeypatch.setattr(archive_ui, 'cleanup_stale_cache', lambda *args: None)
    win = MainWindow()
    win.home_page.card_archive.clicked.emit()
    page = win.archive_page

    assert page is win.stack.currentWidget()
    assert not page.isWindow()
    key_file = tmp_path / 'chosen.txt'
    settings['key_file'] = str(key_file)
    assert page._key_file() == str(key_file)
    win._go_home()
    assert win.stack.currentWidget() is win.home_page
    win.home_page.card_archive.clicked.emit()
    assert win.stack.currentWidget() is page
