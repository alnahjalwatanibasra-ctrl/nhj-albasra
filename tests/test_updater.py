# -*- coding: utf-8 -*-
"""آلية التحديث التلقائي عبر GitHub Releases: مقارنة الإصدارات والفحص."""
import base64
import io
import json
import os
import subprocess
from pathlib import Path
import pytest
from core import updater


def test_parse_ver():
    assert updater.parse_ver('1.4') == (1, 4, 0)
    assert updater.parse_ver('2.0.3') == (2, 0, 3)
    assert updater.parse_ver('') == (0, 0, 0)
    assert updater.parse_ver('1.10') > updater.parse_ver('1.9')


def test_no_drive_legacy_remains():
    """GitHub هو المصدر الوحيد — لا تُعِد أي تحويل لروابط درايف."""
    assert not hasattr(updater, 'gdrive_direct')
    assert 'drive.google' not in open(updater.__file__, encoding='utf-8').read()


def _mock_manifest(monkeypatch, payload):
    monkeypatch.setattr(updater.urllib.request, 'urlopen',
                        lambda req, timeout=30: io.BytesIO(json.dumps(payload).encode()))


def test_check_newer_found(monkeypatch):
    _mock_manifest(monkeypatch, {'version': '9.9', 'url': 'http://x/app.exe', 'notes': 'جديد'})
    info = updater.check('http://x/version.json', '1.4')
    assert info['version'] == '9.9' and info['notes'] == 'جديد'


def test_check_same_or_older_none(monkeypatch):
    _mock_manifest(monkeypatch, {'version': '1.4', 'url': 'http://x/app.exe'})
    assert updater.check('http://x/version.json', '1.4') is None
    _mock_manifest(monkeypatch, {'version': '1.3', 'url': 'http://x/app.exe'})
    assert updater.check('http://x/version.json', '1.4') is None


def test_apply_refuses_outside_frozen(tmp_path):
    with pytest.raises(RuntimeError):
        updater.apply_and_restart(str(tmp_path / 'new.exe'), lambda: True, tmp_path / 'log.txt')


@pytest.mark.parametrize('close_accepted', [False, True])
def test_installer_waits_until_application_accepts_close(tmp_path, monkeypatch, close_accepted):
    class Instructions(io.BytesIO):
        def close(self):
            self.written = self.getvalue()
            super().close()

    instructions = Instructions()
    monkeypatch.setattr(updater.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(updater.sys, 'executable', str(tmp_path / 'نهج البصرة %1.exe'))
    monkeypatch.setenv('_PYI_APPLICATION_HOME_DIR', 'old-extraction')

    class FakeProcess:
        stdin = instructions

    def popen(args, **kwargs):
        assert args[-2] == '-EncodedCommand'
        decoded = base64.b64decode(args[-1]).decode('utf-16le')
        assert decoded == updater._INSTALL_SCRIPT
        assert kwargs['env']['NHJ_UPDATE_TARGET'] == updater.sys.executable
        assert '_PYI_APPLICATION_HOME_DIR' not in kwargs['env']
        return FakeProcess()

    def close():
        assert instructions.getvalue() == b''
        return close_accepted

    monkeypatch.setattr(updater.subprocess, 'Popen', popen)
    result = updater.apply_and_restart(tmp_path / 'new.exe', close, tmp_path / 'log.txt')
    assert result == close_accepted
    assert instructions.written == (b'install\n' if close_accepted else b'')


@pytest.mark.skipif(os.name != 'nt', reason='الاستبدال يستخدم PowerShell ونظام ملفات Windows')
@pytest.mark.parametrize('allow, launch_fails', [(False, False), (True, False), (True, True)])
def test_windows_installer_replaces_or_rolls_back_local_fixture(tmp_path, allow, launch_fails):
    import socket

    powershell = (Path(os.environ['SystemRoot']) / 'System32' / 'WindowsPowerShell'
                  / 'v1.0' / 'powershell.exe')
    if not powershell.is_file():
        pytest.skip('Windows PowerShell is unavailable')

    original = tmp_path / 'نهج البصرة %1 (اختبار).exe'
    source = tmp_path / 'new.exe'
    log = tmp_path / 'update_log.txt'
    original.write_bytes(b'previous application')
    source.write_bytes(b'updated application')
    script = updater._INSTALL_SCRIPT
    message_start = script.index('    Add-Type -AssemblyName System.Windows.Forms')
    message_end = script.index('    exit 1', message_start)
    script = script[:message_start] + script[message_end:]
    stub = "function Start-Process($FilePath) { "
    if launch_fails:
        stub += "if ([IO.File]::ReadAllText($FilePath) -eq 'updated application') { throw 'test failure' }; "
    script = stub + "}\n" + script

    with socket.socket() as reserved_port:
        reserved_port.bind(('127.0.0.1', 0))
        port = reserved_port.getsockname()[1]
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive',
             '-EncodedCommand', base64.b64encode(script.encode('utf-16le')).decode('ascii')],
            input=b'install\n' if allow else b'',
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            env={
                **os.environ, 'NHJ_UPDATE_SOURCE': str(source),
                'NHJ_UPDATE_TARGET': str(original), 'NHJ_UPDATE_LOG': str(log),
                'NHJ_UPDATE_GUI_PID': '2147483647',
                'NHJ_UPDATE_CONTROL': f'http://127.0.0.1:{port}/stop-for-update',
            },
            timeout=15,
        )
    assert result.returncode == int(launch_fails), result.stderr
    assert original.read_bytes() == (b'updated application' if allow and not launch_fails
                                     else b'previous application')
    assert source.exists() is launch_fails
    assert not list(tmp_path.glob('*.update*'))
    assert log.exists() is allow
    if launch_fails:
        assert 'test failure' in log.read_text(encoding='utf-8-sig')


def test_update_rechecks_owner_before_install(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QMessageBox
    from ui import update_flow

    app = QApplication.instance() or QApplication([])
    host = QMainWindow()
    origin = QDialog(host)
    reasons = iter(('', '', 'هناك مسودة مفتوحة.'))
    host.update_block_reason = lambda: next(reasons)
    downloaded = tmp_path / 'new.exe'
    downloaded.write_bytes(b'fixture')
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    messages = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: messages.append(args[-1]))
    monkeypatch.setattr(updater, 'download', lambda url, progress: str(downloaded))
    monkeypatch.setattr(updater.sys, 'frozen', True, raising=False)

    def unexpected_install(*args):
        pytest.fail('The installer ran while a draft was open')

    monkeypatch.setattr(updater, 'apply_and_restart', unexpected_install)
    assert not update_flow.offer_update(origin, {'version': '9.9', 'url': 'test'})
    assert messages == ['هناك مسودة مفتوحة.']
    assert not downloaded.exists()


def test_settings_check_and_show_update_log_stay_inside_app(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPlainTextEdit, QPushButton
    from core import config
    from ui.dialogs.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(config, 'APP_DIR', str(tmp_path))
    monkeypatch.setattr(config, 'SETTINGS_PATH', str(tmp_path / 'settings.json'))
    monkeypatch.setattr(updater, 'check', lambda *args: None)
    messages = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: messages.append(args[-1]))

    views = []

    def inspect_log_dialog(dialog):
        log_view = dialog.findChild(QPlainTextEdit)
        assert dialog.windowTitle() == 'سجل التحديث'
        assert log_view.isReadOnly()
        views.append(log_view.toPlainText())

    monkeypatch.setattr(QDialog, 'exec', inspect_log_dialog)

    def forbid_external_editor(*args):
        pytest.fail('Update settings opened an external editor')

    monkeypatch.setattr(os, 'startfile', forbid_external_editor, raising=False)
    settings = SettingsDialog(config.load_settings())
    buttons = {button.text(): button for button in settings.findChildren(QPushButton)}
    check = buttons['فحص التحديثات الآن']
    show_log = buttons['عرض سجل التحديث']
    assert not show_log.autoDefault()

    show_log.click()
    assert 'لا يوجد سجل' in messages[-1]
    check.click()
    assert 'أحدث إصدار' in messages[-1]
    assert not views
    show_log.click()
    assert len(views) == 1 and 'الفحص ناجح' in views[0]
