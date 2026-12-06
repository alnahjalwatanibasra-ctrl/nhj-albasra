import json

from arjif_archive.core.provider_selection import ExtractionConnection
from core import text_rewrite


def test_google_receives_only_the_exact_guide_and_returns_plain_text_unchanged(monkeypatch):
    source = '  نص الطلب\nرقم الهاتف: ٠٧٧٠٠٠٠٠٠٠٠\n'
    answer = 'إلى/ جهة أخرى\nمسودة النموذج بلا تعديل محلي.'
    sent = []
    monkeypatch.setattr(
        text_rewrite.config, 'load_settings',
        lambda: {'gemini_models': ['gemini-3.5-flash-lite']},
    )
    monkeypatch.setattr(
        text_rewrite.document_provider, 'resolve',
        lambda settings: ExtractionConnection('google', 'gemini-3.5-flash-lite', 'test-key'),
    )

    class Response:
        def read(self):
            return json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {
                'parts': [{'text': answer}],
            }}]}, ensure_ascii=False).encode('utf-8')

    def fake_urlopen(request, timeout):
        sent.append(json.loads(request.data))
        return Response()

    monkeypatch.setattr(text_rewrite.gemini_ocr.urllib.request, 'urlopen', fake_urlopen)
    text_rewrite.gemini_ocr.reset_dead_models()

    result = text_rewrite.rewrite_text(source)

    with text_rewrite.GUIDE_PATH.open('r', encoding='utf-8-sig', newline='') as guide_file:
        exact_guide = guide_file.read()
    request = sent[0]
    generation = request['generationConfig']
    assert request['systemInstruction']['parts'][0]['text'] == exact_guide
    assert request['contents'][0]['parts'][0]['text'] == source
    assert generation == {'temperature': 0.1}
    assert result == answer


def test_alternate_provider_receives_only_the_exact_guide_and_raw_source(monkeypatch):
    source = 'نص الطلب ورقم الهاتف 07700000000\n'
    answer = 'المسودة كما أرجعها النموذج.'
    seen = []
    monkeypatch.setattr(text_rewrite.config, 'load_settings', lambda: {})
    monkeypatch.setattr(
        text_rewrite.document_provider, 'resolve',
        lambda settings: ExtractionConnection('openai', 'gpt-test', 'test-key'),
    )

    def complete_text(connection, text, instructions):
        seen.append((connection.provider, text, instructions))
        return answer

    monkeypatch.setattr(text_rewrite.document_provider, 'complete_text', complete_text)

    result = text_rewrite.rewrite_text(source)

    with text_rewrite.GUIDE_PATH.open('r', encoding='utf-8-sig', newline='') as guide_file:
        exact_guide = guide_file.read()
    assert seen == [('openai', source, exact_guide)]
    assert result == answer
