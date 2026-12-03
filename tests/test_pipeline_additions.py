# -*- coding: utf-8 -*-
import threading, pytest
from core import pipeline


def test_cancelled_error_exists():
    assert issubclass(pipeline.CancelledError, Exception)


def test_extract_honors_cancel_event(monkeypatch):
    calls = []
    monkeypatch.setattr(pipeline.gemini_ocr, 'extract_image',
        lambda k, img, m, vocab=None, progress=None: calls.append(img) or {'headers': [], 'rows': []})
    ev = threading.Event(); ev.set()
    with pytest.raises(pipeline.CancelledError):
        pipeline._extract(['a.jpg', 'b.jpg'], 'k', ['m'], None, None, cancel=ev)
    assert calls == []          # أُلغي قبل أول صورة


def test_rows_carry_page_index(monkeypatch):
    pages = {'p1.jpg': {'headers': ['اسم صاحب الكتاب'],
                        'rows': [{'cells': {'اسم صاحب الكتاب': {'v': 'x', 'c': 'high'}}}] * 2},
             'p2.jpg': {'headers': ['اسم صاحب الكتاب'],
                        'rows': [{'cells': {'اسم صاحب الكتاب': {'v': 'y', 'c': 'high'}}}]}}
    monkeypatch.setattr(pipeline.gemini_ocr, 'extract_image',
                        lambda k, img, m, vocab=None, progress=None: pages[img])
    rows = pipeline._extract(['p1.jpg', 'p2.jpg'], 'k', ['m'], None, None)
    assert [r['_page'] for r in rows] == [0, 0, 1]


def test_register_resume_reuses_successful_pages(monkeypatch):
    from urllib.error import HTTPError

    calls = []
    attempts = {}

    def read(key, path, models, **kwargs):
        calls.append(path)
        attempts[path] = attempts.get(path, 0) + 1
        if path == 'failed' and attempts[path] == 1:
            raise HTTPError('https://example.invalid', 503, 'Unavailable', {}, None)
        return {'headers': ['اسم'], 'rows': [{'cells': {'اسم': {'v': path}}}], 'model': 'm'}

    monkeypatch.setattr(pipeline.gemini_ocr, 'extract_image', read)
    pages = {}
    with pytest.raises(HTTPError):
        pipeline._extract(['first', 'failed', 'third'], 'k', ['m'], None, None, page_results=pages)
    assert set(pages) == {0, 2}
    calls.clear()
    rows = pipeline._extract(['first', 'failed', 'third'], 'k', ['m'], None, None, page_results=pages)
    assert calls == ['failed']
    assert [row['name'][0] for row in rows] == ['first', 'failed', 'third']
