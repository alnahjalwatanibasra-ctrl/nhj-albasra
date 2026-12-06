"""Use the same extraction prompt and response schema with alternate cloud providers."""
from __future__ import annotations

import json

from .provider_http import ProviderResponseError, post_json


ALTERNATE_MODELS = {
    "openai": "gpt-5.4-mini",
    "anthropic": "claude-haiku-5-5",
    "deepseek": "deepseek-flash",
}
MAX_OUTPUT_TOKENS = 16_384


def _standard_schema(schema: dict) -> dict:
    """Convert Gemini's type names to JSON Schema without changing shared rules."""
    result = dict(schema)
    if "type" in result:
        result["type"] = result["type"].lower()
    if "properties" in result:
        result["properties"] = {
            field: _standard_schema(child) for field, child in result["properties"].items()
        }
    if "items" in result:
        result["items"] = _standard_schema(result["items"])
    return result


def _strict_schema(schema: dict) -> dict:
    """Structured outputs require all declared object fields and reject extra keys."""
    result = dict(schema)
    if result.get("type") == "object":
        fields = result["properties"]
        result["properties"] = {name: _strict_schema(child) for name, child in fields.items()}
        result["required"] = list(fields)
        result["additionalProperties"] = False
    elif "items" in result:
        result["items"] = _strict_schema(result["items"])
    return result


def _data_url(part: dict) -> str:
    image = part["inline_data"]
    return f'data:{image["mime_type"]};base64,{image["data"]}'


def _parse_result(text: str | None, provider: str) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise ProviderResponseError(f"لم يُرجع {provider} نتيجة استخراج.")
    try:
        result = json.loads(text)
    except ValueError:
        raise ProviderResponseError(f"أعاد {provider} نتيجة استخراج غير صالحة بصيغة JSON.") from None
    if not isinstance(result, dict):
        raise ProviderResponseError(f"صيغة نتيجة الاستخراج من {provider} غير صالحة.")
    return result


def _response_blocks(blocks, provider: str) -> list[dict]:
    if not isinstance(blocks, list) or any(not isinstance(block, dict) for block in blocks):
        raise ProviderResponseError(f"تعذرت قراءة محتوى رد {provider}.")
    return blocks


def _text_from_blocks(blocks: list[dict], text_type: str, provider: str) -> str:
    if any(block.get("type") == "refusal" for block in blocks):
        raise RuntimeError(f"لم تسمح خدمة {provider} بمعالجة هذه الصفحات.")
    texts = [block.get("text") for block in blocks if block.get("type") == text_type]
    if any(not isinstance(text, str) for text in texts):
        raise ProviderResponseError(f"تعذرت قراءة نص رد {provider}.")
    return "".join(texts)


def _read_openai(key: str, parts: list[dict], schema: dict, system_instruction: str = "") -> dict:
    content = [
        {"type": "input_text", "text": part["text"]}
        if "text" in part else
        {"type": "input_image", "image_url": _data_url(part), "detail": "high"}
        for part in parts
    ]
    payload = {
        "model": ALTERNATE_MODELS["openai"],
        "input": [{"role": "user", "content": content}],
        "text": {"format": {
            "type": "json_schema", "name": "archive_extraction",
            "strict": True, "schema": _strict_schema(schema),
        }},
        "store": False,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
    }
    if system_instruction:
        payload["instructions"] = system_instruction
    result = post_json(
        "https://api.openai.com/v1/responses", payload,
        {"Authorization": f"Bearer {key}"}, "OpenAI",
    )
    if result.get("error"):
        raise RuntimeError("أبلغت خدمة OpenAI عن تعذّر معالجة الصفحات.")
    status = result.get("status")
    if status == "incomplete":
        details = result.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        if reason in (None, "", "max_output_tokens"):
            raise ProviderResponseError("توقف رد OpenAI قبل اكتمال استخراج الصفحات.")
    if not isinstance(status, str) or not status:
        raise ProviderResponseError("تعذّر تحديد حالة رد OpenAI.")
    if status != "completed":
        raise RuntimeError("لم يكتمل رد OpenAI على صفحات المستند.")
    blocks = [
        block for item in _response_blocks(result.get("output"), "OpenAI") if item.get("type") == "message"
        for block in _response_blocks(item.get("content"), "OpenAI")
    ]
    response_text = _text_from_blocks(blocks, "output_text", "OpenAI")
    return _parse_result(response_text, "OpenAI")


def _read_claude(key: str, parts: list[dict], schema: dict, system_instruction: str = "") -> dict:
    content = []
    for part in parts:
        if "text" in part:
            content.append({"type": "text", "text": part["text"]})
        else:
            image = part["inline_data"]
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": image["mime_type"], "data": image["data"],
            }})
    payload = {
        "model": ALTERNATE_MODELS["anthropic"],
        "messages": [{"role": "user", "content": content}],
        "output_config": {"format": {"type": "json_schema", "schema": _strict_schema(schema)}},
        "max_tokens": MAX_OUTPUT_TOKENS,
    }
    if system_instruction:
        payload["system"] = system_instruction
    result = post_json(
        "https://api.anthropic.com/v1/messages", payload,
        {"x-api-key": key, "anthropic-version": "2023-06-01"}, "Claude",
    )
    if result.get("type") == "error" or result.get("error"):
        raise RuntimeError("أبلغت خدمة Claude عن تعذّر معالجة الصفحات.")
    reason = result.get("stop_reason")
    if reason in ("max_tokens", "model_context_window_exceeded") or not isinstance(reason, str) or not reason:
        raise ProviderResponseError("لم يصل رد Claude كاملاً.")
    if reason != "end_turn":
        raise RuntimeError("لم يكتمل رد Claude على صفحات المستند.")
    response_text = _text_from_blocks(_response_blocks(result.get("content"), "Claude"), "text", "Claude")
    return _parse_result(response_text, "Claude")


def _read_deepseek(key: str, parts: list[dict], schema: dict, system_instruction: str = "") -> dict:
    content = [
        {"type": "text", "text": part["text"]}
        if "text" in part else
        {"type": "image_url", "image_url": {"url": _data_url(part), "detail": "high"}}
        for part in parts
    ]
    example = {"pages": [{
        "page_number": 1, "applicants": [],
        "document": {"document_kind": "other", "target_presence": "unclear"},
    }]}
    instruction = (
        "أعد كائن JSON مطابقاً لهذا المخطط. المثال يوضّح شكل الرد فقط. "
        "استخرج بيانات الصور الفعلية وأدرج جميع الصفحات وصفوفها.\n"
        f"مخطط JSON: {json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}\n"
        f"مثال JSON: {json.dumps(example, ensure_ascii=False)}"
    )
    if system_instruction:
        instruction = (
            system_instruction + "\nأعد كائن JSON مطابقاً لهذا المخطط.\n"
            + json.dumps(schema, ensure_ascii=False, separators=(',', ':'))
        )
    payload = {
        "model": ALTERNATE_MODELS["deepseek"],
        "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": content}],
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
        "max_tokens": MAX_OUTPUT_TOKENS,
    }
    result = post_json(
        "https://api.deepseek.com/chat/completions", payload,
        {"Authorization": f"Bearer {key}"}, "DeepSeek",
    )
    if result.get("error"):
        raise RuntimeError("أبلغت خدمة DeepSeek عن تعذّر معالجة الصفحات.")
    choices = _response_blocks(result.get("choices"), "DeepSeek")
    if not choices:
        raise ProviderResponseError("لم يتضمّن رد DeepSeek نتيجة قابلة للقراءة.")
    reason = choices[0].get("finish_reason")
    if reason == "length" or not isinstance(reason, str) or not reason:
        raise ProviderResponseError("لم يصل رد DeepSeek كاملاً.")
    if reason != "stop":
        raise RuntimeError("لم يكتمل رد DeepSeek على صفحات المستند.")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ProviderResponseError("تعذرت قراءة محتوى رد DeepSeek.")
    if message.get("refusal"):
        raise RuntimeError("لم تسمح خدمة DeepSeek بمعالجة هذه الصفحات.")
    return _parse_result(message.get("content"), "DeepSeek")


def _write_openai(key: str, text: str, instructions: str) -> str:
    payload = {
        "model": ALTERNATE_MODELS["openai"],
        "input": [{"role": "user", "content": [{"type": "input_text", "text": text}]}],
        "instructions": instructions,
        "store": False,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
    }
    result = post_json(
        "https://api.openai.com/v1/responses", payload,
        {"Authorization": f"Bearer {key}"}, "OpenAI",
    )
    if result.get("error"):
        raise RuntimeError("أبلغت خدمة OpenAI عن تعذّر إعادة الصياغة.")
    status = result.get("status")
    if status == "incomplete":
        raise ProviderResponseError("لم يصل رد OpenAI كاملاً.")
    if not isinstance(status, str) or not status:
        raise ProviderResponseError("تعذّر تحديد حالة رد OpenAI.")
    if status != "completed":
        raise RuntimeError("لم يكتمل رد OpenAI على النص.")
    blocks = [
        block for item in _response_blocks(result.get("output"), "OpenAI") if item.get("type") == "message"
        for block in _response_blocks(item.get("content"), "OpenAI")
    ]
    return _text_from_blocks(blocks, "output_text", "OpenAI")


def _write_claude(key: str, text: str, instructions: str) -> str:
    payload = {
        "model": ALTERNATE_MODELS["anthropic"],
        "messages": [{"role": "user", "content": text}],
        "system": instructions,
        "max_tokens": MAX_OUTPUT_TOKENS,
    }
    result = post_json(
        "https://api.anthropic.com/v1/messages", payload,
        {"x-api-key": key, "anthropic-version": "2023-06-01"}, "Claude",
    )
    if result.get("type") == "error" or result.get("error"):
        raise RuntimeError("أبلغت خدمة Claude عن تعذّر إعادة الصياغة.")
    reason = result.get("stop_reason")
    if reason in ("max_tokens", "model_context_window_exceeded") or not isinstance(reason, str) or not reason:
        raise ProviderResponseError("لم يصل رد Claude كاملاً.")
    if reason != "end_turn":
        raise RuntimeError("لم يكتمل رد Claude على النص.")
    return _text_from_blocks(_response_blocks(result.get("content"), "Claude"), "text", "Claude")


def _write_deepseek(key: str, text: str, instructions: str) -> str:
    payload = {
        "model": ALTERNATE_MODELS["deepseek"],
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": text},
        ],
        "max_tokens": MAX_OUTPUT_TOKENS,
    }
    result = post_json(
        "https://api.deepseek.com/chat/completions", payload,
        {"Authorization": f"Bearer {key}"}, "DeepSeek",
    )
    if result.get("error"):
        raise RuntimeError("أبلغت خدمة DeepSeek عن تعذّر إعادة الصياغة.")
    choices = _response_blocks(result.get("choices"), "DeepSeek")
    if not choices:
        raise ProviderResponseError("لم يتضمّن رد DeepSeek نصًا.")
    reason = choices[0].get("finish_reason")
    if reason == "length" or not isinstance(reason, str) or not reason:
        raise ProviderResponseError("لم يصل رد DeepSeek كاملاً.")
    if reason != "stop":
        raise RuntimeError("لم يكتمل رد DeepSeek على النص.")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ProviderResponseError("تعذّرت قراءة رد DeepSeek.")
    if message.get("refusal"):
        raise RuntimeError("لم تسمح خدمة DeepSeek بإعادة صياغة النص.")
    answer = message.get("content")
    if not isinstance(answer, str) or not answer.strip():
        raise ProviderResponseError("لم يُرجع DeepSeek نصًا.")
    return answer


def read_pages(provider: str, key: str, parts: list[dict], schema: dict, *, system_instruction: str = "") -> dict:
    """Translate the shared extraction request to the selected provider's API."""
    reader = {
        "openai": _read_openai,
        "anthropic": _read_claude,
        "claude": _read_claude,
        "deepseek": _read_deepseek,
    }.get(provider)
    if reader is None:
        raise ValueError("مزوّد الاستخراج غير مدعوم.")
    return reader(key, parts, _standard_schema(schema), system_instruction)


def write_text(provider: str, key: str, text: str, instructions: str) -> str:
    """Send only the user's text and instruction file, returning plain model text."""
    writer = {
        "openai": _write_openai,
        "anthropic": _write_claude,
        "claude": _write_claude,
        "deepseek": _write_deepseek,
    }.get(provider)
    if writer is None:
        raise ValueError("مزوّد إعادة الصياغة غير مدعوم.")
    return writer(key, text, instructions)
