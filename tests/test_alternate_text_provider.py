import pytest

from arjif_archive.core import alternate_providers


@pytest.mark.parametrize('provider,reply', [
    ('openai', {
        'status': 'completed',
        'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'الرد'}]}],
    }),
    ('anthropic', {
        'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'الرد'}],
    }),
    ('deepseek', {
        'choices': [{'finish_reason': 'stop', 'message': {'content': 'الرد'}}],
    }),
])
def test_plain_text_rewrite_sends_only_the_supplied_text_and_guide(
        monkeypatch, provider, reply):
    text = 'نص الطلب كما استُخرج.'
    guide = 'التعليمات المقدمة من المستخدم فقط.'
    captured = {}

    def post_json(url, payload, headers, provider_name):
        captured.update(url=url, payload=payload, provider_name=provider_name)
        return reply

    monkeypatch.setattr(alternate_providers, 'post_json', post_json)

    result = alternate_providers.write_text(provider, 'test-key', text, guide)

    payload = captured['payload']
    assert result == 'الرد'
    if provider == 'openai':
        assert payload['instructions'] == guide
        assert payload['input'] == [{'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}]
    elif provider == 'anthropic':
        assert payload['system'] == guide
        assert payload['messages'] == [{'role': 'user', 'content': text}]
    else:
        assert payload['messages'] == [
            {'role': 'system', 'content': guide},
            {'role': 'user', 'content': text},
        ]
    assert 'response_format' not in payload
    assert 'output_config' not in payload
    assert 'text' not in payload
