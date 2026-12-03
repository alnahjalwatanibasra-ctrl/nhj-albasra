# -*- coding: utf-8 -*-
"""صفحة «مشاركة الملفات»: مساحة واحدة موحّدة (ملفاتي + ملفات الزملاء) كبطاقات
أيقونات، مقسّمة بفواصل تاريخ حسب اليوم، مع بحث بالاسم، وتستقبل السحب والإفلات.
تعتمد على ShareService (P2P على الشبكة المحلية)."""
import os
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QLineEdit, QFrame, QScrollArea, QFileDialog, QMessageBox,
                               QProgressDialog, QLayout, QSizePolicy)
from PySide6.QtCore import Qt, QTimer, QSize, QRect, QPoint, Signal
from PySide6.QtGui import QPixmap, QPainter, QColor, QFont, QIcon
from .sharing_worker import RefreshWorker, DownloadWorker
from core.sharing import grouping

_EXT_LABEL = {'xlsx': 'XLS', 'xls': 'XLS', 'docx': 'DOC', 'doc': 'DOC', 'pdf': 'PDF',
              'jpg': 'IMG', 'jpeg': 'IMG', 'png': 'IMG', 'txt': 'TXT'}


def _type_label(t):
    t = (t or '').lower()
    return _EXT_LABEL.get(t, (t[:4].upper() or 'FILE'))


def _file_icon(t, faded=False):
    """أيقونة نوع الملف: بطاقة تركوازية مدوّرة باختصار الامتداد (بأسلوب هوية النهج)."""
    S = 2
    pm = QPixmap(64 * S, 64 * S)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor('#9DC3C0' if faded else '#13908C'))
    m = 9 * S
    p.drawRoundedRect(m, m, 64 * S - 2 * m, 64 * S - 2 * m, 11 * S, 11 * S)
    f = QFont('Segoe UI'); f.setPixelSize(15 * S); f.setBold(True)
    p.setFont(f)
    p.setPen(QColor('#FFFFFF'))
    p.drawText(pm.rect(), Qt.AlignCenter, _type_label(t))
    p.end()
    return QIcon(pm)


class FlowLayout(QLayout):
    """تخطيط انسيابي: يرصّ البطاقات يساراً ويلفّها لأسطر حسب العرض المتاح."""
    def __init__(self, parent=None, spacing=12):
        super().__init__(parent)
        self._items = []
        self._sp = spacing
        self.setContentsMargins(4, 4, 4, 4)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._layout(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _layout(self, rect, test):
        m = self.contentsMargins()
        x = rect.x() + m.left()
        y = rect.y() + m.top()
        right = rect.right() - m.right()
        line_h = 0
        for it in self._items:
            w = it.sizeHint().width()
            h = it.sizeHint().height()
            if x + w > right and line_h > 0:
                x = rect.x() + m.left()
                y += line_h + self._sp
                line_h = 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), it.sizeHint()))
            x += w + self._sp
            line_h = max(line_h, h)
        return y + line_h + m.bottom() - rect.y()


class FlowWidget(QWidget):
    """حاوية للتخطيط الانسيابي تُبلّغ ارتفاعها الصحيح حسب العرض (heightForWidth)
    حتى لا تتراكب البطاقات داخل منطقة التمرير."""
    def __init__(self):
        super().__init__()
        self.setStyleSheet('background:transparent')
        self._flow = FlowLayout(self)
        sp = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def addTile(self, tile):
        self._flow.addWidget(tile)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._flow.heightForWidth(w)

    def sizeHint(self):
        w = self.width() or 700
        return QSize(w, self._flow.heightForWidth(w))

    def resizeEvent(self, e):
        self.updateGeometry()
        super().resizeEvent(e)


class FileTile(QFrame):
    """بطاقة ملف: أيقونة + اسم + سطر مصدر. قابلة للتحديد والنقر المزدوج."""
    clicked = Signal(object)
    activated = Signal(object)

    def __init__(self, data):
        super().__init__()
        self.data = data
        self._sel = False
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName('tile')
        self.setFixedSize(120, 116)
        self.setCursor(Qt.PointingHandCursor)
        v = QVBoxLayout(self); v.setContentsMargins(4, 8, 4, 6); v.setSpacing(3)
        icon = QLabel(); icon.setAlignment(Qt.AlignCenter)
        icon.setPixmap(_file_icon(data['type'], data['faded']).pixmap(50, 50))
        icon.setStyleSheet('background:transparent')
        name = QLabel(data['name']); name.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        name.setWordWrap(True)
        name.setStyleSheet('background:transparent; color:#0A5A54; font-size:11px')
        sub = QLabel(data['sub']); sub.setAlignment(Qt.AlignHCenter)
        sub.setWordWrap(True)
        sub.setStyleSheet('background:transparent; color:#5f8a86; font-size:10px')
        v.addWidget(icon); v.addWidget(name); v.addWidget(sub, 1)
        self.setToolTip(f"{data['name']} — {data['sub']}")
        self._apply()

    def setSelected(self, b):
        self._sel = b
        self._apply()

    def _apply(self):
        bg = '#A2D8CA' if self._sel else 'transparent'
        self.setStyleSheet('#tile { border-radius:10px; background:%s; }' % bg)

    def mousePressEvent(self, e):
        self.clicked.emit(self.data)

    def mouseDoubleClickEvent(self, e):
        self.activated.emit(self.data)


class DropArea(QScrollArea):
    """منطقة التمرير التي تقبل إفلات أي ملف لمشاركته."""
    filesDropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setAcceptDrops(True)
        self.setStyleSheet(
            'QScrollArea { background:#CDEBE1; border:2px dashed #6FBFB4;'
            ' border-radius:12px; }')

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
            if paths:
                self.filesDropped.emit(paths)
            e.acceptProposedAction()


class SharingPage(QWidget):
    def __init__(self, service):
        super().__init__()
        self.service = service
        self._selected = None
        v = QVBoxLayout(self); v.setContentsMargins(28, 16, 28, 14); v.setSpacing(9)

        hint = QLabel('اسحب ملفات إلى المساحة لمشاركتها مع أجهزة المكتب على نفس الشبكة '
                      '(يمكن عدّة ملفات معاً). أول مرة قد يسألك ويندوز عن السماح — اضغط «سماح».')
        hint.setWordWrap(True); hint.setStyleSheet('color:#7d8587')
        v.addWidget(hint)

        self.search = QLineEdit()
        self.search.setPlaceholderText('🔍 بحث بالاسم أو باسم المُشارِك...')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._rebuild)
        v.addWidget(self.search)

        self.area = DropArea()
        self.area.filesDropped.connect(self.add_files)
        self.container = QWidget()
        self.container.setStyleSheet('background:transparent')
        self.vbox = QVBoxLayout(self.container)
        self.vbox.setContentsMargins(6, 6, 6, 6); self.vbox.setSpacing(4)
        self.vbox.setAlignment(Qt.AlignTop)
        self.area.setWidget(self.container)
        v.addWidget(self.area, 1)

        self.lbl_empty = QLabel('لا توجد ملفات مشاركة بعد — اسحب ملفاتك هنا.')
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        self.lbl_empty.setStyleSheet('color:#8aa3a1')
        v.addWidget(self.lbl_empty)

        bar = QHBoxLayout()
        self.btn_go = QPushButton('تنزيل / فتح المحدد'); self.btn_go.setObjectName('primary')
        self.btn_go.clicked.connect(self._activate_selected)
        b_pick = QPushButton('اختيار ملفات...'); b_pick.setObjectName('ghost')
        b_pick.clicked.connect(self._pick)
        b_open = QPushButton('فتح مجلد المستلمات'); b_open.setObjectName('ghost')
        b_open.clicked.connect(self._open_received)
        self.btn_rm = QPushButton('إزالة من المشاركة'); self.btn_rm.setObjectName('danger')
        self.btn_rm.clicked.connect(self._remove_selected)
        bar.addWidget(self.btn_go); bar.addWidget(b_pick); bar.addWidget(b_open)
        bar.addStretch(1); bar.addWidget(self.btn_rm)
        v.addLayout(bar)

        self._tiles = []
        self._timer = QTimer(self); self._timer.setInterval(4000)
        self._timer.timeout.connect(self._refresh_incoming)
        self.refresh()

    def busy(self):
        return any(worker is not None and worker.isRunning() for worker in (
            getattr(self, '_dw', None), getattr(self, '_rw', None),
        ))

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    # -- المشاركة --
    def add_files(self, paths):
        for p in paths:
            if p and os.path.isfile(p):
                self.service.share(p)
        self.refresh()

    def _pick(self):
        paths, _ = QFileDialog.getOpenFileNames(self, 'اختر ملفات للمشاركة', '',
                                                'كل الملفات (*.*)')
        self.add_files(paths)

    def _open_received(self):
        if os.path.isdir(self.service.received):
            os.startfile(self.service.received)

    def _open_path(self, path):
        """يفتح الملف؛ وإن تعذّر (نوع بلا برنامج مرتبط، كـ PDF بلا قارئ) يفتح مجلده."""
        try:
            os.startfile(path)
            return
        except Exception:
            pass
        import subprocess
        ext = os.path.splitext(path)[1] or '؟'
        QMessageBox.information(
            self, 'الملف محفوظ',
            f'الملف محفوظ:\n{path}\n\nلكن لا يوجد برنامج مرتبط بنوع «{ext}» لفتحه. '
            'سأفتح لك مجلده.')
        try:
            subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])
        except Exception:
            self._open_received()

    # -- التحديد والإجراءات --
    def _on_tile_clicked(self, data):
        self._selected = data
        for t in self._tiles:
            t.setSelected(t.data is data)
        self._sync_buttons()

    def _sync_buttons(self):
        d = self._selected
        self.btn_go.setEnabled(d is not None)
        if d and d['kind'] == 'mine':
            self.btn_rm.setEnabled(True); self.btn_rm.setText('إزالة من المشاركة')
        elif d and d['kind'] == 'peer':
            self.btn_rm.setEnabled(True); self.btn_rm.setText('إزالة من قائمتي')
        else:
            self.btn_rm.setEnabled(False); self.btn_rm.setText('إزالة من المشاركة')

    def _activate_selected(self):
        if self._selected:
            self._activate(self._selected)

    def _activate(self, d):
        """ملف زميل ⟵ تنزيل، وملفي ⟵ فتحه من مكانه."""
        if d['kind'] == 'mine':
            if os.path.exists(d['path']):
                self._open_path(d['path'])
            else:
                QMessageBox.information(self, 'الملف مفقود',
                                        'الأصل لم يعد موجوداً في مكانه على جهازك.')
            return
        self._download(d['row'])

    def _remove_selected(self):
        d = self._selected
        if not d:
            return
        if d['kind'] == 'mine':
            if QMessageBox.question(
                    self, 'إزالة',
                    'إزالة هذا الملف من المشاركة؟ (لن يُحذف الأصل من جهازك)'
                    ) == QMessageBox.StandardButton.Yes:
                self.service.unshare(d['id'])
                self.refresh()
        else:
            r = d['row']
            if QMessageBox.question(
                    self, 'إزالة من قائمتي',
                    'إزالة هذا الملف من قائمتك؟\n'
                    '(إن كان صاحبه ما زال يشاركه ومتصلاً فسيعود؛ وإن كان قد حذفه فلن يعود.)'
                    ) == QMessageBox.StandardButton.Yes:
                self.service.forget_incoming(r['peer_id'], r['id'])
                self.refresh()

    # -- التنزيل --
    def _download(self, row):
        if not row.get('peer_online') or not row.get('available'):
            QMessageBox.information(self, 'غير متاح',
                                    'هذا الملف غير متاح الآن (جهاز صاحبه مطفأ). حاول لاحقاً.')
            return
        if getattr(self, '_dw', None) is not None and self._dw.isRunning():
            return
        dlg = QProgressDialog('جاري التنزيل...', 'إلغاء', 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        self._dw = DownloadWorker(self.service, row)
        self._dw.progressed.connect(
            lambda d, t: dlg.setValue(int(d * 100 / t)) if t else None)
        self._dw.finished_ok.connect(lambda p: (dlg.close(), self._downloaded(p)))
        self._dw.failed.connect(lambda e: (dlg.close(), QMessageBox.warning(
            self, 'تعذّر التنزيل', 'انقطع الاتصال، حاول لاحقاً.')))
        self._dw.start()

    def _downloaded(self, path):
        box = QMessageBox(self); box.setWindowTitle('اكتمل التنزيل')
        box.setText(f'تم حفظ «{os.path.basename(path)}» في مجلد المستلمات.')
        b_open = box.addButton('فتح الملف', QMessageBox.ButtonRole.AcceptRole)
        b_dir = box.addButton('فتح المجلد', QMessageBox.ButtonRole.ActionRole)
        box.addButton('إغلاق', QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is b_open:
            self._open_path(path)
        elif box.clickedButton() is b_dir:
            self._open_received()

    # -- التحديث --
    def _refresh_incoming(self):
        # حماية QThread: لا تُنشئ عاملاً جديداً وآخر ما زال يعمل (إصلاح الإغلاق المتزامن)
        if getattr(self, '_rw', None) is not None and self._rw.isRunning():
            return
        if self.service.peers():
            self._rw = RefreshWorker(self.service)
            self._rw.done.connect(self._refresh_visible)
            self._rw.start()
        else:
            self.refresh()

    def _refresh_visible(self):
        if self.isVisible():
            self.refresh()

    def _all_rows(self):
        """كل الملفات: ملفاتي + ملفات الزملاء، الأحدث أولاً."""
        rows = []
        for f in self.service.my_files():
            avail = os.path.exists(f['path'])
            dl = f.get('downloaded_by') or []
            sub = ('✔ نزّله: ' + '، '.join(dl)) if dl else (
                'منك' if avail else '⚠️ الأصل مفقود')
            rows.append({'kind': 'mine', 'sort': f.get('shared_at', 0),
                         'name': f['name'], 'type': f['type'], 'sub': sub,
                         'faded': not avail, 'id': f['id'], 'path': f['path']})
        for r in self.service.incoming():
            if r['peer_online'] and r['available']:
                sub, faded = f"من: {r['peer_name']}", False
            elif not r['peer_online']:
                sub, faded = f"من: {r['peer_name']} — غير متاح الآن", True
            else:
                sub, faded = f"من: {r['peer_name']} — الأصل مفقود", True
            rows.append({'kind': 'peer', 'sort': r.get('shared_at', 0),
                         'name': r['name'], 'type': r['type'], 'sub': sub,
                         'faded': faded, 'row': r})
        rows.sort(key=lambda x: x['sort'], reverse=True)
        return rows

    def refresh(self):
        self._rows_cache = self._all_rows()
        self._rebuild()

    def _clear_container(self):
        while self.vbox.count():
            item = self.vbox.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                self._delete_layout(item.layout())

    def _delete_layout(self, lay):
        while lay.count():
            it = lay.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()
        lay.deleteLater()

    def _day_divider(self, label):
        row = QWidget(); row.setStyleSheet('background:transparent')
        h = QHBoxLayout(row); h.setContentsMargins(2, 6, 2, 2); h.setSpacing(8)
        line1 = QFrame(); line1.setFrameShape(QFrame.HLine)
        line1.setStyleSheet('color:#6FBFB4')
        line2 = QFrame(); line2.setFrameShape(QFrame.HLine)
        line2.setStyleSheet('color:#6FBFB4')
        lbl = QLabel(label)
        lbl.setStyleSheet('color:#0A5A54; font-weight:700; font-size:12px;'
                          ' background:transparent; padding:0 6px')
        h.addWidget(line1, 1); h.addWidget(lbl); h.addWidget(line2, 1)
        return row

    def _rebuild(self):
        """يعيد بناء المساحة: تصفية بالبحث ⟵ تجميع حسب اليوم ⟵ فواصل + بطاقات."""
        self._clear_container()
        self._tiles = []
        rows = grouping.filter_rows(getattr(self, '_rows_cache', []), self.search.text())
        groups = grouping.group_by_day(rows)
        for label, items in groups:
            self.vbox.addWidget(self._day_divider(label))
            flow_host = FlowWidget()
            for d in items:
                tile = FileTile(d)
                tile.clicked.connect(self._on_tile_clicked)
                tile.activated.connect(self._activate)
                if self._selected is not None and (
                        (d.get('id') and d.get('id') == self._selected.get('id')) or
                        (d.get('row') and self._selected.get('row') and
                         d['row'].get('id') == self._selected['row'].get('id'))):
                    tile.setSelected(True)
                flow_host.addTile(tile)
                self._tiles.append(tile)
            self.vbox.addWidget(flow_host)
        self.vbox.addStretch(1)
        has_any = bool(getattr(self, '_rows_cache', []))
        self.lbl_empty.setVisible(not has_any)
        if has_any and not rows:
            self.lbl_empty.setText('لا نتائج مطابقة للبحث.')
            self.lbl_empty.setVisible(True)
        else:
            self.lbl_empty.setText('لا توجد ملفات مشاركة بعد — اسحب ملفاتك هنا.')
        self._sync_buttons()
