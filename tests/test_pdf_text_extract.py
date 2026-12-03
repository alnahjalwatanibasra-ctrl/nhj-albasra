# -*- coding: utf-8 -*-
"""استخراج النصوص يقبل PDF: يُرسل كما هو بنوع application/pdf (Gemini يقرأ صفحاته)."""
import urllib.error

import pytest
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


def test_prepare_file_bytes_keeps_png_mime_and_original_pixels(tmp_path):
    path = tmp_path / 'letter.png'
    Image.new('RGB', (1200, 1700), 'white').save(path, 'PNG')
    assert G.prepare_file_bytes(path) == (path.read_bytes(), 'image/png')


def test_failed_ocr_model_does_not_delay_healthy_alternative(monkeypatch):
    G.reset_dead_models()
    payload = b'%PDF-1.7'
    monkeypatch.setattr(G, 'prepare_file_bytes', lambda path: (payload, 'application/pdf'))
    calls = []

    def call(key, model, data, *, timeout, prompt, mime, thinking, data_mime):
        calls.append(model)
        assert data is payload and data_mime == 'application/pdf'
        assert timeout == G.TEXT_PDF_REQUEST_TIMEOUT
        assert '——— الصفحة 2 ———' in prompt
        if model == 'primary':
            raise urllib.error.HTTPError('https://example.test', 503, '', {}, None)
        return 'كتاب رسمي'

    monkeypatch.setattr(G, '_call', call)
    monkeypatch.setattr(G.time, 'sleep', lambda seconds: pytest.fail('Waited before fallback'))
    result = G.extract_text_image('test-key', 'letter.pdf', ['primary', 'backup'])
    assert result == {'text': 'كتاب رسمي', 'model': 'backup'}
    assert calls == ['primary', 'backup']


def test_extraction_retry_budgets_and_single_retry(monkeypatch):
    G.reset_dead_models()
    monkeypatch.setattr(G, 'prepare_file_bytes', lambda path: (b'jpeg', 'image/jpeg'))
    now = 1000
    timeouts = []
    monkeypatch.setattr(G.time, 'monotonic', lambda: now)

    def timeout(*args, timeout, **kwargs):
        nonlocal now
        timeouts.append(timeout)
        now += timeout
        raise TimeoutError('simulated network failure')

    def delay(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(G, '_call', timeout)
    monkeypatch.setattr(G.time, 'sleep', delay)
    with pytest.raises(RuntimeError, match='TimeoutError'):
        G.extract_text_image('test-key', 'letter.jpg', ['primary'])
    assert timeouts == [G.TEXT_IMAGE_REQUEST_TIMEOUT, G.TEXT_IMAGE_REQUEST_TIMEOUT]

    timeouts.clear()
    with pytest.raises(RuntimeError, match='TimeoutError'):
        G.extract_text_image('test-key', 'letter.jpg', ['one', 'two', 'three', 'four'])
    assert sum(timeouts) == G.TEXT_IMAGE_RETRY_BUDGET
    assert len(timeouts) == 3


def test_ocr_partial_model_response_is_not_treated_as_complete(monkeypatch):
    class Response:
        def read(self):
            return b'{"candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[{"text":"partial"}]}}]}'

    monkeypatch.setattr(G.urllib.request, 'urlopen', lambda *a, **kw: Response())
    with pytest.raises(ValueError, match='اكتمال النص'):
        G._call('test-key', 'model', b'%PDF', mime=None, data_mime='application/pdf')


def test_generate_text_requests_json_and_uses_gemini_3_thinking_level(monkeypatch):
    import json
    captured = {}

    class Response:
        def read(self):
            content = {'parts': [{'text': json.dumps({'name': 'EXAMPLE'})}]}
            return json.dumps({'candidates': [{'content': content}]}).encode()

    def respond(request, *, timeout):
        captured.update(json.loads(request.data))
        return Response()

    monkeypatch.setattr(G.urllib.request, 'urlopen', respond)
    assert G.generate_text('test-key', 'models/gemini-3.5-flash-lite', 'input', 'system',
                           response_mime='application/json') == {'name': 'EXAMPLE'}
    assert captured['generationConfig']['thinkingConfig'] == {'thinkingLevel': 'MINIMAL'}
    assert captured['generationConfig']['responseMimeType'] == 'application/json'


def test_text_models_reuse_success_and_cooldown_is_per_key(monkeypatch):
    G.reset_dead_models()
    now = 1000
    monkeypatch.setattr(G.time, 'monotonic', lambda: now)
    models = ['primary', 'fallback']
    G.note_text_model_failure('first', 'primary', 503)
    assert G.text_model_order('first', models, 'rewrite') == ['fallback']
    assert G.text_model_order('second', models, 'rewrite') == models
    G.note_text_model_success('first', models, 'image', 'fallback')
    G.note_text_model_failure('first', 'fallback', 429)
    with pytest.raises(G.ModelsCoolingDown):
        G.text_model_order('first', models, 'image')
    now += 61
    assert G.text_model_order('first', models, 'image') == ['fallback', 'primary']
    assert G.text_model_order('first', models, 'rewrite') == models


def test_raw_ocr_starts_with_lite_for_default_settings_but_preserves_custom_order():
    from core import config
    assert config.raw_ocr_models(config.DEFAULTS)[0] == 'gemini-3.5-flash-lite'
    assert config.raw_ocr_models({'gemini_models': ['custom-a', 'custom-b']}) == ['custom-a', 'custom-b']
    assert G._thinking_config('gemini-flash-lite-latest', 0) == {'thinkingLevel': 'MINIMAL'}


def test_single_page_pdf_uses_short_timeout_without_changing_payload(monkeypatch, tmp_path):
    import pymupdf

    filename = tmp_path / 'one.pdf'
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(filename)

    seen = {}

    def read(key, model, data, **kwargs):
        seen.update(kwargs)
        assert data == filename.read_bytes()
        return 'نص'

    monkeypatch.setattr(G, '_call', read)
    assert G.extract_text_image('test-single-pdf-key', filename, ['test-model'])['text'] == 'نص'
    assert seen['timeout'] == G.TEXT_ONE_PAGE_PDF_REQUEST_TIMEOUT
    assert seen['data_mime'] == 'application/pdf'


def test_multipage_pdf_rejects_missing_pages_and_blank_ocr():
    with pytest.raises(ValueError, match='نص فارغ'):
        G.validate_ocr_text('   ', None)
    with pytest.raises(ValueError, match='غير مكتمل'):
        G.validate_ocr_text('نص الصفحة الأولى فقط', 2)
    with pytest.raises(ValueError, match='غير مكتمل'):
        G.validate_ocr_text('صفحة أولى\n——— الصفحة 3 ———\nصفحة ثانية', 2)
    assert G.validate_ocr_text('صفحة أولى\n——— الصفحة ٢ ———\n[صفحة فارغة]', 2)
