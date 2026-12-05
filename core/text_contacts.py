"""Capture applicant phones from OCR text and keep them in the local contact list."""

from contextlib import closing
from dataclasses import dataclass
import hashlib
import re
import sqlite3
import unicodedata
from pathlib import Path

from . import config


_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
_DIRECTION_MARKS = '\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'
_DIRECTION = str.maketrans('', '', _DIRECTION_MARKS)
_GAP = rf'[ \t\u00a0.\-\u0640\u2010-\u2014\u2212{_DIRECTION_MARKS}]*'
_MOBILE = re.compile(
    rf'(?<![+\d])(?:(?:\+|00)?964{_GAP})?'
    rf'(?:(?:\(0\)|0)?{_GAP}7(?:{_GAP}[0-9]){{9}}'
    rf'|\(0?7[0-9]{{2}}\)(?:{_GAP}[0-9]){{7}})(?!\d)'
)
_APPLICANT = r'(?:صاحب(?:ة)?|مقدّ?م(?:ة)?)\s+(?:الطلب|المعاملة)'
_PHONE_LABEL = re.compile(
    rf'(?:رقم\s+(?:ال)?هاتف|الهاتف|هاتف|رقم\s+(?:ال)?(?:موبايل|جوال|تلفون|اتصال|واتساب)|'
    rf'(?:ال)?(?:موبايل|جوال|تلفون|واتساب)|هاتفي)(?:\s+{_APPLICANT})?(?!\w)'
)
_PERSONAL_PHONE = re.compile(rf'{_PHONE_LABEL.pattern}\s*{_APPLICANT}|(?:رقم\s+)?هاتفي(?!\w)')
_OTHER_PHONE = re.compile(rf'{_PHONE_LABEL.pattern}\s+(?:(?:ال)?مكتب|(?:ال)?وزارة|(?:ال)?دائرة|'
                          r'(?:ال)?مديرية|(?:ال)?سكرتارية|(?:ال)?جهة)')
_LABELLED_NUMBER = re.compile(rf'^[ \t:：=/(]*(?P<number>\+?[0-9](?:{_GAP}[0-9]){{6,14}})(?!\d)')
_LABELLED_SPLIT_NUMBER = re.compile(r'^\s*[:：=]\s*(0?7[0-9]{2}/[0-9]{3}/[0-9]{4})(?!\d)')
_NAME_FIELD = re.compile(
    rf'(?<!\w)(?:[اأإ]سم\s+{_APPLICANT}|^{_APPLICANT}|(?:ال)?[اأإ]سم\s+(?:الثلاثي|الرباعي|الكامل)|[اأإ]سمي'
    rf'|(?:{_APPLICANT}|ال[اأإ]سم|المستدعي(?:ة)?|مقدمته|مقدمه)(?=\s*[:：/|=\-(（]|\s*$))'
    rf'(?!\w)\s*[:：/|=\-]?\s*'
)
_BODY_NAME = re.compile(
    r'(?:(?:^|[.،؛])\s*(?:[اأإ]نّ?ن?ي|[اأإ]نا)|الطلب\s+المقدّ?م\s+من(?:\s+قبل)?)'
    r'(?=\s|[(（]|$)\s*'
)
_NAME_END = re.compile(
    r'[.|،,؛;:()/（）\d]|\s+(?:الذي|التي|والذي|والتي|وأطلب|اطلب|أطلب|أتقدم|ارجو|أرجو|'
    r'الساکن|الساكن(?:ة)?|المنسوب(?:ة)?|العامل(?:ة)?|بشأن|بخصوص|لغرض|يروم|تروم|المحترم(?:ة)?)(?=\s|$)'
)
_APPLICANT_ROLE = r'(?:المواطن|الموظف|الطالب)(?:ة)?'
_TITLE = re.compile(
    rf'^(?:{_APPLICANT_ROLE}|السيد|السيدة|المهندس(?:ة)?|الدكتور(?:ة)?|الأستاذ(?:ة)?|التدريسي(?:ة)?)'
    rf'(?=\s|[(（/:])\s*'
)
_STANDALONE_APPLICANT = re.compile(rf'^{_APPLICANT_ROLE}\s*[(（/:=]\s*')
_NOT_NAME = re.compile(
    r'\b(?:[اأإ]سمي|يرجى|كتاب|وزارة|مديرية|دائرة|محافظة|الموضوع|التوقيع|العنوان|الوظيفي|المرفقات|'
    r'للتفضل|طلب|رقم|السيد|السيدة|تحية|مع|التقدير|والاحترام|التاريخ|مذكور|المذكور|المذكورة|'
    r'[أا]علاه|[أا]دناه|على|[إا]لى|في|من)\b'
)
_NOT_NAME_START = re.compile(
    r'^(?:غير\s+(?:مقروء|واضح|محدد|معلوم|معروف|متوفر)|لا\s+(?:يوجد|يتوفر)|'
    r'يعمل|تعمل|يطلب|تطلب|يتقدم|تتقدم|يلتمس|تلتمس|يريد|تريد|متزوج(?:ة)?|مقيم(?:ة)?)\b'
)
_PAGE_BREAK = re.compile(r'\f|(?m:^\s*[—–\-]{2,}\s*(?:الصفحة|صفحة)\s+\d+\s*[—–\-]{2,}\s*$)')


def _digits(text):
    return ''.join(ch for ch in text.translate(_DIGITS) if '0' <= ch <= '9')


def _clean_name(name):
    return ' '.join(unicodedata.normalize('NFKC', name).translate(_DIRECTION).split())


def _read_name(value):
    value = _clean_name(value)
    value = _PHONE_LABEL.split(value, maxsplit=1)[0]
    value = value.lstrip(' (/:-–—')
    value = _TITLE.sub('', value).lstrip(' (/:-–—')
    value = _NAME_END.split(value, maxsplit=1)[0]
    value = value.strip(' .-–—')
    words = value.split()
    if not 2 <= len(words) <= 6:
        return ''
    if _NOT_NAME.search(value) or _NOT_NAME_START.match(value):
        return ''
    if not all(any(ch.isalpha() and '\u0600' <= ch <= '\u06ff' for ch in word) and
               all(ch.isalpha() or unicodedata.combining(ch) for ch in word) for word in words):
        return ''
    return value


def _name_on_line(lines, index, match):
    value = lines[index][match.end():].strip()
    if not value or value in ('(', '（'):
        following = index + 1
        if following >= len(lines) or _NAME_FIELD.search(lines[following]):
            return None
        value = lines[following]
        index = following
    name = _read_name(value)
    return (index, name) if name else None


def _phone_matches(line, above=''):
    normalized = line.translate(_DIGITS)
    matches = []
    for match in _MOBILE.finditer(normalized):
        digits = _digits(match.group())
        if len(digits) >= 10 and digits[-10] == '7':
            matches.append((match.start(), match.end(), '0' + digits[-10:]))
    labels = list(_PHONE_LABEL.finditer(normalized))
    bounds = [(label.end(), labels[index + 1].start() if index + 1 < len(labels) else len(line))
              for index, label in enumerate(labels)]
    if not labels and _phone_label_continues(above):
        bounds.append((0, len(line)))
    for start, end in bounds:
        part = re.split(r'[|،,؛;]', normalized[start:end], maxsplit=1)[0]
        split_match = _LABELLED_SPLIT_NUMBER.match(part)
        if split_match:
            left, right = start + split_match.start(1), start + split_match.end(1)
            matches.append((left, right, '0' + _digits(split_match[1])[-10:]))
            continue
        match = _LABELLED_NUMBER.match(part)
        if not match:
            continue
        left, right = start + match.start('number'), start + match.end('number')
        if any(left < match_end and right > match_start for match_start, match_end, _ in matches):
            continue
        number = match.group('number')
        matches.append((left, right, ('+' if number.startswith('+') else '') + _digits(number)))
    return sorted(matches)


def _phone_label_continues(line):
    stripped = line.translate(_DIRECTION).strip()
    return bool(re.search(r'[:：/\-]$', stripped) and
                (_PHONE_LABEL.fullmatch(stripped[:-1].strip()) or
                 _OTHER_PHONE.fullmatch(stripped[:-1].strip())))


def redact_phones(text):
    """Remove recognizable phones from a copy of the text for the rewriting step."""
    parts = []
    above = ''
    for original in text.splitlines(keepends=True):
        line = original
        for start, end, _ in reversed(_phone_matches(original, above)):
            line = line[:start] + line[end:]
        parts.append(line)
        above = original
    return ''.join(parts)


def capture_candidates(text):
    """Return (name, phone) candidates in order. An empty name requires review."""
    for _, candidates in _capture_pages(text):
        yield from candidates


def _capture_pages(text):
    for page_index, page in enumerate(_PAGE_BREAK.split(text), start=1):
        lines = [line.strip() for line in page.translate(_DIRECTION).splitlines() if line.strip()]
        names = []
        phones = []
        for index, line in enumerate(lines):
            for match in (*_NAME_FIELD.finditer(line), *_BODY_NAME.finditer(line)):
                candidate = _name_on_line(lines, index, match)
                if candidate:
                    names.append(candidate)
            above = lines[index - 1] if index else ''
            for start, _, phone in _phone_matches(line, above):
                preceding = re.split(r'[|،,؛;]', line[:start])[-1]
                if not preceding.strip() and _phone_label_continues(above):
                    preceding = above
                tags = [(match.start(), False) for match in _PHONE_LABEL.finditer(preceding)]
                tags += [(match.start(), True) for match in _OTHER_PHONE.finditer(preceding)]
                if not tags or not max(tags)[1]:
                    label_start = max(tags)[0] if tags else 0
                    phones.append((index, phone, bool(tags),
                                   bool(_PERSONAL_PHONE.search(preceding[label_start:]))))

        if not names:
            contact_lines = {index for index, _, _, _ in phones}
            for index, line in enumerate(lines):
                role = _STANDALONE_APPLICANT.match(line)
                if role and (index in contact_lines or index + 1 in contact_lines):
                    candidate = _name_on_line(lines, index, role)
                    if candidate:
                        names.append(candidate)

        all_names = {name for _, name in names}
        all_phones = {phone for _, phone, _, _ in phones}
        resolved = {}
        explicit = {}
        for index, phone, labelled, personal in phones:
            same_line = {name for loc, name in names if loc == index}
            line_phones = {value for loc, value, _, _ in phones if loc == index}
            if len(same_line) == 1 and len(line_phones) == 1:
                explicit.setdefault(phone, set()).update(same_line)
            elif len(all_names) == 1 and (personal or len(all_phones) == 1 and (
                    labelled or any(abs(index - loc) <= 2 for loc, _ in names))):
                resolved.setdefault(phone, set()).update(all_names)
        candidates = []
        for phone in dict.fromkeys(number for _, number, _, _ in phones):
            choices = explicit.get(phone)
            if choices:
                candidates.extend((name, phone) for name in sorted(choices))
                continue
            choices = resolved.get(phone, set())
            candidates.append((next(iter(choices)) if len(choices) == 1 else '', phone))
        yield page_index, candidates


@dataclass(frozen=True)
class ContactEntry:
    id: int
    name: str
    phone: str
    source: str

    @property
    def pending(self):
        return not self.name


class ContactStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else Path(config.APP_DIR, 'text_contacts.sqlite3')

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        try:
            with db:
                db.execute('''CREATE TABLE IF NOT EXISTS contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, phone TEXT NOT NULL,
                    source TEXT NOT NULL, source_key TEXT NOT NULL, UNIQUE (source_key, phone))''')
                db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS confirmed_contacts
                    ON contacts (name, phone) WHERE name <> '' ''')
        except sqlite3.Error:
            db.close()
            raise
        return db

    def capture(self, documents):
        """Store newly obtained contacts from (source label or path, raw text) pairs."""
        records = []
        for source, raw in documents:
            source = str(source)
            label = Path(source).name
            for page, candidates in _capture_pages(raw):
                source_key = hashlib.sha256(f'{source}\0{page}'.encode('utf-8')).hexdigest()
                records.extend((name, phone, label, source_key) for name, phone in candidates)
        if not records:
            return 0
        added = 0
        with closing(self._connect()) as db, db:
            for name, phone, source, source_key in records:
                if name:
                    db.execute("DELETE FROM contacts WHERE source_key = ? AND phone = ? AND name = ''",
                               (source_key, phone))
                    existing = db.execute('SELECT name FROM contacts WHERE source_key = ? AND phone = ?',
                                          (source_key, phone)).fetchone()
                    if existing and existing[0] != name:
                        source_key = hashlib.sha256(f'{source_key}\0{name}'.encode('utf-8')).hexdigest()
                result = db.execute('INSERT OR IGNORE INTO contacts (name, phone, source, source_key) '
                                    'VALUES (?, ?, ?, ?)', (name, phone, source, source_key))
                added += result.rowcount
        return added

    def entries(self):
        if not self.path.exists():
            return []
        with closing(self._connect()) as db:
            result = db.execute('SELECT id, name, phone, source FROM contacts ORDER BY id DESC')
            return [ContactEntry(*row) for row in result]

    def resolve(self, entry_id, name):
        name = _clean_name(name)
        if not name or not self.path.exists():
            return False
        with closing(self._connect()) as db, db:
            result = db.execute('UPDATE OR IGNORE contacts SET name = ? WHERE id = ?', (name, entry_id))
            if result.rowcount:
                return True
            result = db.execute('DELETE FROM contacts WHERE id = ? AND phone IN '
                                '(SELECT phone FROM contacts WHERE name = ?)', (entry_id, name))
            return bool(result.rowcount)

    def remove(self, entry_id):
        if not self.path.exists():
            return False
        with closing(self._connect()) as db, db:
            return bool(db.execute('DELETE FROM contacts WHERE id = ?', (entry_id,)).rowcount)
