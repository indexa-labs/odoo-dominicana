# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

PAYMENT_FORMS = [
    ("cash", "Cash"),
    ("bank", "Cheque, transfer, or deposit"),
    ("card", "Debit or credit card"),
    ("gift", "Gift voucher or certificate"),
    ("barter", "Barter"),
    ("other", "Other"),
]

_LEGACY_FORM_ALIASES = {
    "swap": "barter",
    "1": "cash",
    "2": "bank",
    "3": "card",
    "5": "gift",
    "6": "barter",
    "8": "other",
}

_FORM_TO_606 = {
    "cash": "01",
    "bank": "02",
    "card": "03",
    "credit": "04",
    "barter": "05",
    "credit_note": "06",
    "mixed": "07",
    "gift": "01",
    "other": "07",
}

_FORM_TO_607 = {
    "cash": "cash",
    "bank": "bank",
    "card": "card",
    "credit": "credit",
    "gift": "gift",
    "barter": "barter",
    "other": "other",
}

_FORM_TO_ECF = {
    "cash": "1",
    "bank": "2",
    "card": "3",
    "credit": "4",
    "gift": "5",
    "barter": "6",
    "credit_note": "7",
    "other": "8",
}

_ECF_TO_FORM = {code: form for form, code in _FORM_TO_ECF.items()}


def normalize_payment_form(value):
    """Normalize a canonical, legacy ('swap'), or e-CF ('1'..'8') payment form to its canonical key."""
    if not value:
        return False
    return _LEGACY_FORM_ALIASES.get(value, value)


def to_606_code(form):
    """Map a canonical payment form (or 'credit' / 'credit_note' / 'mixed') to its DGII Format 606 code ('01'..'07')."""
    normalized = normalize_payment_form(form)
    return _FORM_TO_606.get(normalized, "")


def to_607_column(form):
    """Map a canonical payment form (or 'credit') to its DGII Format 607 tender bucket."""
    normalized = normalize_payment_form(form)
    return _FORM_TO_607.get(normalized, "other")


def to_ecf_code(form):
    """Map a canonical payment form (or 'credit' / 'credit_note') to its DGII e-CF FormaPago code ('1'..'8')."""
    normalized = normalize_payment_form(form)
    return _FORM_TO_ECF.get(normalized, "")


def from_ecf_code(code):
    """Map an e-CF FormaPago code ('1'..'8') back to its canonical payment form."""
    if not code:
        return False
    return _ECF_TO_FORM.get(str(code), False)


def resolve_payment_form(record):
    """Resolve the canonical DGII payment form across POS, payment, statement line, move, or journal records.

    Resolution precedence:
    ``pos.payment -> account.payment (payment_method_line_id -> journal_id) -> account.bank.statement.line ->
    account.move (origin_payment_id -> statement_line_id -> journal_id) -> account.journal``.
    """
    if not record:
        return False
    model = record._name
    if model == "pos.payment":
        method = record.payment_method_id
        form = normalize_payment_form(getattr(method, "l10n_do_payment_form", False))
        if form:
            return form
        return resolve_payment_form(method.journal_id) if method.journal_id else False
    if model == "pos.payment.method":
        form = normalize_payment_form(getattr(record, "l10n_do_payment_form", False))
        if form:
            return form
        return resolve_payment_form(record.journal_id) if record.journal_id else False
    if model == "account.payment":
        form = normalize_payment_form(getattr(record, "l10n_do_payment_form", False))
        if form:
            return form
        pos_method = getattr(record, "pos_payment_method_id", False)
        if pos_method:
            form = resolve_payment_form(pos_method)
            if form:
                return form
        method_line = record.payment_method_line_id
        form = normalize_payment_form(getattr(method_line, "l10n_do_payment_form", False))
        if form:
            return form
        return resolve_payment_form(record.journal_id)
    if model == "account.payment.method.line":
        form = normalize_payment_form(getattr(record, "l10n_do_payment_form", False))
        return form or resolve_payment_form(record.journal_id)
    if model == "account.bank.statement.line":
        return resolve_payment_form(record.journal_id)
    if model == "account.move":
        if record.origin_payment_id:
            return resolve_payment_form(record.origin_payment_id)
        pos_payments = getattr(record, "pos_payment_ids", False)
        if pos_payments:
            form = resolve_payment_form(pos_payments[0])
            if form:
                return form
        if record.statement_line_id:
            return resolve_payment_form(record.statement_line_id)
        return resolve_payment_form(record.journal_id)
    if model == "account.journal":
        return normalize_payment_form(getattr(record, "l10n_do_payment_form", False))
    return False
