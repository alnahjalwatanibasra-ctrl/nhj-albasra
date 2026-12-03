# -*- coding: utf-8 -*-
"""خيط ميزة «استخراج النصوص»: الصور بالتوازي ⟵ نص واحد بفواصل صفحات."""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from PySide6.QtCore import QThread, Signal
from core import config, document_provider, pipeline
from core.text_contacts import ContactStore
from core.text_rewrite import RewriteError, rewrite_text


def join_pages(texts):
    """يجمع نصوص الصفحات بفاصل واضح — صفحة واحدة تُعاد كما هي بلا فاصل."""
    if len(texts) == 1:
        return texts[0] or ''
    parts = []
    for i, t in enumerate(texts):
        if t is None:
            continue
        if i:
            parts.append(f'\n——— الصفحة {i + 1} ———\n')
        parts.append(t)
    return '\n'.join(parts).strip()


class TextWorker(QThread):
    progressed = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)
    contacts_saved = Signal(int, bool)
    results_ready = Signal(object)

    def __init__(self, images, contacts=None):
        super().__init__()
        self.images = list(images)
        self.contacts = contacts if contacts is not None else ContactStore()
        self.cancel = threading.Event()

    def stop(self):
        self.cancel.set()

    def run(self):
        texts = [None] * len(self.images)
        try:
            settings = config.load_settings()
            connection = document_provider.resolve(settings)
            models = config.raw_ocr_models(settings)
            if len(self.images) > 1:
                self.progressed.emit('استخراج %d صور بالتوازي...' % len(self.images))

            def work(i, img):
                if self.cancel.is_set():
                    raise pipeline.CancelledError()
                self.progressed.emit('استخراج الصورة %d/%d' % (i + 1, len(self.images)))
                return i, document_provider.extract_text(connection, img, models, self.progressed.emit)
            errors = []
            with ThreadPoolExecutor(max_workers=min(3, max(1, len(self.images)))) as ex:
                futures = [ex.submit(work, i, img) for i, img in enumerate(self.images)]
                for done, future in enumerate(as_completed(futures), start=1):
                    try:
                        i, result = future.result()
                        texts[i] = result['text']
                    except Exception as exc:
                        errors.append(exc)
                    if len(self.images) > 1:
                        self.progressed.emit('انتهت معالجة %d من %d صور' % (done, len(self.images)))
            self._capture_contacts(texts)
            self.results_ready.emit({
                path: text for path, text in zip(self.images, texts) if text is not None
            })
            if errors:
                raise errors[0]
            if self.cancel.is_set():
                self.failed.emit('CANCELLED'); return
            self.finished_ok.emit(join_pages(texts))
        except pipeline.CancelledError:
            self.failed.emit('CANCELLED')
        except config.KeyFileError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f'{type(exc).__name__}: {exc}')

    def _capture_contacts(self, texts):
        try:
            count = self.contacts.capture(
                (path, text) for path, text in zip(self.images, texts) if text
            )
        except (OSError, sqlite3.Error):
            self.contacts_saved.emit(0, False)
        else:
            self.contacts_saved.emit(count, True)


class RewriteWorker(QThread):
    progressed = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, text):
        super().__init__()
        self.text = text

    def run(self):
        try:
            draft = rewrite_text(self.text, progress=self.progressed.emit)
        except RewriteError as exc:
            self.failed.emit(str(exc))
        except Exception:
            self.failed.emit('تعذّرت إعادة الصياغة. حاول مجددًا.')
        else:
            self.finished_ok.emit(draft)
