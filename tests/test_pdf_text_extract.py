# -*- coding: utf-8 -*-
"""استخراج النصوص يقبل PDF: يُرسل كما هو بنوع application/pdf (Gemini يقرأ صفحاته)."""
from PIL import Image
from core import gemini_ocr as G


def test_is_pdf():
    assert G.is_pdf('x.pdf') and G.is_pdf('A.PDF')
    assert not G.is_pdf('x.jpg') and not G.is_pdf('')


def test_prepare_file_bytes_pdf_sent_as_is(tmp_path):
    p = tmp_path / 'doc.pdf'
    p.write_bytes(b'%PDF-1.7 hello')
    data, mime = G.prepare_file_bytes(str(p))
    assert mime == 'application/pdf'
    assert data == b'%PDF-1.7 hello'          # بلا إعادة ترميز


def test_prepare_file_bytes_image_uses_image_mime(tmp_path):
    p = tmp_path / 'a.jpg'
    Image.new('RGB', (1000, 800)).save(p, 'JPEG')
    data, mime = G.prepare_file_bytes(str(p))
    assert mime == 'image/jpeg'
    assert data[:2] == b'\xff\xd8'             # JPEG


def test_call_forwards_pdf_mime(monkeypatch):
    """_call يضع نوع البيانات الممرَّر في inline_data (image/jpeg افتراضاً، أو pdf)."""
    captured = {}

    class _Resp:
        def read(self):
            import json
            return json.dumps(
                {'candidates': [{'content': {'parts': [{'text': 'نص'}]}}]}).encode()

    def fake_urlopen(req, timeout=300):
        import json
        captured['body'] = json.loads(req.data.decode())
        return _Resp()

    monkeypatch.setattr(G.urllib.request, 'urlopen', fake_urlopen)
    G._call('k', 'm', b'PDFDATA', prompt='p', mime=None,
            thinking=0, data_mime='application/pdf')
    part = captured['body']['contents'][0]['parts'][1]['inline_data']
    assert part['mime_type'] == 'application/pdf'
