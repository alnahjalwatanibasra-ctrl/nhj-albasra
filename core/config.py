# -*- coding: utf-8 -*-
"""الإعدادات: المفتاح المشترك، قوائم الاستبدال، تنسيقات — تُحفظ في settings.json."""
import json, os, re, sys

# داخل exe المجمّد: الملفات القابلة للكتابة (الإعدادات، الجلسة، الكاش) في AppData
# حتى يبقى ملف exe وحيداً نظيفاً على سطح المكتب بلا ملفات متناثرة حوله
if getattr(sys, 'frozen', False):
    EXE_DIR = os.path.dirname(sys.executable)
    _roaming = os.environ.get('APPDATA', EXE_DIR)
    APP_DIR = os.path.join(_roaming, 'Nhj AL-Basra')
    try:
        for _old_name in ('Nhj-AL-Basra', 'سجلات النهج'):
            _old = os.path.join(_roaming, _old_name)
            if os.path.isdir(_old) and not os.path.isdir(APP_DIR):
                os.rename(_old, APP_DIR)      # ترحيل بيانات الأسماء القديمة
        os.makedirs(APP_DIR, exist_ok=True)
    except OSError:
        APP_DIR = EXE_DIR
else:
    EXE_DIR = APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS_PATH = os.path.join(APP_DIR, 'settings.json')

from .version import MANIFEST_URL as _DEFAULT_MANIFEST_URL

DEFAULT_GEMINI_MODELS = (
    "gemini-3-flash-preview", "gemini-3.5-flash", "gemini-flash-latest",
    "gemini-3.1-flash-lite", "gemini-flash-lite-latest",
)
DEFAULT_RAW_OCR_MODELS = (
    # Keep the light model first. If Google returns 503, move quickly to the
    # verified Flash fallback instead of spending the whole retry window on Lite aliases.
    "gemini-3.5-flash-lite", "gemini-3.5-flash",
    "gemini-flash-lite-latest", "gemini-3.1-flash-lite",
)

DEFAULTS = {
    "key_file": "",
    "device_name": "",
    "scanner_device_id": "",
    "gemini_models": list(DEFAULT_GEMINI_MODELS),
    "arabic_numerals": True,          # مخرجات بالأرقام العربية ٠١٢
    # استبدالات مصطلحات الموضوع (تُطبّق تلقائياً)
    "subject_replacements": {
        "رضخي": "وظيفي",
        "أجهزة": "أعمدة",
        "اجهزة": "اعمدة",
        "أجرة": "ظفيرة",
        "اجرة": "ظفيرة",
        "تخديم": "تخصيص",
    },
    # الحقول التي تُسحب من المرجع عند مطابقة الاسم
    "reference_pull_fields": ["هاتف", "معرف", "دائرة", "موضوع", "جهة", "تاريخ"],
    "vocab_in_prompt": True,          # حقن مفردات المرجع في prompt الاستخراج (يرشد قراءة خط اليد)
    # رابط version.json على GitHub Releases — مدمج افتراضياً فيعمل التحديث من نفسه
    "update_manifest_url": _DEFAULT_MANIFEST_URL,
    "match_threshold": 0.82,          # عتبة تشابه الاسم
    "first_token_threshold": 0.55,    # حارس الاسم الأول
    "rare_referrer_max": 4,           # المعرّف النادر يؤكّد الهوية
}


def load_settings():
    s = dict(DEFAULTS)
    if os.path.exists(SETTINGS_PATH):
        try:
            s.update(json.load(open(SETTINGS_PATH, encoding='utf-8')))
        except Exception:
            pass
    s.pop("gemini_key", None)
    # تنظيف ذاتي: رابط تحديث موروث غير صالح يُهمَل بدل أن يعطّل التحديث بصمت
    if not is_valid_manifest_override(s.get('update_manifest_url')):
        s['update_manifest_url'] = ''
    return s


def raw_ocr_models(settings):
    """استخدم نماذج القراءة الخفيفة مع الإعداد الافتراضي، واحترم ترتيب المستخدم المخصّص."""
    models = settings.get('gemini_models')
    if not isinstance(models, (list, tuple)) or not models or tuple(models) == DEFAULT_GEMINI_MODELS:
        return DEFAULT_RAW_OCR_MODELS
    return models


def save_settings(s):
    public_settings = {name: value for name, value in s.items() if name != 'gemini_key'}
    with open(SETTINGS_PATH, 'w', encoding='utf-8') as output:
        json.dump(public_settings, output, ensure_ascii=False, indent=2)


def is_valid_manifest_override(url):
    """التجاوز مقبول فقط إن كان رابط GitHub. أي رابط قديم (درايف/تالف/فارغ)
    كان يُستعمل فيفشل الفحص بصمت فلا يصل تحديث أبداً — علّة أصابت أجهزة المكتب."""
    u = (url or '').strip().lower()
    return bool(u) and 'github.com' in u


def manifest_url(settings=None):
    """رابط التحديثات الفعّال: تجاوز GitHub صالح إن وُجد، وإلا الرابط المدمج."""
    settings = settings if settings is not None else load_settings()
    override = (settings.get('update_manifest_url') or '').strip()
    if is_valid_manifest_override(override):
        return override
    return _DEFAULT_MANIFEST_URL


class KeyFileError(ValueError):
    """خطأ في اختيار ملف مفتاح API أو قراءته."""


def get_key_file(settings=None):
    settings = load_settings() if settings is None else settings
    value = settings.get('key_file')
    return value.strip() if isinstance(value, str) else ''


def read_key_file(path):
    try:
        with open(path, encoding='utf-8-sig') as source:
            contents = source.read(1025)
    except (OSError, ValueError):
        raise KeyFileError('تعذّرت قراءة ملف مفتاح API. أعد اختياره من الإعدادات.') from None
    key = contents.strip()
    if len(contents) > 1024 or not key or any(char.isspace() for char in key):
        raise KeyFileError('ضع مفتاح API واحدًا فقط في الملف النصي.')
    return key


def read_gemini_key_file(path):
    key = read_key_file(path)
    if not re.fullmatch(r'(?:AIza[A-Za-z0-9_-]{35}|AQ\.[A-Za-z0-9_-]{40,100})', key):
        raise KeyFileError('الملف المختار لا يحتوي على مفتاح Gemini صالح من حيث الصيغة.')
    return key


def get_key(settings=None):
    path = get_key_file(settings)
    return read_gemini_key_file(path) if path else ''


def device_name(settings=None):
    """اسم الجهاز الظاهر للأقران عند المشاركة؛ الافتراضي = اسم حاسوب ويندوز."""
    settings = settings if settings is not None else load_settings()
    name = (settings.get('device_name') or '').strip()
    if name:
        return name
    import socket
    return socket.gethostname() or 'مستخدم'


def received_dir():
    """مجلد الملفات المستلمة (يُنشأ إن لم يوجد)."""
    d = os.path.join(APP_DIR, 'الملفات المستلمة')
    os.makedirs(d, exist_ok=True)
    return d


def sharing_registry_path():
    return os.path.join(APP_DIR, 'sharing_registry.json')


def sharing_index_cache_path():
    return os.path.join(APP_DIR, 'sharing_index_cache.json')


def device_id():
    """هوية ثابتة للجهاز تبقى بين الجلسات — يتشاركها التطبيق وخدمة الخلفية
    فيظهر الجهاز كوحدة واحدة على الشبكة (لا مرّتين). تُنشأ مرة وتُحفظ."""
    import uuid
    p = os.path.join(APP_DIR, 'device_id.txt')
    try:
        if os.path.exists(p):
            v = open(p, encoding='utf-8').read().strip()
            if v:
                return v
        v = uuid.uuid4().hex[:12]
        os.makedirs(APP_DIR, exist_ok=True)
        open(p, 'w', encoding='utf-8').write(v)
        return v
    except OSError:
        return uuid.uuid4().hex[:12]


def background_share(settings=None):
    """هل تشغيل المشاركة في الخلفية (خدمة خفيفة عند بدء ويندوز) مفعّل؟"""
    settings = settings if settings is not None else load_settings()
    return bool(settings.get('background_share', False))
