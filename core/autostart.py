# -*- coding: utf-8 -*-
"""تسجيل خدمة المشاركة الخلفية في بدء تشغيل ويندوز (مفتاح Run لهذا المستخدم).
اختياري وقابل للإلغاء؛ يعمل في نسخة exe فقط."""
import os, sys

_RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
_APP_NAME = 'NhjALBasraShare'


def daemon_command():
    """الأمر الذي يُشغّل الخدمة الخلفية (الـ exe نفسه مع علم --share-daemon)."""
    exe = sys.executable
    if getattr(sys, 'frozen', False):
        return f'"{exe}" --share-daemon'
    # تطويراً: بايثون + run_app.py
    script = os.path.join(os.getcwd(), 'run_app.py')
    return f'"{exe}" "{script}" --share-daemon'


def set_autostart(enabled):
    """يضيف/يزيل تسجيل الإقلاع. يعيد True عند النجاح."""
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, _APP_NAME, 0, winreg.REG_SZ, daemon_command())
            else:
                try:
                    winreg.DeleteValue(k, _APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def is_autostart():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.QueryValueEx(k, _APP_NAME)
        return True
    except (ImportError, OSError):
        return False


def spawn_daemon():
    """يشغّل الخدمة الخلفية كعملية مستقلة (بلا نافذة)."""
    import subprocess
    exe = sys.executable
    if getattr(sys, 'frozen', False):
        args = [exe, '--share-daemon']
    else:
        args = [exe, os.path.join(os.getcwd(), 'run_app.py'), '--share-daemon']
    flags = 0
    if os.name == 'nt':
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | \
                getattr(subprocess, 'DETACHED_PROCESS', 0)
    try:
        subprocess.Popen(args, close_fds=True, creationflags=flags)
        return True
    except Exception:
        return False
