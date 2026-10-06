# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Client for the public taxpayer directory (https://api.indexa.do/v1/taxpayers).

Each Odoo worker process keeps one state: a short success-only cache, the directory's Retry-After back-off, a
circuit breaker after consecutive failures, and a request budget per user. Lookups typed in forms therefore never
turn the server into an unthrottled proxy for the directory.
"""

import math
import re
import threading
import time
from collections import OrderedDict, deque
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import requests

DEFAULT_URL = "https://api.indexa.do/v1/taxpayers"
# Seconds to connect and to read the answer.
TIMEOUT = (2, 3)
CACHE_SECONDS = 60
CACHE_SIZE = 256
BREAKER_FAILURES = 3
BREAKER_SECONDS = 30
USER_REQUESTS = 30
USER_SECONDS = 60
DEFAULT_RETRY_SECONDS = 60
SEARCH_LIMIT = 10
NAME_MAX_LENGTH = 250

# A 9-digit RNC or an 11-digit cédula.
TAX_ID = re.compile(r"\d{9}|\d{11}")
# The directory searches 3 to 120 characters with at least 3 consecutive letters or digits.
_NAME_QUERY = re.compile(r"[^\W_]{3}")
# A name query never carries a number long enough to be a partial tax ID or phone number.
_DIGIT_RUN = re.compile(r"\d{5,}")

_lock = threading.Lock()
_cache = OrderedDict()
_state = {"blocked_until": 0.0, "failures": 0, "open_until": 0.0}
_user_requests = {}


def reset():
    """Forget the cache, back-off, breaker, and budgets, for tests."""
    with _lock:
        _cache.clear()
        _user_requests.clear()
        _state.update(blocked_until=0.0, failures=0, open_until=0.0)


def compact_tax_id(value):
    return re.sub(r"[\s-]", "", value or "")


def classify(query):
    """Return ("tax_id", digits), ("name", text), or (None, None) when the query must not leave Odoo.

    Emails, phone-like text, and numbers that are not a complete RNC or cédula are never sent.
    """
    query = (query or "").strip()
    if not query or "@" in query or any(char in query for char in "+()"):
        return None, None
    tax_id = compact_tax_id(query)
    if tax_id.isdigit():
        return ("tax_id", tax_id) if TAX_ID.fullmatch(tax_id) else (None, None)
    if 3 <= len(query) <= 120 and _NAME_QUERY.search(query) and not _DIGIT_RUN.search(query):
        return "name", query
    return None, None


def lookup(base_url, kind, value, user_key):
    """Look up a classified query. Return (outcome, payload).

    outcome is "ok" with the taxpayer rows, "not_found", "rate_limited" with the seconds to wait, or
    "unavailable". Exact rows keep every directory field; search rows keep the tax ID and names only.
    """
    key = (base_url, kind, value)
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached and cached[0] > now:
            _cache.move_to_end(key)
            return "ok", cached[1]
        if _state["blocked_until"] > now:
            return "rate_limited", math.ceil(_state["blocked_until"] - now)
        if _state["open_until"] > now:
            return "unavailable", None
        requests_made = _user_requests.setdefault(user_key, deque())
        while requests_made and requests_made[0] <= now - USER_SECONDS:
            requests_made.popleft()
        if len(requests_made) >= USER_REQUESTS:
            return "rate_limited", math.ceil(requests_made[0] + USER_SECONDS - now)
        requests_made.append(now)

    try:
        response = requests.get(
            f"{base_url.rstrip('/')}/{value if kind == 'tax_id' else 'search'}",
            params=None if kind == "tax_id" else {"q": value, "limit": SEARCH_LIMIT},
            headers={"Accept": "application/json"},
            timeout=TIMEOUT,
            allow_redirects=False,
        )
    except requests.RequestException:
        _record_failure()
        return "unavailable", None
    if response.status_code == 429:
        seconds = retry_after_seconds(response.headers.get("Retry-After"))
        with _lock:
            _state["blocked_until"] = max(_state["blocked_until"], time.monotonic() + seconds)
        return "rate_limited", seconds
    if response.status_code in (400, 404):
        # The directory's source policy decides what it lists: no match does not mean unregistered.
        _record_success()
        return "not_found", None
    if response.status_code != 200:
        _record_failure()
        return "unavailable", None
    try:
        rows = _exact_rows(response.json(), value) if kind == "tax_id" else _search_rows(response.json())
    except (ValueError, KeyError, TypeError, AttributeError):
        rows = None
    _record_success()
    if rows is None:
        return "unavailable", None
    with _lock:
        _cache[key] = (time.monotonic() + CACHE_SECONDS, rows)
        _cache.move_to_end(key)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return "ok", rows


def retry_after_seconds(value):
    """Read a Retry-After header in seconds or as an HTTP date."""
    value = (value or "").strip()
    if value.isdigit():
        return max(1, int(value))
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return DEFAULT_RETRY_SECONDS
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(1, math.ceil((when - datetime.now(UTC)).total_seconds()))


def _record_success():
    with _lock:
        _state["failures"] = 0


def _record_failure():
    with _lock:
        _state["failures"] += 1
        if _state["failures"] >= BREAKER_FAILURES:
            _state["failures"] = 0
            _state["open_until"] = time.monotonic() + BREAKER_SECONDS


def _taxpayer_row(row, tax_id=None):
    """Return the row with a valid tax ID and a trimmed name, or None."""
    if not isinstance(row, dict):
        return None
    row_tax_id, name = row.get("taxId"), row.get("registeredName")
    if not isinstance(row_tax_id, str) or not TAX_ID.fullmatch(row_tax_id) or (tax_id and row_tax_id != tax_id):
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    commercial = row.get("commercialName")
    return {
        **row,
        "registeredName": name.strip()[:NAME_MAX_LENGTH],
        "commercialName": commercial.strip()[:NAME_MAX_LENGTH] if isinstance(commercial, str) else "",
    }


def _exact_rows(data, tax_id):
    row = _taxpayer_row(data["taxpayer"], tax_id)
    return [row] if row else None


def _search_rows(data):
    rows = (_taxpayer_row(row) for row in data["taxpayers"][:SEARCH_LIMIT])
    return [{key: row[key] for key in ("taxId", "registeredName", "commercialName")} for row in rows if row is not None]
