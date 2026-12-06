import pytest
from PIL import Image

from arjif_archive.core.provider_selection import read_connection
from core import document_provider


@pytest.mark.parametrize('filename,key,provider', [
    ('openai.txt', 'sk-proj-example-local-test', 'openai'),
    ('claude.txt', 'sk-ant-api03-example-local-test', 'anthropic'),
    ('deepseek.txt', 'sk-' + 'x' * 24, 'deepseek'),
])
def test_shared_key_routes_ocr_and_register_to_same_provider(tmp_path, monkeypatch, filename, key, provider):
    keyfile = tmp_path / filename
    keyfile.write_text(key, encoding='utf-8')
    connection = document_provider.resolve({'key_file': str(keyfile)})
    assert connection == read_connection(str(keyfile))
    image = tmp_path / 'test.png'
    Image.new('RGB', (20, 20), 'white').save(image)
    calls = []

    def read_pages(selected, credential, parts, schema, *, system_instruction):
        calls.append(selected)
        assert selected == provider and credential == key
        assert system_instruction and parts[1]['inline_data']['mime_type'] == 'image/png'
        if 'headers' in schema['properties']:
            return {'headers': ['اسم صاحب الكتاب'], 'rows': [{'values': ['اسم تجريبي']}]}
        return {'text': 'سطر تجريبي'}

    monkeypatch.setattr(document_provider, 'read_pages', read_pages)
    assert document_provider.extract_text(connection, image, [], None)['text'] == 'سطر تجريبي'
    table = document_provider.extract_register(connection, image, [], None, None)
    assert table['rows'][0]['cells']['اسم صاحب الكتاب']['v'] == 'اسم تجريبي'
    assert calls == [provider, provider]


def test_rewrite_uses_alternate_provider_with_only_current_text_and_instructions(tmp_path, monkeypatch):
    from core import config, text_rewrite

    keyfile = tmp_path / 'openai.txt'
    keyfile.write_text('sk-proj-example-local-test', encoding='utf-8')
    monkeypatch.setattr(config, 'load_settings', lambda: {'key_file': str(keyfile)})
    seen = []
    results = iter(['طلب أول كما أعاده النموذج.', 'طلب ثان كما أعاده النموذج.'])
    with text_rewrite.GUIDE_PATH.open('r', encoding='utf-8-sig', newline='') as guide_file:
        guide = guide_file.read()

    def write_text(provider, key, text, instructions):
        seen.append((provider, text, instructions))
        assert instructions == guide
        assert key == 'sk-proj-example-local-test'
        return next(results)

    monkeypatch.setattr(document_provider, 'write_text', write_text)
    first = text_rewrite.rewrite_text('نص المعاملة الأولى')
    second = text_rewrite.rewrite_text('نص المعاملة الثانية')
    assert first == 'طلب أول كما أعاده النموذج.'
    assert second == 'طلب ثان كما أعاده النموذج.'
    assert seen == [('openai', 'نص المعاملة الأولى', guide),
                    ('openai', 'نص المعاملة الثانية', guide)]
