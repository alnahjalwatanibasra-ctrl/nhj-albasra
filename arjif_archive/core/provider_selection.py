"""Choose one extraction service once per run from the existing key file."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .alternate_providers import ALTERNATE_MODELS
from .config import MODEL


PROVIDER_NAMES = {
    "google": "Google Gemini", "openai": "OpenAI", "anthropic": "Claude", "deepseek": "DeepSeek",
}


@dataclass
class ExtractionConnection:
    provider: str
    model: str
    key: str = field(repr=False)
    fallback_models: tuple[str, ...] = field(default=(), repr=False)

    @property
    def label(self) -> str:
        return PROVIDER_NAMES[self.provider]

    def advance_model(self) -> bool:
        if not self.fallback_models:
            return False
        self.model = self.fallback_models[0]
        self.fallback_models = self.fallback_models[1:]
        return True


def read_connection(key_file: str, google_model: str = MODEL, *,
                    google_models=()) -> ExtractionConnection:
    path = Path(key_file)
    try:
        with path.open(encoding="utf-8-sig") as file:
            contents = file.read(1025)
    except (OSError, ValueError):
        raise ValueError("تعذّرت قراءة ملف مفتاح API.") from None
    key = contents.strip()
    google_auth=bool(re.fullmatch(r"AQ\.[A-Za-z0-9_-]{40,100}", key))
    if len(contents) > 1024 or not (google_auth or re.fullmatch(r"[A-Za-z0-9_-]{16,512}", key)):
        raise ValueError("ضع مفتاح API واحدًا فقط في ملف المفتاح.")

    if google_auth or re.fullmatch(r"AIza[A-Za-z0-9_-]{35}", key):
        provider = "google"
    elif key.startswith("sk-ant-api03-"):
        provider = "anthropic"
    elif key.startswith(("sk-proj-", "sk-svcacct-")):
        provider = "openai"
    elif path.name.casefold() == "deepseek.txt" and re.fullmatch(r"sk-[A-Za-z0-9]{16,128}", key):
        provider = "deepseek"
    elif key.startswith("sk-"):
        raise ValueError("تعذّر تحديد مزوّد هذا المفتاح. إذا كان من DeepSeek فسمِّ الملف deepseek.txt واختره من الإعدادات.")
    else:
        raise ValueError("تعذّر تحديد مزوّد هذا المفتاح. استخدم مفتاح API لمزوّد مدعوم.")

    if provider != "google":
        return ExtractionConnection(provider, ALTERNATE_MODELS[provider], key)

    configured = google_models if isinstance(google_models, (list, tuple)) else ()
    models = _google_model_names(configured) or _google_model_names((google_model,)) or (MODEL,)
    return ExtractionConnection(provider, models[0], key, models[1:])


def _google_model_names(values) -> tuple[str, ...]:
    models = {}
    for value in values:
        if isinstance(value, str):
            name = value.strip().removeprefix("models/")
            if re.fullmatch(r"gemini-[A-Za-z0-9.-]+", name):
                models[name] = None
    return tuple(models)
