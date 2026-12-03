# -*- coding: utf-8 -*-
"""خيط المسح الضوئي — المسح يأخذ ثوانٍ فلا نجمّد الواجهة."""
import sys

from PySide6.QtCore import QThread, Signal
from core import scanner


class ScanWorker(QThread):
    progressed = Signal(str)
    scanned = Signal(str)      # مسار الصورة الممسوحة
    failed = Signal(str)       # رسالة عربية

    def run(self):
        com = None
        try:
            if sys.platform == 'win32':
                import pythoncom
                pythoncom.CoInitialize()
                com = pythoncom
            path = scanner.scan_to_file(progress=self.progressed.emit)
            self.scanned.emit(path)
        except scanner.ScannerError as e:
            self.failed.emit(str(e))
        except Exception:
            self.failed.emit('حدث خطأ غير متوقع أثناء المسح — أعد المحاولة.')
        finally:
            if com is not None:
                com.CoUninitialize()
