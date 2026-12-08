# -*- coding: utf-8 -*-
"""استخراج جدول سجل الصادر من صورة عبر Gemini (استخراج كامل + ثقة لكل خلية)."""
import urllib.request, urllib.parse, json, base64, time, io
import re
from hashlib import sha256
from threading import Lock

MAX_SIDE = 2200      # صور الكاميرا الضخمة تُبطئ الرفع وتُسقط المهلة — التصغير لا يضر خط اليد
LOW_RES_SIDE = 1600  # أقل من هذا = صورة مضغوطة (واتساب) تُضعف قراءة خط اليد
# لا نعدّل ميلاناً أقل من هذا: صور المستخدم الحالية ميلانها ≤ 1° والتدوير العبثي يضرّ
DESKEW_MIN_ANGLE = 1.5
DESKEW_MAX_ANGLE = 8.0


def detect_skew(im, max_angle=DESKEW_MAX_ANGLE, step=0.5):
    """زاوية ميلان الجدول بالدرجات (موجب = يحتاج تدويراً عكس عقارب الساعة).
    الطريقة: أحدّ إسقاط أفقي — الخطوط الأفقية للجدول تعطي أعلى تباين عند الزاوية الصحيحة."""
    try:
        import numpy as np
        from PIL import Image
        g = im.convert('L')
        if g.width > 700:
            g = g.resize((700, round(g.height * 700 / g.width)), Image.BILINEAR)
        a = np.asarray(g, dtype=np.float32)
        binary = ((a < (a.mean() - a.std() * 0.5)) * 255).astype('uint8')
        if binary.max() == 0:          # صورة بلا محتوى داكن ⟵ لا ميلان يُقاس
            return 0.0
        src = Image.fromarray(binary)

        def score_at(deg):
            rot = src.rotate(deg, resample=Image.BILINEAR, fillcolor=0) if deg else src
            proj = np.asarray(rot).sum(axis=1, dtype=np.int32).astype(np.float32)
            return float(np.var(np.diff(proj)))

        # الصفر هو المرجع: لا نغادره إلا لتحسّن معتبر — الأمان أهم من تصحيح ميلان طفيف
        best, best_score = 0.0, score_at(0.0)
        ang = -max_angle
        while ang <= max_angle + 1e-9:
            if abs(ang) > 1e-9:
                s = score_at(ang)
                if s > best_score * 1.02:
                    best, best_score = float(ang), s
            ang += step
        return best
    except Exception:
        return 0.0           # أي فشل = لا تدوير


def prepare_image_bytes(img_path):
    """يهيّئ الصورة قبل الإرسال: دوران EXIF ⟵ تعديل ميلان واضح ⟵ تصغير الضخمة.
    الصورة السليمة تُرسل كما هي بلا إعادة ترميز (حفاظاً على الجودة والسلوك المُتحقَّق منه)."""
    raw = open(img_path, 'rb').read()
    try:
        from PIL import Image, ImageOps
        im = Image.open(io.BytesIO(raw))
        changed = False

        # 1) دوران EXIF: صور الهاتف المُدارة كان تُرسل مقلوبة فتضعف قراءتها
        if (im.getexif() or {}).get(274) not in (None, 1):
            im = ImageOps.exif_transpose(im)
            changed = True

        # 2) ميلان واضح فقط (≥ DESKEW_MIN_ANGLE) — لا نلمس الصور شبه المستقيمة
        angle = detect_skew(im)
        if DESKEW_MIN_ANGLE <= abs(angle) <= DESKEW_MAX_ANGLE:
            im = im.convert('RGB').rotate(angle, resample=Image.BICUBIC,
                                          expand=True, fillcolor=(255, 255, 255))
            changed = True

        # 3) تصغير الضخمة
        if max(im.size) > MAX_SIDE:
            ratio = MAX_SIDE / max(im.size)
            im = im.convert('RGB').resize(
                (round(im.width * ratio), round(im.height * ratio)), Image.LANCZOS)
            changed = True

        if not changed:
            return raw
        buf = io.BytesIO()
        im.convert('RGB').save(buf, 'JPEG', quality=88)
        return buf.getvalue()
    except Exception:
        return raw           # أي فشل في التهيئة = أرسل الأصل كما هو


def is_pdf(path):
    return str(path or '').lower().endswith('.pdf')


def prepare_file_bytes(path):
    """يعيد (bytes, mime) للإرسال إلى Gemini. PDF يُرسل كما هو (Gemini يقرأ كل
    صفحاته في نداء واحد)؛ الصور تمرّ عبر التهيئة المعتادة (دوران/ميلان/تصغير)."""
    if is_pdf(path):
        with open(path, 'rb') as document:
            return document.read(), 'application/pdf'
    data = prepare_image_bytes(path)
    mime = 'image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else 'image/jpeg'
    return data, mime


def low_res_images(paths):
    """يعيد [(اسم الملف، العرض، الارتفاع)] للصور المضغوطة (أقل من LOW_RES_SIDE).
    صور واتساب (1280×960) تُضعف قراءة خط اليد — الإرسال كـ«ملف» يتجنّب الضغط."""
    import os
    out = []
    for p in paths or []:
        try:
            from PIL import Image, ImageOps
            im = ImageOps.exif_transpose(Image.open(p))
            if max(im.size) < LOW_RES_SIDE:
                out.append((os.path.basename(p), im.width, im.height))
        except Exception:
            pass
    return out

ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'

PROMPT = '''هذه صورة جدول عربي مكتوب بخط اليد (سجل الصادر) اتجاهه من اليمين لليسار.
اقرأ عناوين الأعمدة من الصورة كما هي، ثم استخرج كل صف.
{vocab}تعليمات دقة:
- رقم الهاتف: رقم عراقي بالضبط 11 خانة يبدأ بـ 07 (077/078/079). تأمّل كل خانة على حدة بتأنٍّ وتأكّد أن الناتج 11 خانة.
- الاسم: اقرأ الاسم الثلاثي/الرباعي حرفاً حرفاً.
- علامة التكرار (قوس/مثله «») تعني: كرّر قيمة الخلية التي فوقها.
- لكل خلية أعطِ درجة ثقة: "high" إن كنت واثقاً، "low" إن كان الخط غامضاً.
أعِد JSON فقط بهذا الشكل بلا أي شرح:
{{"headers":["..."],"rows":[{{"cells":{{"<العنوان>":{{"v":"القيمة","c":"high"}}}}}}]}}'''

# قوائم مفردات المرجع تُحقن في الـ prompt — مُقاسة: ترفع قراءة الأسماء الخام من 5/10 إلى 9/10
VOCAB_TMPL = '''لديك قوائم مفردات معروفة من سجلات هذا المكتب — معظم ما في الصورة موجود فيها:
{lists}
- اقرأ خط اليد أولاً؛ إن طابقت قراءتك أحد عناصر القوائم بوضوح فاكتبه بصيغته من القائمة وثقة "high".
- إن لم تجد تطابقاً واضحاً في القائمة فاكتب ما تراه حرفياً بثقة "low" — لا تخترع تطابقاً.
'''

MAX_VOCAB_ITEMS = 1500   # سقف حجم القوائم الكلي حتى لا يتضخم الـ prompt


def build_prompt(vocab=None):
    """vocab: dict عنوان⟵قائمة قيم (مثل {'أسماء معروفة': [...], ...}) أو None."""
    if not vocab:
        return PROMPT.format(vocab='')
    lines, budget = [], MAX_VOCAB_ITEMS
    for title, items in vocab.items():
        items = [str(x).strip() for x in items if x and str(x).strip()][:budget]
        if not items:
            continue
        budget -= len(items)
        lines.append('- %s: %s' % (title, ' | '.join(items)))
        if budget <= 0:
            break
    if not lines:
        return PROMPT.format(vocab='')
    return PROMPT.format(vocab=VOCAB_TMPL.format(lists='\n'.join(lines)))


TEXT_PROMPT = '''اكتب كل النص المكتوب في هذه الصورة كما هو تماماً، سطراً بسطر بنفس ترتيب الورقة.
- حافظ على فواصل الأسطر الأصلية.
- إن وجدت جدولاً فاكتب كل صف من صفوفه في سطر واحد مع فاصل « | » بين الخلايا.
- لا تضف أي شرح أو عنوان أو ترجمة أو تعليق من عندك — النص الموجود في الصورة فقط.'''


def _thinking_config(model, budget):
    if budget is None:
        return None
    if budget != 0:
        return {"thinkingBudget": budget}
    if model.startswith("gemini-2.5-flash"):
        return {"thinkingBudget": 0}
    if model.startswith(("gemini-3-flash", "gemini-3.1-flash-lite",
                         "gemini-3.5-flash-lite", "gemini-3.6-flash")) or model == "gemini-flash-lite-latest":
        return {"thinkingLevel": "MINIMAL"}
    if model.startswith(("gemini-3-pro", "gemini-3.1-pro", "gemini-3.8-flash", "gemini-4-")):
        return {"thinkingLevel": "LOW"}
    return None


def _call(key, model, img_bytes, timeout=300, prompt=None, mime='application/json',
          thinking=None, data_mime='image/jpeg', system_instruction=None, response_schema=None,
          temperature=0):
    model = model.removeprefix('models/')
    parts = [{"text": prompt or build_prompt()}]
    if img_bytes is not None:
        b64 = base64.b64encode(img_bytes).decode()
        parts.append({"inline_data": {"mime_type": data_mime, "data": b64}})
    gen = {"temperature": temperature}
    if mime:
        gen["responseMimeType"] = mime
    if response_schema is not None:
        gen["responseJsonSchema"] = response_schema
    thinking_config = _thinking_config(model, thinking)
    if thinking_config:
        gen["thinkingConfig"] = thinking_config
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": gen,
    }
    if system_instruction:
        body["systemInstruction"] = {"parts": [{"text": system_instruction}]}
    url = ENDPOINT.format(model=urllib.parse.quote(model, safe=''))
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "x-goog-api-key": key})
    r = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    candidate = r['candidates'][0]
    if (img_bytes is None or mime is None) and candidate.get('finishReason', 'STOP') != 'STOP':
        raise ValueError('انتهت الاستجابة قبل اكتمال النص.')
    txt = ''.join(part.get('text', '') for part in candidate['content']['parts']
                  if not part.get('thought'))
    return json.loads(txt) if mime == 'application/json' else txt


# نماذج نفدت حصتها في هذه الجلسة — لا نعيد تجربتها مع كل صورة (كانت سبب بطء شديد)
_dead_models = set()


_model_lock = Lock()
_working_models = {}
_unavailable_until = {}
_cooldown_seconds = {429: 60, 503: 45, 404: 300}


class ModelsCoolingDown(RuntimeError):
    """كل النماذج المحددة تنتظر انتهاء المهلة بعد عطل مؤقت."""

    def __init__(self, seconds):
        super().__init__(f'نماذج Gemini غير متاحة حالياً. أعد المحاولة بعد نحو {seconds} ثانية.')


def reset_dead_models():
    with _model_lock:
        _dead_models.clear()
        _working_models.clear()
        _unavailable_until.clear()


def _key_fingerprint(key):
    return sha256(key.encode('utf-8')).digest()


def _configured_text_models(models):
    if not isinstance(models, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(
        model.strip().removeprefix('models/') for model in models
        if isinstance(model, str) and model.strip().removeprefix('models/')
    ))


def text_model_order(key, models, operation):
    """ابدأ بآخر نموذج نجح لنفس العملية وتجاوز النماذج المتعثّرة مؤقتاً."""
    configured = _configured_text_models(models)
    if not configured:
        return ()
    fingerprint = _key_fingerprint(key)
    now = time.monotonic()
    with _model_lock:
        ready_at = {
            model: max(_unavailable_until.get((fingerprint, model, None), 0),
                       _unavailable_until.get((fingerprint, model, operation), 0))
            for model in configured
        }
        available = [model for model, ready in ready_at.items() if ready <= now]
        if not available:
            raise ModelsCoolingDown(max(1, int(min(ready_at.values()) - now) + 1))
        preferred = _working_models.get((fingerprint, configured, operation))
    # OCR's default order is cost-sensitive: use Flash Lite whenever it has
    # recovered, and only stay on the verified Flash fallback while Lite is cooling down.
    from .config import DEFAULT_RAW_OCR_MODELS
    keep_ocr_default_order = configured == tuple(DEFAULT_RAW_OCR_MODELS)
    if preferred in available and not keep_ocr_default_order:
        available.remove(preferred)
        available.insert(0, preferred)
    return available


def note_text_model_failure(key, model, status, *, operation=None):
    delay = _cooldown_seconds.get(status)
    if delay is not None:
        scope = operation if status == 503 else None
        with _model_lock:
            _unavailable_until[(_key_fingerprint(key), model, scope)] = time.monotonic() + delay


def note_text_model_success(key, models, operation, model):
    configured = _configured_text_models(models)
    fingerprint = _key_fingerprint(key)
    with _model_lock:
        _unavailable_until.pop((fingerprint, model, None), None)
        _unavailable_until.pop((fingerprint, model, operation), None)
        _working_models[(fingerprint, configured, operation)] = model


def generate_text(key, model, text, system_instruction, timeout=45, *, response_mime=None,
                  response_schema=None, temperature=0):
    """يستخدم عميل Gemini لإرسال نص مع تعليمات منفصلة والاستجابة بالنوع المطلوب."""
    return _call(key, model, None, timeout=timeout, prompt=text, mime=response_mime,
                 thinking=None, system_instruction=system_instruction, response_schema=response_schema,
                 temperature=temperature)


REGISTER_REQUEST_TIMEOUT = 22
REGISTER_RETRY_BUDGET = 50


def extract_image(key, img_path, models, vocab=None, progress=None):
    """استخراج جدول السجل مع انتقال سريع إلى النموذج التالي عند تعثر الطلب."""
    data = prepare_image_bytes(img_path)
    prompt = build_prompt(vocab)
    deadline = time.monotonic() + REGISTER_RETRY_BUDGET
    error = 'حدّد نموذج استخراج سجل الصادر.'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        file_format = {'data_mime': 'image/png'}
    else:
        file_format = {}
    for model in text_model_order(key, models, 'register'):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            out = _call(key, model, data, timeout=min(REGISTER_REQUEST_TIMEOUT, remaining),
                        prompt=prompt, thinking=0, **file_format)
            if not isinstance(out, dict) or not isinstance(out.get('headers'), list) or not isinstance(out.get('rows'), list):
                raise ValueError('بنية جدول غير مكتملة')
            note_text_model_success(key, models, 'register', model)
            return {'headers': out['headers'], 'rows': out['rows'], 'model': model}
        except urllib.error.HTTPError as exc:
            if exc.code not in {*_TEXT_TRANSIENT_STATUS, 404, 429}:
                raise
            note_text_model_failure(key, model, exc.code, operation='register')
            error = f'HTTP {exc.code} ({model})'
        except OSError as exc:
            error = type(exc).__name__
        except (KeyError, IndexError, ValueError):
            error = 'رد غير مكتمل من نموذج استخراج السجل.'
        if progress:
            progress('تعذّر الرد من النموذج الحالي…')
    raise RuntimeError('تعذّر استخراج سجل الصادر: ' + error)


TEXT_IMAGE_REQUEST_TIMEOUT = 12
TEXT_IMAGE_RETRY_BUDGET = 30
TEXT_ONE_PAGE_PDF_REQUEST_TIMEOUT = 16
TEXT_ONE_PAGE_PDF_RETRY_BUDGET = 40
TEXT_PDF_REQUEST_TIMEOUT = 110
TEXT_PDF_RETRY_BUDGET = 200
_TEXT_TRANSIENT_STATUS = {408, 500, 502, 503, 504}


_OCR_PAGE_MARKER = re.compile(r'(?m)^\s*[—–-]{2,}\s*الصفحة\s+(\d+)\s*[—–-]{2,}\s*$')


def _pdf_page_count(data):
    import pymupdf

    try:
        with pymupdf.open(stream=data, filetype='pdf') as document:
            return document.page_count
    except (RuntimeError, ValueError):
        return None


def validate_ocr_text(text, page_count):
    if not isinstance(text, str) or not text.strip():
        raise ValueError('رجع النموذج بنص فارغ.')
    text = text.strip()
    if not page_count or page_count == 1:
        return text
    sections = _OCR_PAGE_MARKER.split(text)
    starting_at_one = not sections[0].strip()
    expected = list(range(1 if starting_at_one else 2, page_count + 1))
    if [int(number) for number in sections[1::2]] != expected or any(
        not section.strip() for section in sections[2 if starting_at_one else 0::2]
    ):
        raise ValueError(f'وصل نص غير مكتمل لملف PDF من {page_count} صفحات.')
    if starting_at_one:
        text = text[_OCR_PAGE_MARKER.match(text).end():].lstrip()
    return text


def extract_text_image(key, img_path, models, progress=None):
    """ينسخ النص من صورة أو PDF، ويجرّب الاحتياطي فور تعثّر النموذج."""
    data, data_mime = prepare_file_bytes(img_path)
    request_timeout = TEXT_IMAGE_REQUEST_TIMEOUT
    retry_budget = TEXT_IMAGE_RETRY_BUDGET
    page_count = None
    prompt = TEXT_PROMPT
    if data_mime == 'application/pdf':
        request_timeout = TEXT_PDF_REQUEST_TIMEOUT
        retry_budget = TEXT_PDF_RETRY_BUDGET
        page_count = _pdf_page_count(data)
        if page_count == 1:
            request_timeout = TEXT_ONE_PAGE_PDF_REQUEST_TIMEOUT
            retry_budget = TEXT_ONE_PAGE_PDF_RETRY_BUDGET
        prompt += ('\nإذا تعددت صفحات الملف، ضع سطرًا مستقلًا بين كل صفحتين '
                   'بصيغة «——— الصفحة 2 ———»، مع رقم الصفحة التالية. '
                   'انقل ترتيب الصفحات كما هو. اكتب [صفحة فارغة] للصفحة الخالية تمامًا.')

    operation = 'pdf' if data_mime == 'application/pdf' else 'image'
    queue = list(text_model_order(key, models, operation))
    if not queue:
        raise RuntimeError('حدّد نموذج الاستخراج من إعدادات البرنامج.')
    deadline = time.monotonic() + retry_budget
    retry_model = None
    retry_used = False
    last_err = None
    while queue:
        model = queue.pop(0)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            txt = _call(key, model, data, timeout=min(request_timeout, remaining),
                        prompt=prompt, mime=None, thinking=0, data_mime=data_mime)
            txt = validate_ocr_text(txt, page_count)
            note_text_model_success(key, models, operation, model)
            return {'text': txt, 'model': model}
        except urllib.error.HTTPError as exc:
            last_err = f'HTTP {exc.code} ({model})'
            if exc.code in _cooldown_seconds:
                note_text_model_failure(key, model, exc.code, operation=operation)
            elif exc.code in _TEXT_TRANSIENT_STATUS:
                retry_model = retry_model or model
            else:
                raise
        except OSError as exc:
            last_err = f'{type(exc).__name__}: {exc}'
            retry_model = retry_model or model
        except (IndexError, KeyError, ValueError) as exc:
            last_err = f'استجابة غير مكتملة ({model}): {exc}'

        if queue:
            if progress:
                progress('جارٍ تجربة نموذج الاستخراج الاحتياطي…')
        elif retry_model and not retry_used and deadline - time.monotonic() > 0.75:
            queue.append(retry_model)
            retry_used = True
            if progress:
                progress('جارٍ إعادة المحاولة بعد تعثّر الاتصال…')
            time.sleep(0.5)

    raise RuntimeError('تعذّر استخراج النص: ' + str(last_err))


def cell_value(cell):
    """يستخرج القيمة من خلية {v,c} أو قيمة مباشرة."""
    if isinstance(cell, dict):
        return str(cell.get('v', '') or '')
    return str(cell or '')


def cell_conf(cell):
    if isinstance(cell, dict):
        return (cell.get('c', 'high') or 'high').lower()
    return 'high'
