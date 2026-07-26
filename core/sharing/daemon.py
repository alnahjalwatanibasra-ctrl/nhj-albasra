# -*- coding: utf-8 -*-
"""خدمة المشاركة الخلفية الخفيفة (بلا واجهة Qt): تشغّل ShareService بهوية ثابتة
+ واجهة تحكّم محلية على 127.0.0.1 يتصل بها التطبيق. مثيل واحد فقط."""
import json, socket, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from .service import ShareService
from .control import control_route

CONTROL_HOST = '127.0.0.1'
CONTROL_PORT = 48720          # منفذ التحكّم المحلي (لا يُبثّ على الشبكة)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _read_body(self):
        try:
            n = int(self.headers.get('Content-Length') or 0)
            return json.loads(self.rfile.read(n).decode('utf-8')) if n else {}
        except Exception:
            return {}

    def _send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def do_GET(self):
        s, o = control_route(self.server.service, 'GET', self.path.split('?')[0], {})
        self._send(s, o)

    def do_POST(self):
        s, o = control_route(self.server.service, 'POST',
                             self.path.split('?')[0], self._read_body())
        self._send(s, o)


def is_running(host=CONTROL_HOST, port=CONTROL_PORT, timeout=1.0):
    """هل خدمة خلفية تعمل بالفعل؟ (منفذ التحكّم يستجيب)"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def run_daemon():
    """يشغّل الخدمة + واجهة التحكّم للأبد. يعود فوراً إن كانت خدمة أخرى تعمل (مثيل واحد)."""
    from core import config
    try:
        ctrl = ThreadingHTTPServer((CONTROL_HOST, CONTROL_PORT), _Handler)
    except OSError:
        return 0        # منفذ التحكّم محجوز ⟵ خدمة أخرى تعمل بالفعل
    svc = ShareService(config.APP_DIR, lambda: config.device_name(),
                       device_id=config.device_id())
    svc.start()
    ctrl.service = svc

    def _refresher():
        while True:
            try:
                svc.refresh()
            except Exception:
                pass
            time.sleep(4)

    threading.Thread(target=_refresher, daemon=True).start()
    try:
        ctrl.serve_forever()
    finally:
        svc.stop()
    return 0
