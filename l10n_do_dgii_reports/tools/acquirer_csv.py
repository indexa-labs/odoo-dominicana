# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Stdlib-only parser for Dominican acquirer card retention CSV statements."""

import csv
import io
import re
import unicodedata
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_ROWS = 25_000
MAX_INTEGER_DIGITS = 15

_UTF8_BOM = b"\xef\xbb\xbf"
_PERIOD_RE = re.compile(r"^(?P<year>\d{4})-(?P<month>0[1-9]|1[0-2])$")
_CURRENCY_PREFIX_RE = re.compile(r"^(?:RD\$|DOP|\$)\s*", re.IGNORECASE)
_PLAIN_DECIMAL_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_US_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_EU_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+,\d+$")
_DOT_THOUSANDS_ONLY_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+$")
_DECIMAL_COMMA_RE = re.compile(r"^[+-]?\d+,\d{1,2}$")
_ISO_DATETIME_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_EXACT_DATE_PATTERNS = (
    (re.compile(r"^\d{4}-\d{2}-\d{2}$"), "%Y-%m-%d"),
    (re.compile(r"^\d{4}/\d{2}/\d{2}$"), "%Y/%m/%d"),
    (re.compile(r"^\d{2}/\d{2}/\d{4}$"), "%d/%m/%Y"),
    (re.compile(r"^\d{2}-\d{2}-\d{4}$"), "%d-%m-%Y"),
    (re.compile(r"^\d{2}/\d{2}/\d{2}$"), "%d/%m/%y"),
    (re.compile(r"^\d{2}-\d{2}-\d{2}$"), "%d-%m-%y"),
)
_QUOTED_SEGMENT_RE = re.compile(r'"[^"]*"')
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE_RE = re.compile(r"\s+")
_DANGEROUS_LEADING_CHARS = ("=", "+", "-", "@", "\t", "\r")
_QUANT_TWO = Decimal("0.01")
_ZERO = Decimal("0.00")

_ALLOWED_MAP_KEYS = frozenset({"date", "gross", "retained", "commission", "reference"})
_REQUIRED_MAP_KEYS = ("date", "gross", "retained")

_WARNING_TEMPLATES = {
    "no_data_rows": "CSV file contains no data rows.",
    "outside_period_rows": (
        "%(count)s row(s) fall outside %(period)s (%(min_date)s to %(max_date)s, "
        "often Fri-Thu straddling settlement weeks). Excluded retained total outside %(period)s: %(outside_retained_total)s."
    ),
    "refund_rows_included": (
        "%(count)s refund or negative adjustment row(s) were included and reduced the totals."
    ),
    "reference_formula_sanitized": (
        "Formula-like characters were sanitized in %(count)s reference value(s) "
        "(first at row %(first_row)s: '%(sample)s')."
    ),
}

_AZUL_SIGNATURES = frozenset(
    {
        "fecha transaccion",
        "fecha de transaccion",
        "fecha lote",
        "fecha deposito",
        "numero lote",
        "num lote",
        "no lote",
        "monto bruto",
        "venta bruta",
        "total bruto",
        "retencion itbis",
        "retencion 2%",
        "retencion dgii",
        "retencion norma 08 04",
        "comision azul",
        "descuento comision",
        "codigo comercio",
    }
)
_CARDNET_SIGNATURES = frozenset(
    {
        "fecha trx",
        "fecha proceso",
        "fecha corte",
        "importe bruto",
        "valor bruto",
        "monto transaccion",
        "ret itbis",
        "itbis ret",
        "retencion cardnet",
        "comision cardnet",
        "no autorizacion",
        "num referencia",
        "lote cardnet",
        "terminal",
        "mid",
    }
)

_COLUMN_ALIASES = {
    "date": (
        "fecha transaccion",
        "fecha de transaccion",
        "fecha lote",
        "fecha liquidacion",
        "fecha deposito",
        "fecha venta",
        "fecha trx",
        "fecha proceso",
        "fecha corte",
        "fecha pago",
        "transaction date",
        "settlement date",
        "deposit date",
        "date",
        "fecha",
    ),
    "gross": (
        "monto bruto",
        "venta bruta",
        "total bruto",
        "importe bruto",
        "valor bruto",
        "monto transaccion",
        "total ventas",
        "monto venta",
        "gross amount",
        "gross sales",
        "gross",
        "bruto",
        "monto",
        "sales",
        "amount",
        "total",
    ),
    "retained": (
        "retencion itbis",
        "retencion itbis cardnet",
        "retencion 2%",
        "retencion norma 08 04",
        "retencion norma",
        "retencion dgii",
        "ret itbis",
        "itbis ret",
        "itbis retenido",
        "itbis retained",
        "itbis withheld",
        "norma 08 04",
        "n06 23",
        "tax withheld",
        "withholding",
        "withheld",
        "retention",
        "retained",
        "retencion",
        "retenido",
    ),
    "commission": (
        "comision azul",
        "comision cardnet",
        "comision bancaria",
        "descuento comision",
        "cargo servicio",
        "commission",
        "comision",
        "descuento",
        "tarifa",
        "fees",
        "fee",
    ),
    "reference": (
        "no autorizacion",
        "numero lote",
        "num referencia",
        "lote cardnet",
        "num lote",
        "no lote",
        "autorizacion",
        "referencia",
        "reference",
        "batch",
        "lote",
        "ref",
        "id",
    ),
}


class AcquirerCsvError(ValueError):
    """Structured CSV validation error preserving machine-readable ``code`` and sanitized ``params``."""

    def __init__(self, code, message, params=None):
        super().__init__(message)
        self.code = code
        self.params = dict(params or {})


def sanitize_csv_text(value, max_len=80):
    """Strip control characters and leading formula-injection prefixes from untrusted CSV strings."""
    cleaned = _CONTROL_CHAR_RE.sub(" ", str(value or ""))
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    while cleaned and cleaned[0] in _DANGEROUS_LEADING_CHARS:
        cleaned = cleaned[1:].lstrip()
    if max_len and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned


def _format_msg(template, params=None, translate=None):
    safe_params = params or {}
    if translate is not None:
        return translate(template, **safe_params)
    return template % safe_params if safe_params else template


def _raise_csv_error(code, template, params=None, translate=None, cause=None):
    message = _format_msg(template, params=params, translate=translate)
    err = AcquirerCsvError(code, sanitize_csv_text(message, 300), params=params)
    if cause is not None:
        raise err from cause
    raise err


def _has_formula_risk(raw_value):
    raw = str(raw_value or "")
    if "\t" in raw or "\r" in raw or "\n" in raw:
        return True
    stripped = raw.lstrip(" ")
    return bool(stripped and stripped[0] in _DANGEROUS_LEADING_CHARS)


def _normalize_header(raw_header):
    text = str(raw_header or "").lstrip("\ufeff").strip()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[^a-z0-9%]+", " ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def _decode_csv_content(content, translate=None):
    if isinstance(content, (bytes, bytearray, memoryview)):
        raw = bytes(content)
        if len(raw) > MAX_CSV_BYTES:
            _raise_csv_error(
                "file_too_large",
                "CSV file exceeds the maximum allowed size of %(limit)s bytes.",
                {"limit": MAX_CSV_BYTES},
                translate=translate,
            )
        # Strip a UTF-8 BOM before attempting UTF-8 or Latin-1 decoding so BOM + Latin-1 headers work.
        if raw.startswith(_UTF8_BOM):
            raw = raw[len(_UTF8_BOM) :]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
    elif isinstance(content, str):
        text = content.lstrip("\ufeff")
    else:
        _raise_csv_error(
            "invalid_content_type",
            "CSV content must be bytes or text.",
            translate=translate,
        )
    if len(text) > MAX_CSV_BYTES:
        _raise_csv_error(
            "file_too_large",
            "CSV file exceeds the maximum allowed decoded size of %(limit)s characters.",
            {"limit": MAX_CSV_BYTES},
            translate=translate,
        )
    if not text.strip():
        _raise_csv_error("empty_file", "CSV file is empty.", translate=translate)
    return text


def _detect_delimiter(text, translate=None):
    first_line = ""
    for line in text.splitlines():
        if line.strip():
            first_line = line
            break
    if not first_line:
        _raise_csv_error("no_header", "CSV file has no header row.", translate=translate)
    unquoted = _QUOTED_SEGMENT_RE.sub("", first_line)
    comma_count = unquoted.count(",")
    semicolon_count = unquoted.count(";")
    if comma_count == 0 and semicolon_count == 0:
        _raise_csv_error(
            "unknown_delimiter",
            "Could not detect CSV delimiter (expected ',' or ';').",
            translate=translate,
        )
    return ";" if semicolon_count > comma_count else ","


def _parse_period(period, translate=None):
    if not isinstance(period, str):
        _raise_csv_error(
            "invalid_period",
            "Period must use strict YYYY-MM format.",
            translate=translate,
        )
    match = _PERIOD_RE.match(period.strip())
    if not match:
        _raise_csv_error(
            "invalid_period",
            "Period must use strict YYYY-MM format.",
            {"period": sanitize_csv_text(period, 20)},
            translate=translate,
        )
    return int(match.group("year")), int(match.group("month"))


def _detect_acquirer(normalized_headers):
    header_set = set(normalized_headers)
    azul_score = sum(1 for h in header_set if h in _AZUL_SIGNATURES)
    cardnet_score = sum(1 for h in header_set if h in _CARDNET_SIGNATURES)
    for h in header_set:
        words = set(h.split())
        if "azul" in words:
            azul_score += 2
        if "cardnet" in words:
            cardnet_score += 2
    if azul_score > cardnet_score:
        return "azul"
    if cardnet_score > azul_score:
        return "cardnet"
    return "generic"


def _resolve_columns(raw_headers, normalized_headers, column_map=None, translate=None):
    exact_index = {}
    norm_index = {}
    seen_norm = set()
    for idx, (raw, norm) in enumerate(zip(raw_headers, normalized_headers, strict=True)):
        clean_raw = raw.lstrip("\ufeff").strip()
        if norm:
            if norm in seen_norm:
                _raise_csv_error(
                    "duplicate_header",
                    "CSV contains ambiguous duplicate header '%(header)s'.",
                    {"header": sanitize_csv_text(clean_raw or norm, 60)},
                    translate=translate,
                )
            seen_norm.add(norm)
            norm_index[norm] = idx
        if clean_raw and clean_raw not in exact_index:
            exact_index[clean_raw] = idx

    resolved = {}
    used_indices = {}
    if column_map is not None:
        if not isinstance(column_map, dict):
            _raise_csv_error(
                "invalid_column_map",
                "column_map must be a dictionary.",
                translate=translate,
            )
        unknown = set(column_map) - _ALLOWED_MAP_KEYS
        if unknown:
            bad = ", ".join(sanitize_csv_text(k, 32) for k in sorted(unknown))
            _raise_csv_error(
                "invalid_column_map_keys",
                "Unsupported column_map keys: %(keys)s.",
                {"keys": bad},
                translate=translate,
            )
        for key, header_name in column_map.items():
            if header_name is None or header_name == "":
                continue
            if not isinstance(header_name, str):
                _raise_csv_error(
                    "invalid_column_map_value",
                    "column_map value for '%(key)s' must be a header name string.",
                    {"key": key},
                    translate=translate,
                )
            clean_target = header_name.strip()
            norm_target = _normalize_header(clean_target)
            if clean_target in exact_index:
                idx = exact_index[clean_target]
            elif norm_target in norm_index:
                idx = norm_index[norm_target]
            else:
                _raise_csv_error(
                    "mapped_column_not_found",
                    "Mapped column '%(header)s' for '%(key)s' was not found in the CSV header.",
                    {"header": sanitize_csv_text(clean_target, 60), "key": key},
                    translate=translate,
                )
            if idx in used_indices:
                _raise_csv_error(
                    "duplicate_column_mapping",
                    "Columns '%(first)s' and '%(second)s' cannot map to the same CSV column.",
                    {"first": used_indices[idx], "second": key},
                    translate=translate,
                )
            resolved[key] = idx
            used_indices[idx] = key

    for key, aliases in _COLUMN_ALIASES.items():
        if key in resolved:
            continue
        for alias in aliases:
            idx = norm_index.get(alias)
            if idx is not None and idx not in used_indices:
                resolved[key] = idx
                used_indices[idx] = key
                break

    if "retained" not in resolved:
        _raise_csv_error(
            "missing_retention_column",
            "CSV is missing a required ITBIS retention column.",
            translate=translate,
        )
    missing = [key for key in _REQUIRED_MAP_KEYS if key not in resolved]
    if missing:
        _raise_csv_error(
            "missing_required_columns",
            "CSV is missing required columns: %(columns)s.",
            {"columns": ", ".join(missing)},
            translate=translate,
        )
    return resolved


def _parse_date(raw_value, row_num, translate=None):
    cleaned = str(raw_value or "").strip()
    if not cleaned:
        _raise_csv_error(
            "missing_date",
            "Row %(row)s: missing transaction date.",
            {"row": row_num},
            translate=translate,
        )
    iso_match = _ISO_DATETIME_RE.match(cleaned)
    if iso_match:
        try:
            return datetime.strptime(iso_match.group("date"), "%Y-%m-%d").date()
        except ValueError as err:
            _raise_csv_error(
                "invalid_date",
                "Row %(row)s: invalid date '%(value)s'.",
                {"row": row_num, "value": sanitize_csv_text(cleaned, 40)},
                translate=translate,
                cause=err,
            )
    for pattern, fmt in _EXACT_DATE_PATTERNS:
        if pattern.match(cleaned):
            try:
                return datetime.strptime(cleaned, fmt).date()
            except ValueError as err:
                _raise_csv_error(
                    "invalid_date",
                    "Row %(row)s: invalid date '%(value)s'.",
                    {"row": row_num, "value": sanitize_csv_text(cleaned, 40)},
                    translate=translate,
                    cause=err,
                )
    _raise_csv_error(
        "invalid_date",
        "Row %(row)s: invalid date '%(value)s'.",
        {"row": row_num, "value": sanitize_csv_text(cleaned, 40)},
        translate=translate,
    )


def _parse_decimal(raw_value, row_num, field_label, allow_empty=False, translate=None):
    text = str(raw_value or "").strip()
    if not text:
        if allow_empty:
            return _ZERO
        _raise_csv_error(
            "missing_number",
            "Row %(row)s: missing numeric value for '%(field)s'.",
            {"row": row_num, "field": field_label},
            translate=translate,
        )

    safe_raw = sanitize_csv_text(raw_value, 40)
    negative_paren = text.startswith("(") and text.endswith(")")
    if negative_paren:
        text = text[1:-1].strip()
    text = _CURRENCY_PREFIX_RE.sub("", text).replace(" ", "")
    if not text or "e" in text or "E" in text:
        _raise_csv_error(
            "invalid_number",
            "Row %(row)s: invalid number '%(value)s' for '%(field)s'.",
            {"row": row_num, "value": safe_raw, "field": field_label},
            translate=translate,
        )

    if _DOT_THOUSANDS_ONLY_RE.match(text):
        _raise_csv_error(
            "ambiguous_number",
            "Row %(row)s: ambiguous number '%(value)s' for '%(field)s'. Include decimal digits.",
            {"row": row_num, "value": safe_raw, "field": field_label},
            translate=translate,
        )
    elif _PLAIN_DECIMAL_RE.match(text):
        normalized = text
    elif _US_THOUSANDS_RE.match(text):
        normalized = text.replace(",", "")
    elif _EU_THOUSANDS_RE.match(text):
        normalized = text.replace(".", "").replace(",", ".")
    elif _DECIMAL_COMMA_RE.match(text):
        normalized = text.replace(",", ".")
    else:
        _raise_csv_error(
            "invalid_number",
            "Row %(row)s: invalid number '%(value)s' for '%(field)s'.",
            {"row": row_num, "value": safe_raw, "field": field_label},
            translate=translate,
        )

    int_part = normalized.lstrip("+-").split(".", 1)[0].lstrip("0") or "0"
    if len(int_part) > MAX_INTEGER_DIGITS:
        _raise_csv_error(
            "number_too_large",
            "Row %(row)s: number '%(value)s' for '%(field)s' exceeds %(limit)s integer digits.",
            {"row": row_num, "value": safe_raw, "field": field_label, "limit": MAX_INTEGER_DIGITS},
            translate=translate,
        )

    try:
        value = Decimal(normalized)
    except InvalidOperation as err:
        _raise_csv_error(
            "invalid_number",
            "Row %(row)s: invalid number '%(value)s' for '%(field)s'.",
            {"row": row_num, "value": safe_raw, "field": field_label},
            translate=translate,
            cause=err,
        )
    if not value.is_finite():
        _raise_csv_error(
            "invalid_number",
            "Row %(row)s: non-finite number for '%(field)s'.",
            {"row": row_num, "field": field_label},
            translate=translate,
        )
    if negative_paren:
        value = -abs(value)
    return value


def _format_money(value):
    quantized = value.quantize(_QUANT_TWO, rounding=ROUND_HALF_UP)
    if quantized == _ZERO:
        quantized = _ZERO
    return f"{quantized:.2f}"


def parse_acquirer_retention_csv(content, period, column_map=None, translate=None):
    """Parse an Azul, CardNet, or generic acquirer retention CSV for a strict ``YYYY-MM`` period.

    Returns a dictionary matching the shared contract reused by ``l10n_do_dgii_reports`` wizards and
    external API adapters. Raises ``AcquirerCsvError`` (a ``ValueError`` subclass) on malformed,
    ambiguous, incomplete, or oversized input.
    """
    target_year, target_month = _parse_period(period, translate=translate)
    text = _decode_csv_content(content, translate=translate)
    delimiter = _detect_delimiter(text, translate=translate)

    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        raw_headers = None
        header_line_num = 0
        for raw_row in reader:
            header_line_num += 1
            if any((cell or "").strip() for cell in raw_row):
                raw_headers = raw_row
                break
        if not raw_headers:
            _raise_csv_error("no_header", "CSV file has no header row.", translate=translate)

        expected_width = len(raw_headers)
        normalized_headers = [_normalize_header(h) for h in raw_headers]
        col_idx = _resolve_columns(raw_headers, normalized_headers, column_map=column_map, translate=translate)
        acquirer = _detect_acquirer(normalized_headers)

        row_count = 0
        in_period_row_count = 0
        outside_period_row_count = 0
        refund_row_count = 0
        in_period_gross = _ZERO
        in_period_retained = _ZERO
        in_period_commission = _ZERO
        outside_period_retained = _ZERO
        outside_min_date = None
        outside_max_date = None
        sanitized_ref_count = 0
        first_sanitized_ref = None
        first_sanitized_row = None

        date_i = col_idx["date"]
        gross_i = col_idx["gross"]
        retained_i = col_idx["retained"]
        commission_i = col_idx.get("commission")
        ref_i = col_idx.get("reference")

        for line_offset, raw_row in enumerate(reader, start=header_line_num + 1):
            if not any((cell or "").strip() for cell in raw_row):
                continue
            row_count += 1
            if row_count > MAX_CSV_ROWS:
                _raise_csv_error(
                    "too_many_rows",
                    "CSV file exceeds the maximum allowed row count of %(limit)s.",
                    {"limit": MAX_CSV_ROWS},
                    translate=translate,
                )
            if len(raw_row) != expected_width:
                _raise_csv_error(
                    "inconsistent_row_width",
                    "Row %(row)s: expected %(expected)s columns, got %(actual)s.",
                    {"row": line_offset, "expected": expected_width, "actual": len(raw_row)},
                    translate=translate,
                )

            row_date = _parse_date(raw_row[date_i], line_offset, translate=translate)
            gross = _parse_decimal(raw_row[gross_i], line_offset, "gross", translate=translate)
            retained = _parse_decimal(raw_row[retained_i], line_offset, "retained", translate=translate)
            commission = (
                _parse_decimal(raw_row[commission_i], line_offset, "commission", allow_empty=True, translate=translate)
                if commission_i is not None
                else _ZERO
            )
            if ref_i is not None and _has_formula_risk(raw_row[ref_i]):
                sanitized_ref_count += 1
                if first_sanitized_ref is None:
                    first_sanitized_ref = sanitize_csv_text(raw_row[ref_i], 40)
                    first_sanitized_row = line_offset

            if gross < _ZERO or retained < _ZERO:
                refund_row_count += 1

            if (row_date.year, row_date.month) == (target_year, target_month):
                in_period_row_count += 1
                in_period_gross += gross
                in_period_retained += retained
                in_period_commission += commission
            else:
                outside_period_row_count += 1
                outside_period_retained += retained
                if outside_min_date is None or row_date < outside_min_date:
                    outside_min_date = row_date
                if outside_max_date is None or row_date > outside_max_date:
                    outside_max_date = row_date
    except AcquirerCsvError:
        raise
    except csv.Error as err:
        _raise_csv_error(
            "malformed_csv",
            "Malformed CSV content: %(error)s.",
            {"error": sanitize_csv_text(err, 80)},
            translate=translate,
            cause=err,
        )

    warning_items = []
    if row_count == 0:
        warning_items.append({"code": "no_data_rows", "params": {}})
    if outside_period_row_count > 0:
        warning_items.append(
            {
                "code": "outside_period_rows",
                "params": {
                    "count": outside_period_row_count,
                    "period": period,
                    "min_date": outside_min_date.isoformat(),
                    "max_date": outside_max_date.isoformat(),
                    "outside_retained_total": _format_money(outside_period_retained),
                },
            }
        )
    if refund_row_count > 0:
        warning_items.append({"code": "refund_rows_included", "params": {"count": refund_row_count}})
    if sanitized_ref_count > 0:
        warning_items.append(
            {
                "code": "reference_formula_sanitized",
                "params": {
                    "count": sanitized_ref_count,
                    "first_row": first_sanitized_row,
                    "sample": first_sanitized_ref,
                },
            }
        )

    warnings = [
        sanitize_csv_text(_format_msg(_WARNING_TEMPLATES[item["code"]], item["params"], translate=translate), 300)
        for item in warning_items
    ]

    return {
        "acquirer_detected": acquirer,
        "row_count": row_count,
        "in_period_row_count": in_period_row_count,
        "outside_period_row_count": outside_period_row_count,
        "refund_row_count": refund_row_count,
        "in_period_gross_total": _format_money(in_period_gross),
        "in_period_retained_total": _format_money(in_period_retained),
        "in_period_commission_total": _format_money(in_period_commission),
        "outside_period_retained_total": _format_money(outside_period_retained),
        "warnings": warnings,
        "warning_items": warning_items,
    }
