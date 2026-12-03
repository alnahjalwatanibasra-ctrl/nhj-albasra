"""Transport for the Gemini API."""
from __future__ import annotations

import json

from .provider_http import ProviderResponseError, post_json


_FAST_MODEL = "gemini-3.5-flash-lite"
_READ_TIMEOUT = 150
_DEFAULT_OUTPUT_LIMIT = 16384
_FAST_OUTPUT_LIMIT = 8192


def read_pages(model: str, key: str, parts: list[dict], schema: dict) -> dict:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    single_page = sum("inline_data" in part for part in parts) == 1
    generation = {"responseMimeType": "application/json", "responseSchema": schema,
                  "maxOutputTokens": _DEFAULT_OUTPUT_LIMIT}
    if model == _FAST_MODEL:
        generation.update(thinkingConfig={"thinkingLevel": "LOW"}, maxOutputTokens=_FAST_OUTPUT_LIMIT)
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": generation,
    }
    def send():
        return post_json(url, payload, {"x-goog-api-key": key}, "Google Gemini",
                         timeout=_READ_TIMEOUT, split_on_overload=not single_page)
    result = send()
    if model == _FAST_MODEL and single_page and _incomplete_output(result):
        generation["maxOutputTokens"] = _DEFAULT_OUTPUT_LIMIT
        result = send()
    return _parse_result(result)


def _incomplete_output(result):
    candidates = result.get("candidates")
    return (isinstance(candidates, list) and candidates and isinstance(candidates[0], dict)
            and candidates[0].get("finishReason") == "MAX_TOKENS")


def _parse_result(result):
    if result.get("error"):
        raise RuntimeError("أبلغت خدمة Google Gemini عن تعذّر معالجة الصفحات.")
    feedback = result.get("promptFeedback")
    if isinstance(feedback, dict) and feedback.get("blockReason") not in (None, "", "BLOCK_REASON_UNSPECIFIED"):
        raise RuntimeError("لم تسمح خدمة Google Gemini بمعالجة هذه الصفحات.")
    candidates = result.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        raise ProviderResponseError("لم يتضمّن رد Google Gemini نتيجة قابلة للقراءة.")
    candidate = candidates[0]
    reason = candidate.get("finishReason", "STOP")
    if reason == "MAX_TOKENS":
        raise ProviderResponseError("توقف رد Google Gemini قبل اكتمال استخراج الصفحات.")
    if not isinstance(reason, str) or not reason:
        raise ProviderResponseError("تعذّر تحديد حالة رد Google Gemini.")
    if reason != "STOP":
        raise RuntimeError("لم يكتمل رد Google Gemini على صفحات المستند.")
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list) or any(not isinstance(part, dict) for part in parts):
        raise ProviderResponseError("رد Google Gemini لا يحتوي على نص صالح للاستخراج.")
    texts = [part.get("text") for part in parts if not part.get("thought") and "text" in part]
    if not all(isinstance(text, str) for text in texts):
        raise ProviderResponseError("رد Google Gemini لا يحتوي على نص صالح للاستخراج.")
    text = "".join(texts)
    try:
        parsed = json.loads(text)
    except ValueError:
        raise ProviderResponseError("تعذرت قراءة نتائج Google Gemini.") from None
    if not isinstance(parsed, dict):
        raise ProviderResponseError("أرجع Google Gemini نتائج بصيغة غير صالحة.")
    return parsed
