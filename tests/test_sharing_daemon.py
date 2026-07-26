# -*- coding: utf-8 -*-
"""خدمة المشاركة الخلفية: توجيه التحكّم النقي + العميل الرقيق + الهوية الثابتة."""
import threading
from http.server import ThreadingHTTPServer
from core.sharing.control import control_route
from core.sharing.daemon import _Handler
from core.sharing.daemon_client import DaemonClient
from core import config


class FakeService:
    device_id = 'dev-fixed'
    received = 'C:/received'

    def __init__(self):
        self.shared = []
        self.removed = []
        self.forgot = []
        self.downloaded = []
        self._incoming = [{'peer_id': 'p1', 'id': 'f1', 'name': 'a.pdf',
                           'type': 'pdf', 'peer_online': True, 'available': True,
                           'shared_at': 1.0}]

    def my_files(self):
        return [{'id': s, 'name': 'x'} for s in self.shared]

    def incoming(self):
        return self._incoming

    def share(self, path):
        self.shared.append('nid'); return 'nid'

    def unshare(self, fid):
        self.removed.append(fid)

    def forget_incoming(self, peer_id, file_id):
        self.forgot.append((peer_id, file_id))

    def download(self, row):
        self.downloaded.append(row['id']); return 'C:/received/a.pdf'


def test_control_route_state_and_actions(tmp_path):
    svc = FakeService()
    assert control_route(svc, 'GET', '/ping', {})[0] == 200
    st = control_route(svc, 'GET', '/state', {})[1]
    assert st['received'] == 'C:/received' and st['incoming'][0]['id'] == 'f1'
    f = tmp_path / 'doc.pdf'; f.write_bytes(b'%PDF')
    assert control_route(svc, 'POST', '/share', {'path': str(f)})[1]['id'] == 'nid'
    assert control_route(svc, 'POST', '/share', {'path': 'nope'})[0] == 400
    control_route(svc, 'POST', '/unshare', {'id': 'z'})
    assert svc.removed == ['z']
    control_route(svc, 'POST', '/forget', {'peer_id': 'p1', 'file_id': 'f1'})
    assert svc.forgot == [('p1', 'f1')]
    r = control_route(svc, 'POST', '/download', {'peer_id': 'p1', 'file_id': 'f1'})
    assert r[1]['path'].endswith('a.pdf') and svc.downloaded == ['f1']
    assert control_route(svc, 'POST', '/download',
                         {'peer_id': 'x', 'file_id': 'y'})[0] == 404


def test_daemon_client_against_real_control_server(tmp_path):
    svc = FakeService()
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    httpd.service = svc
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        c = DaemonClient(host='127.0.0.1', port=port)
        assert c.received == 'C:/received'
        assert c.incoming()[0]['id'] == 'f1'
        f = tmp_path / 'r.pdf'; f.write_bytes(b'%PDF')
        assert c.share(str(f)) == 'nid'
        saved = c.download({'peer_id': 'p1', 'id': 'f1'})
        assert saved.endswith('a.pdf')
        c.unshare('q'); assert 'q' in svc.removed
        c.forget_incoming('p1', 'f1'); assert ('p1', 'f1') in svc.forgot
    finally:
        httpd.shutdown(); httpd.server_close()


def test_device_id_stable(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'APP_DIR', str(tmp_path))
    a = config.device_id()
    b = config.device_id()
    assert a and a == b                       # ثابت بين النداءات


def test_autostart_command_has_flag():
    from core import autostart
    assert '--share-daemon' in autostart.daemon_command()
