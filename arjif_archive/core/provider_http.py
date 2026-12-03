"""HTTP transport for the fixed extraction API endpoints."""
from __future__ import annotations

import json
import math
import random
import re
import ssl
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_GEMINI_HOST = "generativelanguage.googleapis.com"
_HOSTS = frozenset({_GEMINI_HOST, "api.openai.com", "api.anthropic.com", "api.deepseek.com"})
_UNAVAILABLE = {408, 500, 502, 503, 504, 529}
_RETRYABLE = _UNAVAILABLE | {429}
_MAX_RETRY_WAIT = 30
_REQUEST_TIMEOUT = 40
MAX_REQUEST_BYTES = 14 * 1024 * 1024
_trace = ContextVar("provider_request_trace", default=None)


@contextmanager
def trace_requests(db_path, batch_id, pages):
    token = _trace.set((db_path, batch_id, json.dumps(list(pages))))
    try:
        yield
    finally:
        _trace.reset(token)


def _record_attempt(label, outcome, started, size):
    trace = _trace.get()
    if trace is None:
        return
    path, batch, pages = trace
    elapsed = round((time.monotonic() - started) * 1000)
    try:
        uri = Path(path).resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("""INSERT INTO provider_attempts
                        (batch_id,page_numbers,provider,outcome,elapsed_ms,payload_bytes)
                        VALUES (?,?,?,?,?,?)""", (batch, pages, label, outcome, elapsed, size))
            db.execute("DELETE FROM provider_attempts WHERE id <= (SELECT max(id)-5000 FROM provider_attempts)")
    except (OSError, sqlite3.Error):
        # Diagnostic writes must never discard a provider result.
        pass


def _send_request(opener, request, label, timeout):
    started = time.monotonic()
    outcome = "connection_error"
    try:
        with opener.open(request, timeout=timeout) as response:
            outcome = "HTTP " + str(response.getcode())
            return json.load(response)
    except HTTPError as error:
        outcome = f"HTTP {error.code}"
        raise
    finally:
        _record_attempt(label, outcome, started, len(request.data))


def _error_details(error):
    try:
        data = json.loads(error.read(16384))
        details = data["error"]["details"]
    except (KeyError, OSError, TypeError, ValueError, IncompleteRead, RecursionError):
        return []
    return [detail for detail in details if isinstance(detail, dict)] if isinstance(details, list) else []


def _gemini_quota(details):
    daily = False
    per_minute = False
    reported_delay = None
    limit_ids = []
    for detail in details:
        detail_type = detail.get("@type")
        if detail_type == "type.googleapis.com/google.rpc.QuotaFailure":
            violations = detail.get("violations")
            if isinstance(violations, list):
                for quota in violations:
                    if isinstance(quota, dict):
                        limit_ids.extend((quota.get("quotaId"), quota.get("quotaMetric")))
        elif detail_type == "type.googleapis.com/google.rpc.ErrorInfo":
            metadata = detail.get("metadata")
            if isinstance(metadata, dict) and detail.get("reason") in (
                "RATE_LIMIT_EXCEEDED", "QUOTA_EXCEEDED", "RESOURCE_EXHAUSTED",
            ):
                limit_ids.extend((metadata.get("quota_limit"), metadata.get("quota_metric"),
                                  metadata.get("quotaLimit"), metadata.get("quotaMetric")))
        elif detail_type == "type.googleapis.com/google.rpc.RetryInfo":
            duration = detail.get("retryDelay")
            if isinstance(duration, str) and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,9})?s", duration):
                seconds = math.ceil(float(duration[:-1]))
                reported_delay = max(reported_delay or 0, seconds)
    for identifier in limit_ids:
        if isinstance(identifier, str):
            normalized = re.sub(r"[^a-z0-9]", "", identifier.lower())
            daily |= "perday" in normalized or "daily" in normalized
            per_minute |= "perminute" in normalized
    return daily, per_minute, reported_delay


class ProviderRunError(RuntimeError):
    """Stop submitting new pages after a failure that affects the current run."""


class ProviderSetupError(ProviderRunError):
    """A key, model, or account problem that affects all pages."""


class ProviderModelUnavailableError(ProviderSetupError):
    """The configured model is unavailable, so another configured model may work."""


class ProviderQuotaError(ProviderRunError):
    """The Gemini project is out of capacity for the reported quota window."""

    def __init__(self, message: str, *, daily: bool, retry_after: int | None = None):
        super().__init__(message)
        self.daily = daily
        self.retry_after = retry_after


class ProviderUnavailableError(RuntimeError):
    """Request retries failed, but later or smaller page groups may work."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ProviderResponseError(RuntimeError):
    """A completed request returned unusable data. A page can be retried alone."""


class ProviderPayloadError(ProviderResponseError):
    """The service rejected the request size. Smaller groups can work."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _retry_delay(headers, attempt: int) -> tuple[float, int | None]:
    value = headers.get("Retry-After") if headers else None
    if value:
        try:
            try:
                seconds = float(int(value))
            except ValueError:
                when = parsedate_to_datetime(value)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                seconds = (when - datetime.now(timezone.utc)).total_seconds()
            seconds = max(0, math.ceil(seconds))
            return max(0.5, seconds), seconds
        except (ValueError, TypeError, OverflowError):
            pass
    return 4 * (2 ** attempt) + random.uniform(0, 1), None


def post_json(url: str, payload: dict, headers: dict, provider_label: str, *,
              timeout=_REQUEST_TIMEOUT, split_on_overload=False) -> dict:
    endpoint = urlsplit(url)
    if (endpoint.scheme != "https" or endpoint.netloc not in _HOSTS
            or endpoint.query or endpoint.fragment):
        raise ValueError("عنوان الاتصال بمزوّد الاستخراج غير مسموح.")
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_REQUEST_BYTES:
        raise ProviderPayloadError("تجاوز حجم الصور والتعليمات حد الطلب بعد الترميز.")
    request = Request(url, data=encoded,
                      headers={"Content-Type": "application/json", **headers}, method="POST")
    opener = build_opener(_NoRedirect)
    for attempt in range(3):
        try:
            result = _send_request(opener, request, provider_label, timeout)
        except HTTPError as error:
            status = error.code
            delay, requested_wait = _retry_delay(error.headers, attempt)
            gemini_quota = status == 429 and endpoint.netloc == _GEMINI_HOST
            try:
                details = _error_details(error) if status == 400 or gemini_quota else []
                if status == 400 and any(detail.get("reason") == "API_KEY_INVALID" for detail in details):
                    raise ProviderSetupError(f"{provider_label} (HTTP {status}). مفتاح API غير صالح.") from None
            finally:
                error.close()
            daily, per_minute, body_wait = _gemini_quota(details) if gemini_quota else (False, False, None)
            if body_wait is not None:
                requested_wait = max(requested_wait or 0, body_wait)
                delay = max(0.5, requested_wait)
            retries = 2 if status == 429 else 1
            if split_on_overload and status in _UNAVAILABLE:
                retries = 0
            if status in _RETRYABLE and not daily and attempt < retries and delay <= _MAX_RETRY_WAIT:
                time.sleep(delay)
                continue
            explanation = {
                400: "رفضت الخدمة صيغة الطلب أو حجم الصفحات.",
                401: "تحقق من صلاحية المفتاح.",
                402: "تحقق من رصيد حساب الخدمة.",
                403: "تحقق من صلاحيات المفتاح لاستخدام النموذج.",
                404: "النموذج غير متاح لهذا المفتاح.",
                413: "حجم الصفحات أكبر من حد الخدمة.",
                429: "بلغ طلب الاستخراج حد الاستخدام مؤقتًا.",
                503: "خدمة الاستخراج غير متاحة مؤقتًا.",
            }.get(status, "تعذّر تنفيذ طلب الاستخراج.")
            requires_pause = (status in _RETRYABLE and requested_wait is not None
                              and requested_wait > _MAX_RETRY_WAIT)
            if gemini_quota and daily:
                explanation = "بلغ مشروع Google حد الاستخدام اليومي. استأنف بعد تجدد الحصة."
            elif gemini_quota and per_minute:
                explanation = "بلغ مشروع Google حد الاستخدام في الدقيقة."
            if requires_pause or (gemini_quota and requested_wait):
                explanation += f" تطلب الخدمة الانتظار {requested_wait} ثانية قبل إعادة المحاولة."
            message = f"{provider_label} (HTTP {status}). {explanation}"
            if gemini_quota:
                raise ProviderQuotaError(message, daily=daily, retry_after=requested_wait) from None
            if status == 404:
                error_type = ProviderModelUnavailableError
            elif status in {401, 402, 403}:
                error_type = ProviderSetupError
            elif status == 413:
                error_type = ProviderPayloadError
            elif status == 429 or requires_pause:
                error_type = ProviderRunError
            elif status in _UNAVAILABLE:
                raise ProviderUnavailableError(message, delay if requested_wait is not None or split_on_overload else None) from None
            else:
                error_type = RuntimeError
            raise error_type(message) from None
        except (URLError, TimeoutError, ConnectionError, IncompleteRead, ssl.SSLError) as error:
            cause = error.reason if isinstance(error, URLError) else error
            if isinstance(cause, ssl.SSLCertVerificationError):
                raise ProviderSetupError(
                    f"تعذّر التحقق من شهادة الاتصال بخدمة {provider_label}. تحقق من تاريخ الحاسبة واتصالها."
                ) from None
            if attempt < 1 and not split_on_overload:
                time.sleep(_retry_delay(None, attempt)[0])
                continue
            explanation = ("انتهت مهلة انتظار الرد." if isinstance(cause, TimeoutError)
                           else "تعذّر الاتصال بخدمة الاستخراج.")
            raise ProviderUnavailableError(f"{provider_label}. {explanation}",
                                           _retry_delay(None, attempt)[0] if split_on_overload else None) from None
        except (UnicodeError, ValueError):
            raise ProviderResponseError(f"أرجعت خدمة {provider_label} استجابة غير صالحة.") from None
        if not isinstance(result, dict):
            raise ProviderResponseError(f"أرجعت خدمة {provider_label} استجابة غير صالحة.")
        return result
