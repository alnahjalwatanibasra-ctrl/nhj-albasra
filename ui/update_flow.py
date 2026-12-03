# -*- coding: utf-8 -*-
"""تدفق التحديث في الواجهة: فحص بالخلفية ⟵ سؤال ⟵ تنزيل بتقدم ⟵ استبدال وإعادة تشغيل."""
import os
import sys
from PySide6.QtCore import QEventLoop, QThread, Signal, Qt
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QApplication
from core import updater, config
from core.version import VERSION


def log_update(line):
    """يسجّل نتيجة كل فحص في %APPDATA%\\Nhj AL-Basra\\update_log.txt —
    الفشل الصامت كان يخفي السبب ويجعل التشخيص عن بُعد شبه مستحيل."""
    try:
        import time
        p = os.path.join(config.APP_DIR, 'update_log.txt')
        with open(p, 'a', encoding='utf-8') as f:
            f.write('[%s] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), line))
    except Exception:
        pass


def update_log_path():
    return os.path.join(config.APP_DIR, 'update_log.txt')


class CheckWorker(QThread):
    found = Signal(dict)
    none_found = Signal()
    failed = Signal(str)

    def __init__(self, manifest_url):
        super().__init__()
        self.manifest_url = manifest_url

    def run(self):
        try:
            info = updater.check(self.manifest_url, VERSION)
            if info:
                self.found.emit(info)
            else:
                self.none_found.emit()
        except Exception as e:
            self.failed.emit(str(e))


class DownloadWorker(QThread):
    progressed = Signal(int)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        try:
            self.done.emit(updater.download(self.url, progress=self.progressed.emit))
        except Exception as e:
            self.failed.emit(str(e))


def _close_host(parent):
    host = parent
    while host is not None and not callable(getattr(host, 'update_block_reason', None)):
        host = host.parentWidget()
    return host


def _update_blocked(parent, host):
    reason = host.update_block_reason() if host is not None else ''
    if reason:
        QMessageBox.information(parent, 'التحديث', reason)
    return bool(reason)


def _run_worker(parent, worker, label, progress=False):
    loop = QEventLoop()
    dlg = QProgressDialog(label, None, 0, 100 if progress else 0, parent)
    dlg.setWindowTitle('التحديث')
    dlg.setWindowFlag(Qt.WindowCloseButtonHint, False)
    dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
    dlg.setCancelButton(None)
    dlg.setMinimumDuration(0)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    if progress:
        def on_progress(value):
            maximum = 100 if value >= 0 else 0
            if dlg.maximum() != maximum:
                dlg.setMaximum(maximum)
            if value >= 0:
                dlg.setValue(value)
        worker.progressed.connect(on_progress)
    worker.finished.connect(loop.quit)
    dlg.show()
    worker.start()
    loop.exec()
    dlg.close()
    worker.wait()


def _remove_download(path):
    try:
        os.remove(path)
    except OSError:
        pass


def offer_update(parent, info):
    """يعرض التحديث ويقوده حتى إعادة التشغيل. يعيد True إن بدأ التثبيت."""
    host = _close_host(parent)
    if _update_blocked(parent, host):
        return False
    if getattr(host, '_update_offer_open', False):
        return False
    if host is not None:
        host._update_offer_open = True
    try:
        return _offer_update(parent, host, info)
    finally:
        if host is not None:
            host._update_offer_open = False


def _offer_update(parent, host, info):
    notes = ('\n\nالجديد:\n' + info['notes']) if info.get('notes') else ''
    btn = QMessageBox.question(
        parent, 'تحديث متوفر',
        f'يتوفر إصدار أحدث ({info["version"]}) — إصدارك الحالي {VERSION}.{notes}\n\n'
        'تنزيل التحديث وتثبيته الآن؟ (سيُغلق التطبيق ويُعاد فتحه وحده)')
    if btn != QMessageBox.StandardButton.Yes:
        return False
    if _update_blocked(parent, host):
        return False
    w = DownloadWorker(info['url'])
    state = {}
    def _on_done(path):
        state['path'] = path
    def _on_failed(err):
        state['err'] = err
    w.done.connect(_on_done)
    w.failed.connect(_on_failed)
    _run_worker(parent, w, 'جارٍ تنزيل التحديث…', progress=True)
    if 'path' not in state:
        error = state.get('err', 'لم يكتمل التنزيل.')
        log_update('فشل تنزيل التحديث | ' + error)
        QMessageBox.warning(parent, 'التحديث',
                            'تعذّر تنزيل التحديث.\n' + error)
        return False
    if _update_blocked(parent, host):
        _remove_download(state['path'])
        return False
    if not getattr(sys, 'frozen', False):
        QMessageBox.information(parent, 'التحديث',
                                'نُزّل الملف الجديد:\n%s\n(الاستبدال الذاتي يعمل في نسخة exe فقط)'
                                % state['path'])
        return False
    owner = host or parent

    def close_for_update():
        owner._closing_for_update = True
        try:
            return owner.close()
        finally:
            owner._closing_for_update = False

    try:
        if not updater.apply_and_restart(state['path'], close_for_update, update_log_path()):
            log_update('أُلغي التحديث قبل إغلاق التطبيق.')
            return False
    except Exception as e:
        _remove_download(state['path'])
        log_update('تعذّر تشغيل مثبّت التحديث | ' + str(e))
        QMessageBox.warning(parent, 'التحديث', 'تعذّر تثبيت التحديث.\n' + str(e))
        return False
    QApplication.quit()
    return True


def manual_check(parent):
    """Check with the event loop running so Windows keeps the app responsive."""
    url = config.manifest_url()
    if not url:
        QMessageBox.information(parent, 'التحديثات', 'رابط التحديثات غير متاح.')
        return
    state = {}
    worker = CheckWorker(url)
    worker.found.connect(lambda result: state.update(info=result))
    worker.failed.connect(lambda error: state.update(err=error))
    _run_worker(parent, worker, 'جارٍ فحص التحديثات…')
    info, err = state.get('info'), state.get('err')
    if err is not None:
        # نُظهر الخطأ الحقيقي وتقرير كل محاولة — الرسالة العامة السابقة
        # («تحقق من الإنترنت») كانت تُخفي السبب فيستحيل التشخيص
        log_update('فشل الفحص | المصدر: %s | %s' % (url, err.replace('\n', ' | ')))
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle('التحديثات')
        box.setText('تعذّر فحص التحديثات.')
        box.setInformativeText('اضغط «Show Details» لعرض السبب الدقيق، '
                               'وأرسله للمطوّر إن تكرّر.')
        box.setDetailedText('مصدر التحديث:\n%s\n\nالتفاصيل:\n%s\n\nسجل الفحص:\n%s'
                            % (url, err, update_log_path()))
        box.exec()
    elif info:
        log_update('وُجد إصدار أحدث: %s (الحالي %s)' % (info['version'], VERSION))
        offer_update(parent, info)
    else:
        log_update('الفحص ناجح — أحدث إصدار (%s)' % VERSION)
        QMessageBox.information(parent, 'التحديثات',
                                f'أنت على أحدث إصدار ({VERSION}) ✓')
