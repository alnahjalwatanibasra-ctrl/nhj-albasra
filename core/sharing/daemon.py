# -*- coding: utf-8 -*-
"""خدمة المشاركة الخلفية الخفيفة (بلا واجهة Qt): تشغّل ShareService بهوية ثابتة
+ واجهة تحكّم محلية على 127.0.0.1 يتصل بها التطبيق. مثيل واحد فقط."""
import json, os, socket, sys, threading
from contextlib import nullcontext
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
        path = self.path.split('?')[0]
        if path == '/stop-for-update':
            self._stop_for_update()
            return
        activity = getattr(self.server, 'transfer_activity', None)
        with activity.transfer() if activity is not None else nullcontext(True) as allowed:
            if not allowed:
                self._send(503, {'error': 'تحديث التطبيق جارٍ'})
                return
            status, body = control_route(self.server.service, 'POST', path, self._read_body())
            self._send(status, body)

    def _stop_for_update(self):
        if self.headers.get('Content-Type') != 'application/json' or self.headers.get('Origin'):
            self._send(400, {'ok': False})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            length = 0
        if not 0 < length <= 32768:
            self._send(400, {'ok': False})
            return
        executable = getattr(self.server, 'executable_for_update', '')
        body = self._read_body()
        target = body.get('exe') if isinstance(body, dict) else None
        if (not executable or not isinstance(target, str)
                or os.path.normcase(executable) != os.path.normcase(target)):
            self._send(200, {'ok': True, 'stopping': False})
            return
        if not self.server.transfer_activity.reserve_shutdown():
            self._send(409, {'ok': False})
            return
        self._send(200, {'ok': True, 'stopping': True})
        threading.Thread(target=self.server.shutdown, daemon=True).start()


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
    ctrl.transfer_activity = svc.server.transfer_activity
    ctrl.executable_for_update = sys.executable if getattr(sys, 'frozen', False) else ''
    stopped = threading.Event()

    def _refresher():
        while not stopped.is_set():
            with ctrl.transfer_activity.transfer() as allowed:
                if allowed:
                    try:
                        svc.refresh()
                    except Exception:
                        pass
            stopped.wait(4)

    threading.Thread(target=_refresher, daemon=True).start()
    try:
        ctrl.serve_forever()
    finally:
        stopped.set()
        ctrl.server_close()
        svc.stop()
    return 0
