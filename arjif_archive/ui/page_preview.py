"""Display the source words for the selected archive entry."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pymupdf
from PIL import Image
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy

from ..core.pipeline import SUPPORTED_IMAGES


def _pixel_region(box, width: int, height: int) -> QRect:
    if isinstance(box, str):
        try:
            box = json.loads(box)
        except ValueError:
            return QRect()
    if not isinstance(box, (tuple, list)) or len(box) != 4:
        return QRect()
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in box):
        return QRect()
    top, left, bottom, right = box
    if not (0 <= top < bottom <= 1000 and 0 <= left < right <= 1000):
        return QRect()
    # Keep surrounding letters and a little context when the reported box is tight.
    x = max(0, int((left - 8) * width / 1000))
    y = max(0, int((top - 4) * height / 1000))
    end_x = min(width, math.ceil((right + 8) * width / 1000))
    end_y = min(height, math.ceil((bottom + 4) * height / 1000))
    return QRect(x, y, end_x - x, end_y - y)


def _read_page(path: Path, page: int) -> QImage:
    if path.suffix.lower() == '.pdf':
        with pymupdf.open(path) as document:
            source = document[page - 1]
            scale = min(3, 2300 / max(source.rect.width, source.rect.height))
            raster = source.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
            return QImage(raster.samples, raster.width, raster.height, raster.stride,
                          QImage.Format.Format_RGB888).copy()
    with Image.open(path) as source:
        source.thumbnail((2600, 2600))
        raster = source.convert('RGB')
        return QImage(raster.tobytes(), raster.width, raster.height,
                      raster.width * 3, QImage.Format.Format_RGB888).copy()


class EvidencePreview(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(90)
        self._cache_key = None
        self._page_image = QImage()
        self._selection = QImage()
        self.hide()

    def show_region(self, image_path, bbox, *, page=1):
        self._selection = QImage()
        self.clear()
        self.hide()
        if not image_path or _pixel_region(bbox, 1000, 1000).isEmpty():
            return
        try:
            path = Path(image_path)
            if path.is_dir():
                images = sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGES)
                if not 1 <= page <= len(images):
                    return
                path = images[page - 1]
            key = (path, page, path.stat().st_mtime_ns)
            if key != self._cache_key:
                self._page_image = _read_page(path, page)
                self._cache_key = key
            region = _pixel_region(bbox, self._page_image.width(), self._page_image.height())
            self._selection = self._page_image.copy(region)
        except (ValueError, OSError, IndexError, RuntimeError, Image.DecompressionBombError):
            return
        if not self._selection.isNull():
            self.setToolTip('الموضع الذي حدّدته القراءة في صورة الصفحة')
            self.show()
            self._scale_selection()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._selection.isNull():
            self._scale_selection()

    def _scale_selection(self):
        self.setPixmap(QPixmap.fromImage(self._selection).scaled(
            self.contentsRect().size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
