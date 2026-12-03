# -*- coding: utf-8 -*-
"""النافذة الرئيسية: شريط علوي بهوية النهج + ثلاث صفحات (بداية/تقدم/مراجعة)."""
import os
import threading
import time
from concurrent.futures import Future, InvalidStateError
from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                               QLabel, QToolButton, QStackedWidget)
from PySide6.QtGui import QPixmap
from PySide6.QtCore import Qt, QTimer
from .app import APP_DIR

from core.version import VERSION
TITLE = f'Nhj AL-Basra — تحالف النهج الوطني (الإصدار {VERSION})'


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.resize(1100, 750)
        root = QWidget(); self.setCentralWidget(root)
        lay = QVBoxLayout(root); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        lay.addWidget(self._topbar())
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.worker = None
        self._register_workers = set()
        self._register_resume = None
        self._last_images = []
        self._build_pages()
        self.btn_settings.clicked.connect(self._open_settings)
        self._start_share_service()
        self._maybe_restore_session()
        self._silent_update_check()

    def _silent_update_check(self):
        """فحص صامت عند الإقلاع + دورياً كل نصف ساعة والبرنامج مفتوح —
        فيصل التحديث دون الحاجة لإغلاق البرنامج وإعادة فتحه."""
        self._upd_busy = False
        self._initial_update_timer = QTimer(self)
        self._initial_update_timer.setSingleShot(True)
        self._initial_update_timer.timeout.connect(self._run_update_check)
        self._initial_update_timer.start(750)
        self._upd_timer = QTimer(self)
        self._upd_timer.setInterval(30 * 60 * 1000)     # كل 30 دقيقة
        self._upd_timer.timeout.connect(self._run_update_check)
        self._upd_timer.start()

    def update_block_reason(self):
        from . import session

        if self.stack.currentWidget() is self.progress_page or any(
            worker.isRunning() for worker in self._register_workers
        ):
            return 'انتظر انتهاء العمل الجاري في سجل الصادر.'
        if self.stack.currentWidget() is self.review_page and session.load(session.DEFAULT_PATH):
            return 'أكمل مراجعة سجل الصادر قبل تثبيت التحديث.'
        if self.text_page.busy() or not self.text_page.txt.document().isEmpty() or not self.text_page.draft.document().isEmpty():
            return 'احفظ النص أو المسودة التي تحتاجها، ثم اختر «صور جديدة» قبل تثبيت التحديث.'
        if self.archive_page is not None and (
            self.archive_page.busy() or self.stack.currentWidget() is self.archive_page
        ):
            return 'أكمل عملك في أرشيف النهج ثم عد إلى الشاشة الرئيسية.'
        if not self._share_result.done():
            return 'انتظر اكتمال تهيئة خدمة المشاركة.'
        if self.share_service is not None and (
            self.sharing_page.busy() or self.stack.currentWidget() is self.sharing_page
        ):
            return 'أكمل مشاركة الملفات ثم عد إلى الشاشة الرئيسية.'
        return ''

    def _run_update_check(self):
        from core import config
        url = config.manifest_url(self.settings)
        if not url or self._upd_busy or self.update_block_reason():
            return
        from .update_flow import CheckWorker, offer_update
        self._upd_busy = True
        self._upd_worker = CheckWorker(url)
        def _on_found(info):
            self._upd_busy = False
            if not self.update_block_reason():
                offer_update(self, info)
        from .update_flow import log_update
        self._upd_worker.found.connect(_on_found)

        def _on_none():
            self._upd_busy = False
            log_update('الفحص الصامت: لا يوجد أحدث')

        def _on_failed(e):
            self._upd_busy = False
            # كان يُبتلع بصمت تام — الآن يُسجَّل ليمكن تشخيصه لاحقاً
            log_update('الفحص الصامت فشل | المصدر: %s | %s'
                       % (url, str(e).replace('\n', ' | ')))

        self._upd_worker.none_found.connect(_on_none)
        self._upd_worker.failed.connect(_on_failed)
        self._upd_worker.start()

    def _open_settings(self):
        from .dialogs.settings_dialog import SettingsDialog
        SettingsDialog(self.settings, self).exec()
        self.start_page._refresh()
        if self.archive_page is not None:
            self.archive_page.refresh_extraction_label()

    def _maybe_restore_session(self):
        from PySide6.QtWidgets import QMessageBox
        from . import session
        data = session.load(session.DEFAULT_PATH)
        if not data:
            return
        n = len(data['result'].get('rows', []))
        btn = QMessageBox.question(
            self, 'جلسة سابقة',
            f'لديك جلسة لم تُصدَّر ({n} صفاً) من {data.get("time", "")} — استكمالها؟')
        if btn == QMessageBox.StandardButton.Yes:
            self._last_images = [p for p in data.get('images', []) if os.path.exists(p)]
            self.review_page.load_result(data['result'], self._last_images)
            self.stack.setCurrentWidget(self.review_page)
        else:
            session.clear(session.DEFAULT_PATH)

    def closeEvent(self, event):
        from PySide6.QtWidgets import QMessageBox
        from . import session
        update_worker = getattr(self, '_upd_worker', None)
        if update_worker is not None and update_worker.isRunning():
            event.ignore()
            QMessageBox.information(self, 'التحديث', 'انتظر انتهاء فحص التحديث قبل إغلاق البرنامج.')
            return
        if any(worker.isRunning() for worker in self._register_workers):
            event.ignore()
            QMessageBox.information(self, 'عملية جارية', 'انتظر اكتمال العمل الجاري في سجل الصادر.')
            return
        if self.text_page.busy():
            event.ignore()
            QMessageBox.information(self, 'عملية جارية', 'انتظر اكتمال العملية الجارية في أداة استخراج النصوص.')
            return
        if self.archive_page is not None and self.archive_page.busy():
            event.ignore()
            QMessageBox.information(self, 'عملية جارية', 'انتظر اكتمال العملية الجارية في أرشيف النهج.')
            return
        if (self.stack.currentWidget() is self.review_page
                and session.load(session.DEFAULT_PATH) is not None):
            btn = QMessageBox.question(
                self, 'إغلاق',
                'المراجعة غير مصدَّرة (محفوظة تلقائياً وستُعرض عند الفتح القادم) — إغلاق؟')
            if btn != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if self.share_service is not None and self.sharing_page.busy():
            event.ignore()
            QMessageBox.information(self, 'المشاركة', 'انتظر انتهاء العمل الجاري في مشاركة الملفات.')
            return
        if getattr(self, '_closing_for_update', False) and self._share_result.done() and not self._share_result.cancelled():
            service = self._share_result.result() if self._share_result.exception() is None else None
            activity = getattr(getattr(service, 'server', None), 'transfer_activity', None)
            if activity is not None and not activity.reserve_shutdown():
                event.ignore()
                QMessageBox.information(self, 'المشاركة', 'انتظر انتهاء تنزيل الزميل قبل تثبيت التحديث.')
                return
        self._share_timer.stop()
        if not self._share_result.cancel() and self._share_result.exception() is None:
            self._share_result.result().stop()
        if hasattr(self, '_initial_update_timer'):
            self._initial_update_timer.stop()
            self._upd_timer.stop()
        event.accept()

    def _topbar(self):
        bar = QWidget(); bar.setObjectName('topbar'); bar.setFixedHeight(58)
        h = QHBoxLayout(bar); h.setContentsMargins(16, 6, 16, 6)
        logo = QLabel()
        pix = QPixmap(os.path.join(APP_DIR, 'assets', 'logo.png'))
        if not pix.isNull():
            logo.setPixmap(pix.scaledToHeight(42, Qt.SmoothTransformation))
        h.addWidget(logo)
        h.addWidget(QLabel('Nhj AL-Basra — تحالف النهج الوطني'))
        ver = QLabel(f'الإصدار {VERSION}'); ver.setObjectName('version')
        h.addWidget(ver)
        h.addStretch(1)
        self.btn_home = QToolButton(); self.btn_home.setText('الرئيسية')
        h.addWidget(self.btn_home)
        self.btn_settings = QToolButton(); self.btn_settings.setText('الإعدادات')
        h.addWidget(self.btn_settings)
        return bar

    def _make_share_service(self, config):
        """يقرّر مصدر المشاركة: خدمة خلفية (عميل) إن كانت تعمل أو وضع الخلفية مفعّل،
        وإلا خدمة داخل التطبيق. الهوية ثابتة فلا يظهر الجهاز مرّتين."""
        from core.sharing.daemon import is_running
        from core.sharing.daemon_client import DaemonClient
        from core.sharing.service import ShareService
        if is_running():
            return DaemonClient()
        if config.background_share(self.settings):
            from core import autostart
            if autostart.spawn_daemon():
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if is_running(timeout=0.1):
                        return DaemonClient()
                    time.sleep(0.25)
            # تعذّر تشغيل الخدمة ⟵ عُد للوضع الداخلي حتى لا تتعطّل المشاركة
        svc = ShareService(config.APP_DIR,
                           lambda: config.device_name(self.settings),
                           device_id=config.device_id())
        try:
            svc.start()
        except Exception:
            pass
        return svc

    def _start_share_service(self):
        from core import config

        result = self._share_result = Future()

        def initialize():
            try:
                service = self._make_share_service(config)
            except Exception as error:
                try:
                    result.set_exception(error)
                except InvalidStateError:
                    pass
            else:
                try:
                    result.set_result(service)
                except InvalidStateError:
                    service.stop()

        threading.Thread(target=initialize, name='sharing-startup', daemon=True).start()

    def _open_sharing_page(self):
        if self.share_service is not None:
            self.stack.setCurrentWidget(self.sharing_page)
            return
        self.stack.setCurrentWidget(self.sharing_page)
        if self._share_result.done():
            self._finish_sharing_page()
        else:
            self._share_timer.start()

    def _finish_sharing_page(self):
        if not self._share_result.done():
            return
        self._share_timer.stop()
        if self.stack.currentWidget() is not self.sharing_page:
            return
        if self._share_result.exception() is not None:
            self._share_status.setText('تعذّر تشغيل مشاركة الملفات.')
            return

        from .sharing_page import SharingPage

        placeholder = self.sharing_page
        self.share_service = self._share_result.result()
        self.sharing_page = SharingPage(self.share_service)
        self.stack.addWidget(self.sharing_page)
        self.stack.setCurrentWidget(self.sharing_page)
        self.stack.removeWidget(placeholder)
        placeholder.deleteLater()

    def _build_pages(self):
        from core import config
        self.settings = config.load_settings()
        from .home_page import HomePage
        from .start_page import StartPage
        from .progress_page import ProgressPage
        from .text_page import TextPage
        self.home_page = HomePage()
        self.start_page = StartPage(self.settings)
        self.progress_page = ProgressPage()
        self.text_page = TextPage()
        self.archive_page = None
        self.share_service = None
        self.sharing_page = QWidget()
        placeholder_layout = QVBoxLayout(self.sharing_page)
        self._share_status = QLabel('جارٍ تشغيل مشاركة الملفات…')
        self._share_status.setAlignment(Qt.AlignCenter)
        placeholder_layout.addWidget(self._share_status)
        self._share_timer = QTimer(self)
        self._share_timer.setInterval(100)
        self._share_timer.timeout.connect(self._finish_sharing_page)
        self.stack.addWidget(self.home_page)
        self.stack.addWidget(self.start_page)
        self.stack.addWidget(self.progress_page)
        self.stack.addWidget(self.text_page)
        self.stack.addWidget(self.sharing_page)
        self.home_page.featureRequested.connect(self._open_feature)
        self.btn_home.clicked.connect(self._go_home)
        self.stack.currentChanged.connect(
            lambda _: self.btn_home.setVisible(self.stack.currentWidget() is not self.home_page))
        self.btn_home.hide()
        from .review_page import ReviewPage
        self.review_page = ReviewPage()
        self.stack.addWidget(self.review_page)
        self.start_page.startRequested.connect(self._start_extract)
        self.progress_page.cancelRequested.connect(self._cancel_extract)
        self.review_page.changed.connect(self._autosave)
        self.review_page.phonesRequested.connect(self._open_phones)
        self.review_page.exportRequested.connect(self._do_export)
        self.review_page.backRequested.connect(self._back_to_start)

    def _open_feature(self, name):
        if name == 'share':
            self._open_sharing_page()
            return
        if name == 'archive':
            from core import config
            from arjif_archive.ui.main_window import ArchivePage
            if self.archive_page is None:
                self.archive_page = ArchivePage(
                    key_file=lambda: config.get_key_file(self.settings),
                    models=lambda: config.raw_ocr_models(self.settings),
                )
                self.stack.addWidget(self.archive_page)
            self.archive_page.refresh_extraction_label()
            self.stack.setCurrentWidget(self.archive_page)
            return
        page = self.text_page if name == 'text' else self.start_page
        self.stack.setCurrentWidget(page)

    def _go_home(self):
        from PySide6.QtWidgets import QMessageBox
        from . import session
        cur = self.stack.currentWidget()
        if cur is self.progress_page or (cur is self.text_page and self.text_page.busy()):
            QMessageBox.information(self, 'انتظر', 'ثمة استخراج جارٍ — أوقفه أولاً أو انتظر اكتماله.')
            return
        if cur is self.review_page and session.load(session.DEFAULT_PATH) is not None:
            btn = QMessageBox.question(
                self, 'الرئيسية',
                'المراجعة غير مصدَّرة — ستبقى محفوظة ويُعرض استكمالها عند فتح البرنامج.\nالعودة للرئيسية؟')
            if btn != QMessageBox.StandardButton.Yes:
                return
        self.stack.setCurrentWidget(self.home_page)

    def _back_to_start(self):
        from PySide6.QtWidgets import QMessageBox
        from . import session
        if session.load(session.DEFAULT_PATH) is not None:
            btn = QMessageBox.question(
                self, 'عملية جديدة',
                'المراجعة الحالية غير مصدَّرة — ستبقى محفوظة، لكنها ستُستبدل إذا أكملت استخراجاً جديداً.\n'
                'البدء بعملية جديدة الآن؟')
            if btn != QMessageBox.StandardButton.Yes:
                return
        self.stack.setCurrentWidget(self.start_page)
        if self.worker is not None:
            self.worker.stop()
        self.worker = None
        self._register_resume = None
        self._last_images = []

    def _do_export(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from core.excel_export import export
        from core.corrections import to_western_digits
        from . import logic, session
        rows = self.review_page.current_rows()
        res = self.review_page.result
        # اقتراحات هواتف لم تُراجع: صفّها ما زال بلا خانات هاتف
        left = [s for s in res.get('phone_suggestions', [])
                if isinstance(s.get('row'), int) and 0 <= s['row'] < len(rows)
                and not to_western_digits(rows[s['row']].get('رقم الهاتف', ''))]
        if left:
            btn = QMessageBox.question(
                self, 'تنبيه',
                f'توجد {len(left)} اقتراحات هواتف لم تُؤكد — تصدير على أي حال؟')
            if btn != QMessageBox.StandardButton.Yes:
                return
        path, _ = QFileDialog.getSaveFileName(self, 'حفظ السجل',
                                              logic.export_filename(rows),
                                              'Excel (*.xlsx)')
        if not path:
            return
        try:
            export(path, res['headers'], rows, colors=res['colors'], source_col=False)
        except PermissionError:
            QMessageBox.warning(self, 'الملف مفتوح',
                                'أغلق الملف في Excel ثم أعد المحاولة.')
            return
        session.clear(session.DEFAULT_PATH)
        if self.worker is not None:
            self.worker.stop()
            self.worker = None
        box = QMessageBox(self)
        box.setWindowTitle('تم التصدير')
        box.setText('تم حفظ السجل بنجاح.')
        b_file = box.addButton('فتح الملف', QMessageBox.ButtonRole.AcceptRole)
        b_dir = box.addButton('فتح المجلد', QMessageBox.ButtonRole.ActionRole)
        box.addButton('إغلاق', QMessageBox.ButtonRole.RejectRole)
        box.exec()
        import subprocess
        if box.clickedButton() is b_file:
            os.startfile(path)
        elif box.clickedButton() is b_dir:
            subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])

    def _open_phones(self):
        from .dialogs.phones_dialog import PhonesDialog
        sugs = self.review_page.result.get('phone_suggestions', [])
        dlg = PhonesDialog(sugs, self.settings.get('word_folder'), self)
        dlg.accepted_one.connect(
            lambda row, phone: self.review_page.set_cell(row, 'رقم الهاتف',
                                                         phone, color_key='word'))
        dlg.exec()

    def _start_extract(self, images, paths):
        from .worker import ExtractWorker
        if self.worker is not None:
            self.worker.stop()
        fingerprint = []
        for path in (*images, paths['reference'], paths['prev_register'], paths['word_folder']):
            try:
                stat = os.stat(path) if path else None
            except OSError:
                stat = None
            fingerprint.append((path, stat.st_size, stat.st_mtime_ns) if stat else (path,))
        fingerprint = tuple(fingerprint)
        if self._register_resume is None or self._register_resume[0] != fingerprint:
            self._register_resume = (fingerprint, {})
        worker = ExtractWorker(images, paths['reference'], paths['prev_register'], paths['word_folder'])
        worker.page_results = self._register_resume[1]
        self.worker = worker
        self._register_workers.add(worker)
        worker.progressed.connect(self._extract_progress)
        worker.finished_ok.connect(self._extract_done)
        worker.phones_ready.connect(self._phones_ready)
        worker.failed.connect(self._extract_failed)
        worker.finished.connect(self._register_worker_finished)
        self.progress_page.set_status('جاري التحضير...')
        self.progress_page.start_clock()
        self.stack.setCurrentWidget(self.progress_page)
        self.worker.start()

    def _extract_progress(self, message):
        if self.sender() is self.worker:
            self.progress_page.set_status(message)

    def _register_worker_finished(self):
        worker = self.sender()
        self._register_workers.discard(worker)
        if worker is self.worker:
            self.worker = None
        worker.deleteLater()

    def _cancel_extract(self):
        if self.worker:
            self.worker.stop()
            self.progress_page.set_status('جاري الإيقاف...')

    def _extract_done(self, res):
        if self.sender() is not self.worker or self.worker is None:
            return
        self._register_resume = None
        self.progress_page.stop_clock()
        self._last_images = list(self.worker.images)
        self.review_page.load_result(res, self._last_images)
        self.stack.setCurrentWidget(self.review_page)
        self._autosave()

    def _phones_ready(self, sugs):
        if self.sender() is self.worker and self.stack.currentWidget() is self.review_page:
            count = self.review_page.table.rowCount()
            self.review_page.set_phone_suggestions(
                [item for item in sugs if isinstance(item.get('row'), int) and 0 <= item['row'] < count]
            )

    def _autosave(self):
        from . import session
        if self.review_page.result is None:
            return
        res = dict(self.review_page.result)
        res['rows'] = self.review_page.current_rows()
        session.save(session.DEFAULT_PATH, res, self._last_images)

    def _extract_failed(self, err):
        if self.sender() is not self.worker or self.worker is None:
            return
        from PySide6.QtWidgets import QMessageBox
        self.progress_page.stop_clock()
        self.stack.setCurrentWidget(self.start_page)
        if err == 'CANCELLED':
            return
        msg = 'تعذر الاستخراج الآن — أعد المحاولة لاحقاً.'
        if err.startswith(('اختر ملف مفتاح', 'تعذّرت قراءة ملف مفتاح', 'الملف المختار', 'ضع مفتاحًا')):
            msg = err
        if '429' in err:
            msg = 'انتهت حصة اليوم لكل النماذج — أعد المحاولة غداً.'
        if 'URLError' in err or 'ConnectionReset' in err or 'getaddrinfo' in err:
            msg = 'لا يوجد اتصال بالإنترنت — تحقق من الشبكة ثم أعد المحاولة.'
        saved = len(self.worker.page_results)
        if saved:
            msg += f' تم الاحتفاظ بنتائج {saved} صفحة لهذه الدفعة. اضغط بدء الاستخراج مجددًا لمتابعة الصفحات المتبقية.'
        QMessageBox.warning(self, 'خطأ', msg)
