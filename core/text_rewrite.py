"""صياغة طلب رسمي من النص المستخرج."""
import re
import unicodedata
import urllib.error
from pathlib import Path
from time import monotonic, sleep

from arjif_archive.core.provider_http import retry_delay

from . import config, document_provider, gemini_ocr
from .text_contacts import redact_phones


GUIDE_PATH = Path(__file__).resolve().parents[1] / 'assets' / 'text_rewrite.md'
_DEFAULT_REWRITE_MODELS = ('gemini-3.6-flash', 'gemini-3.5-flash-lite', 'gemini-3.1-flash-lite')
_TRANSIENT_HTTP = {408, 500, 502, 503, 504}
_RETRY_BUDGET = 65
_MAX_RETRY_WAIT = 10
_OPENING = 'نرافق إليكم ربطاً الطلب المقدم من'
_PREAMBLE = (
    'استناداَ الى المادة (61 - ثانيا) من الدستور والمادة (15 – اولاً , ثانياً , ثالثاً , رابعاً) '
    'من قانون مجلس النواب العراقي وتشكيلاته رقم (13) لسنة 2018 م.'
)
_FORMS = {'male': 'والذي يروم فيه', 'female': 'والتي تروم فيه', 'group': 'والذين يرومون فيه'}
_CLOSING = 'للتفضل بالاطلاع وإعلامنا... مع وافر الشكر والتقدير'
_FIELDS = ('recipient', 'subject', 'applicant_kind', 'referral', 'reason', 'attachment')
_RESPONSE_FIELDS = (
    *_FIELDS, 'applicant', 'context_evidence', 'action_evidence', 'source_excerpt', 'reason_evidence'
)
_RESPONSE_SCHEMA = {
    'type': 'object',
    'properties': {
        'requests': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    **{key: {'type': 'string'} for key in _RESPONSE_FIELDS},
                    'material_facts': {
                        'type': 'array',
                        'items': {
                            'type': 'object',
                            'properties': {'text': {'type': 'string'}, 'evidence': {'type': 'string'}},
                            'required': ['text', 'evidence'],
                        },
                    },
                },
                'required': [*_RESPONSE_FIELDS, 'material_facts'],
            },
        },
    },
    'required': ['requests'],
}
_GENERIC_REASON = re.compile(
    r'(?:(?:و?ذلك\s+)?بسبب\s+|و?مراعاة\s+ل|نظرا\s+ل|ل)?'
    r'ظروف(?:ها|ه|هم|هن|ي|نا)?'
    r'(?:\s+(?:الخاصة|الشخصية|الصحية|العائلية|الاجتماعية|الاستثنائية|الصعبة|الطارئة)){1,4}'
)
_EVIDENCE_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
_EVIDENCE_WORD = re.compile(r'[^\W_]+')
_NUMBER = r'(?<![0-9])\d+(?:\s*[./-]\s*\d+)*'
_NUMBERS = re.compile(_NUMBER, re.ASCII)
_DECISION_NUMBERS = (
    re.compile(rf'({_NUMBER})\s*%'),
    re.compile(rf'(?:معدل\w*|نسبة\s+القبول|الحد\s+(?:الأدنى|الأعلى)|درجة\s+(?:القبول|المفاضلة)|'
               rf'نقاط\s+المفاضلة|عتبة\s+القبول|الترتيب|المرتبة|الأقدمية|المرقم)'
               rf'(?:\s+(?:هو|هي|البالغ(?:ة)?|المطلوب(?:ة)?|التراكمي|العام|لا\s+يقل\s+عن|'
               rf'لا\s+تقل\s+عن|على\s+الأقل))*[\s:=(]*({_NUMBER})'),
    re.compile(rf'({_NUMBER})\s+(?:سنة|سنوات|عاما|أعوام|شهرا|أشهر|أيام|يوما|أسابيع|أسبوعا)\b'),
)
_LABELED_VALUES = {
    'score': re.compile(rf'(?:معدل\w*|الدرجة\s+التراكمية|درجت\w*)'
                        rf'(?:\s+(?:البالغ(?:ة)?|هو|هي|التراكمي|العام))*[\s:=(]*({_NUMBER})'),
    'minimum': re.compile(rf'(?:الحد\s+الأدنى|عتبة\s+القبول)'
                          rf'(?:\s+(?:البالغ(?:ة)?|هو|المطلوب|للقبول))*[\s:=(]*({_NUMBER})'),
}
_GENERIC_EVIDENCE = re.compile(
    r'^(?:و)?(?:(?:و?ذلك\s+)?بسبب\s+|و?مراعاة\s+ل|نظرا\s+ل|ل)?'
    r'ظروف(?:ها|ه|هم|هن|ي|نا)?'
    r'(?:\s+(?:الخاصة|الشخصية|الصحية|العائلية|الاجتماعية|الاستثنائية|الصعبة|الطارئة)){1,4}'
    r'(?:\s+(?:أطلب|ألتمس|أرجو|التمس|اطلب|ارجو)\b.*)?$'
)
_INLINE_BLOCKS = ('تحية طيبة', 'للتفضل بالاطلاع', 'مع وافر الشكر', 'استنادا الى المادة',
                  'لذا نأمل تفضلكم', 'المرفقات:')
_ADDRESSEE = re.compile(
    r'(?m)^[ \t]*(?P<address>(?:معالي[ \t]+|السيد(?:ة)?[ \t]*[/：]?[ \t]+|السادة[ \t]+)[^\n.،؛]+)'
    r'|^[ \t]*[إا]لى(?:[ \t]*[/：:][ \t]*|[ \t]+)(?P<entity>[^\n.،؛]+)'
)
_HONORIFIC = re.compile(r'\s+(?:المحترم(?:ة|ون|ين)?|الموقر(?:ة|ون|ين)?)$')
_ATTACHMENT = re.compile(
    r'(?:^|\n)\s*(?:المرفقات|المرفق)\s*[:：]\s*(?P<list>[^\n.؛]+(?:\n\s*[-•*]\s*[^\n.؛]+)*)'
    r'|(?<!\w)(?:أرفقت|أرفق|مرفق\s+مع\s+الطلب)\s+(?:لكم\s+)?(?P<item>[^\n.،؛]+)'
)
_CLAUSE_SEPARATOR = re.compile(r'\n+|[،؛!?؟]|(?<!\d)\.|\.(?!\d)')
_CAUSE = re.compile(
    r'(?<!\w)(?:و?(?:بسبب|لكون\w*|لأن\w*|لان\w*|لعدم|لتعذ[رّ]+|لتعارض|لظروف\w*|'
    r'السبب\s*[:：]|حيث\s+(?:[اإأ]ن\w*|تعذر)|نظرا\s+ل\w*|نتيجة\s+ل\w*))(?!\w)'
)
_NEGATIONS = frozenset(('لم', 'لن', 'لا', 'ليس', 'ليست', 'غير', 'عدم', 'دون', 'بدون'))
_NEGATION_PATTERN = re.compile(r'\bو?(?:' + '|'.join(sorted(_NEGATIONS)) + r')\b')
_GRAMMAR = frozenset((
    'أن', 'أنه', 'أنها', 'أنهم', 'أنني', 'إني', 'إنا', 'إنه', 'إنها', 'إن', 'ان', 'انه', 'انها', 'انهم',
    'من', 'في', 'على', 'عن', 'إلى', 'الى', 'مع', 'لدى', 'و', 'ف', 'لي', 'له', 'لها', 'لهم', 'عليّ',
    'عليه', 'عليها', 'عليهم', 'بي', 'به', 'بها', 'ذلك', 'هذه', 'هذا', 'هو', 'هي', 'هم', 'قد',
    'المنسوب', 'المنسوبة', 'المنتسب', 'المنتسبة', 'حيث', 'لكون', 'لكونها', 'لكونه', 'لكونهم',
    'لكوني', 'لأن', 'لأنها', 'لأنه', 'لأنهم', 'لأنني', 'لانني', 'بسبب', 'نظرا', 'مراعاة', 'أيضا',
))
_REQUEST_LEAD = re.compile(
    r'^(?:(?:و?الموافقة\s+على|التفضل\s+بالموافقة\s+على|و?أطلب|اطلب|نطلب|أرجو|ارجو|نرجو|ألتمس|التمس|'
    r'نلتمس|يلتمس(?:ون)?|تلتمس|أريد|أرغب|طلبي|طلب|منكم)\s+)+'
)
_CLAIM_LEAD = re.compile(
    r'^(?:و?(?:(?:يذكر|تذكر|ذكر|ذكرت|يذكرون|أذكر|اذكر|يقول|تقول|قال|قالت|'
    r'يبين|تبين|أوضح)\s+(?:(?:صاحب|صاحبة|مقدم|مقدمة|أصحاب)\s+الطلب\s+)?)|'
    r'(?:حسب\s+ما\s+ورد\s+في\s+الطلب\s+))'
)
_REQUEST_ROLES = frozenset(('من', 'الى', 'إلى', 'لدى'))
_FOLD_LETTERS = str.maketrans('إأآٱى', 'ااااي')
_GRAMMATICAL_SUFFIXES = ('كما', 'هما', 'كم', 'كن', 'هم', 'هن', 'ها', 'نا', 'تي', 'ه', 'ي', 'ت', 'ة')
_IRREGULAR_INFLECTIONS = {'اجتز': 'اجتاز'}


_DEPUTY_REFERENCE = re.compile(
    r'(?<!\w)(?:النائب(?:ة)?\b(?!\s+(?:الفني|الإداري|[اأ]ول|الأول|الثاني)\b)|عضو\s+مجلس\s+النواب|'
    r'زياد\s+علي\s+فاضل|سوزان\s+السعد)(?!\w)'
)
_CONTACT_LABEL = re.compile(
    r'(?:رقم\s+)?(?:الهاتف|الهاتف\s+المحمول|هاتف|الجوال|الموبايل|'
    r'واتس\s*ا?ب|الاتصال|للاتصال|تلفون|whatsapp|phone|tel|mobile)',
    flags=re.IGNORECASE,
)


class RewriteError(RuntimeError):
    """تعذّر إتمام إعادة الصياغة."""


def _read_guide():
    try:
        guide = GUIDE_PATH.read_text(encoding='utf-8-sig').strip()
    except (OSError, UnicodeError):
        guide = ''
    rules = re.search(r'(?ms)^## 3\. .*?\n(.*?)(?=^## 4\.)', guide)
    _, marker, application = guide.partition('## 6. صياغة المسودة في نهج البصرة')
    if not rules or not marker:
        raise RewriteError('تعذّر تحميل ملف تعليمات إعادة الصياغة.')
    return f'{marker}{application}\n\n## القواعد التحريرية الأصلية\n\n{rules[1].strip()}\n\nالديباجة الثابتة: {_PREAMBLE}'


def _normalize_for_check(text):
    return ''.join(
        char for char in unicodedata.normalize('NFKC', text)
        if not unicodedata.combining(char)
        and unicodedata.category(char) != 'Cf' and char != 'ـ'
    )


def _check_draft(draft):
    draft = draft.strip()
    if not draft:
        raise RewriteError('لم يُرجع النموذج مسودة قابلة للنسخ.')
    normalized = _normalize_for_check(draft)
    if _DEPUTY_REFERENCE.search(normalized):
        raise RewriteError('ذكرت المسودة النائب أو صفته. تعذّر اعتمادها للصياغة.')
    if redact_phones(draft) != draft or any(
        _CONTACT_LABEL.fullmatch(line.strip(' :-،؛[]()'))
        for line in normalized.splitlines()
    ):
        raise RewriteError('احتوت المسودة على بيانات اتصال. تعذّر اعتمادها للصياغة.')
    return draft


def _evidence_text(text):
    text = _normalize_for_check(text).translate(_EVIDENCE_DIGITS)
    return ' '.join(_EVIDENCE_WORD.findall(text))


def _number_text(text):
    return _normalize_for_check(text).translate(_EVIDENCE_DIGITS).translate(str.maketrans('٫٪', '.%'))


def _number_set(text):
    return {re.sub(r'\s+', '', value) for value in _NUMBERS.findall(_number_text(text))}


def _decision_numbers(text):
    text = _number_text(text)
    return {re.sub(r'\s+', '', value) for pattern in _DECISION_NUMBERS for value in pattern.findall(text)}


def _check_labeled_values(text, source):
    text = _number_text(text)
    source = _number_text(source)
    for pattern in _LABELED_VALUES.values():
        original = {re.sub(r'\s+', '', value) for value in pattern.findall(source)}
        drafted = {re.sub(r'\s+', '', value) for value in pattern.findall(text)}
        if original and original != drafted:
            raise RewriteError('لم تطابق المسودة القيم المؤثرة مع تسمياتها في الطلب.')


def _is_source_excerpt(excerpt, source):
    excerpt = _evidence_text(excerpt)
    return bool(excerpt and f' {excerpt} ' in f' {source} ')


def _source_scope(excerpt, source, words, index):
    excerpt = _evidence_text(excerpt)
    indexed_source = f' {index} '
    needle = f' {excerpt} '
    location = indexed_source.find(needle)
    if not excerpt or location < 0 or indexed_source.find(needle, location + 1) >= 0:
        raise RewriteError('تعذّر ربط مسودة بأصلها ضمن الدفعة.')
    first_word = index.count(' ', 0, location)
    start = words[first_word].start()
    end = words[first_word + excerpt.count(' ')].end()
    begins_on_line = not source[source.rfind('\n', 0, start) + 1:start].strip()
    next_break = source.find('\n', end)
    ends_on_line = not source[end:next_break if next_break >= 0 else len(source)].strip(' .،؛\t\r')
    scope = source[start:end]
    # Preserve whether the quoted words begin and end a line in the scanned source.
    if not begins_on_line:
        scope = f'… {scope}'
    if not ends_on_line:
        scope = f'{scope} …'
    return scope, location, location + len(excerpt)


def _word_forms(word):
    word = word.translate(_FOLD_LETTERS)
    if not re.fullmatch(r'[ء-ي]+', word):
        return {word}
    forms = {word}
    for prefix in ('وال', 'بال', 'كال', 'فال', 'ولل', 'لل', 'ال', 'و', 'ف', 'ب', 'ل'):
        if word.startswith(prefix) and len(word) >= len(prefix) + 3:
            forms.add(word[len(prefix):])
    for form in tuple(forms):
        for suffix in _GRAMMATICAL_SUFFIXES:
            if form.endswith(suffix) and len(form) >= len(suffix) + 3:
                stem = form[:-len(suffix)]
                forms.add(stem)
                if stem.endswith('ت') and len(stem) >= 4:
                    forms.add(stem[:-1])
    return {_IRREGULAR_INFLECTIONS.get(form, form) for form in forms}


def _phrase_words(phrase, *, action=False):
    phrase = _evidence_text(phrase)
    phrase = _REQUEST_LEAD.sub('', phrase) if action else _CLAIM_LEAD.sub('', phrase)
    phrase = re.sub(r'^السبب\s+|(?<=تعذر)\s+علي\b', ' ', phrase)
    words = []
    for word in phrase.split():
        if word.isdecimal():
            continue
        if action and word in _REQUEST_ROLES:
            words.append({word.translate(_FOLD_LETTERS)})
            continue
        if word in _GRAMMAR or word[0] in 'وف' and word[1:] in _GRAMMAR:
            continue
        words.append(_word_forms(word))
    return words


def _verify_phrase(text, evidence, message, *, action=False, complete=True):
    written = _phrase_words(text, action=action)
    original = _phrase_words(evidence, action=action)
    if action and complete:
        matches = len(written) == len(original) and all(
            first & second for first, second in zip(written, original)
        )
    else:
        original_words = set().union(*original)
        written_words = set().union(*written)
        matches = all(word & original_words for word in written)
        if complete:
            matches = matches and all(word & written_words for word in original)
    if not matches:
        raise RewriteError(message)
    if complete:
        if _negations(evidence) != _negations(text):
            raise RewriteError(message)


def _negations(text):
    return sorted(word.removeprefix('و') for word in _NEGATION_PATTERN.findall(_evidence_text(text)))


def _strip_honorific(text):
    return _HONORIFIC.sub('', _evidence_text(text))


def _check_recipient(recipient, scope):
    if recipient and not any(
        _strip_honorific(recipient) == _strip_honorific(match.group('address') or match.group('entity'))
        for match in _ADDRESSEE.finditer(scope)
    ):
        raise RewriteError('لم تثبت الجهة المخاطبة كما كتبت في الطلب.')


def _check_attachment(attachment, scope):
    if attachment and not any(
        _is_source_excerpt(attachment, _evidence_text(match.group('list') or match.group('item')))
        for match in _ATTACHMENT.finditer(scope)
    ):
        raise RewriteError('لم يرد بيان المرفق في النص المستخرج.')


def _check_explicit_reasons(scope, evidence):
    specific = False
    has_generic = False
    for clause in _CLAUSE_SEPARATOR.split(_normalize_for_check(scope)):
        match = _CAUSE.search(clause)
        if match:
            fragment = clause[match.start():].strip()
            if _GENERIC_EVIDENCE.fullmatch(_evidence_text(fragment)):
                has_generic = True
            else:
                specific = True
                if not _is_source_excerpt(fragment, evidence):
                    raise RewriteError('سقط من المسودة سبب صريح منصوص عليه في الطلب.')
    if has_generic and not specific and not evidence:
        raise RewriteError('سقط من المسودة سبب صريح منصوص عليه في الطلب.')


def _material_details(details, scope, material_already_in_referral):
    if not isinstance(details, list):
        raise RewriteError('تعذّرت مراجعة التفاصيل المؤثرة في القرار.')
    source_index = _evidence_text(scope)
    result = []
    included = set()
    for detail in details:
        if not isinstance(detail, dict):
            raise RewriteError('تعذّرت مراجعة تفاصيل الطلب.')
        text, evidence = detail.get('text'), detail.get('evidence')
        if not isinstance(text, str) or not isinstance(evidence, str):
            raise RewriteError('تعذّر إسناد أحد تفاصيل الطلب إلى مصدره.')
        text = ' '.join(_check_draft(text).split()).strip(' .،؛')
        if not text or not _is_source_excerpt(evidence, source_index):
            raise RewriteError('تعذّر إسناد أحد تفاصيل الطلب إلى مصدره.')
        if _number_set(text) != _number_set(evidence):
            raise RewriteError('تغيّر رقم وارد في تفاصيل الطلب أو لم يُذكر في المسودة.')
        _check_labeled_values(text, evidence)
        _verify_phrase(text, evidence, 'لم تطابق صياغة أحد التفاصيل ما يثبته مقتطفه في الطلب.')
        if any(marker in _normalize_for_check(text) for marker in _INLINE_BLOCKS):
            raise RewriteError('احتوت تفاصيل الطلب على نص خارج فقرة الإحالة.')
        if text not in included and not _is_source_excerpt(text, material_already_in_referral):
            result.append(text)
            included.add(text)
    return result


def _combine_reason(referral, reason, evidence, source):
    if not reason and not evidence:
        return referral
    if not reason or not _is_source_excerpt(evidence, source):
        raise RewriteError('تعذّر إسناد سبب الطلب إلى النص المستخرج.')
    if _number_set(reason) != _number_set(evidence):
        raise RewriteError('تغيّر رقم في سبب الطلب أو سقط من المسودة.')
    if _GENERIC_REASON.fullmatch(_evidence_text(reason)) and not _GENERIC_EVIDENCE.fullmatch(_evidence_text(evidence)):
        raise RewriteError('اختزلت المسودة سبب الطلب رغم ورود تفاصيل في النص.')
    _verify_phrase(reason, evidence, 'لم تطابق صياغة السبب ما يثبته مقتطفه في الطلب.')
    if any(marker in _normalize_for_check(reason) for marker in _INLINE_BLOCKS):
        raise RewriteError('احتوى سبب الطلب على نص خارج فقرة الإحالة.')
    return referral.rstrip(' .،؛') + '، ' + reason.strip(' .،؛') + '.'


def _render_requests(data, source):
    if not isinstance(data, dict) or not isinstance(data.get('requests'), list) or not data['requests']:
        raise RewriteError('تعذّر تحديد حقول الطلب من استجابة النموذج.')

    drafts = []
    normalized_source = _normalize_for_check(source).translate(_EVIDENCE_DIGITS)
    source_words = list(_EVIDENCE_WORD.finditer(normalized_source))
    evidence_source = ' '.join(word.group() for word in source_words)
    request_scopes = []
    all_rendered_numbers = set()
    for request in data['requests']:
        if not isinstance(request, dict):
            raise RewriteError('تعذّر تحديد حقول الطلب من استجابة النموذج.')
        if any(not isinstance(request.get(key, ''), str) for key in _RESPONSE_FIELDS):
            raise RewriteError('تعذّرت قراءة أحد حقول الطلب.')
        scope = source
        if len(data['requests']) > 1:
            scope, location, end = _source_scope(
                request.get('source_excerpt', ''), normalized_source, source_words, evidence_source
            )
            if any(location < right and left < end for left, right in request_scopes):
                raise RewriteError('تداخل مصدر طلبين ضمن الدفعة.')
            request_scopes.append((location, end))
        _check_draft('\n'.join(request.get(key, '') for key in _FIELDS))
        fields = {key: ' '.join(request.get(key, '').split()) for key in _FIELDS}

        referral = fields['referral']
        if not referral.startswith(_OPENING + ' '):
            raise RewriteError('لم تتبع المسودة افتتاح طلبات الإحالة المعتمد.')
        normalized = _normalize_for_check(referral)
        if _GENERIC_REASON.search(_evidence_text(normalized)):
            raise RewriteError('ورد سبب عام في متن الطلب خارج الموضع المخصص للسبب.')
        if normalized.count(_normalize_for_check(_OPENING)) != 1 or any(
            marker in normalized for marker in _INLINE_BLOCKS
        ):
            raise RewriteError('تضمّن متن الطلب فقرات يجب أن تبقى خارج الإحالة.')
        if re.search(r'(?<!\w)(?:أطلب|ألتمس|أرجو|قبولي|استضافتي|نقلي|تعييني|خدمتي|معدلي)(?!\w)', normalized):
            raise RewriteError('بقيت صيغة المتكلم في فقرة الإحالة.')
        kind = fields['applicant_kind']
        if kind not in ('', *_FORMS):
            raise RewriteError('تعذّر التحقق من صيغة صاحب الطلب.')
        marker = _FORMS.get(kind, 'المتضمن طلب')
        markers = (*_FORMS.values(), 'المتضمن طلب')
        if normalized.count(marker) != 1 or any(other in normalized for other in markers if other != marker):
            raise RewriteError('لم تتوافق صيغة الإحالة مع صاحب الطلب.')

        recipient = fields['recipient'].removeprefix('إلى/').strip()
        _check_recipient(recipient, scope)
        if recipient:
            if not recipient.endswith(('المحترم', 'المحترمة', 'المحترمون')):
                honorific = 'المحترمة' if recipient.startswith(('السيدة ', 'معالي الوزيرة ')) else 'المحترم'
                recipient += f' {honorific}'
        else:
            recipient = '[تُحدّد الجهة المخاطبة]'
        subject = fields['subject'].removeprefix('م/').strip() or '[يُراجع عنوان الطلب]'
        scope_index = _evidence_text(scope)
        applicant = request.get('applicant')
        action_evidence = request.get('action_evidence')
        for value, placeholder in ((applicant, '[يُراجع اسم صاحب الطلب]'),
                                   (action_evidence, '[يُراجع الإجراء المطلوب]')):
            if not isinstance(value, str) or not (
                _is_source_excerpt(value, scope_index) if value.strip() else placeholder in referral
            ):
                raise RewriteError('تعذّر إسناد صاحب الطلب أو الإجراء إلى النص المستخرج.')
        head, action = normalized.split(marker, 1)
        head = head[len(_normalize_for_check(_OPENING)):].strip().removeprefix('قبل ')
        if applicant.strip() and not _is_source_excerpt(applicant, _evidence_text(head)):
            raise RewriteError('لم تطابق المسودة اسم صاحب الطلب أو وصفه كما ورد في النص.')
        head = head.replace('[يراجع اسم صاحب الطلب]', '')
        context = request.get('context_evidence', '')
        if context and not _is_source_excerpt(context, scope_index):
            raise RewriteError('تعذّر إسناد صفة صاحب الطلب أو جهة انتسابه إلى النص.')
        _verify_phrase(head, f'{applicant} {context}',
                       'لم تطابق صفة صاحب الطلب أو جهة انتسابه ما ورد في الطلب.', complete=False)
        if action_evidence.strip():
            _verify_phrase(action, action_evidence, 'لم يطابق الإجراء أو الجهة المطلوبة ما ورد في الطلب.',
                           action=True)
            if fields['subject']:
                title = _REQUEST_LEAD.sub('', _evidence_text(subject))
                if re.search(r'\b(?:الطالبة|الطالب|الدراسة|الكلية|الجامعة|دراسي\w*)\b', scope_index):
                    title = re.sub(r'\bدراسي(?:ة)?\b', '', title)
                title_words = _phrase_words(title)
                action_words = set().union(*_phrase_words(action_evidence, action=True))
                if (not title_words or any(not (word & action_words) for word in title_words)
                        or _negations(title) != _negations(action_evidence)):
                    raise RewriteError('لم يطابق عنوان المسودة الإجراء المطلوب.')
        elif _evidence_text(action) != _evidence_text('[يُراجع الإجراء المطلوب]'):
            raise RewriteError('تعذّر اعتماد إجراء غير مقروء في النص المستخرج.')
        elif fields['subject']:
            raise RewriteError('تعذّر اعتماد عنوان لإجراء غير مقروء في الطلب.')
        details = _material_details(request.get('material_facts'), scope, _evidence_text(referral))
        if details:
            referral = referral.rstrip(' .،؛') + '. ' + '، '.join(details) + '.'
        reason_evidence = request.get('reason_evidence', '')
        referral = _combine_reason(referral, fields['reason'], reason_evidence, scope_index)
        _check_explicit_reasons(scope, _evidence_text(reason_evidence))
        _check_attachment(fields['attachment'], scope)
        draft_numbers = _number_set(f"{referral} {subject} {recipient} {fields['attachment']}")
        if draft_numbers - _number_set(scope):
            raise RewriteError('أضافت المسودة رقمًا أو تاريخًا لا يظهر في الطلب الحالي.')
        body_numbers = _number_set(referral)
        if _decision_numbers(scope) - body_numbers:
            raise RewriteError('سقطت قيمة مؤثرة من متن الطلب، مثل معدل أو مدة أو رقم أمر.')
        _check_labeled_values(referral, scope)
        all_rendered_numbers.update(body_numbers)
        parts = [f'إلى/ {recipient}\nم/ {subject}', 'تحية طيبة...', _PREAMBLE, referral, _CLOSING]
        if fields['attachment']:
            parts.append(f"المرفقات:\n• {fields['attachment']}")
        drafts.append('\n\n'.join(parts))
    if _decision_numbers(source) - all_rendered_numbers:
        raise RewriteError('بقيت تفاصيل مؤثرة في النص المستخرج خارج المسودة.')
    return '\n\n──────────\n\n'.join(drafts)


def rewrite_text(text, *, progress=None):
    """يرسل النص المنقّح لنموذج الاستخراج المضبوط في التطبيق."""
    source = redact_phones(text).strip()
    if not source:
        raise RewriteError('أضف نص الطلب قبل إعادة الصياغة.')
    guide = _read_guide()
    settings = config.load_settings()
    try:
        connection = document_provider.resolve(settings)
    except config.KeyFileError as exc:
        raise RewriteError(str(exc)) from None
    if connection.provider != 'google':
        if progress:
            progress(f'جارٍ إعادة الصياغة باستخدام {connection.label}…')
        try:
            fields = document_provider.complete(connection, source, guide, _RESPONSE_SCHEMA)
        except (OSError, RuntimeError, ValueError) as exc:
            raise RewriteError(f'تعذّرت إعادة الصياغة باستخدام {connection.label}: {exc}') from None
        return _render_requests(fields, source)

    key = connection.key
    models = settings.get('gemini_models')
    if not isinstance(models, (list, tuple)) or not models or tuple(models) == config.DEFAULT_GEMINI_MODELS:
        models = _DEFAULT_REWRITE_MODELS
    try:
        queue = gemini_ocr.text_model_order(key, models, 'rewrite')
    except gemini_ocr.ModelsCoolingDown as exc:
        raise RewriteError(str(exc)) from None
    return _rewrite_with_gemini(key, models, queue, source, guide, progress)


def _rewrite_with_gemini(key, models, queue, source, guide, progress):
    last_error = 'حدّد نموذج الاستخراج من إعدادات البرنامج.'
    validation_error = None
    outage_error = None
    retry = None
    retry_used = False
    end = monotonic() + _RETRY_BUDGET
    if queue and progress:
        progress('جارٍ إعادة الصياغة…')
    while queue:
        model = queue.pop(0)
        remaining = end - monotonic()
        if remaining < 1:
            break
        delay = None
        try:
            fields = gemini_ocr.generate_text(
                key, model, source, guide, timeout=min(30, remaining),
                response_mime='application/json', response_schema=_RESPONSE_SCHEMA,
            )
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status in (401, 403):
                raise RewriteError(
                    f'تعذّر استخدام مفتاح الاستخراج (HTTP {status}). راجع الإعدادات.'
                ) from None
            if status in _TRANSIENT_HTTP:
                delay, requested_wait = retry_delay(exc.headers, attempt=0)
                message = (f'خدمة Gemini غير متاحة مؤقتًا (HTTP {status}). '
                           'النص موجود ويمكنك إعادة الصياغة لاحقًا.')
                if requested_wait and requested_wait > _MAX_RETRY_WAIT:
                    message = (f'خدمة Gemini غير متاحة مؤقتًا (HTTP {status}). '
                               f'انتظر {requested_wait} ثانية على الأقل ثم أعد الصياغة.')
                if outage_error is None or status == 503:
                    outage_error = message
            else:
                gemini_ocr.note_text_model_failure(key, model, status, operation='rewrite')
                last_error = f'تعذّر الاتصال بخدمة إعادة الصياغة (HTTP {status}).'
        except OSError:
            delay, _ = retry_delay(None, attempt=0)
            last_error = 'تعذّر الاتصال بخدمة إعادة الصياغة. تحقّق من الاتصال وحاول مجددًا.'
        except (IndexError, KeyError, TypeError, ValueError):
            last_error = 'أعاد النموذج استجابة غير مكتملة لإعادة الصياغة.'
        else:
            try:
                draft = _render_requests(fields, source)
            except RewriteError as exc:
                validation_error = str(exc)
            else:
                gemini_ocr.note_text_model_success(key, models, 'rewrite', model)
                return draft
        if not retry_used and delay is not None and delay <= _MAX_RETRY_WAIT:
            ready_at = monotonic() + delay
            if retry is None or ready_at < retry[0]:
                retry = ready_at, model
        if queue:
            if progress:
                progress('جارٍ تجربة نموذج صياغة آخر…')
        elif retry is not None and not retry_used and end - max(monotonic(), retry[0]) >= 5:
            if progress:
                progress('جارٍ إعادة محاولة الصياغة بعد تعثّر الاتصال…')
            sleep(max(0, retry[0] - monotonic()))
            queue.append(retry[1])
            retry_used = True
    raise RewriteError(validation_error or outage_error or last_error)
