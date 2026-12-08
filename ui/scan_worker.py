# -*- coding: utf-8 -*-
"""خيط المسح الضوئي — المسح يأخذ ثوانٍ فلا نجمّد الواجهة."""
import sys

from PySide6.QtCore import QThread, Signal
from core import scanner


class ScanWorker(QThread):
    progressed = Signal(str)
    scanned = Signal(str)      # مسار الصورة الممسوحة
    failed = Signal(str)       # رسالة عربية

    def __init__(self, device_id=None, parent=None):
        super().__init__(parent)
        self.device_id = device_id

    def run(self):
        com = None
        try:
            if sys.platform == 'win32':
                import pythoncom
                pythoncom.CoInitialize()
                com = pythoncom
            path = scanner.scan_to_file(device_id=self.device_id,
                                        progress=self.progressed.emit)
            self.scanned.emit(path)
        except scanner.ScannerError as e:
            self.failed.emit(str(e))
        except Exception as e:
            detail = ' '.join(str(e).split())[:220]
            self.failed.emit('حدث خطأ أثناء الاتصال بالماسح.'
                             + (f' التفاصيل: {detail}' if detail else ' أعد المحاولة.'))
        finally:
            if com is not None:
                com.CoUninitialize()
