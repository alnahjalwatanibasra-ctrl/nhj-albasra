# -*- coding: utf-8 -*-
"""عميل رقيق لخدمة الخلفية عبر واجهة التحكّم المحلية. يحاكي واجهة ShareService
التي تستخدمها صفحة المشاركة، فلا تحتاج الصفحة أي تغيير (duck typing)."""
import json, urllib.request
from .daemon import CONTROL_HOST, CONTROL_PORT


class DaemonClient:
    def __init__(self, host=CONTROL_HOST, port=CONTROL_PORT):
        self._base = f'http://{host}:{port}'
        self._state = {'my_files': [], 'incoming': [], 'received': ''}
        self.received = ''
        self.refresh()

    def _call(self, path, body=None, timeout=5):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(self._base + path, data=data,
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))

    # -- القراءة (من الحالة المخزّنة محلياً؛ refresh يجلبها من الخدمة) --
    def refresh(self):
        try:
            self._state = self._call('/state')
            self.received = self._state.get('received', '')
        except Exception:
            pass

    def my_files(self):
        return self._state.get('my_files', [])

    def incoming(self):
        return self._state.get('incoming', [])

    def peers(self):
        # نُبقيها «مشغولة» دائماً حتى يعيد المؤقّت جلب الحالة من الخدمة كل دورة
        return [1]

    # -- الإجراءات (تُمرَّر للخدمة) --
    def share(self, path):
        try:
            return self._call('/share', {'path': path}).get('id')
        except Exception:
            return None

    def unshare(self, fid):
        try:
            self._call('/unshare', {'id': fid})
        except Exception:
            pass

    def forget_incoming(self, peer_id, file_id):
        try:
            self._call('/forget', {'peer_id': peer_id, 'file_id': file_id})
        except Exception:
            pass

    def resolve_missing(self, fid, new_path):
        pass        # الخدمة تملك السجل

    def download(self, row, progress=None):
        r = self._call('/download',
                       {'peer_id': row['peer_id'], 'file_id': row['id']}, timeout=180)
        if 'path' not in r:
            raise ConnectionError(r.get('error', 'فشل التنزيل'))
        return r['path']

    def stop(self):
        pass        # الخدمة تبقى تعمل في الخلفية بعد إغلاق التطبيق
