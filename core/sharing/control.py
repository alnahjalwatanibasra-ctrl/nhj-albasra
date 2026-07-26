# -*- coding: utf-8 -*-
"""توجيه واجهة التحكّم المحلية (127.0.0.1) بين التطبيق وخدمة الخلفية.
دالة نقية `control_route` قابلة للاختبار: تعرض حالة المشاركة وتنفّذ الإجراءات."""
import os


def control_route(service, method, path, body):
    """يعيد (status, dict). `service` يحاكي ShareService."""
    body = body or {}
    if path == '/ping':
        return 200, {'ok': True, 'device': getattr(service, 'device_id', '')}
    if path == '/state':
        return 200, {
            'my_files': service.my_files(),
            'incoming': service.incoming(),
            'received': getattr(service, 'received', ''),
        }
    if path == '/share':
        p = body.get('path')
        if not p or not os.path.isfile(p):
            return 400, {'error': 'ملف غير صالح'}
        return 200, {'id': service.share(p)}
    if path == '/unshare':
        service.unshare(body.get('id'))
        return 200, {'ok': True}
    if path == '/forget':
        service.forget_incoming(body.get('peer_id'), body.get('file_id'))
        return 200, {'ok': True}
    if path == '/download':
        rows = [r for r in service.incoming()
                if r.get('peer_id') == body.get('peer_id')
                and r.get('id') == body.get('file_id')]
        if not rows:
            return 404, {'error': 'الملف لم يعد موجوداً'}
        try:
            return 200, {'path': service.download(rows[0])}
        except Exception as e:
            return 500, {'error': type(e).__name__}
    return 404, {'error': 'غير معروف'}
