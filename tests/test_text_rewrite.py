import json
import urllib.error

import pytest

from arjif_archive.core.provider_selection import ExtractionConnection
from core import text_rewrite


def test_rewrite_falls_back_after_503_without_changing_the_prompt(monkeypatch):
    models = ['gemini-first', 'gemini-second']
    source = 'نص الطلب كاملًا دون تنظيف أو حذف.'
    answer = 'النص الذي أعاده النموذج كما هو.'
    seen = []
    monkeypatch.setattr(text_rewrite.config, 'load_settings', lambda: {'gemini_models': models})
    monkeypatch.setattr(
        text_rewrite.document_provider, 'resolve',
        lambda settings: ExtractionConnection('google', '', 'test-key'),
    )
    text_rewrite.gemini_ocr.reset_dead_models()

    class Response:
        def read(self):
            return json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {
                'parts': [{'text': answer}],
            }}]}, ensure_ascii=False).encode('utf-8')

    def respond(request, timeout):
        seen.append((request.full_url, json.loads(request.data)))
        if len(seen) == 1:
            raise urllib.error.HTTPError(request.full_url, 503, 'Unavailable', {}, None)
        return Response()

    monkeypatch.setattr(text_rewrite.gemini_ocr.urllib.request, 'urlopen', respond)

    result = text_rewrite.rewrite_text(source)

    with text_rewrite.GUIDE_PATH.open('r', encoding='utf-8-sig', newline='') as guide_file:
        exact_guide = guide_file.read()
    assert len(seen) == 2
    assert 'gemini-first:generateContent' in seen[0][0]
    assert 'gemini-second:generateContent' in seen[1][0]
    for _, body in seen:
        assert body['systemInstruction']['parts'][0]['text'] == exact_guide
        assert body['contents'][0]['parts'][0]['text'] == source
        assert body['generationConfig'] == {'temperature': 0.1}
    assert result == answer


def test_empty_source_is_rejected():
    with pytest.raises(text_rewrite.RewriteError, match='أضف نص الطلب'):
        text_rewrite.rewrite_text(' \n ')
