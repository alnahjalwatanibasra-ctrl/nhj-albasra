import json
import urllib.error

import pytest

from core import text_rewrite


OFFICE_PREAMBLE = (
    'استناداَ الى المادة (61 - ثانيا) من الدستور والمادة (15 – اولاً , ثانياً , ثالثاً , رابعاً) '
    'من قانون مجلس النواب العراقي وتشكيلاته رقم (13) لسنة 2018 م.'
)
OFFICE_CLOSING = 'للتفضل بالاطلاع وإعلامنا... مع وافر الشكر والتقدير'
MALE_REFERRAL = (
    'نرافق إليكم ربطاً الطلب المقدم من الموظف (محمد حسن سالم) المنسوب إلى مدرسة الأمل '
    'بموجب الأمر الإداري المرقم ١٨٠ في ٢١/٩/٢٠٢٦، والذي يروم فيه الموافقة على نقل '
    'خدماته إلى مدرسة الرافدين.'
)
FEMALE_REFERRAL = (
    'نرافق إليكم ربطاً الطلب المقدم من الطالبة (مريم علي كريم) في المرحلة الثالثة '
    'بكلية العلوم، والتي تروم فيه الموافقة على استضافتها في كلية العلوم '
    'بجامعة البصرة.'
)
GROUP_REFERRAL = (
    'نرافق إليكم ربطاً الطلب المقدم من مجموعة من أهالي حي السلام، والذين يرومون فيه '
    'صيانة الطريق المؤدي إلى المدرسة.'
)

FEMALE_CONTEXT = 'الطالبة مريم علي كريم في المرحلة الثالثة بكلية العلوم'
FEMALE_ACTION = 'تلتمس الاستضافة في كلية العلوم بجامعة البصرة'
FEMALE_SOURCE = f'{FEMALE_CONTEXT} {FEMALE_ACTION}.'
GROUP_SOURCE = 'مجموعة من أهالي حي السلام يلتمسون صيانة الطريق المؤدي إلى المدرسة.'
FEMALE_FIELDS = {
    'applicant': 'مريم علي كريم', 'context_evidence': FEMALE_CONTEXT,
    'action_evidence': FEMALE_ACTION, 'material_facts': [],
}
GROUP_FIELDS = {
    'applicant': 'مجموعة من أهالي حي السلام', 'action_evidence': 'صيانة الطريق المؤدي إلى المدرسة',
    'material_facts': [],
}


@pytest.fixture
def settings(monkeypatch):
    text_rewrite.gemini_ocr.reset_dead_models()
    monkeypatch.setattr(text_rewrite.config, 'load_settings',
                        lambda: {'gemini_models': ['model-one', 'model-two']})
    monkeypatch.setattr(text_rewrite.config, 'get_key', lambda settings: 'test-key')


def test_shared_gemini_sends_style_guide_and_phone_free_text(monkeypatch, settings):
    seen = []
    context = 'الموظف المنسوب إلى مدرسة الأمل بموجب الأمر الإداري المرقم ١٨٠ في ٢١/٩/٢٠٢٦'
    result = {'requests': [{
        'recipient': 'معالي وزير التربية', 'subject': 'نقل خدمات',
        'applicant_kind': 'male', 'referral': MALE_REFERRAL,
        'applicant': 'محمد حسن سالم', 'context_evidence': context,
        'action_evidence': 'نقل خدماته إلى مدرسة الرافدين', 'material_facts': [],
    }]}

    class Response:
        def read(self):
            return json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {
                'parts': [{'text': 'hidden reasoning', 'thought': True}, {'text': json.dumps(result)}]
            }}]}).encode()

    def fake_urlopen(request, timeout):
        seen.append(request)
        if len(seen) == 1:
            raise urllib.error.HTTPError(request.full_url, 503, 'unavailable', {}, None)
        return Response()

    monkeypatch.setattr(text_rewrite.gemini_ocr.urllib.request, 'urlopen', fake_urlopen)
    source = (
        f'إلى/ معالي وزير التربية\nصاحب الطلب: محمد حسن سالم\nرقم الهاتف: ٠٧٧٠ ٠٠٠ ٠٠٠٠\n{context}.\n'
        'الكتاب: ١٨٠ في ٢١/٩/٢٠٢٦. الإجراء المطلوب نقل خدماته إلى مدرسة الرافدين.'
    )
    draft = text_rewrite.rewrite_text(source)
    assert draft.split('\n\n') == [
        'إلى/ معالي وزير التربية المحترم\nم/ نقل خدمات',
        'تحية طيبة...',
        OFFICE_PREAMBLE,
        MALE_REFERRAL,
        OFFICE_CLOSING,
    ]
    assert 'model-two:generateContent' in seen[1].full_url
    assert 'test-key' not in seen[1].full_url
    assert seen[1].get_header('X-goog-api-key') == 'test-key'
    body = json.loads(seen[1].data)
    guide = body['systemInstruction']['parts'][0]['text']
    assert OFFICE_PREAMBLE in guide
    assert 'نرافق إليكم ربطاً الطلب المقدم من' in guide
    assert 'لذا نأمل تفضلكم بالاطلاع' not in guide
    assert 'وهب مصطفى داوود' not in guide
    assert 'التجريد والإيجاز الإداري' in guide
    assert body['generationConfig']['responseMimeType'] == 'application/json'
    assert len(body['contents'][0]['parts']) == 1
    cleaned = body['contents'][0]['parts'][0]['text']
    assert '٠٧٧٠' not in cleaned
    assert 'صاحب الطلب: محمد حسن سالم' in cleaned
    assert 'الكتاب: ١٨٠ في ٢١/٩/٢٠٢٦' in cleaned


@pytest.mark.parametrize('provider', ['google', 'openai'])
def test_rewrite_supports_request_type_absent_from_examples(monkeypatch, settings, provider):
    context = 'الموظفة سلمى كاظم حسن في مديرية الماء'
    action = 'ألتمس رفع الحجز الإداري عن مخصصاتي لمدة 3 أشهر'
    source = f'{context}. {action}.'
    referral = (
        'نرافق إليكم ربطاً الطلب المقدم من الموظفة (سلمى كاظم حسن) في مديرية الماء، '
        'والتي تروم فيه الموافقة على رفع الحجز الإداري عن مخصصاتها لمدة 3 أشهر.'
    )
    request = {
        'applicant': 'سلمى كاظم حسن', 'applicant_kind': 'female', 'context_evidence': context,
        'action_evidence': action, 'subject': 'رفع الحجز الإداري', 'referral': referral,
        'material_facts': [],
    }

    def complete(text, guide):
        assert text == source
        assert 'أمثلة هذا القسم مرجع للأسلوب فقط' in guide
        assert 'وجود مثال مطابق ليس شرطًا للصياغة' in guide
        assert 'رفع الحجز الإداري' not in guide
        return {'requests': [request]}

    if provider == 'google':
        monkeypatch.setattr(text_rewrite.gemini_ocr, 'generate_text',
                            lambda key, model, text, guide, **options: complete(text, guide))
    else:
        from arjif_archive.core.provider_selection import ExtractionConnection

        monkeypatch.setattr(text_rewrite.document_provider, 'resolve',
                            lambda settings: ExtractionConnection('openai', 'test-model', 'test-key'))
        monkeypatch.setattr(text_rewrite.document_provider, 'complete',
                            lambda connection, text, guide, schema: complete(text, guide))

    draft = text_rewrite.rewrite_text(source)
    assert 'م/ رفع الحجز الإداري' in draft
    assert referral in draft
    assert OFFICE_PREAMBLE in draft
    request['referral'] = referral.replace('مديرية الماء', 'مديرية الكهرباء')
    with pytest.raises(text_rewrite.RewriteError, match='جهة انتسابه'):
        text_rewrite.rewrite_text(source)


@pytest.mark.parametrize('retry_after,attempts,wait', [('2', 2, 2), ('40', 1, None)])
def test_rewrite_recovers_from_single_model_overload(monkeypatch, settings, retry_after, attempts, wait):
    monkeypatch.setattr(text_rewrite.config, 'load_settings', lambda: {'gemini_models': ['model-one']})
    now = 100
    sleeps = []
    calls = []

    def sleep(seconds):
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    def generate(key, model, *args, **kwargs):
        calls.append(model)
        if len(calls) == 1:
            raise urllib.error.HTTPError('https://example.test', 503, '', {'Retry-After': retry_after}, None)
        return {'requests': [{**FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL}]}

    monkeypatch.setattr(text_rewrite, 'monotonic', lambda: now)
    monkeypatch.setattr(text_rewrite, 'sleep', sleep)
    monkeypatch.setattr(text_rewrite.gemini_ocr, 'generate_text', generate)
    if wait is None:
        with pytest.raises(text_rewrite.RewriteError, match=r'HTTP 503.*40'):
            text_rewrite.rewrite_text(FEMALE_SOURCE)
    else:
        assert FEMALE_REFERRAL in text_rewrite.rewrite_text(FEMALE_SOURCE)
    assert calls == ['model-one'] * attempts
    assert sleeps == ([] if wait is None else [wait])
    assert text_rewrite.gemini_ocr.text_model_order('test-key', ['model-one'], 'image') == ['model-one']


@pytest.mark.parametrize('status,expected_calls', [(503, ['model-one', 'model-two', 'model-one']), (403, ['model-one'])])
def test_rewrite_requests_are_bounded_on_persistent_http_error(monkeypatch, settings, status, expected_calls):
    calls = []

    def generate(key, model, *args, **kwargs):
        calls.append(model)
        raise urllib.error.HTTPError('https://example.test', status, '', {'Retry-After': '1'}, None)

    monkeypatch.setattr(text_rewrite, 'monotonic', lambda: 100)
    monkeypatch.setattr(text_rewrite, 'sleep', lambda seconds: None)
    monkeypatch.setattr(text_rewrite.gemini_ocr, 'generate_text', generate)
    with pytest.raises(text_rewrite.RewriteError, match=f'HTTP {status}'):
        text_rewrite.rewrite_text(FEMALE_SOURCE)
    assert calls == expected_calls


def test_rewrite_uses_default_models_without_being_blocked_by_another_operations_503(monkeypatch, settings):
    models = text_rewrite.config.DEFAULT_GEMINI_MODELS
    monkeypatch.setattr(text_rewrite.config, 'load_settings', lambda: {'gemini_models': list(models)})
    expected = text_rewrite._DEFAULT_REWRITE_MODELS[0]
    text_rewrite.gemini_ocr.note_text_model_failure('test-key', expected, 503, operation='image')

    def generate(key, model, *args, **kwargs):
        assert model == expected
        return {'requests': [{**FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL}]}

    monkeypatch.setattr(text_rewrite.gemini_ocr, 'generate_text', generate)
    assert FEMALE_REFERRAL in text_rewrite.rewrite_text(FEMALE_SOURCE)
    with pytest.raises(text_rewrite.gemini_ocr.ModelsCoolingDown):
        text_rewrite.gemini_ocr.text_model_order('test-key', [expected], 'image')


@pytest.mark.parametrize('addition', [
    'النائب المهندس زياد علي فاضل',
    'الهاتف: +964 770 000 0000',
])
def test_returned_draft_must_omit_office_and_phones(monkeypatch, settings, addition):
    result = {'requests': [{
        'applicant_kind': 'male', 'referral': f'{MALE_REFERRAL} {addition}',
    }]}
    monkeypatch.setattr(text_rewrite.gemini_ocr, 'generate_text', lambda *args, **kwargs: result)
    with pytest.raises(text_rewrite.RewriteError):
        text_rewrite.rewrite_text('طلب نقل خدمات')


@pytest.mark.parametrize('invalid', [
    FEMALE_REFERRAL.replace('نرافق إليكم ربطاً الطلب المقدم من', 'نتقدم إليكم بطلب'),
    FEMALE_REFERRAL.replace('والتي تروم فيه', 'والذي يروم فيه'),
])
def test_incorrect_opening_or_gender_uses_backup_model(monkeypatch, settings, invalid):
    calls = []

    def generate_text(key, model, *args, **kwargs):
        calls.append(model)
        referral = invalid if model == 'model-one' else FEMALE_REFERRAL
        return {'requests': [{**FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': referral}]}

    monkeypatch.setattr(text_rewrite.gemini_ocr, 'generate_text', generate_text)
    draft = text_rewrite.rewrite_text(FEMALE_SOURCE)
    assert calls == ['model-one', 'model-two']
    assert FEMALE_REFERRAL in draft


def test_female_request_and_group_keep_their_own_inlines_and_attachments(monkeypatch, settings):
    female_source = f'إلى/ معالي وزير التعليم العالي\n{FEMALE_SOURCE}\nالمرفقات: طلب الطالبة'
    result = {'requests': [
        {**FEMALE_FIELDS, 'source_excerpt': female_source.replace('\n', ' '),
         'recipient': 'معالي وزير التعليم العالي', 'subject': 'استضافة دراسية',
         'applicant_kind': 'female', 'referral': FEMALE_REFERRAL, 'attachment': 'طلب الطالبة'},
        {**GROUP_FIELDS, 'source_excerpt': GROUP_SOURCE,
         'subject': 'طلب صيانة', 'applicant_kind': 'group', 'referral': GROUP_REFERRAL},
    ]}
    monkeypatch.setattr(text_rewrite.gemini_ocr, 'generate_text', lambda *args, **kwargs: result)
    female, group = text_rewrite.rewrite_text(female_source + '\n' + GROUP_SOURCE).split('\n\n──────────\n\n')
    assert female.startswith('إلى/ معالي وزير التعليم العالي المحترم\nم/ استضافة دراسية')
    assert FEMALE_REFERRAL in female.split('\n\n')
    assert female.endswith('المرفقات:\n• طلب الطالبة')
    assert GROUP_REFERRAL in group.split('\n\n')
    assert group.endswith(OFFICE_CLOSING)
    assert group.count(OFFICE_PREAMBLE) == 1
    assert 'طلب الطالبة' not in group


def test_specific_reason_is_rendered_in_the_referral_from_source_evidence():
    source = FEMALE_SOURCE + ('تعذّر عليّ الانتظام في الدوام بعد نقل مقر عملي. '
              'أريد الموافقة على استضافتي بسبب ظروفي الخاصة.')
    response = {'requests': [{
        **FEMALE_FIELDS, 'applicant_kind': 'female',
        'referral': FEMALE_REFERRAL,
        'reason': 'لتعذّر انتظامها في الدوام بعد نقل مقر عملها',
        'reason_evidence': 'تعذر علي الانتظام في الدوام بعد نقل مقر عملي',
    }]}
    draft = text_rewrite._render_requests(response, source)
    assert ('بجامعة البصرة، لتعذّر انتظامها في الدوام بعد نقل مقر عملها.'
            in draft)
    assert 'تعذّر عليّ الانتظام' not in draft


@pytest.mark.parametrize('reason,evidence,source,expected', [
    ('وذلك بسبب ظروفها الخاصة', 'لظروفي الخاصة', 'ألتمس الاستضافة لظروفي الخاصة.', None),
    ('وذلك بسبب ظروفها الخاصة', 'نُقل مقر عملي إلى ناحية أخرى',
     'أطلب الاستضافة، نُقل مقر عملي إلى ناحية أخرى.', 'اختزلت'),
    ('لتعارض مواعيد التدريب مع الدوام', 'تتعارض مواعيد التدريب مع الدوام',
     'ألتمس الموافقة على الاستضافة.', 'إسناد'),
])
def test_reason_must_be_supported_and_keeps_generic_reason_only_when_document_is_generic(
        reason, evidence, source, expected):
    response = {'requests': [{
        **FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL,
        'reason': reason, 'reason_evidence': evidence,
    }]}
    if expected:
        with pytest.raises(text_rewrite.RewriteError, match=expected):
            text_rewrite._render_requests(response, FEMALE_SOURCE + source)
    else:
        assert 'بجامعة البصرة، وذلك بسبب ظروفها الخاصة.' in text_rewrite._render_requests(response, FEMALE_SOURCE + source)


def test_boilerplate_cannot_bypass_evidence_check_through_referral():
    response = {'requests': [{
        **FEMALE_FIELDS, 'applicant_kind': 'female',
        'referral': FEMALE_REFERRAL.rstrip('.') + ' مراعاةً لظروفها الخاصة.',
    }]}
    with pytest.raises(text_rewrite.RewriteError, match='خارج الموضع'):
        text_rewrite._render_requests(response, FEMALE_SOURCE + 'تعذّر عليّ الانتظام في الدوام بعد نقل مقر عملي.')


def test_material_facts_precede_reason_and_missing_score_is_rejected():
    source = (FEMALE_SOURCE + ' معدلي ٨٧٫٥٪، والحد الأدنى ٨٥٪. اجتزت اختبار المفاضلة. '
              'أطلب ذلك لتعارض مواعيد التدريب مع الدوام.')
    request = {
        **FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL,
        'material_facts': [
            {'text': 'وذكرت أن معدلها 87.5% والحد الأدنى 85%', 'evidence': 'معدلي ٨٧٫٥٪، والحد الأدنى ٨٥٪'},
            {'text': 'وأنها اجتازت اختبار المفاضلة', 'evidence': 'اجتزت اختبار المفاضلة'},
        ],
        'reason': 'لتعارض مواعيد تدريبها مع دوامها', 'reason_evidence': 'لتعارض مواعيد التدريب مع الدوام',
    }
    draft = text_rewrite._render_requests({'requests': [request]}, source)
    assert 'معدلها 87.5% والحد الأدنى 85%' in draft
    assert draft.index('اجتازت اختبار المفاضلة') < draft.index('لتعارض مواعيد تدريبها')
    request['material_facts'].pop(0)
    with pytest.raises(text_rewrite.RewriteError, match='قيمة مؤثرة'):
        text_rewrite._render_requests({'requests': [request]}, source)


def test_material_fact_cannot_contain_a_number_from_another_request():
    source = (FEMALE_SOURCE + ' معدلي ٨٧٪. ' + GROUP_SOURCE + ' عدد الطلبة المتضررين ٢٥٠.')
    female = {
        **FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL,
        'source_excerpt': FEMALE_SOURCE + ' معدلي ٨٧٪.',
        'material_facts': [{'text': 'ويبلغ عدد الطلبة المتضررين 250', 'evidence': 'عدد الطلبة المتضررين ٢٥٠'}],
    }
    group = {**GROUP_FIELDS, 'applicant_kind': 'group', 'referral': GROUP_REFERRAL,
             'source_excerpt': GROUP_SOURCE + ' عدد الطلبة المتضررين ٢٥٠.'}
    with pytest.raises(text_rewrite.RewriteError, match='إسناد أحد تفاصيل'):
        text_rewrite._render_requests({'requests': [female, group]}, source)


def test_sequential_calls_send_only_the_current_request(monkeypatch, settings):
    messages = []
    referrals = iter([
        {**FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL},
        {**GROUP_FIELDS, 'applicant_kind': 'group', 'referral': GROUP_REFERRAL},
    ])

    class Response:
        def read(self):
            payload = json.dumps({'requests': [next(referrals)]})
            return json.dumps({'candidates': [{'content': {'parts': [{'text': payload}]}}]}).encode()

    def fake_urlopen(request, timeout):
        messages.append(json.loads(request.data))
        return Response()

    monkeypatch.setattr(text_rewrite.gemini_ocr.urllib.request, 'urlopen', fake_urlopen)
    text_rewrite.rewrite_text(FEMALE_SOURCE)
    text_rewrite.rewrite_text(GROUP_SOURCE)
    for message, source in zip(messages, [FEMALE_SOURCE, GROUP_SOURCE]):
        assert message['contents'] == [{'parts': [{'text': source}]}]
        assert 'cachedContent' not in message
        assert 'previousInteractionId' not in message


def test_rejects_score_and_minimum_with_swapped_labels():
    source = FEMALE_SOURCE + ' معدلي ٨٧٪ والحد الأدنى ٨٥٪.'
    request = {
        **FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL,
        'material_facts': [{'text': 'وتذكر أن معدلها 85% والحد الأدنى 87%',
                            'evidence': 'معدلي ٨٧٪ والحد الأدنى ٨٥٪'}],
    }
    with pytest.raises(text_rewrite.RewriteError, match='تسمياتها'):
        text_rewrite._render_requests({'requests': [request]}, source)


def test_decision_reference_belongs_in_body_even_when_attachment_names_it():
    source = FEMALE_SOURCE + ' أرفقت الأمر الإداري المرقم ١٨٠.'
    request = {
        **FEMALE_FIELDS, 'applicant_kind': 'female', 'referral': FEMALE_REFERRAL,
        'attachment': 'الأمر الإداري المرقم ١٨٠',
    }
    with pytest.raises(text_rewrite.RewriteError, match='متن الطلب'):
        text_rewrite._render_requests({'requests': [request]}, source)


@pytest.mark.parametrize('action,answer', [
    ('تلتمس قبولها في كلية العلوم بجامعة البصرة', 'نقلها إلى كلية العلوم بجامعة البصرة'),
    ('تلتمس استضافتها في كلية العلوم بجامعة البصرة', 'استضافتها في كلية العلوم بجامعة بغداد'),
    ('تلتمس نقلها من جامعة البصرة إلى جامعة بغداد', 'نقلها من جامعة بغداد إلى جامعة البصرة'),
    ('تلتمس نقلها إلى جامعة البصرة', 'نقلها من جامعة البصرة'),
])
def test_referral_cannot_change_the_requested_action_or_destination(action, answer):
    request = {
        **FEMALE_FIELDS, 'applicant_kind': 'female', 'action_evidence': action,
        'referral': FEMALE_REFERRAL.split('الموافقة على ')[0] + f'الموافقة على {answer}.',
    }
    with pytest.raises(text_rewrite.RewriteError, match='الإجراء أو الجهة المطلوبة'):
        text_rewrite._render_requests({'requests': [request]}, f'{FEMALE_CONTEXT} {action}.')


@pytest.mark.parametrize('replacement,message', [
    ({'recipient': 'جامعة البصرة'}, 'الجهة المخاطبة'),
    ({'attachment': 'طلب الطالبة'}, 'بيان المرفق'),
    ({'subject': 'نقل خدمات'}, 'عنوان المسودة'),
    ({'referral': FEMALE_REFERRAL.replace('المرحلة الثالثة', 'المرحلة الرابعة')}, 'صفة صاحب الطلب'),
])
def test_unsupported_additions_in_individual_fields_are_rejected(replacement, message):
    request = dict(FEMALE_FIELDS, applicant_kind='female', referral=FEMALE_REFERRAL)
    request.update(replacement)
    with pytest.raises(text_rewrite.RewriteError, match=message):
        text_rewrite._render_requests({'requests': [request]}, FEMALE_SOURCE)


def test_non_numeric_explicit_reason_cannot_be_omitted():
    source = FEMALE_SOURCE + ' أريد ذلك لأن دوام التدريب يتزامن مع دراستي.'
    request = dict(FEMALE_FIELDS, applicant_kind='female', referral=FEMALE_REFERRAL)
    with pytest.raises(text_rewrite.RewriteError, match='سقط من المسودة سبب صريح'):
        text_rewrite._render_requests({'requests': [request]}, source)

    request.update(reason='لأن دوام التدريب يتزامن مع دراستها',
                   reason_evidence='لأن دوام التدريب يتزامن مع دراستي')
    assert 'لأن دوام التدريب يتزامن مع دراستها.' in text_rewrite._render_requests(
        {'requests': [request]}, source
    )


@pytest.mark.parametrize('evidence,rewritten', [
    ('رفضت الجامعة الطلب مسبقًا', 'وافقت الجامعة على الطلب مسبقًا'),
    ('لم اجتز اختبار المفاضلة', 'واجتازت اختبار المفاضلة'),
    ('تم الرفض قبل انتهاء المهلة', 'تم الرفض بعد انتهاء المهلة'),
])
def test_previous_decision_and_qualification_cannot_change_meaning(evidence, rewritten):
    request = dict(FEMALE_FIELDS, applicant_kind='female', referral=FEMALE_REFERRAL,
                   material_facts=[{'text': rewritten, 'evidence': evidence}])
    with pytest.raises(text_rewrite.RewriteError, match='صياغة أحد التفاصيل'):
        text_rewrite._render_requests({'requests': [request]}, f'{FEMALE_SOURCE} {evidence}.')


def test_batch_cannot_treat_destination_as_addressee_by_changing_excerpt_line_breaks():
    action = 'تلتمس نقلها إلى جامعة البصرة'
    first_source = f'{FEMALE_CONTEXT} {action}.'
    first = {
        **FEMALE_FIELDS, 'applicant_kind': 'female', 'action_evidence': action,
        'referral': FEMALE_REFERRAL.split('الموافقة على ')[0] + 'الموافقة على نقلها إلى جامعة البصرة.',
        'recipient': 'جامعة البصرة', 'source_excerpt': first_source.replace('إلى', '\nإلى'),
    }
    second = {**GROUP_FIELDS, 'applicant_kind': 'group', 'referral': GROUP_REFERRAL,
              'source_excerpt': GROUP_SOURCE}
    with pytest.raises(text_rewrite.RewriteError, match='الجهة المخاطبة'):
        text_rewrite._render_requests({'requests': [first, second]}, first_source + '\n' + GROUP_SOURCE)
