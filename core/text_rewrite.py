"""إعادة صياغة النص بتعليمات ملف المستخدم فقط."""
import urllib.error
from pathlib import Path
from time import monotonic, sleep

from arjif_archive.core.provider_http import retry_delay

from . import config, document_provider, gemini_ocr


GUIDE_PATH = Path(__file__).resolve().parents[1] / 'assets' / 'text_rewrite.md'
_TRANSIENT_HTTP = {408, 500, 502, 503, 504}
_RETRY_BUDGET = 50
_MAX_RETRY_WAIT = 10


class RewriteError(RuntimeError):
    """تعذّرت إعادة الصياغة."""


def _read_guide():
    try:
        with GUIDE_PATH.open('r', encoding='utf-8-sig', newline='') as source:
            guide = source.read()
    except (OSError, UnicodeError):
        raise RewriteError('تعذّر تحميل ملف تعليمات إعادة الصياغة.') from None
    if not guide.strip():
        raise RewriteError('تعذّر تحميل ملف تعليمات إعادة الصياغة.')
    return guide


def rewrite_text(text, *, progress=None):
    """Send the source and the complete instruction file; return the model response unchanged."""
    if not isinstance(text, str) or not text.strip():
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
            draft = document_provider.complete_text(connection, text, guide)
        except (OSError, RuntimeError, ValueError) as exc:
            raise RewriteError(f'تعذّرت إعادة الصياغة باستخدام {connection.label}: {exc}') from None
        if not isinstance(draft, str) or not draft.strip():
            raise RewriteError('لم يُرجع النموذج نصًا لإعادة الصياغة.')
        return draft

    models = config.raw_ocr_models(settings)
    try:
        queue = gemini_ocr.text_model_order(connection.key, models, 'rewrite')
    except gemini_ocr.ModelsCoolingDown as exc:
        raise RewriteError(str(exc)) from None
    return _rewrite_with_gemini(connection.key, models, queue, text, guide, progress)


def _rewrite_with_gemini(key, models, queue, text, guide, progress):
    last_error = 'حدّد نموذج الاستخراج من إعدادات البرنامج.'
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
            draft = gemini_ocr.generate_text(
                key, model, text, guide, timeout=min(20, remaining),
                temperature=0.1,
            )
        except urllib.error.HTTPError as exc:
            status = exc.code
            headers = exc.headers
            exc.close()
            if status in (401, 403):
                raise RewriteError(
                    f'تعذّر استخدام مفتاح الاستخراج (HTTP {status}). راجع الإعدادات.'
                ) from None
            if status in _TRANSIENT_HTTP:
                delay, requested_wait = retry_delay(headers, attempt=0)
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
            if isinstance(draft, str) and draft.strip():
                gemini_ocr.note_text_model_success(key, models, 'rewrite', model)
                return draft
            last_error = 'لم يُرجع النموذج نصًا لإعادة الصياغة.'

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

    raise RewriteError(outage_error or last_error)
