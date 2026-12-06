"""One key-file selection for the registry, OCR, rewriting, and archive."""
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory

from arjif_archive.core.alternate_providers import read_pages, write_text
from arjif_archive.core.provider_selection import ExtractionConnection, read_connection

from . import config, gemini_ocr


_OCR_SCHEMA = {
    'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text'],
}
_REGISTER_SCHEMA = {
    'type': 'object',
    'properties': {
        'headers': {'type': 'array', 'items': {'type': 'string'}},
        'rows': {
            'type': 'array', 'items': {
                'type': 'object', 'properties': {'values': {'type': 'array', 'items': {'type': 'string'}}},
                'required': ['values'],
            },
        },
    },
    'required': ['headers', 'rows'],
}


def resolve(settings):
    path = config.get_key_file(settings)
    if not path:
        key = config.get_key(settings)
        if key:  # Non-GUI callers may supply a configured Google client.
            return ExtractionConnection('google', '', key)
        raise config.KeyFileError('اختر ملف مفتاح API من إعدادات البرنامج.')
    try:
        return read_connection(path)
    except ValueError as exc:
        raise config.KeyFileError(str(exc)) from None


def complete(connection, text, instructions, schema, *, image=None):
    parts = [{'text': text}]
    if image is not None:
        data, mime = image
        parts.append({'inline_data': {'mime_type': mime, 'data': b64encode(data).decode('ascii')}})
    return read_pages(connection.provider, connection.key, parts, schema, system_instruction=instructions)


def complete_text(connection, text, instructions):
    return write_text(connection.provider, connection.key, text, instructions)


def _alternate_ocr(connection, path):
    data = complete(connection, 'انسخ كل سطر كما يظهر في الصورة.', gemini_ocr.TEXT_PROMPT,
                    _OCR_SCHEMA, image=gemini_ocr.prepare_file_bytes(path))
    return gemini_ocr.validate_ocr_text(data.get('text'), None)


def extract_text(connection, path, models, progress):
    if connection.provider == 'google':
        return gemini_ocr.extract_text_image(connection.key, path, models, progress=progress)
    if gemini_ocr.is_pdf(path):
        from arjif_archive.core.pipeline import render_pages

        parts = []
        with TemporaryDirectory(prefix='nhj-ocr-pages-') as folder:
            for number, page in render_pages(str(path), Path(folder)):
                if progress:
                    progress(f'جارٍ استخراج الصفحة {number}…')
                if number > 1:
                    parts.append(f'——— الصفحة {number} ———')
                parts.append(_alternate_ocr(connection, page))
        text = gemini_ocr.validate_ocr_text('\n'.join(parts), None)
    else:
        text = _alternate_ocr(connection, path)
    return {'text': text, 'model': connection.model}


def extract_register(connection, path, models, vocab, progress):
    if connection.provider == 'google':
        return gemini_ocr.extract_image(connection.key, path, models, vocab=vocab, progress=progress)
    instructions = (
        'اقرأ جدول سجل الصادر بدقة. أعد headers كما تظهر في الصورة بترتيب الأعمدة. '
        'أعد عنصرًا في rows لكل سطر وفيه values بالترتيب نفسه، واستعمل نصًا فارغًا للخانة الخالية. '
        'اترك العلامات الدالة على التكرار كما هي، وانسخ الاسم والرقم والموضوع حرفيًا دون تخمين.'
    )
    if vocab:
        instructions += '\nاستعمل المفردات التالية لتفسير الخط عند وضوح الدليل في الصورة: ' + str(vocab)
    data = complete(connection, 'استخرج الجدول من الصورة.', instructions, _REGISTER_SCHEMA,
                    image=gemini_ocr.prepare_file_bytes(path))
    headers, raw_rows = data.get('headers'), data.get('rows')
    if not isinstance(headers, list) or not headers or not all(isinstance(value, str) and value.strip() for value in headers):
        raise ValueError('تعذّر قراءة عناوين جدول سجل الصادر.')
    if len(set(headers)) != len(headers) or not isinstance(raw_rows, list):
        raise ValueError('تعذّر التحقق من أعمدة جدول سجل الصادر.')
    rows = []
    for row in raw_rows:
        values = row.get('values') if isinstance(row, dict) else None
        if not isinstance(values, list) or len(values) != len(headers) or not all(isinstance(value, str) for value in values):
            raise ValueError('لم تُقرأ كل خانات أحد صفوف سجل الصادر.')
        rows.append({'cells': {header: {'v': value, 'c': 'low'} for header, value in zip(headers, values)}})
    return {'headers': headers, 'rows': rows, 'model': connection.model}
