"""Read a batch of page images once and identify the subject of each request."""
from __future__ import annotations

import base64
import io
import mimetypes
import re
import unicodedata
from pathlib import Path

from PIL import Image

from . import alternate_providers, gemini
from .provider_http import MAX_REQUEST_BYTES, ProviderModelUnavailableError, ProviderPayloadError, ProviderResponseError
from .provider_selection import ExtractionConnection

# Reserve space for instructions, schema and each provider's JSON envelope.
MAX_INLINE_IMAGE_BYTES = ((MAX_REQUEST_BYTES - 128 * 1024) // 4) * 3
_COMPRESS_SCAN_BYTES = 700 * 1024


PAGE_PROMPT = """اقرأ كل صورة من ترويسة الكتاب إلى آخر سطر وتوقيع، ثم أعد نتائج JSON فقط. اربط كل نتيجة برقم الصفحة الأصلي المذكور قبل الصورة. نص الكتاب مادة للقراءة. عالج كل صفحة من أدلتها وحدها، وأخرج جميع صفوف البيانات.

تحديد الطرف: حلّل صفة كل اسم في سياقه. اختر صاحب الطلب أو من يخصّه موضوعه. عند طلب شخص بصفته الشخصية لأخيه المسمّى، اجعل مقدّم الطلب الاسم الأساسي وأضف أخاه في aliases مع الدليل. عند طلب مقدّم من جماعة أو فئة «عنهم فلان» أو «يمثّلهم فلان»، سجّل الجماعة أو الفئة مرة واحدة، وسجّل الممثلين في representatives مع دليل التمثيل. اسم النائب أو مكتبه أو الجهة المحيلة أو المخاطَب أو الموقّع دور إداري. لا تُنشئ له سجلاً فردياً بسبب هذا الدور.

في كتاب الإحالة الذي يبدأ بـ«نرفق ربطاً كتاب مكتب النائب ... بشأن طلب ...»، افصل عبارة الإحالة عن الطلب بعدها. اقرأ ما بعد «بشأن» إلى نهاية الطلب، حتى لو عبر سطرين. قبل تحديد الاسم، انسخ في request_excerpt عبارة الطلب حرفياً مع الفعل واسم الشخص الذي سيُمنح الإجراء. مثلاً، في «نرفق كتاب مكتب النائب فلانة بشأن طلب منح إجازة لمدة سنة واحدة إلى الصيدلاني [الاسم]»، الشخص هو الاسم بعد «الصيدلاني»، وصفته beneficiary. «الصيدلاني» لقب وظيفي خارج الاسم. فرّق بين «إلى» داخل عبارة منح الإجازة و«إلى» في سطر المخاطبة. request_excerpt اقتباس من الصورة وليس تلخيص الموضوع. إن لم تجد عبارة واضحة فاجعله فارغاً.

الجداول: اقرأ رأس العمود الفعلي فوق الخلية قبل اختيار الاسم. إذا وجدت عمود «اسم النائب» وعمود «الموظف/التدريسي»، فخذ اسم الموظف كاملاً من عموده. انسخ عنوان العمود حرفياً في target_column واكتب معلومات المعاملة من الصف نفسه، بما في ذلك جهة الانتقال والهامش أو الشرط عند ظهورهما. أسماء المرسلين والممثلين في الأعمدة المجاورة لا تُعالج كطلبات منفصلة. املأ name_row بترتيب صف البيانات ابتداءً من 1، وخارج الجدول اجعله صفراً وtarget_column فارغاً. اكتب column_role=target لعمود صاحب المعاملة أو المنطقة المعنية، وadministrative لعمود النائب أو المخاطَب أو الموقّع أو الممثل أو خلية البيانات الإدارية، وunknown إذا لم يتضح عمود الاسم، وnot_table خارج الجدول.

التسمية: individual لفرد. اقرأ الاسم كاملاً حتى آخر جزء، ولو استمر عبر سطرين أو ورد وراء لقب مهنة أو عبارة إحالة. أعد target_anchor بأجزاء الاسم كاملة كما طُبعت، وname مطابقاً له حرفياً، مع حذف اللقب فقط إذا كان مهنة أو صفة منفصلة عن الاسم. انقل في name_evidence الخلية أو العبارة الأصلية بكامل الاسم وأقواسه أو ما يحيط به. لا تُكمل حروف الاسم من الذاكرة ولا تصحح تهجئته. عند اختلاف صيغة الاسم بين العنوان والمتن، اعتمد الصيغة الكاملة في المتن إذا اتضح أنه الشخص نفسه. group لجماعة، category لفئة، وarea لمكان يخصه الطلب. صِف الجماعة أو الفئة كما وردت. في «استحداث مركز صحي في قرية هريكو»، name وtarget_anchor هما «قرية هريكو» من نفس الخلية، وsubject هو استحداث المركز. اختر اسم المنطقة لا فعل المشروع. استخدم «أهالي» فقط إذا دل السياق على الجماعة. لا تجعل جهة العمل أو المخاطَب اسماً للفئة دون صلة يثبتها الكتاب.

الأدلة: name_role=applicant أو beneficiary أو table للطرف الصحيح، وrepresentative أو sender أو recipient أو signer للأدوار الإدارية عند الشك، وunknown عند التباس صلته. اكتب role_evidence باقتباس قصير يربط الاسم بالطلب. قد تظهر عبارة الصلة أول الفقرة والاسم آخرها. name_clear=true لاسم كامل واضح وصلة مؤكدة. إذا كان الاسم أو دوره غير محسوم، أبقِ القراءة المرئية في name وtarget_anchor وname_evidence واضبط name_clear=false واشرح سبب الشك في notes. أضف أسماء المستفيدين الفرديين فقط في aliases، والممثلين فقط في representatives، مع name وevidence لكل واحد. لا تضع لجنة أو جهة عمل في قائمة الأشخاص. name_bbox مستطيل خلية الاسم أو موضعه، [أعلى، يسار، أسفل، يمين] بأعداد صحيحة من 0 إلى 1000 أو [] إذا لم يتضح الموضع.

موضوع ومعالجة الكتاب: subject وصف موجز للعمل المطلوب فعلاً. إذا صحّح المتن «نقل سجين» إلى «نقل موظف»، فالموضوع «تصحيح موضوع الكتاب إلى نقل موظف». outcome للجواب الصريح أو حالة الطلب، مثل «تعذر تلبية الطلب» أو «موافقة بعد إقرار الموازنة». اكتب sender للجهة التي أصدرت الكتاب من الترويسة والتوقيع، recipient للمخاطَب الرسمي من سطر المخاطبة، وministry للجهة المختصة التي تعالج الموضوع إن عُرفت. أبقِ أي حقل غير واضح فارغاً. إذا كان موضوع الصفحة واضحاً والطرف غير مذكور فاستعمل general واترك name فارغاً. إذا احتملت اسماً مطموساً فاستعمل unknown واحتفظ ببقية بيانات الصفحة. أعد سجلاً عاماً أو للمراجعة حتى إن غابت أسماء الأطراف.

وثيقة ومرفق: املأ في document موضوع الصفحة والجهة المرسلة والمخاطَب والجهة المختصة والرد، واكتب document_number وdocument_date من رقم الكتاب الحالي وتاريخه كما طُبعا. document_kind=letter للمكاتبة العادية، attachment_table لجدول المرفق، وattachment_cover للكتاب الذي يقدّم القائمة المرفقة بذكر أول اسم وآخر اسم للتعريف بنطاقها دون أن يقدّما طلبين مستقلين. للغلاف اكتب attachment_first وattachment_last كما طبعا وattachment_count إذا ذكر العدد أو فُهم من تسلسل يبدأ بالواحد، وأعد سجلاً عاماً واحداً بالموضوع وملخص الرد. للمرفق الجدولي احسب العدد من صفوفه الفعلية وانقل الاسم الأول والأخير من خلاياه الواضحة. target_presence هو present عند وجود طرف مسمّى، not_stated عند غيابه وunclear عند الشك."""


TARGET_TYPES = ("individual", "group", "category", "area", "general", "unknown")
TARGET_ROLES = ("applicant", "beneficiary", "table", "representative", "sender", "recipient", "signer", "unknown")
COLUMN_ROLES = ("target", "administrative", "unknown", "not_table")
DOCUMENT_KINDS = ("letter", "attachment_cover", "attachment_table", "other")

_PERSON_EVIDENCE = {
    "type": "OBJECT", "properties": {"name": {"type": "STRING"}, "evidence": {"type": "STRING"}},
    "required": ["name", "evidence"],
}
_TEXT = {"type": "STRING"}

_ROW_FIELDS = {
    "request_excerpt": _TEXT,
    "name": {"type": "STRING"},
    "target_type": {"type": "STRING", "enum": list(TARGET_TYPES)},
    "name_role": {"type": "STRING", "enum": list(TARGET_ROLES)},
    "target_anchor": {"type": "STRING"},
    "name_evidence": {"type": "STRING"},
    "role_evidence": {"type": "STRING"},
    "name_clear": {"type": "BOOLEAN"},
    "name_row": {"type": "INTEGER"},
    "name_bbox": {"type": "ARRAY", "items": {"type": "INTEGER"}},
    "target_column": _TEXT,
    "column_role": {"type": "STRING", "enum": list(COLUMN_ROLES)},
    "aliases": {"type": "ARRAY", "items": _PERSON_EVIDENCE},
    "representatives": {"type": "ARRAY", "items": _PERSON_EVIDENCE},
    "sender": _TEXT,
    "recipient": _TEXT,
    "outcome": _TEXT,
    "subject": {"type": "STRING"},
    "ministry": {"type": "STRING"},
    "notes": {"type": "STRING"},
}
_ROW_SCHEMA = {"type": "OBJECT", "properties": _ROW_FIELDS, "required": [
    "name", "target_type", "name_role", "target_anchor", "name_evidence", "role_evidence",
    "name_clear", "name_row", "target_column", "column_role", "subject", "ministry",
]}
_PAGE_TEXT_FIELDS = (
    "document_number", "document_date", "attachment_first", "attachment_last",
    "subject", "sender", "recipient", "ministry", "outcome",
)
_DOCUMENT_SCHEMA = {"type": "OBJECT", "properties": {
    **{key: _TEXT for key in _PAGE_TEXT_FIELDS},
    "document_kind": {"type": "STRING", "enum": list(DOCUMENT_KINDS)},
    "target_presence": {"type": "STRING", "enum": ["present", "not_stated", "unclear"]},
    "attachment_count": {"type": "INTEGER"},
}, "required": ["document_kind", "target_presence"]}
_PAGE_SCHEMA = {"type": "OBJECT", "properties": {
    "page_number": {"type": "INTEGER"}, "applicants": {"type": "ARRAY", "items": _ROW_SCHEMA},
    "document": _DOCUMENT_SCHEMA},
    "required": ["page_number", "applicants", "document"]}
RESPONSE_SCHEMA = {"type": "OBJECT", "properties": {
    "pages": {"type": "ARRAY", "items": _PAGE_SCHEMA}}, "required": ["pages"]}



def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _normalized(value: str) -> str:
    # Ignore visual formatting while preserving letters (including hamzas) and word boundaries.
    value = unicodedata.normalize("NFC", value)
    return " ".join(re.sub(r"[\u0640\u064b-\u0652\u0670\u200e\u200f]", "", value).split())


def _quotes(phrase: str, excerpt: str) -> bool:
    """Allow a printed prefix such as ل in للموظف while avoiding substring name matches."""
    phrase = _normalized(phrase)
    excerpt = _normalized(excerpt)
    return bool(phrase and re.search(r"(?<!\w)[وبفل]{0,2}" + re.escape(phrase) + r"(?!\w)", excerpt))


def _literal_name_in(name: str, excerpt: str) -> bool:
    name = _normalized(name)
    return bool(name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", _normalized(excerpt)))


def _label_text(value: str) -> str:
    """Normalize punctuation and common orthography of administrative labels only."""
    return " ".join(re.findall(r"\w+", _normalized(value).translate(str.maketrans("أإآة", "اااه"))))


_SENDER_ONLY = re.compile(
    r"(?:الجهه المرسله(?: النائب)?|اسم النائب(?:ه)?|مكتب (?:السيد |السيده )?النائب(?:ه)?|"
    r"الجهه المخاطبه|المخاطب|المرسل|التوقيع|توقيع|نسخه منه الى|معالي الوزير)$"
)
_ADMIN_COLUMN = re.compile(
    r"^(?:(?:اسم|الاسم|اسماء|الاسماء) )?(?:(?:السيد |السيده )?النائب(?:ه)?|الجهه المرسله|الجهه المحيله|الجهه المخاطبه|المخاطب|الموقع|"
    r"مرسل الكتاب|كاتب الكتاب|الممثل)(?= |$)|"
    r"^(?:رقم|تاريخ|نوع|نسبه|الجامعه|الكليه|جهه الانتساب|الجهه المنقول اليها)(?: |$)"
)
_REPRESENTED_BY = re.compile(r"(?<!\w)(?:[وف]?عنهم|[وف]?عنهن|[وف]?يمثلهم|[وف]?يمثلهن|ممثلا عن)\s+")
_MP_OFFICE = re.compile(r"(?:مكتب|كتاب)\s+(?:(?:السيد|السيدة)\s+)?النائب(?:ة)?\s+")
_LETTER_REFERENCE_END = re.compile(r"\s+(?:ذي|ذو|المرقم|بالعدد|رقم|بشأن|بشان|بخصوص|المتضمن|عن)\b")
_ADMIN_TITLE = re.compile(r"^(?:مكتب (?:السيد |السيده )?النائب(?:ه)?|اسم النائب(?:ه)?|الموقع|المخاطب)(?: |$)")
_NONPERSON = re.compile(r"^(?:لجنه|وزاره|هيئه|شركه|مجلس|مكتب|مديريه|دائره|مجموعه|اهالي)(?: |$)")
_PROSE_ROLE_CUE = re.compile(r"\s+(?:الذي|التي|الذين|بشأن|بخصوص|يرومون|يروم)\b")
_HONORIFIC = re.compile(
    r"^(?:(?:م\s*\.\s*م|أ\s*\.\s*د)(?:\s*\.\s*|\s+)|[دم]\s*\.\s*|"
    r"(?:السيد|السيدة|الطبيب|الطبيبة|الصيدلاني|المهندس|المهندسة)\s+)"
)


_ADMIN_ROLES = frozenset({"representative", "sender", "recipient", "signer"})


def _is_administrative_name(label, kind, role, name_evidence, relation):
    if role in _ADMIN_ROLES or _SENDER_ONLY.fullmatch(_label_text(relation)):
        return True
    if kind != "individual":
        return False
    if _ADMIN_TITLE.match(_label_text(name_evidence)) and _literal_name_in(label, name_evidence):
        return True
    for excerpt in (name_evidence, relation):
        normalized = _normalized(excerpt)
        for marker in _MP_OFFICE.finditer(normalized):
            office = _LETTER_REFERENCE_END.split(normalized[marker.end():marker.end() + 90],maxsplit=1)[0]
            if _literal_name_in(label, office):
                return True
        for marker in _REPRESENTED_BY.finditer(normalized):
            span = _PROSE_ROLE_CUE.split(normalized[marker.end():marker.end() + 120], maxsplit=1)[0]
            if _literal_name_in(label, span):
                return True
    return False


def _may_be_partial_name(label, evidence, is_table, column=""):
    """Treat an explicitly bounded longer name containing the candidate as a mismatch."""
    spans = re.findall(r"[\(﴿]([^()﴿﴾]{2,120})[\)﴾]", evidence)
    if is_table:
        cell = _normalized(evidence)
        header = _normalized(column)
        if header:
            cell = re.sub(r"^" + re.escape(header) + r"(?:\s*[:：|]\s*|\s+)", "", cell)
        spans.append(cell)
    words = _normalized(label).split()
    for span in spans:
        span = _HONORIFIC.sub("", _normalized(span)).split("/", 1)[0].strip(" .،()")
        span_words = span.split()
        if not (len(words) >= 2 and len(words) < len(span_words) <= len(words) + 2):
            continue
        if not all(word.isalpha() for word in span_words):
            continue
        iterator = iter(span_words)
        if all(word in iterator for word in words):
            return True
    return False


_VALID_ARCHIVE_ROLES = ("applicant", "beneficiary", "table")
_PROJECT = re.compile(
    r"^(?:(?:استحداث|إنشاء|انشاء|تشييد|تأهيل|تبليط|تجهيز|صيانة) (?:مركز|قطاع|طريق|"
    r"مستشفى|مستوصف|مدرسة|مبنى|شارع|شوارع|شبكة)|مشروع (?:بناء|إنشاء|انشاء|تبليط))(?= |$)"
)
_GROUP_PREFIXES = {
    "group": ("أهالي", "اهالي", "أهالي قرية", "اهالي قرية", "سكان", "سكان قرية",
              "أبناء", "ابناء", "أعضاء", "اعضاء", "عائلات", "عوائل"),
    "category": ("موظفي", "موظفو", "موظفون", "العاملين في", "العاملون في", "منتسبي",
                 "منتسبو", "متقاعدي", "خريجي", "خريجو", "طلبة", "طلاب", "أصحاب", "اصحاب"),
    "area": ("قرية", "حي", "ناحية", "قضاء", "محافظة", "منطقة"),
}


def _supports_label(label: str, kind: str, anchor: str, evidence: str) -> bool:
    # Model-provided evidence is a traceable citation, not independent OCR proof.
    if not anchor or not any(c.isalpha() for c in label):
        return False
    if _PROJECT.search(_normalized(label)):
        return False
    if kind == "individual":
        return (_normalized(anchor) == _normalized(label) and _literal_name_in(label, evidence)
                and not _NONPERSON.match(_label_text(label))
                and all(c.isalpha() or c in " -'’" for c in _normalized(label)))
    label, anchor, evidence = (_normalized(re.sub(r"[-‐‑–—−]\s*", " ", value))
                               for value in (label, anchor, evidence))
    if not _quotes(anchor, evidence):
        return False
    if _quotes(label, evidence):
        return _quotes(anchor, label)
    # Residents may be identified from a service for their named village. Only the
    # collective descriptor can be added; the identifying place/class must be quoted.
    return any(_normalized(label) == prefix + " " + _normalized(anchor)
               for prefix in _GROUP_PREFIXES.get(kind, ()))


def _bbox(value) -> list[int]:
    if not isinstance(value, list) or len(value) != 4 or any(type(x) is not int for x in value):
        return []
    top, left, bottom, right = value
    return value if 0 <= top < bottom <= 1000 and 0 <= left < right <= 1000 else []


def _secondary_people(values, primary):
    names, quotes = [], []
    if isinstance(values, list):
        for item in values:
            if not isinstance(item, dict):
                continue
            label = _text(item.get("name"))
            evidence = _text(item.get("evidence"))
            if (label and _normalized(label) != _normalized(primary) and label not in names
                    and _supports_label(label, "individual", label, evidence)):
                names.append(label)
                quotes.append(evidence)
    return names, "\n".join(quotes)


_LEAVE_TARGET = re.compile(
    r"(?<!\w)(?:طلب\s+)?(?:منح|[إا]عطاء)\s+(?:ال)?[إا]جازة\b[^.؟؛!]{0,96}?"
    r"\s+(?:[إا]لى\s+(?:ال)?|لل?)(?:صيدلاني(?:ة)?|طبيب(?:ة)?|موظف(?:ة)?|سيد(?:ة)?)\s+"
)
_LEAVE_TARGET_FIRST = re.compile(
    r"(?<!\w)(?:منح|[إا]عطاء)\s+(?:ال)?(?:صيدلاني(?:ة)?|طبيب(?:ة)?|موظف(?:ة)?|سيد(?:ة)?)\s+"
)
_LEAVE_END = re.compile(
    r"[,،؛;؟!?….]|\s+(?:الذي|التي|المذكور(?:ة)?|المنسوب(?:ة)?|المنتسب(?:ة)?|"
    r"في|من|لدى|على|لمدة|لغرض|حسب|وفق|وذلك|اعتبارا?ً?|راجين)(?=\s|$)"
)


def _leave_recipient(text: str) -> tuple[str, str] | None:
    """Return the exact named recipient inside a direct leave request."""
    text = " ".join(text.split())
    matches = list(_LEAVE_TARGET.finditer(text))
    if not matches:
        matches = list(_LEAVE_TARGET_FIRST.finditer(text))
        if len(matches) == 1:
            end = re.search(r"\s+(?:ال)?[إا]جازة\b", text[matches[0].end():matches[0].end() + 100])
            if not end:
                return None
            text = text[:matches[0].end() + end.start()]
    if len(matches) != 1:
        return None
    match = matches[0]
    if re.search(r"(?:عدم|رفض|تعذّر|تعذر|تأجيل|لم يتم)(?:\s+(?:طلب|الموافقة على))?\s*$",
                 text[:match.start()]):
        return None
    tail = text[match.end():].strip()
    addressed_in_parentheses = tail.startswith(("(", "﴿"))
    if addressed_in_parentheses:
        close = ")" if tail[0] == "(" else "﴾"
        if close not in tail:
            return None
        end = tail.index(close)
        name = tail[1:end].strip()
        quote_end = end + 1
    else:
        name = _LEAVE_END.split(tail, maxsplit=1)[0].strip(" :")
        quote_end = tail.index(name) + len(name) if name else 0
    words = _normalized(name).split()
    if not 3 <= len(words) <= (6 if addressed_in_parentheses else 4):
        return None
    if not all(re.fullmatch(r"[\u0621-\u063a\u0641-\u064a\u0671-\u06d3]+", word) for word in words):
        return None
    if any(word in {"و", "عن", "إلى", "الى", "مع", "أو", "او", "الدكتور", "السيد", "السيدة",
                    "في", "من", "المذكور", "المذكورة"}
           for word in words):
        return None
    if re.search(r"\b(?:و(?:ال)?(?:صيدلاني|طبيب|موظف|سيد)(?:ة)?|[إا]لى)\b", tail):
        return None
    if _NONPERSON.match(_label_text(name)):
        return None
    return name, text[match.start():match.end() + quote_end]


def _recover_leave_recipient(item: dict, result: dict) -> dict:
    if (result["name_row"]
            or result["column_role"] in {"target", "administrative"}
            or result["target_type"] not in {"individual", "general", "unknown"}):
        return result
    explicit = _leave_recipient(_text(item.get("request_excerpt")))
    if result["name_status"] == "identified":
        if result["name_role"] == "beneficiary" or not _literal_name_in(result["name"], result["role_evidence"]):
            documented_aliases = {_normalized(name) for name in result["aliases"]}
            for recipient in (explicit, _leave_recipient(result["role_evidence"])):
                if recipient and _normalized(recipient[0]) not in documented_aliases | {_normalized(result["name"])}:
                    _mark_for_review(result, f"ورد في عبارة منح الإجازة مستفيد مختلف ({recipient[0]}). طابق الاسمين مع الصفحة.")
                    break
        return result
    original_name = _text(item.get("name"))
    was_administrative = _is_administrative_name(
        original_name, result["target_type"], result["name_role"], result["name_evidence"], result["role_evidence"]
    )
    uncertain = re.search(r"غير مقروء|غير واضح|غير مؤكد|مطموس|تخمين", _text(item.get("notes")))
    if explicit:
        name, quote = explicit
        # An already rejected administrative name must not be reused as a candidate.
        if was_administrative and _normalized(name) == _normalized(original_name):
            return result
        if not uncertain and (was_administrative or item.get("name_clear") is True):
            recovered = _reading({
                **item, "name": name, "target_anchor": name, "name_evidence": quote,
                "role_evidence": quote, "name_role": "beneficiary", "target_type": "individual",
                "name_clear": True, "name_bbox": [], "column_role": "not_table", "name_row": 0,
                "aliases": [], "notes": "",
            })
            if recovered["name_status"] == "identified":
                return recovered
    suggested = explicit or _leave_recipient(result["subject"])
    if suggested and not result["suggested_name"]:
        name, _ = suggested
        if not was_administrative or _normalized(name) != _normalized(original_name):
            source = "عبارة الطلب" if explicit else "الموضوع المستخرج"
            result.update(name_status="review", target_type="individual", suggested_name=name,
                          notes=f"ورد الاسم في {source}. طابقه مع نص الصفحة قبل اعتماده.")
    return result


def _reading(item: dict) -> dict:
    label = _text(item.get("name"))
    kind = _text(item.get("target_type"))
    role = _text(item.get("name_role"))
    evidence = _text(item.get("name_evidence"))
    relation = _text(item.get("role_evidence"))
    anchor = _text(item.get("target_anchor"))
    column = _text(item.get("target_column"))
    column_role = _text(item.get("column_role"))
    row_no = item.get("name_row")
    valid_row = type(row_no) is int and row_no >= 0
    is_table = role == "table" or (valid_row and row_no > 0) or column_role in ("target", "administrative")
    result = {
        "name": "", "suggested_name": "", "aliases": [], "secondary_evidence": "",
        "representatives": [], "representative_evidence": "",
        "target_type": kind if kind in TARGET_TYPES else "unknown",
        "name_status": "review", "name_clear": False, "confidence": 0.0,
        "name_role": role if role in TARGET_ROLES else "unknown",
        "name_row": row_no if valid_row else 0, "name_bbox": _bbox(item.get("name_bbox")),
        "name_evidence": evidence, "role_evidence": relation, "target_column": column,
        "column_role": column_role if column_role in COLUMN_ROLES else "unknown",
        "subject": _text(item.get("subject")), "outcome": _text(item.get("outcome")),
        "sender": _text(item.get("sender")), "recipient": _text(item.get("recipient")),
        "ministry": _text(item.get("ministry")), "notes": _text(item.get("notes")), "ocr_text": "",
    }
    if kind == "general" and not label and role == "unknown" and result["subject"]:
        result["name_status"] = "general"
        return result
    failure = "تحتاج قراءة الطرف أو صلته بموضوع الطلب إلى مراجعة صورة الصفحة."
    wrong_column = is_table and (column_role == "administrative"
                                 or bool(_ADMIN_COLUMN.search(_label_text(column))))
    excluded = wrong_column or _is_administrative_name(label, kind, role, evidence, relation)
    column_proven = (not is_table or
                     (valid_row and row_no > 0 and bool(column) and column_role == "target"))
    if excluded:
        failure = ("العنوان المحدد يخص عموداً إدارياً. راجع عمود صاحب المعاملة."
                   if wrong_column else "الاسم الظاهر لدور إداري أو تمثيلي. راجع مَن يخصّه الطلب.")
        result["name_bbox"] = []
    if kind in ("individual", "group", "category", "area"):
        supported = _supports_label(label, kind, anchor, evidence)
        partial = kind == "individual" and label and _may_be_partial_name(label, evidence, is_table, column)
        if partial and not excluded:
            failure = "الاسم المقترح أقصر من قراءة الاسم في المصدر. راجع الاسم كاملاً."
            supported = False
        if (item.get("name_clear") is True and supported and valid_row and role in _VALID_ARCHIVE_ROLES
                and column_proven and relation and not excluded):
            result.update(name=label, name_status="identified", name_clear=True)
            if kind == "individual" and role in ("applicant", "table"):
                result["aliases"], result["secondary_evidence"] = _secondary_people(item.get("aliases"), label)
            if kind in ("group", "category", "area"):
                result["representatives"], result["representative_evidence"] = _secondary_people(
                    item.get("representatives"), label)
            return result
        if not excluded:
            if is_table and not column_proven:
                failure = "لم يتأكد عنوان عمود صاحب المعاملة. راجع الخلية في صورة الصفحة."
            if supported:
                result["suggested_name"] = label
            elif (kind == "individual" and not partial and _supports_label(anchor, kind, anchor, evidence)
                  and not _may_be_partial_name(anchor, evidence, is_table, column)):
                result["suggested_name"] = anchor
            elif not partial and _supports_label(label, kind, label, evidence):
                result["suggested_name"] = label
    if failure not in result["notes"]:
        result["notes"] = "\n".join(filter(None, (result["notes"], failure)))
    return result


def failed_page(message: str) -> dict:
    row = _reading({"notes": "تعذر استخراج الصفحة تلقائياً: " + message})
    return {"applicants": [row], "verification_error": message, "ocr_text": ""}


def _document(item):
    raw = item.get("document")
    if not isinstance(raw, dict):
        return {}
    kind = _text(raw.get("document_kind"))
    presence = _text(raw.get("target_presence"))
    count = raw.get("attachment_count")
    return {
        **{key: _text(raw.get(key)) for key in _PAGE_TEXT_FIELDS},
        "document_kind": kind if kind in DOCUMENT_KINDS else "other",
        "target_presence": presence if presence in ("present", "not_stated", "unclear") else "unclear",
        "attachment_count": count if type(count) is int and count > 0 else 0,
    }


def _context_row(document, *, attachment_cover=False):
    general = attachment_cover or document.get("target_presence") == "not_stated"
    return _reading({
        **document, "target_type": "general" if general else "unknown", "name_role": "unknown",
        "column_role": "not_table", "name_row": 0,
        "notes": "كتاب يقدّم قائمة مرفقة. الأسماء المذكورة تحدّد نطاق المرفق." if attachment_cover else "",
    })


def _mark_for_review(row, reason):
    if row["name"]:
        row["suggested_name"] = row["name"]
    row.update(name="", name_status="review", name_clear=False, aliases=[], representatives=[])
    if reason not in row["notes"].splitlines():
        row["notes"] = "\n".join(filter(None, (row["notes"], reason)))


def _mark_page_incomplete(page, reason):
    for row in page["applicants"]:
        _mark_for_review(row, reason)
    notes = page.get("verification_error", "").splitlines()
    if reason not in notes:
        notes.append(reason)
    page.update(verification_error="\n".join(notes), partial_result=True)


def _validate_table(document, rows):
    attachment = document.get("document_kind") == "attachment_table"
    if not attachment and not all(r["name_role"] == "table" or r["name_row"] > 0 for r in rows):
        return ""
    ordered = sorted(rows, key=lambda row: row["name_row"])
    count = document.get("attachment_count", 0)
    if count and count != len(ordered):
        return f"عدد الأسماء المذكور للجدول {count} وعدد الصفوف المستخرجة {len(ordered)}. راجع اكتمال الجدول."
    if [r["name_row"] for r in ordered] != list(range(1, len(ordered) + 1)):
        return "أرقام صفوف الجدول المستخرجة مفقودة أو متكررة. راجع اكتمال الجدول."
    if attachment:
        for key, row in (("attachment_first", ordered[0]), ("attachment_last", ordered[-1])):
            if document.get(key) and row["name"] and _normalized(document[key]) != _normalized(row["name"]):
                return "يختلف أول اسم أو آخر اسم في بيانات الجدول عن صفوفه المستخرجة."
        if all(r["name_status"] == "identified" and r["target_type"] == "individual" for r in ordered):
            document.update(attachment_first=ordered[0]["name"], attachment_last=ordered[-1]["name"],
                            attachment_count=len(ordered))
    return ""


def keep_partial_expectations(previous_document, current_page):
    """Carry evidence from an incomplete reading through an individual retry or resume."""
    if not previous_document or not current_page or not current_page.get("document"):
        return current_page
    previous = dict(previous_document)
    doc = dict(current_page["document"])
    rows = current_page["applicants"]
    problem = ""
    if previous.get("document_kind") == "attachment_table":
        expected = previous.get("attachment_count") or 0
        if expected and len(rows) != expected:
            problem = f"ذكرت قراءة سابقة للجدول {expected} اسماً وعادت القراءة الحالية بـ{len(rows)} صفوف. راجع اكتمال الجدول."
        elif expected and doc.get("attachment_count") not in (None, 0, expected):
            problem = f"اختلف عدد الأسماء المذكور للجدول بين القراءتين ({expected} و{doc['attachment_count']})."
        elif doc.get("document_kind") != "attachment_table":
            problem = "اختلفت القراءتان على كون الصفحة جدول أسماء. راجع صورة الصفحة."
        else:
            for key in ("attachment_first", "attachment_last"):
                if previous.get(key) and doc.get(key) and _normalized(previous[key]) != _normalized(doc[key]):
                    problem = "اختلفت القراءتان على أول اسم أو آخر اسم في الجدول."
                    break
        if problem:
            doc["document_kind"] = "attachment_table"
            doc["attachment_count"] = max(expected, doc.get("attachment_count") or 0)
            for key in ("attachment_first", "attachment_last"):
                # An endpoint inferred from this incomplete retry is not an
                # independent expectation to impose on the next complete result.
                doc[key] = previous.get(key) or ""
    elif previous.get("target_presence") == "present" and all(r["name_status"] == "general" for r in rows):
        problem = "أشارت القراءة السابقة إلى طرف مسمّى وصنّفت القراءة الحالية الطلب عاماً. راجع الصورة."
        doc["target_presence"] = "present"
    if not problem:
        return current_page
    page = {**current_page, "document": doc, "applicants": [dict(r) for r in rows]}
    _mark_page_incomplete(page, problem)
    return page


def _parse_pages(data, page_images):
    """Bind results only to their source page numbers, including incomplete batches."""
    items = data.get("pages") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ProviderResponseError("لم يُرجع مزوّد الاستخراج قائمة صفحات صالحة.")
    expected = {number for number, _ in page_images}
    mapped = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        number = item.get("page_number")
        if type(number) is not int or number not in expected:
            continue
        if number in mapped:
            mapped[number] = failed_page("تكرر رقم الصفحة في استجابة مزوّد الاستخراج.")
            continue
        document = _document(item)
        applicants = item.get("applicants")
        cover = (
            document.get("document_kind") == "attachment_cover"
            and bool(document.get("attachment_first"))
            and bool(document.get("attachment_last"))
            and _normalized(document["attachment_first"]) != _normalized(document["attachment_last"])
        )
        if not isinstance(applicants, list):
            mapped[number] = failed_page("تعذّرت قراءة سجلات الصفحة من الاستجابة.")
            continue
        malformed = any(not isinstance(row, dict) for row in applicants)
        if malformed:
            applicants = [row for row in applicants if isinstance(row, dict)]
        if cover:
            endpoints = {_normalized(document[key]) for key in ("attachment_first", "attachment_last")}
            if any(_text(row.get("name")) and _normalized(_text(row["name"])) not in endpoints for row in applicants):
                cover = False
        if document.get("document_kind") == "attachment_cover" and not cover:
            document["document_kind"] = "letter"
        defaults = {
            key: document.get(key, "")
            for key in ("subject", "sender", "recipient", "ministry", "outcome")
        }
        if cover:
            for key, value in defaults.items():
                document[key] = value or next((_text(row.get(key)) for row in applicants if _text(row.get(key))), "")
        if cover and document.get("subject"):
            rows = [_context_row(document, attachment_cover=True)]
        elif not applicants and document.get("subject"):
            rows = [_context_row(document)]
        elif applicants and any(
            _text(row.get(field))
            for row in applicants for field in ("name", "name_evidence", "role_evidence", "subject")
        ):
            readings = [{**row, **{
                key: _text(row.get(key)) or value for key, value in defaults.items()
            }} for row in applicants]
            rows = [_reading(row) for row in readings]
            if len(rows) == 1 and document.get("document_kind") not in {"attachment_cover", "attachment_table"}:
                rows[0] = _recover_leave_recipient(readings[0], rows[0])
        else:
            mapped[number] = failed_page("تعذّرت قراءة سجلات الصفحة من الاستجابة.")
            continue
        problem = _validate_table(document, rows)
        if malformed and not problem:
            problem = "تضمّنت استجابة الصفحة سجلاً تعذّرت قراءته. راجع اكتمال السجلات."
        if not problem and not cover and document.get("target_presence") == "present" and (
            not applicants or all(row["name_status"] == "general" for row in rows)
        ):
            problem = "تشير بيانات الصفحة إلى وجود طرف مسمّى، لكن الرد لم يحدّده. راجع صورة الصفحة."
        result = {"applicants": rows, "document": document, "ocr_text": ""}
        if problem:
            _mark_page_incomplete(result, problem)
        mapped[number] = result
    for number in expected - mapped.keys():
        mapped[number] = failed_page("لم تعد نتيجة تحمل رقم الصفحة الأصلي.")
    return mapped


def _image_part(path: str, *, compress_scan=False) -> dict:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    source = Path(path)
    size = source.stat().st_size
    if size <= MAX_INLINE_IMAGE_BYTES and (not compress_scan or size <= _COMPRESS_SCAN_BYTES):
        raw = source.read_bytes()
    else:
        # Keep the archival image at its original resolution. Opaque JPEG is a
        # transmission copy only, with a white background for transparent scans.
        with Image.open(source) as original:
            if "A" in original.getbands() or "transparency" in original.info:
                with original.convert("RGBA") as rgba:
                    image = Image.new("RGB", rgba.size, "white")
                    image.paste(rgba, mask=rgba.getchannel("A"))
            else:
                image = original.convert("RGB")
        while True:
            with io.BytesIO() as stream:
                image.save(stream, "JPEG", quality=92, subsampling=0)
                raw = stream.getvalue()
            if len(raw) <= MAX_INLINE_IMAGE_BYTES:
                break
            scale = min(0.85, (MAX_INLINE_IMAGE_BYTES / len(raw)) ** 0.5)
            image = image.resize(tuple(max(1, int(d * scale)) for d in image.size), Image.Resampling.LANCZOS)
        if size <= MAX_INLINE_IMAGE_BYTES and len(raw) >= size:
            raw = source.read_bytes()
        else:
            mime = "image/jpeg"
    return {"inline_data": {"mime_type": mime, "data": base64.b64encode(raw).decode("ascii")}}


def extract_pages(page_images: list[tuple[int,str]], connection: ExtractionConnection) -> dict[int,dict]:
    """Run the same extraction and evidence checks for every supported provider."""
    if not page_images:
        return {}
    parts = [{"text": PAGE_PROMPT}]
    for number, path in page_images:
        parts.extend([{"text": f"رقم الصفحة الأصلية لهذه الصورة: {number}"},
                      _image_part(path, compress_scan=connection.provider == "google")])
    if sum(len(part["inline_data"]["data"]) for part in parts if "inline_data" in part) > 4 * (MAX_INLINE_IMAGE_BYTES // 3):
        raise ProviderPayloadError("تجاوز مجموع صور الصفحات حجم طلب الاستخراج المسموح.")
    if connection.provider == "google":
        while True:
            try:
                response = gemini.read_pages(connection.model, connection.key, parts, RESPONSE_SCHEMA)
                break
            except ProviderModelUnavailableError:
                if not connection.advance_model():
                    raise
    else:
        response = alternate_providers.read_pages(connection.provider, connection.key, parts, RESPONSE_SCHEMA)
    return _parse_pages(response, page_images)
