# -*- coding: utf-8 -*-
"""عام: المفتاح + فحص الاتصال. متقدم (مطوي): الاستبدالات، النماذج، مفردات المرجع."""
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QDialogButtonBox, QGroupBox, QCheckBox, QPlainTextEdit,
                               QMessageBox, QLineEdit, QFileDialog)


class KeyCheckWorker(QThread):
    checked = Signal(bool, str)

    def __init__(self, connection):
        super().__init__()
        self.connection = connection

    def run(self):
        from core import document_provider

        target = self.connection
        try:
            if target.provider == 'google':
                request = Request('https://generativelanguage.googleapis.com/v1beta/models?pageSize=1',
                                  headers={'x-goog-api-key': target.key})
                with urlopen(request, timeout=12):
                    pass
            else:
                result = document_provider.complete(target, 'اكتب نعم في الحقل text.',
                                                    'هذا فحص اتصال فقط.', document_provider._OCR_SCHEMA)
                if not result.get('text'):
                    raise ValueError('رد فارغ')
        except HTTPError as exc:
            self.checked.emit(False, f'تعذّر التحقق من المفتاح (HTTP {exc.code}).')
        except (OSError, RuntimeError, ValueError):
            self.checked.emit(False, f'تعذّر استخدام خدمة {target.label} بهذا المفتاح.')
        else:
            self.checked.emit(True, f'تم الاتصال بخدمة {target.label} باستخدام ملف المفتاح المختار.')


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle('الإعدادات')
        self.resize(500, 480)
        from core import config
        self._saved_settings = settings
        self.settings = dict(settings)
        self._key_file = config.get_key_file(settings)
        self._key_check = None
        v = QVBoxLayout(self)

        g1 = QGroupBox('عام'); v1 = QVBoxLayout(g1)
        r = QHBoxLayout()
        self.lbl_key = QLabel()
        self.lbl_key.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_key.setWordWrap(True)
        self.btn_key = QPushButton('اختيار ملف المفتاح…')
        self.btn_key.setObjectName('ghost')
        self.btn_key.clicked.connect(self._change_key)
        r.addWidget(self.lbl_key, 1)
        r.addWidget(self.btn_key)
        v1.addLayout(r)
        self.btn_check = QPushButton('فحص اتصال المزوّد')
        self.btn_check.setObjectName('ghost')
        self.btn_check.clicked.connect(self._check)
        v1.addWidget(self.btn_check)
        self._refresh_key_label()

        r_dev = QHBoxLayout()
        r_dev.addWidget(QLabel('اسمك (يظهر لزملائك عند مشاركة ملف):'))
        self.txt_device = QLineEdit(settings.get('device_name', ''))
        self.txt_device.setPlaceholderText('اتركه فارغاً لاستخدام اسم الحاسوب')
        r_dev.addWidget(self.txt_device, 1)
        v1.addLayout(r_dev)
        self.chk_bg = QCheckBox('تشغيل المشاركة في الخلفية عند بدء ويندوز '
                                '(خدمة خفيفة — يستطيع الزملاء تنزيل ملفاتك حتى لو '
                                'لم تفتح البرنامج، ما دام الحاسوب يعمل)')
        self.chk_bg.setChecked(settings.get('background_share', False))
        v1.addWidget(self.chk_bg)
        v.addWidget(g1)

        from core.version import VERSION
        g_up = QGroupBox('التحديثات'); v_up = QVBoxLayout(g_up)
        r_up = QHBoxLayout()
        r_up.addWidget(QLabel(f'الإصدار الحالي: {VERSION}'), 1)
        b_up = QPushButton('فحص التحديثات الآن'); b_up.setObjectName('ghost')
        b_up.clicked.connect(self._check_updates)
        r_up.addWidget(b_up)
        v_up.addLayout(r_up)
        # إظهار مصدر التحديث الفعّال — يكشف فوراً أي رابط قديم يعطّل التحديث
        from core import config as _cfg
        lbl_src = QLabel('مصدر التحديث: ' + _cfg.manifest_url(settings))
        lbl_src.setWordWrap(True)
        lbl_src.setStyleSheet('color:#8a9294; font-size:10px')
        v_up.addWidget(lbl_src)
        b_log = QPushButton('عرض سجل التحديث'); b_log.setObjectName('ghost')
        b_log.setAutoDefault(False)
        b_log.clicked.connect(self._open_update_log)
        v_up.addWidget(b_log)
        v.addWidget(g_up)

        self.btn_reveal = QPushButton('⚙ إظهار الإعدادات المتقدمة')
        self.btn_reveal.setObjectName('ghost')
        self.btn_reveal.clicked.connect(self._reveal_advanced)
        v.addWidget(self.btn_reveal)

        self.adv = QGroupBox('متقدم (لا تغيّره إلا إذا كنت تعرف ما تفعل)')
        self.adv.setVisible(False)
        v2 = QVBoxLayout(self.adv)
        b_rep = QPushButton('استبدالات المصطلحات...'); b_rep.setObjectName('ghost')
        b_rep.clicked.connect(self._edit_replacements)
        v2.addWidget(b_rep)
        v2.addWidget(QLabel('نماذج Gemini بالترتيب (سطر لكل نموذج):'))
        self.txt_models = QPlainTextEdit('\n'.join(settings.get('gemini_models', [])))
        self.txt_models.setFixedHeight(100)
        v2.addWidget(self.txt_models)
        self.chk_vocab = QCheckBox('إرشاد القراءة بمفردات المرجع (مُقاس: يحسّن الدقة)')
        self.chk_vocab.setChecked(settings.get('vocab_in_prompt', True))
        v2.addWidget(self.chk_vocab)
        from core import config
        v2.addWidget(QLabel('رابط التحديثات (مدمج تلقائياً — اتركه فارغاً إلا لتجاوزه):'))
        self.txt_update = QLineEdit(settings.get('update_manifest_url', ''))
        self.txt_update.setPlaceholderText(config.manifest_url(settings))
        v2.addWidget(self.txt_update)
        v.addWidget(self.adv)
        v.addStretch(1)

        h = QHBoxLayout(); h.addStretch(1)
        b_save = QPushButton('✓ حفظ')
        b_save.clicked.connect(self._save)
        b_cancel = QPushButton('إلغاء'); b_cancel.setObjectName('ghost')
        b_cancel.clicked.connect(self.reject)
        h.addWidget(b_save); h.addWidget(b_cancel)
        v.addLayout(h)

    def _refresh_key_label(self):
        self.lbl_key.setText(os.path.basename(self._key_file) if self._key_file else 'لم يُحدّد ملف مفتاح API')
        self.lbl_key.setToolTip(self._key_file)
        self.btn_check.setEnabled(bool(self._key_file))

    def _change_key(self):
        from core import config, document_provider
        path, _ = QFileDialog.getOpenFileName(self, 'اختر ملف مفتاح API',
                                              os.path.dirname(self._key_file),
                                              'ملفات النص (*.txt);;كل الملفات (*)')
        if not path:
            return
        try:
            document_provider.resolve({'key_file': path})
        except config.KeyFileError as exc:
            QMessageBox.warning(self, 'ملف المفتاح', str(exc))
            return
        self._key_file = path
        self._refresh_key_label()

    def _check(self):
        from core import config, document_provider
        try:
            connection = document_provider.resolve({'key_file': self._key_file})
        except config.KeyFileError as exc:
            QMessageBox.warning(self, 'فحص الاتصال', str(exc))
            return
        self.btn_check.setEnabled(False)
        self.btn_key.setEnabled(False)
        self._key_check = KeyCheckWorker(connection)
        self._key_check.finished.connect(self._key_check_finished)
        self._key_check.checked.connect(self._show_key_check)
        self._key_check.start()

    def _show_key_check(self, success, message):
        show = QMessageBox.information if success else QMessageBox.warning
        show(self, 'فحص الاتصال', message)

    def _key_check_finished(self):
        self.btn_key.setEnabled(True)
        self._refresh_key_label()

    def done(self, result):
        if self._key_check is not None and self._key_check.isRunning():
            return
        super().done(result)

    def _check_updates(self):
        # يُحفظ الرابط أولاً إن عدّله المسؤول للتو ثم يُفحص
        self._saved_settings['update_manifest_url'] = self.txt_update.text().strip()
        from core import config
        config.save_settings(self._saved_settings)
        from ..update_flow import manual_check
        manual_check(self)

    def _edit_replacements(self):
        from .replacements_dialog import ReplacementsDialog
        dlg = ReplacementsDialog(self.settings.get('subject_replacements', {}), self)
        if dlg.exec():
            self.settings['subject_replacements'] = dlg.values()

    def _open_update_log(self):
        from ..update_flow import update_log_path
        try:
            with open(update_log_path(), encoding='utf-8-sig', errors='replace') as log:
                contents = log.read()
        except FileNotFoundError:
            QMessageBox.information(self, 'سجل التحديث',
                                    'لا يوجد سجل بعد — اضغط «فحص التحديثات الآن» أولاً.')
            return
        except OSError:
            QMessageBox.warning(self, 'سجل التحديث', 'تعذّرت قراءة سجل التحديث.')
            return

        dialog = QDialog(self)
        dialog.setWindowTitle('سجل التحديث')
        dialog.resize(650, 380)
        layout = QVBoxLayout(dialog)
        log_view = QPlainTextEdit(contents, dialog)
        log_view.setReadOnly(True)
        layout.addWidget(log_view)
        buttons = QDialogButtonBox(dialog)
        buttons.addButton('إغلاق', QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _reveal_advanced(self):
        self.adv.setVisible(True)
        self.btn_reveal.setVisible(False)

    def _save(self):
        from core import config
        if self._key_check is not None and self._key_check.isRunning():
            return
        self.settings['key_file'] = self._key_file
        self.settings.pop('gemini_key', None)
        models = [m.strip() for m in self.txt_models.toPlainText().split('\n') if m.strip()]
        if models:
            self.settings['gemini_models'] = models
        self.settings['vocab_in_prompt'] = self.chk_vocab.isChecked()
        self.settings['update_manifest_url'] = self.txt_update.text().strip()
        self.settings['device_name'] = self.txt_device.text().strip()
        self._apply_background_share(config)
        config.save_settings(self.settings)
        self._saved_settings.update(self.settings)
        self._saved_settings.pop('gemini_key', None)
        self.accept()

    def _apply_background_share(self, config):
        """يطبّق تغيير «التشغيل في الخلفية»: تسجيل/إلغاء الإقلاع + تشغيل الخدمة الآن."""
        want = self.chk_bg.isChecked()
        was = self.settings.get('background_share', False)
        self.settings['background_share'] = want
        if want == was:
            return
        from core import autostart
        from core.sharing.daemon import is_running
        if want:
            ok = autostart.set_autostart(True)
            if not is_running():
                autostart.spawn_daemon()
            QMessageBox.information(
                self, 'المشاركة في الخلفية',
                'تم التفعيل. ستعمل المشاركة في الخلفية عند بدء ويندوز.\n'
                + ('' if ok else '⚠️ تعذّر تسجيل بدء التشغيل — قد تحتاج صلاحية.\n')
                + 'ملاحظة: يظهر أثر التفعيل الكامل بعد إعادة تشغيل البرنامج.')
        else:
            autostart.set_autostart(False)
            QMessageBox.information(
                self, 'المشاركة في الخلفية',
                'تم الإلغاء من بدء التشغيل. الخدمة الحالية تبقى حتى إعادة تشغيل الجهاز، '
                'أو أعد تشغيل الحاسوب لإيقافها.')
