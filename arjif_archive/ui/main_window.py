"""Arabic RTL desktop interface."""
from __future__ import annotations
import os
from pathlib import Path
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QFileDialog,QFormLayout,QFrame,QHBoxLayout,
 QComboBox,QLabel,QLineEdit,QMenu,QMessageBox,QProgressBar,QPushButton,QStackedWidget,QStatusBar,QTableWidget,
 QTableWidgetItem,QVBoxLayout,QWidget,QHeaderView,QInputDialog,QPlainTextEdit,QToolButton)
from ..core import config, storage
from ..core.config import CACHE_DIR, DB_PATH
from ..core.pipeline import (archive_image_directory, batch_cache_file, cleanup_batch_cache, cleanup_stale_cache,
                           process_source, prune_excluded_images, recheck_batch_names, render_pages, save_named_images)
from ..core.excel import export_batch, source_total
from ..core.fixed_fields import load_template
from ..core.provider_selection import read_connection
from .announcement_preview import AnnouncementPreview
from .page_preview import EvidencePreview

class ImportWorker(QThread):
    progress=Signal(int,int,int,int,int,float,int); batch_created=Signal(str); completed=Signal(str,bool); failed=Signal(str)
    cooling_down=Signal()
    def __init__(self,source,connection,resume_batch_id=None):
        super().__init__(); self.source=source; self.connection=connection; self._cancel=False; self.resume_batch_id=resume_batch_id
    def cancel(self): self._cancel=True
    def run(self):
        try:
            bid,cancelled=process_source(self.source,self.connection,CACHE_DIR,DB_PATH,
                 self.progress.emit,lambda:self._cancel,self.batch_created.emit,self.resume_batch_id,
                 on_cooldown=self.cooling_down.emit)
            self.completed.emit(bid,cancelled)
        except Exception as exc:
            message=str(exc)
            if self.connection.key:
                message=message.replace(self.connection.key,'[مفتاح مخفي]')
            self.failed.emit(' '.join(message.split())[:500])

class NameCheckWorker(QThread):
    progress=Signal(int,int); completed=Signal(str,int); failed=Signal(str)
    def __init__(self,batch_id,connection,archive_dir,only_pages=None):
        super().__init__(); self.batch_id=batch_id; self.connection=connection; self.archive_dir=archive_dir
        self.only_pages=only_pages
    def run(self):
        try:
            count=recheck_batch_names(self.batch_id,self.connection,DB_PATH,
                self.archive_dir,lambda done,total:self.progress.emit(done,total),only_pages=self.only_pages)
            self.completed.emit(self.batch_id,count)
        except Exception as exc: self.failed.emit(str(exc))

class ArchivePage(QWidget):
    def __init__(self, key_file, models=None):
        super().__init__()
        self._key_file = key_file
        self._models = models
        self.cfg = config.load()
        self.batch_id = ''
        self.worker = None
        self.name_check_worker = None
        self.review_batch_id=''
        self.review_records={}
        self.import_batch_id=''
        self.source_pages={}
        self.related_pages=[]
        self.review_source=None
        self.publication_page=None
        self.setLayoutDirection(Qt.RightToLeft)
        self.pages = QStackedWidget()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)

        top = QFrame()
        top.setObjectName('topbar')
        navigation = QHBoxLayout(top)
        navigation.setContentsMargins(12, 7, 12, 7)
        title = QLabel('أرشيف النهج')
        navigation.addWidget(title)
        navigation.addStretch()
        sections = [('الرئيسية', 0), ('البحث', 1), ('المراجعة', 2), ('الدفعات', 3), ('الحفظ', 4)]
        for label, index in sections:
            button = QToolButton()
            button.setText(label)
            button.clicked.connect(lambda checked=False, i=index: self.pages.setCurrentIndex(i))
            navigation.addWidget(button)
        publication_button = QToolButton()
        publication_button.setText('قوائم النشر')
        publication_button.clicked.connect(self.open_publication)
        navigation.addWidget(publication_button)
        layout.addWidget(top)

        self._home()
        self._search()
        self._review()
        self._batches()
        self._settings()
        layout.addWidget(self.pages, 1)
        self._status = QStatusBar()
        self._status.setSizeGripEnabled(False)
        self._status.showMessage('جاهز')
        layout.addWidget(self._status)
        cleanup_stale_cache(DB_PATH,self.cfg['archive_dir'])
        self.refresh_batches()
        with storage.connect(DB_PATH) as db:
            recent=db.execute('SELECT id FROM batches ORDER BY created_at DESC LIMIT 1').fetchone()
        if recent: self.batch_id=recent['id']
        self.current_needs_commit=False
        if self.batch_id:
            pending=storage.list_batch(self.batch_id,DB_PATH)
            self.current_needs_commit=any(r['status']=='review' and not r['excluded'] for r in pending)
            self.refresh_recovery_actions()
            self.refresh_review()
            if self.current_needs_commit:self.pages.setCurrentIndex(2)

    def open_publication(self):
        if self.publication_page is None:
            try:
                self.publication_page=AnnouncementPreview(load_template())
            except (OSError,ValueError) as error:
                QMessageBox.warning(self,'قوائم النشر',str(error))
                return
            self.pages.addWidget(self.publication_page)
        self.pages.setCurrentWidget(self.publication_page)

    def card(self,title):
        frame = QFrame()
        frame.setProperty('class', 'card')
        box = QVBoxLayout(frame)
        heading = QLabel(title)
        heading.setStyleSheet('color:#0B6663;font-weight:700;font-size:20px')
        box.addWidget(heading)
        return frame, box
    def button(self,text,callback,primary=False):
        b=QPushButton(text)
        if primary: b.setObjectName('primary')
        b.clicked.connect(callback); return b
    def _home(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(28,32,28,20); v.setSpacing(16)
        card,box=self.card('ماذا يحدث الآن؟')
        self.home_status=QLabel('اختر ملف PDF أو صورة. يقرأ النموذج كل صفحة كاملة ويحدّد من سياقها الشخص أو الجماعة أو الفئة أو المنطقة التي يخصّها الطلب.')
        self.home_status.setTextFormat(Qt.PlainText)
        self.home_status.setWordWrap(True); box.addWidget(self.home_status)
        row=QHBoxLayout(); self.progress=QProgressBar(); self.progress.setRange(0,100); self.progress.setValue(0); row.addWidget(self.progress,1)
        self.pick_btn=self.button('اختيار PDF أو صورة…',self.pick_source,True); row.addWidget(self.pick_btn); row.addWidget(self.button('مجلد صور…',self.pick_image_folder)); self.cancel_btn=self.button('إيقاف بعد الطلبات الجارية',self.cancel_processing); self.cancel_btn.setEnabled(False); row.addWidget(self.cancel_btn); self.resume_btn=self.button('متابعة الصفحات المتبقية',self.resume_processing); self.resume_btn.setEnabled(False); row.addWidget(self.resume_btn); box.addLayout(row)
        self.log=QLabel('يُحدد مزوّد الاستخراج من ملف المفتاح.'); self.log.setWordWrap(True); box.addWidget(self.log)
        v.addWidget(card); v.addStretch(); self.pages.addWidget(page)
    def _search(self):
        page=QWidget(); v=QVBoxLayout(page); card,box=self.card('البحث في الأرشيف')
        row=QHBoxLayout(); self.search_input=QLineEdit()
        self.search_input.setPlaceholderText('اسم مقدم الطلب أو المستفيد أو الممثل، أو وصف الجماعة أو المنطقة…')
        self.search_input.returnPressed.connect(self.run_search); row.addWidget(self.search_input,1); row.addWidget(self.button('بحث',self.run_search)); row.addWidget(self.button('طباعة الصورة المحددة',self.print_selected)); box.addLayout(row)
        self.search_table=QTableWidget(0,8)
        self.search_table.setHorizontalHeaderLabels(['مَن يخصّه الطلب','النوع','أطراف مرتبطة','الموضوع','الوزارة','الدفعة','الصورة','المسار'])
        self.search_table.setColumnHidden(7,True)
        self.search_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.search_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.search_table.cellDoubleClicked.connect(self.open_search_result); box.addWidget(self.search_table)
        v.addWidget(card); self.pages.addWidget(page)
    def _review(self):
        page=QWidget(); v=QVBoxLayout(page); card,box=self.card('مراجعة البيانات قبل الحفظ')
        self.review_hint=QLabel('حدّد سجلًا لعرض الدليل أو استخدام «خيارات السجل». انقر مرتين على رقم الصفحة لفتح صورتها.')
        box.addWidget(self.review_hint)
        self.review_table=QTableWidget(0,9)
        self.review_table.setHorizontalHeaderLabels(['الصفحة','مَن يخصّه الطلب','الموضوع','الوزارة المقدَّم إليها','ملاحظات','الحالة','معرّف داخلي','اقتراح للمراجعة','النوع'])
        header=self.review_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.moveSection(header.visualIndex(8),2)
        header.setSectionResizeMode(0,QHeaderView.ResizeToContents)
        self.review_table.setColumnHidden(6,True)
        self.review_table.currentCellChanged.connect(self.show_review_evidence)
        self.review_table.cellDoubleClicked.connect(lambda row,col: self.open_review_source(row,col) if col==0 else None)
        box.addWidget(self.review_table,1)
        self.review_evidence=QPlainTextEdit()
        self.review_evidence.setReadOnly(True)
        self.review_evidence.setFixedHeight(108)
        self.review_evidence.setPlaceholderText('حدّد سجلًا لقراءة أدلته وأطرافه.')
        detail=QHBoxLayout()
        self.preview=EvidencePreview()
        self.preview.setToolTip('معاينة تقريبية للموضع. افتح صورة الصفحة للتأكد من الحروف.')
        detail.addWidget(self.preview)
        detail.addWidget(self.review_evidence,1)
        box.addLayout(detail)
        row=QHBoxLayout(); row.addWidget(self.button('تحديث السجلات',self.reload_review)); row.addWidget(self.button('عرض صورة الصفحة',self.open_selected_review_source)); row.addWidget(self.button('اعتماد الاقتراح',self.apply_selected_name_suggestion)); self.delete_current_btn=self.button('حذف الدفعة',self.delete_current_batch); self.delete_current_btn.setObjectName('danger'); row.addWidget(self.delete_current_btn); row.addStretch(); row.addWidget(self.button('حفظ الصور وتصدير Excel',self.commit_batch,True)); box.addLayout(row)
        verify_row=QHBoxLayout(); self.verify_names_btn=self.button('إعادة تحليل الدفعة',self.start_name_check); verify_row.addWidget(self.verify_names_btn)
        self.retry_pages_btn=self.button('إعادة محاولة الصفحات المتعذّرة',self.resume_processing)
        self.retry_pages_btn.hide()
        verify_row.addWidget(self.retry_pages_btn)
        self.related_page_btn=self.button('عرض الصفحة المرتبطة',self.open_related_page)
        self.related_page_btn.hide()
        verify_row.addWidget(self.related_page_btn)
        verify_row.addWidget(self.button('اعتماد السجل بعد المراجعة', self.confirm_selected_name))
        self.review_options_btn=QPushButton('خيارات السجل')
        self.review_options=QMenu(self.review_options_btn)
        self.clear_field_action=self.review_options.addAction('مسح محتوى الخانة المحددة',self.clear_selected_review_field)
        self.retry_selected_page_action=self.review_options.addAction('إعادة تحليل هذه الصفحة',self.retry_selected_page)
        self.review_options.addSeparator()
        self.exclude_row_action=self.review_options.addAction(
            'استبعاد هذا السجل من التصدير',lambda: self.set_selected_exclusion(True))
        self.exclude_book_action=self.review_options.addAction(
            'استبعاد هذا الكتاب وصفحاته المرتبطة',lambda: self.set_selected_exclusion(True,whole_document=True))
        self.review_options.addSeparator()
        self.restore_row_action=self.review_options.addAction(
            'استعادة هذا السجل للتصدير',lambda: self.set_selected_exclusion(False))
        self.restore_book_action=self.review_options.addAction(
            'استعادة هذا الكتاب وصفحاته المرتبطة',lambda: self.set_selected_exclusion(False,whole_document=True))
        self.review_options.aboutToShow.connect(self.prepare_review_options)
        self.review_options_btn.setMenu(self.review_options)
        self.review_options_btn.setEnabled(False)
        verify_row.addWidget(self.review_options_btn)
        verify_row.addStretch(); box.addLayout(verify_row)
        v.addWidget(card,1); self.pages.addWidget(page)
    def _batches(self):
        page=QWidget(); v=QVBoxLayout(page); card,box=self.card('الدفعات المحفوظة')
        self.batch_table=QTableWidget(0,5); self.batch_table.setHorizontalHeaderLabels(['اسم الدفعة','المصدر','تاريخ الإضافة','Excel','معرّف']); self.batch_table.setColumnHidden(4,True); self.batch_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch); self.batch_table.cellDoubleClicked.connect(self.open_batch); box.addWidget(self.batch_table)
        actions=QHBoxLayout(); actions.addWidget(self.button('تحديث',self.refresh_batches)); self.delete_selected_btn=self.button('حذف الدفعة المحددة من التطبيق',self.delete_selected_batch); self.delete_selected_btn.setObjectName('danger'); actions.addWidget(self.delete_selected_btn); actions.addStretch(); box.addLayout(actions); v.addWidget(card); self.pages.addWidget(page)
    def _settings(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        card, box = self.card('الحفظ في الأرشيف')
        form = QFormLayout()
        self.archive_edit = QLineEdit(self.cfg['archive_dir'])
        row = QHBoxLayout()
        row.addWidget(self.archive_edit, 1)
        row.addWidget(self.button('استعراض…', self._choose_archive_dir))
        form.addRow('المجلد الافتراضي للحفظ', row)
        self.model_label = QLabel()
        form.addRow('مزود الاستخراج', self.model_label)
        box.addLayout(form)
        hint = QLabel('يمكنك اختيار مجلد مختلف لكل دفعة عند التصدير.')
        hint.setWordWrap(True)
        box.addWidget(hint)
        box.addWidget(self.button('حفظ الإعدادات', self.save_settings, True))
        layout.addWidget(card)
        layout.addStretch()
        self.pages.addWidget(page)
        self.pages.currentChanged.connect(self._refresh_model_info)
        self.refresh_extraction_label()

    def _choose_archive_dir(self):
        directory = QFileDialog.getExistingDirectory(self, 'اختر مجلداً', self.archive_edit.text())
        if directory:
            self.archive_edit.setText(directory)

    def _refresh_model_info(self, index):
        if index == 4:
            self.refresh_extraction_label()

    def _connection(self):
        filename = self._key_file()
        if not filename:
            raise ValueError('اختر ملف مفتاح الاستخراج من إعدادات نهج البصرة.')
        models = self._models() if self._models else ()
        return read_connection(filename, self.cfg['model'], google_models=models)

    def refresh_extraction_label(self):
        try:
            connection = self._connection()
        except ValueError:
            self.model_label.setText('يُحدَّد من ملف المفتاح في إعدادات نهج البصرة')
        else:
            self.model_label.setText(f'{connection.label} · {connection.model}')

    def extraction_connection(self):
        self.cfg['archive_dir'] = self.archive_edit.text().strip()
        try:
            connection = self._connection()
        except ValueError as exc:
            QMessageBox.warning(self, 'مفتاح الاستخراج', str(exc))
            return None
        label = f'{connection.label} · {connection.model}'
        self.model_label.setText(label)
        self.log.setText(f'مزوّد الاستخراج لهذا التشغيل: {label}')
        return connection

    def pick_source(self):
        path,_=QFileDialog.getOpenFileName(self,'اختر ملفاً','','PDF وصور (*.pdf *.png *.jpg *.jpeg *.webp *.tif *.tiff)')
        if not path:return
        self.start_source(path)
    def pick_image_folder(self):
        path=QFileDialog.getExistingDirectory(self,'اختر مجلد الصور')
        if path:self.start_source(path)
    def start_source(self,path,resume_batch_id=None):
        if self.name_check_worker and self.name_check_worker.isRunning():
            QMessageBox.information(self,'فحص الأسماء جارٍ','انتظر انتهاء إعادة الفحص قبل بدء دفعة أخرى.')
            return
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self,'المعالجة جارية','انتظر انتهاء الدفعة الحالية أو أوقفها قبل بدء ملف آخر.')
            return
        connection=self.extraction_connection()
        if not connection:return
        if not self.store_visible_edits(): return
        CACHE_DIR.mkdir(parents=True,exist_ok=True)
        self.import_batch_id=resume_batch_id or ''
        self.worker=ImportWorker(path,connection,resume_batch_id); self.worker.progress.connect(self.on_progress); self.worker.batch_created.connect(self.on_batch_started); self.worker.completed.connect(self.on_complete); self.worker.failed.connect(self.on_failure)
        self.worker.cooling_down.connect(self.on_extraction_cooldown)
        self.pick_btn.setEnabled(False); self.cancel_btn.setEnabled(True); self.resume_btn.setEnabled(False)
        self.pages.widget(2).setEnabled(False)
        self.progress.setRange(0,0); self.home_status.setText(f'جارٍ تجهيز الصفحات وتحليلها عبر {connection.label}…')
        self._status.clearMessage()
        self.pages.setCurrentIndex(0)
        self.worker.start()
    def on_batch_started(self,bid):
        self.batch_id=bid
        self.import_batch_id=bid
    def on_extraction_cooldown(self):
        self.home_status.setText('تعثّرت عدة طلبات. ينتظر التطبيق قليلاً ثم يختبر صفحة أخرى…')
    def on_progress(self,done,total,first_page,last_page,count,seconds,failed):
        if self.worker:
            connection = self.worker.connection
            self.log.setText(f'مزوّد الاستخراج لهذا التشغيل: {connection.label} · {connection.model}')
        self.progress.setRange(0,total)
        self.progress.setValue(done)
        batch_pages=f'الصفحة {first_page}' if first_page==last_page else f'الصفحات {first_page}–{last_page}'
        summary=f'قُرئت {done} من {total} صفحة.'
        if failed:
            summary+=f' عدد الصفحات التي لم تصل لها نتيجة صالحة حتى الآن {failed}.'
        if count:
            summary+=f' أضافت نتيجة {batch_pages} {count} سجل في {seconds:.0f} ثانية.'
        self.home_status.setText(summary)
    def on_complete(self,bid,cancelled=False):
        self.batch_id=bid; self.current_needs_commit=True; self.pick_btn.setEnabled(True); self.cancel_btn.setEnabled(False); self.progress.setRange(0,100)
        self.pages.widget(2).setEnabled(True)
        good,failed,total=self.refresh_recovery_actions()
        self.progress.setValue(round(100*len(good)/max(1,total)))
        self.home_status.setText((f'توقفت الدفعة بعد حفظ النتائج المكتملة ({len(good)}/{total}). يمكنك استكمال الصفحات المتبقية.' if cancelled else f'اكتملت المعالجة مع {len(failed)} صفحة تحتاج إعادة المحاولة.' if failed else 'اكتملت القراءة. افتح صفحة المراجعة لتصحيح النتائج ثم احفظ الصور وExcel.'))
        self.refresh_review(); self.refresh_batches(); self.pages.setCurrentIndex(2)
        self._status.showMessage(f'اكتملت قراءة {len(good)} من {total} صفحة' + (f'، وتعذّرت قراءة {len(failed)} صفحة.' if failed else '.'))
    def on_failure(self,message):
        self.pick_btn.setEnabled(True); self.cancel_btn.setEnabled(False); self.progress.setRange(0,100)
        self.pages.widget(2).setEnabled(True)
        good,failed,total=self.refresh_recovery_actions()
        has_active_batch=self.import_batch_id and self.import_batch_id==self.batch_id
        self.progress.setValue(round(100*len(good)/max(1,total)) if has_active_batch else 0)
        message=message or 'تعذّر إكمال الطلب.'
        summary=f'توقفت المعالجة. {message}'
        if has_active_batch:
            summary+=f' قُرئت {len(good)} من {total} صفحة.'
            if failed:
                summary+=f' تعذّر استخراج {len(failed)} صفحة.'
        self.home_status.setText(summary)
        self._status.showMessage('توقفت المعالجة. التفاصيل في الرئيسية.')
        self.refresh_batches()
        self.pages.setCurrentIndex(0)
        if has_active_batch:
            rows=storage.list_batch(self.batch_id,DB_PATH)
            self.current_needs_commit=any(row['status']=='review' and not row['excluded'] for row in rows)
            self.refresh_review()
            if any(row['page_no'] in good and not row['excluded'] for row in rows):
                self.pages.setCurrentIndex(2)
        if has_active_batch and total>len(good)+len(failed):
            summary+=f' صفحات بلا نتيجة مسجّلة: {total-len(good)-len(failed)}.'
        dialog=QMessageBox(QMessageBox.Warning,'توقفت المعالجة',summary,QMessageBox.Ok,self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.exec()
    def cancel_processing(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel(); self.cancel_btn.setEnabled(False); self.home_status.setText('سيتم الإيقاف بعد انتهاء الطلبات الجارية…')
    def resume_processing(self):
        if not self.batch_id:return
        batch=storage.get_batch(self.batch_id,DB_PATH)
        if batch and Path(batch['source_path']).exists():
            self.start_source(batch['source_path'],self.batch_id)

    def refresh_recovery_actions(self):
        batch=storage.get_batch(self.batch_id,DB_PATH) if self.batch_id else None
        good,failed=storage.processed_pages(self.batch_id,DB_PATH) if batch else (set(),set())
        total=(source_total(batch) if batch else None) or max(good|failed,default=0)
        ready=bool(batch and batch['source_path'] and Path(batch['source_path']).exists())
        can_resume=ready and (bool(failed) or len(good)<total)
        self.resume_btn.setEnabled(can_resume)
        self.retry_pages_btn.setVisible(can_resume)
        self.retry_pages_btn.setText(
            f'إعادة محاولة {len(failed)} صفحة' if failed and len(good)+len(failed)==total
            else 'متابعة الصفحات المتبقية')
        self.retry_pages_btn.setToolTip('يعالج الصفحات التي تعذّرت قراءتها والصفحات التي لم تكتمل بعد.')
        return good,failed,total
    def open_selected_review_source(self):
        row=self.review_table.currentRow()
        if row>=0:self.open_review_source(row,0)

    def selected_review_record(self):
        row=self.review_table.currentRow()
        ident=self.review_table.item(row,6) if row>=0 else None
        return self.review_records.get(ident.text()) if ident else None

    def prepare_review_options(self):
        record=self.selected_review_record()
        item=self.review_table.currentItem()
        self.clear_field_action.setEnabled(bool(
            record and not record['excluded'] and item and item.column() in (1,2,3,4) and item.text()))
        self.retry_selected_page_action.setEnabled(bool(record and not record['excluded']))
        self.exclude_row_action.setEnabled(bool(record and not record['excluded']))
        self.restore_row_action.setEnabled(bool(record and record['excluded']))
        scope=set()
        if record:
            page=record['page_no']
            scope.add(page)
            metadata=self.source_pages.get(page,{})
            table=page if metadata.get('document_kind')=='attachment_table' else metadata.get('linked_page')
            if table and self.source_pages.get(table,{}).get('document_kind')=='attachment_table':
                scope.add(table)
                scope.update(p['page_no'] for p in self.source_pages.values()
                             if p.get('document_kind')=='attachment_cover' and p.get('linked_page')==table)
        scoped=[r for r in self.review_records.values() if r['page_no'] in scope]
        self.exclude_book_action.setEnabled(any(not r['excluded'] for r in scoped))
        self.restore_book_action.setEnabled(any(r['excluded'] for r in scoped))

    def clear_selected_review_field(self):
        item=self.review_table.currentItem()
        record=self.selected_review_record()
        if not record or record['excluded'] or not item or item.column() not in (1,2,3,4):
            return
        item.setText('')
        item.setToolTip('')
        self.current_needs_commit=True
        self._status.showMessage('مُسحت الخانة المحددة.')

    def set_selected_exclusion(self,excluded,*,whole_document=False):
        record=self.selected_review_record()
        if not record:return
        try:
            count=storage.set_request_exclusion(
                self.review_batch_id,record['id'],excluded,DB_PATH,whole_document=whole_document)
            updated={r['id']:r for r in storage.list_batch(self.review_batch_id,DB_PATH)}
            # Update row state in place so edits in the review table remain available.
            for index in range(self.review_table.rowCount()):
                ident=self.review_table.item(index,6)
                saved=updated.get(ident.text()) if ident else None
                if saved and saved['excluded']!=self.review_records[saved['id']]['excluded']:
                    self.review_records[saved['id']]=saved
                    self.style_review_row(index,saved)
            self.current_needs_commit=any(not row['excluded'] and row['status']=='review' for row in updated.values())
            self.show_review_evidence()
            self.refresh_recovery_actions()
            self.run_search()
            self._status.showMessage(
                f'استُبعدت السجلات المحددة من التصدير ({count}).' if excluded
                else f'استُعيدت السجلات المحددة للتصدير ({count}).')
        except Exception as exc:
            QMessageBox.warning(self,'تعذر تحديث حالة السجل',str(exc))

    def apply_selected_name_suggestion(self):
        row=self.review_table.currentRow()
        if row<0:
            QMessageBox.information(self,'حدد السجل','حدد صف الاسم الذي تريد اعتماد اقتراحه أولاً.')
            return
        record=self.selected_review_record()
        if not record or record['excluded']:return
        suggestion=self.review_table.item(row,7)
        if not suggestion or not suggestion.text().strip():
            QMessageBox.information(self,'لا يوجد اقتراح','عدّل اسم الطرف أو وصفه مباشرة في الجدول بعد مراجعة صورة الصفحة.')
            return
        if self.review_table.cellWidget(row,8).currentData() not in storage.NAMED_TARGETS:
            QMessageBox.information(self,'حدّد نوع الطرف','اختر النوع من الجدول أولاً، ثم اعتمد الاقتراح بعد مطابقته مع صورة الصفحة.')
            return
        self.review_table.item(row,1).setText(suggestion.text().strip())
        self.confirm_selected_name()

    def confirm_selected_name(self):
        row=self.review_table.currentRow()
        if row < 0:
            QMessageBox.information(self,'اعتماد السجل','حدد السجل الذي راجعته.')
            return
        record=self.selected_review_record()
        if not record or record['excluded']:return
        try:
            with storage.connect(DB_PATH) as db:
                correction=self.save_review_row(db,row,confirm=True)
                rid=self.review_table.item(row,6).text()
                saved=db.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone()
            if correction:
                storage.remember_name_correction(*correction,DB_PATH)
            self.display_review_row(row,saved)
            self.show_review_evidence()
            self.current_needs_commit=True
            self._status.showMessage('حُفظ السجل بعد المراجعة. صدّر الدفعة لتحديث Excel وصور الأرشيف.')
        except Exception as exc:
            QMessageBox.critical(self,'تعذر اعتماد الاسم',str(exc))

    def save_review_row(self,db,row,confirm=False):
        rid=self.review_table.item(row,6).text()
        original=self.review_records[rid]
        name,subject,ministry,notes=[self.review_table.item(row,j).text().strip() for j in (1,2,3,4)]
        kind=self.review_table.cellWidget(row,8).currentData()
        if not confirm and (name,subject,ministry,notes,kind)==tuple(
                original[key] for key in ('person_name','subject','ministry','notes','target_type')):
            return
        saved=db.execute('SELECT * FROM requests WHERE id=? AND batch_id=?',(rid,self.review_batch_id)).fetchone()
        if not saved:
            raise ValueError('تغيرت سجلات الدفعة. حدّث الجدول وأعد فتح الصفحة.')
        if saved['excluded']:return
        if any(saved[key]!=original[key] and value!=saved[key] and (value!=original[key] or confirm)
               for key,value in (('person_name',name),('subject',subject),('ministry',ministry),
                                 ('notes',notes),('target_type',kind))):
            raise ValueError('تغيّر الحقل أثناء المراجعة. حدّث السجلات ثم راجع التعديل.')
        subject,ministry,notes=(saved[key] if value==original[key] else value
                               for key,value in (('subject',subject),('ministry',ministry),('notes',notes)))
        if (name,kind)==(original['person_name'],original['target_type']):
            name,kind=saved['person_name'],saved['target_type']
        if kind=='general' and not name and not subject and not confirm:
            kind='unknown'
        if (subject,ministry,notes)!=(saved['subject'],saved['ministry'],saved['notes']):
            db.execute("""UPDATE requests SET subject=?,ministry=?,notes=?,status='review',
                       details_edited=1,edited_fields=edited_fields | ? WHERE id=?""",
                       (subject,ministry,notes,storage.detail_edit_mask(saved,subject,ministry,notes),rid))
        old_name=saved['person_name']
        changed=(name,kind)!=(old_name,saved['target_type'])
        if not (confirm or changed): return
        if kind=='general' and (name or not subject):
            raise ValueError('للطلب العام اترك خانة «مَن يخصّه الطلب» فارغة وأدخل الموضوع. وإذا عيّن الكتاب جماعة أو منطقة فاختر نوعها وأدخل وصفها.')
        if name and kind not in storage.NAMED_TARGETS:
            raise ValueError(f"اختر نوع «{name}» من قائمة النوع في الصفحة {self.review_table.item(row,0).text()}.")
        if not name and kind!='general' and confirm:
            raise ValueError('أدخل اسم الشخص أو وصف الجماعة أو الفئة أو المنطقة قبل اعتماد السجل.')
        state='manual' if name or kind=='general' else 'review'
        db.execute("""UPDATE requests SET person_name=?,target_type=?,name_status=?,status='review',
                      suggested_name='',confidence=0 WHERE id=?""",(name,kind,state,rid))
        if changed:
            db.execute("""UPDATE requests SET aliases='[]',secondary_evidence='',representatives='[]',
                          representative_evidence='',name_evidence='',target_column='',column_role='',
                          role_evidence='',name_role='',name_clear=0,name_bbox='[]' WHERE id=?""",(rid,))
            if old_name and name and old_name!=name and kind==saved['target_type']=='individual':
                return old_name,name

    def save_table_edits(self):
        if not self.review_batch_id: return
        corrections=[]
        updated=[]
        with storage.connect(DB_PATH) as db:
            db.execute('BEGIN IMMEDIATE')
            for row in range(self.review_table.rowCount()):
                before=db.total_changes
                change=self.save_review_row(db,row)
                if change: corrections.append(change)
                if db.total_changes!=before:
                    rid=self.review_table.item(row,6).text()
                    updated.append((row,db.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone()))
        for row,saved in updated:
            self.display_review_row(row,saved)
        for observed,corrected in corrections:
            storage.remember_name_correction(observed,corrected,DB_PATH)

    def store_visible_edits(self):
        try:
            self.save_table_edits()
            return True
        except Exception as exc:
            QMessageBox.warning(self,'تعذر حفظ تعديلات الجدول',str(exc))
            return False

    def reload_review(self):
        if self.store_visible_edits():
            self.refresh_review()
    def open_review_source(self,row,col):
        item=self.review_table.item(row,6)
        record=self.review_records.get(item.text()) if item else None
        if record:
            self.open_source_page(int(record['page_no']),record)

    def open_source_page(self,page,record=None):
        try:
            path=batch_cache_file(self.review_batch_id,page,self.cfg['archive_dir'])
            if not path.is_file():
                saved=[record] if record else []
                saved.extend(r for r in self.review_records.values() if r['page_no']==page and r is not record)
                metadata=self.source_pages.get(page,{})
                fallback=[r['image_path'] for r in saved if r['image_path']]
                if metadata.get('attachment_image'):
                    fallback.append(metadata['attachment_image'])
                archived=next((Path(item) for item in fallback if Path(item).is_file()),None)
                if archived:
                    path=archived
                elif self.review_source and self.review_source.exists():
                    path.parent.mkdir(parents=True,exist_ok=True)
                    rendered=dict(render_pages(str(self.review_source),path.parent,{page}))
                    if page not in rendered:
                        raise ValueError('هذه الصفحة غير موجودة في الملف الأصلي.')
                    path=Path(rendered[page])
                else:
                    raise FileNotFoundError('تعذر العثور على صورة الصفحة أو الملف الأصلي لهذه الدفعة.')
            os.startfile(str(path))
        except Exception as exc: QMessageBox.warning(self,'تعذر فتح الصفحة',str(exc))

    def open_related_page(self):
        if len(self.related_pages)==1:
            self.open_source_page(self.related_pages[0])
        elif self.related_pages:
            page,ok=QInputDialog.getItem(self,'الصفحات المرتبطة','اختر صفحة',list(map(str,self.related_pages)),0,False)
            if ok: self.open_source_page(int(page))
    def open_batch(self,row,col):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self,'المعالجة جارية','انتظر اكتمال المعالجة قبل تبديل الدفعة.')
            return
        if self.name_check_worker and self.name_check_worker.isRunning():
            QMessageBox.information(self,'فحص الأسماء جارٍ','انتظر انتهاء الفحص الحالي قبل تبديل الدفعة.')
            return
        item=self.batch_table.item(row,4)
        if item and item.text():
            if not self.store_visible_edits(): return
            self.batch_id=item.text(); rows=storage.list_batch(self.batch_id,DB_PATH)
            self.current_needs_commit=any(r['status']=='review' and not r['excluded'] for r in rows)
            self.refresh_recovery_actions()
            self.refresh_review(); self.pages.setCurrentIndex(2)
    def delete_current_batch(self):
        if self.batch_id:self.delete_batch_from_app(self.batch_id)
    def delete_selected_batch(self):
        row=self.batch_table.currentRow()
        item=self.batch_table.item(row,4) if row>=0 else None
        if not item or not item.text():
            QMessageBox.information(self,'حذف دفعة','حدد الدفعة التي تريد حذفها أولاً.')
            return
        self.delete_batch_from_app(item.text())
    def delete_batch_from_app(self,batch_id):
        if self.name_check_worker and self.name_check_worker.isRunning():
            QMessageBox.information(self,'فحص الأسماء جارٍ','انتظر انتهاء الفحص الحالي قبل حذف أي دفعة.')
            return
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self,'المعالجة جارية','انتظر انتهاء المعالجة قبل حذف أي دفعة.')
            return
        batch=storage.get_batch(batch_id,DB_PATH)
        if not batch:return
        rows=storage.list_batch(batch_id,DB_PATH)
        answer=QMessageBox.question(self,'حذف الدفعة من التطبيق',
            f"سيُحذف {len(rows)} سجل وصور الصفحات المؤقتة الخاصة بهذه الدفعة من فهرس التطبيق.\n"
            'سيبقى ملف المصدر وأي Excel أو صور سبق حفظها في مجلد الأرشيف كما هي.\n\nهل تريد حذف الدفعة من التطبيق؟',
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)
        if answer!=QMessageBox.Yes:return
        was_current=batch_id==self.batch_id
        if not storage.delete_batch(batch_id,DB_PATH):return
        cleanup_batch_cache(batch_id,self.cfg.get('archive_dir'))
        self.refresh_batches()
        self.run_search()
        if was_current:
            self.batch_id=''; self.current_needs_commit=False
            self.review_batch_id=''
            self.review_records={}
            self.source_pages={}
            self.review_source=None
            self.review_table.setRowCount(0)
            self.show_review_evidence()
            self.refresh_recovery_actions(); self.progress.setRange(0,100); self.progress.setValue(0)
            self.home_status.setText('حُذفت الدفعة من فهرس التطبيق. يمكنك اختيار ملف جديد أو فتح دفعة أخرى من قائمة الدفعات.')
            if self.pages.currentIndex()==2:self.pages.setCurrentIndex(0)
        self._status.showMessage('حُذفت الدفعة من التطبيق، وبقيت الملفات المحفوظة خارج التطبيق كما هي.')
    def refresh_review(self):
        if not self.batch_id:return
        rows=storage.list_batch(self.batch_id,DB_PATH)
        batch=storage.get_batch(self.batch_id,DB_PATH)
        self.review_batch_id=self.batch_id
        self.review_source=Path(batch['source_path']) if batch and batch['source_path'] else None
        self.source_pages={r['page_no']:dict(r) for r in storage.list_source_pages(self.batch_id,DB_PATH)}
        _,self.failed_review_pages=storage.processed_pages(self.batch_id,DB_PATH)
        self.review_records={}
        self.review_table.blockSignals(True)
        try:
            self.review_table.setRowCount(len(rows))
            for i,record in enumerate(rows):
                self.display_review_row(i,record)
            if rows and self.review_table.currentRow()<0:
                self.review_table.setCurrentCell(0,1)
        finally:
            self.review_table.blockSignals(False)
        self.show_review_evidence()

    def display_review_row(self,index,record):
        self.review_records[record['id']]=record
        values=[record['page_no'],record['person_name'],record['subject'],record['ministry'],record['notes'],'',record['id'],record['suggested_name'] if record['name_status']!='legacy' else '']
        for column,value in enumerate(values):
            item=QTableWidgetItem(str(value or ''))
            if column in (0,5,6,7): item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            if value: item.setToolTip(str(value))
            self.review_table.setItem(index,column,item)
        kinds=QComboBox()
        for code,label in storage.TARGET_LABELS.items():
            kinds.addItem(label,code)
        current=kinds.findData(record['target_type'])
        kinds.setCurrentIndex(current if current>=0 else kinds.findData('unknown'))
        self.review_table.setCellWidget(index,8,kinds)
        self.style_review_row(index,record)

    def style_review_row(self,index,record):
        excluded=bool(record['excluded'])
        state=record['name_status']
        status={'manual':'معتمد يدوياً','identified':'محدّد من النص','general':'طلب عام','verified':'معتمد سابقاً','legacy':'قراءة سابقة','review':'يحتاج مراجعة'}.get(state,'يحتاج مراجعة')
        if state=='review' and record['page_no'] in self.failed_review_pages:
            status='القراءة غير مكتملة'
        if excluded:
            status='مستبعد من التصدير'
        status_item=self.review_table.item(index,5)
        status_item.setText(status)
        status_item.setToolTip(status)
        for column in range(8):
            item=self.review_table.item(index,column)
            flags=item.flags()
            if not excluded and column in (1,2,3,4):
                item.setFlags(flags | Qt.ItemIsEditable)
            else:
                item.setFlags(flags & ~Qt.ItemIsEditable)
            item.setForeground(QBrush(QColor('#636D6D')) if excluded else QBrush())
            item.setBackground(QBrush(QColor('#EDF0F0')) if excluded else QBrush())
        self.review_table.cellWidget(index,8).setEnabled(not excluded)

    def show_review_evidence(self,*_):
        index=self.review_table.currentRow()
        item=self.review_table.item(index,6) if index>=0 else None
        record=self.review_records.get(item.text()) if item else None
        self.related_pages=[]
        self.related_page_btn.hide()
        self.review_options_btn.setEnabled(record is not None)
        self.prepare_review_options()
        if record is None:
            self.review_evidence.clear()
            self.preview.hide()
            return
        role={
            'applicant':'مقدّم الطلب','beneficiary':'المستفيد','table':'طرف في جدول',
            'employee':'الموظف أو التدريسي','representative':'الممثل',
        }.get(record['name_role'])
        context=[]
        if role: context.append('الصفة: '+role)
        if record['name_row']: context.append(f"صف الجدول: {record['name_row']}")
        if record['target_column']: context.append('عنوان العمود: '+record['target_column'])
        fields=[' | '.join(context)] if context else []
        if record['excluded']:
            fields.insert(0,'مستبعد من التصدير. يمكنك استعادته من «خيارات السجل».')
        for label,key in [('الجهة المُرسلة','sender'),('الجهة المخاطَبة','recipient'),('الإجراء أو الرد','outcome')]:
            if record[key]: fields.append(f'{label}: {record[key]}')
        aliases=storage.search_aliases(record)
        representatives=storage.request_representatives(record)
        if aliases: fields.append('المستفيد المرتبط: '+'، '.join(aliases))
        if representatives: fields.append('الممثل: '+'، '.join(representatives))
        if record['role_evidence']: fields.append('صلة الطلب: '+record['role_evidence'])
        if record['name_evidence'] and record['name_evidence']!=record['role_evidence']:
            fields.append('من نص الصفحة: '+record['name_evidence'])
        if aliases and record['secondary_evidence']: fields.append('دليل صلة المستفيد: '+record['secondary_evidence'])
        if representatives and record['representative_evidence']:
            fields.append('دليل صلة الممثل: '+record['representative_evidence'])
        if record['name_status']=='review' and record['suggested_name']:
            fields.append('اقتراح يحتاج تأكيدًا: '+record['suggested_name'])
        if record['name_status']=='review' and record['prior_name']:
            fields.append('القراءة السابقة: '+record['prior_name'])
        page=int(record['page_no'])
        metadata=self.source_pages.get(page,{})
        linked={r['page_no'] for r in self.source_pages.values() if r.get('linked_page')==page}
        if metadata.get('linked_page'): linked.add(metadata['linked_page'])
        self.related_pages=sorted(linked-{page})
        if self.related_pages:
            fields.append('الصفحات المرتبطة: '+ '، '.join(map(str,self.related_pages)))
            self.related_page_btn.show()
        if record['name_row'] or record['name_role']=='table':
            fields.append('طابق اسم صف الجدول مع صورة الصفحة الكاملة.')
            self.preview.hide()
            self.review_evidence.setPlainText('\n'.join(fields))
            return
        image=batch_cache_file(self.review_batch_id,page,self.cfg.get('archive_dir'))
        if not image.is_file():
            saved=Path(record['image_path']) if record['image_path'] else None
            image=saved if saved and saved.is_file() else self.review_source
        self.preview.show_region(image,record['name_bbox'],page=page)
        if not self.preview.isHidden():
            self.preview.setToolTip('معاينة تقريبية للموضع. افتح صورة الصفحة للتأكد من الحروف.')
            fields.append('المعاينة تقرّب موضع النص. افتح صورة الصفحة إذا احتجت إلى التأكد.')
        self.review_evidence.setPlainText('\n'.join(fields))
    def start_name_check(self):
        self._start_name_check()

    def retry_selected_page(self):
        record=self.selected_review_record()
        if record and not record['excluded']:
            self._start_name_check({int(record['page_no'])})

    def _start_name_check(self,only_pages=None):
        if not self.batch_id:
            QMessageBox.information(self,'لا توجد دفعة','افتح الدفعة التي تريد إعادة فحصها أولاً.')
            return
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self,'المعالجة جارية','انتظر انتهاء معالجة الملف قبل إعادة فحص الأسماء.')
            return
        if self.name_check_worker and self.name_check_worker.isRunning(): return
        connection=self.extraction_connection()
        if not connection:return
        try:
            self.save_table_edits()
        except Exception as exc:
            QMessageBox.critical(self,'تعذر حفظ التعديلات',str(exc))
            return
        self.pages.widget(2).setEnabled(False)
        self.name_check_worker=NameCheckWorker(self.batch_id,connection,self.cfg['archive_dir'],only_pages)
        self.name_check_worker.progress.connect(self.on_name_check_progress)
        self.name_check_worker.completed.connect(self.on_name_check_complete)
        self.name_check_worker.failed.connect(self.on_name_check_failure)
        self._status.showMessage('جارٍ تحليل الصفحة المحددة…' if only_pages else 'جارٍ تحليل صفحات الدفعة…')
        self.name_check_worker.start()
    def on_name_check_progress(self,done,total):
        self._status.showMessage(f'اكتملت قراءة {done} من {total} صفحة')
    def on_name_check_complete(self,batch_id,count):
        self.pages.widget(2).setEnabled(True)
        if batch_id==self.batch_id:
            self.refresh_review()
            self.refresh_recovery_actions()
        self._status.showMessage(f'اكتمل فحص {count} صفحة.')
        QMessageBox.information(self,'اكتمل تحليل الدفعة',f'اكتملت قراءة {count} صفحة. راجع السجلات التي تحمل علامة «يحتاج مراجعة».')
    def on_name_check_failure(self,message):
        self.pages.widget(2).setEnabled(True)
        self.refresh_review()
        self.refresh_recovery_actions()
        self._status.showMessage('تعذرت إعادة فحص الأسماء.')
        QMessageBox.critical(self,'تعذر فحص الأسماء',message)
    def commit_batch(self):
        if not self.batch_id:return
        try:
            batch=storage.get_batch(self.batch_id,DB_PATH)
            rows=storage.list_batch(self.batch_id,DB_PATH)
            if not any(not r['excluded'] for r in rows):
                QMessageBox.information(self,'لا توجد سجلات للتصدير','استعد السجلات المطلوبة من «خيارات السجل» قبل الحفظ.')
                return
            default_name=Path(batch['source_path']).stem if batch and batch['source_path'] else (batch['name'] if batch else 'الطلبات')
            name,ok=QInputDialog.getText(self,'تسمية حزمة الأرشفة','اسم مجلد هذا الملف (سيحتوي Excel ومجلد الصور):',text=default_name)
            if not ok:return
            archive_default=str(self.cfg.get('archive_dir') or '').strip()
            initial=Path(archive_default) if archive_default else Path.home()
            if not initial.is_dir(): initial=Path.home()
            output_root=QFileDialog.getExistingDirectory(self,'اختر مكان حفظ ملف Excel ومجلد الصور',str(initial))
            if not output_root:return
            self.cfg['archive_dir']=output_root; config.save(self.cfg); self.archive_edit.setText(output_root)
            from ..core.pipeline import clean_filename
            package_name=clean_filename(name or default_name)
            package_dir=archive_image_directory(output_root,package_name).parent
            package_excel=package_dir/(package_name+'.xlsx')
            self.save_table_edits()
            same_workbook=batch and batch['excel_path'] and Path(batch['excel_path']).resolve()==package_excel.resolve()
            if same_workbook and package_excel.is_file() and any(
                not r['excluded'] and r['name_status']=='legacy' and r['status']=='indexed'
                for r in storage.list_batch(self.batch_id,DB_PATH)
            ):
                QMessageBox.information(self,'الدفعة تحتوي أسماء من الإصدار السابق','أعد فحص الأسماء السابقة أو اعتمدها بعد مراجعة صورها قبل استبدال جدول الأرشيف. يمكنك أيضاً اختيار اسم جديد للحزمة.')
                return
            from ..core.pipeline import batch_worker_lock
            package_lock = 'export:' + os.path.normcase(str(package_dir))
            with batch_worker_lock(self.batch_id,DB_PATH), batch_worker_lock(package_lock,DB_PATH):
                batch=storage.get_batch(self.batch_id,DB_PATH)
                if package_dir.exists():
                    owned=bool(batch and ((batch['excel_path'] and Path(batch['excel_path']).resolve()==package_excel)
                                          or (batch['package_path'] and Path(batch['package_path']).resolve()==package_dir)))
                    if not owned:
                        QMessageBox.warning(self,'الاسم مستخدم',f'يوجد مجلد بهذا الاسم مسبقاً:\n{package_dir}\nاختر اسماً مختلفاً حتى لا تختلط الملفات.')
                        return
                storage.set_package_path(self.batch_id,str(package_dir),DB_PATH)
                package_dir.mkdir(exist_ok=True)
                save_named_images(self.batch_id,output_root,DB_PATH,package_name)
                path,coverage=export_batch(self.batch_id,package_name,output_root,DB_PATH,return_coverage=True)
                retained_images=prune_excluded_images(self.batch_id,output_root,DB_PATH,package_name)
                rows=storage.list_batch(self.batch_id,DB_PATH)
                unresolved=sum(not r['excluded'] and not (storage.can_export_name(r) or storage.is_general_request(r)) for r in rows)
                excluded_without_source=(any(r['excluded'] for r in rows)
                                         and not Path(batch['source_path']).exists())
                if coverage.complete and rows and not unresolved and not excluded_without_source:
                    cleanup_batch_cache(self.batch_id,self.cfg['archive_dir'])
            note=f'\nسجلات تنتظر المراجعة: {unresolved}. تجد تفاصيلها في ورقة «للمراجعة» في Excel.' if unresolved else ''
            if retained_images:
                note+=f'\nبقيت {retained_images} صورة مستبعدة تعذّر التحقق من ملكيتها أو إزالتها.'
            self.refresh_review(); self.refresh_batches()
            title='تم الحفظ' if coverage.complete else 'حُفظ التصدير الجزئي'
            QMessageBox.information(self,title,f'{coverage.summary()}\n\nحُفظت الحزمة في {package_dir}\nجدول Excel: {path}\nمجلد الصور: {package_dir / "الصور"}{note}')
            self.current_needs_commit=bool(unresolved)
        except Exception as exc: QMessageBox.critical(self,'تعذر الحفظ',str(exc))
    def run_search(self):
        rows=storage.search(self.search_input.text().strip(),DB_PATH); self.search_table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            general=storage.is_general_request(r)
            related=[]
            aliases=storage.search_aliases(r)
            representatives=storage.request_representatives(r)
            if aliases: related.append('مستفيد: '+'، '.join(aliases))
            if representatives: related.append('ممثل: '+'، '.join(representatives))
            vals=[r['person_name'],storage.TARGET_LABELS.get(r['target_type'],''),' | '.join(related),
                  r['subject'],r['ministry'],r['batch_name'],'فتح' if r['image_path'] else '—' if general else 'غير محفوظ',r['image_path']]
            for j,val in enumerate(vals):
                item=QTableWidgetItem(str(val or ''))
                item.setToolTip(item.text())
                self.search_table.setItem(i,j,item)
    def open_search_result(self,row,col):
        path=self.search_table.item(row,7).text()
        if path and Path(path).is_file(): os.startfile(path)
        else: QMessageBox.information(self,'الصورة غير محفوظة','اعتمد الطلب من صفحة المراجعة أولاً لحفظ صورته.')
    def print_selected(self):
        row=self.search_table.currentRow()
        if row<0: QMessageBox.information(self,'الطباعة','اختر نتيجة بحث أولاً.'); return
        path=self.search_table.item(row,7).text()
        if not path or not Path(path).is_file(): QMessageBox.information(self,'الطباعة','صورة الطلب غير محفوظة بعد.'); return
        try: os.startfile(path,'print')
        except Exception as exc: QMessageBox.warning(self,'تعذر الطباعة',str(exc))
    def refresh_batches(self):
        with storage.connect(DB_PATH) as db: rows=db.execute('SELECT * FROM batches ORDER BY created_at DESC').fetchall()
        self.batch_table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            for j,val in enumerate([r['name'],r['source_path'],r['created_at'],r['excel_path'],r['id']]): self.batch_table.setItem(i,j,QTableWidgetItem(str(val or '')))
    def save_settings(self):
        self.cfg['archive_dir'] = self.archive_edit.text().strip()
        try:
            config.save(self.cfg)
        except OSError:
            QMessageBox.warning(self, 'الحفظ', 'تعذّر حفظ مجلد الأرشيف في الإعدادات.')
            return
        self._status.showMessage('حُفظ مجلد الأرشيف.', 3500)

    def busy(self):
        return any(worker is not None and worker.isRunning()
                   for worker in (self.worker, self.name_check_worker))
