# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

import csv
import io
import re
import unicodedata
from datetime import date
from decimal import Decimal, ROUND_DOWN

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.account_move import CANCELLATION_TYPES
from odoo.addons.l10n_do_fiscal.models.ncf_number import MAX_608_ROWS
from odoo.addons.l10n_do_fiscal.models.res_partner import CONSUMER_IDENTITY_THRESHOLD_DOP
from odoo.exceptions import ValidationError
from odoo.tools import date_utils, float_repr

from ..tools.countries_609 import (
    SERVICE_DETAIL_TO_TYPE_609,
    resolve_609_country_code,
)
from .event_streams import FOREIGN_VOUCHER_PREFIXES

MAX_606_ROWS = 10000
MAX_607_ROWS = 65000
MAX_609_ROWS = 5000
ONE_BILLION_DOP = 1_000_000_000.0
FOREIGN_VOUCHER_CODES = ("17", "47")
MINOR_EXPENSE_PREFIXES = ("B13", "E43")
TYPE_09_MIN_PERIOD = "202506"
_VALID_CANCELLATION_CODES = frozenset(code for code, _label in CANCELLATION_TYPES)
_NON_DIGITS_RE = re.compile(r"\D+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_NCF_PREFIX_RE = re.compile(r"^([BE]\d{2})")
_LEGACY_NCF_RE = re.compile(r"^[AP]\d{18}$")
_BARE_B_SEQ_RE = re.compile(r"^\d{8}$")
_BARE_E_SEQ_RE = re.compile(r"^\d{10}$")
_REF_609_RE = re.compile(r"^[A-Za-z0-9 ]{1,30}$")


def _digits_only(value):
    return _NON_DIGITS_RE.sub("", value or "")


def _clean_text(value, max_len=None):
    cleaned = (value or "").replace("|", " ").replace("\r", " ").replace("\n", " ")
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    if max_len is not None:
        cleaned = cleaned[:max_len].strip()
    return cleaned


def _normalize_609_alpha_space(value):
    """Strip accents (NFKD), remove non-[A-Za-z0-9 ] characters, and collapse whitespace."""
    raw = (value or "").strip()
    ascii_text = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    ascii_text = re.sub(r"[\r\n\t]+", " ", ascii_text)
    normalized = re.sub(r"[^A-Za-z0-9 ]+", "", ascii_text)
    normalized = _MULTI_SPACE_RE.sub(" ", normalized).strip()
    return raw, normalized


def _format_date(value):
    if not value:
        return ""
    parsed = fields.Date.to_date(value)
    return parsed.strftime("%Y%m%d") if parsed else ""


def _format_amount(value, blank_if_none=False):
    if value is None and blank_if_none:
        return ""
    return float_repr(round(abs(float(value or 0.0)), 2), 2)


def _dotnet_round_2(base_val, rate_val):
    """Match DGII.PreValidado's .NET Math.Round(double * double, 2) half-to-even rounding."""
    return round((float(base_val) * float(rate_val)) * 100.0) / 100.0


def _truncate_cent(value):
    """Truncate down to two decimal places (PreValidado enforces strict tip <= 10% of total)."""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))


def _prevalidator_isr_rate(isr_type, period_code):
    """Return the exact rate table from DGII.PreValidado GETPercentTIPORETENCION_ISR."""
    code = _zfill_code(isr_type, 2)
    after_jun_2026 = bool(period_code and period_code > "202606")
    if code in ("01", "02", "03"):
        return Decimal("0.15") if after_jun_2026 else Decimal("0.10")
    if code == "04":
        return Decimal("0.03") if after_jun_2026 else Decimal("0.02")
    if code in ("05", "09"):
        return Decimal("0.01")
    if code == "06":
        return Decimal("0.10")
    if code in ("07", "08"):
        return Decimal("0.05")
    return None


_DISALLOWED_606_B_ORIGINS = frozenset({"B02", "B03", "B04", "B12", "B13"})
_ALLOWED_606_E_ORIGINS = frozenset({"E31", "E33", "E44", "E45"})
_DISALLOWED_606_EB_ORIGINS = frozenset({"B02", "B04", "B12", "B13"})


def _zfill_code(value, width=2):
    text = _digits_only(str(value or ""))
    if not text:
        return ""
    return text.zfill(width)[:width]


def _one_digit_income_type(value):
    text = _digits_only(str(value or ""))
    if not text:
        return ""
    number = int(text)
    if 1 <= number <= 6:
        return str(number)
    return ""


def _full_ncf(move):
    """Return the normalized NCF string via ``_l10n_do_get_ncf()`` without corrupting legacy or malformed values."""
    if not move:
        return ""
    raw = _clean_text(move._l10n_do_get_ncf()).upper().replace("-", "").replace(" ", "")
    if not raw:
        return ""
    if _NCF_PREFIX_RE.match(raw) or _LEGACY_NCF_RE.match(raw):
        return raw
    prefix = (move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
    if prefix.startswith("B") and _BARE_B_SEQ_RE.match(raw):
        return f"{prefix}{raw}"
    if prefix.startswith("E") and _BARE_E_SEQ_RE.match(raw):
        return f"{prefix}{raw}"
    return raw


def _doc_prefix(move):
    prefix = (move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
    if prefix:
        return prefix
    match = _NCF_PREFIX_RE.match(_full_ncf(move))
    return match.group(1) if match else ""


def _modified_ncf(move):
    """Return the origin NCF for credit notes and debit notes."""
    origin = move.reversed_entry_id or move.debit_origin_id
    if origin:
        return _full_ncf(origin)
    return re.sub(r"[\s-]+", "", (move.l10n_do_external_origin_ncf or "")).upper()


def _domestic_id_and_type(partner):
    """Return ``(normalized_id, tipo_id)`` using digit length for Dominican RNC (1) or cedula (2)."""
    if not partner:
        return "", ""
    if partner.country_id and partner.country_id.code != "DO":
        return "", ""
    digits = _digits_only(partner._l10n_do_domestic_tax_id() or partner.vat)
    if len(digits) == 9:
        return digits, "1"
    if len(digits) == 11:
        return digits, "2"
    return digits, ""


def _buyer_id_and_type(partner):
    """Return ``(id_value, tipo_id)`` allowing Type 3 foreign IDs/passports on Format 607."""
    if not partner:
        return "", ""
    digits, id_type = _domestic_id_and_type(partner)
    if id_type in ("1", "2"):
        return digits, id_type
    foreign = _clean_text(partner._l10n_do_foreign_tax_id() or partner.vat, max_len=20)
    if foreign:
        return foreign, "3"
    return "", ""


def _is_foreign_voucher(move):
    if not move or move.move_type != "in_invoice":
        return False
    prefix = _doc_prefix(move)
    code = (move.l10n_latam_document_type_id.code or "").strip()
    return prefix in FOREIGN_VOUCHER_PREFIXES or code in FOREIGN_VOUCHER_CODES


def _action_for_record(record, name):
    return {
        "type": "ir.actions.act_window",
        "name": name,
        "res_model": record._name,
        "res_id": record.id,
        "view_mode": "form",
        "target": "current",
    }


def _issue_entry(level, message, record=None, action_text=None, action_name=None):
    entry = {
        "level": level,
        "message": message,
    }
    if record:
        entry["action"] = _action_for_record(record, action_name or record.display_name or record._description)
        entry["action_text"] = action_text or record.env._("Open record")
    return entry


def _encode_txt(header, rows):
    """Join header and pipe-delimited rows with CRLF and NO trailing newline."""
    lines = [header, *("|".join(row) for row in rows)]
    return "\r\n".join(lines).encode("utf-8")


def _move_service_goods_split(move):
    """Return ``(service_amount, good_amount)`` in company currency using line.l10n_do_item_kind."""
    service_total = 0.0
    goods_total = 0.0
    currency = move.company_id.currency_id
    sign = -1 if move.move_type == "in_refund" else 1
    for line in move.invoice_line_ids:
        if line.display_type != "product":
            continue
        amount = sign * line.balance
        kind = line.l10n_do_item_kind or "service"
        if kind == "goods":
            goods_total += amount
        else:
            service_total += amount
    return currency.round(service_total), currency.round(goods_total)


class DgiiReportSerializer(models.AbstractModel):
    _name = "l10n_do_dgii_reports.serializer"
    _description = "DGII TXT and CSV Format Serializer"

    def _streams(self):
        return self.env["l10n_do_dgii_reports.event.streams"]

    def _record_unmapped_tax_issues(self, issues, move, taxes, scope_prefix):
        for unm_move, unm_tax in taxes.get("unmapped_taxes") or ():
            target = unm_move or move
            issues[f"{scope_prefix}_unmapped_tax_{target.id}_{unm_tax.id}"] = _issue_entry(
                "danger",
                self.env._(
                    "Tax %(tax)s on %(doc)s has no recognized DGII mapping.",
                    tax=unm_tax.name,
                    doc=target.name,
                ),
                record=target,
                action_text=self.env._("Open document"),
            )

    @api.model
    def build_606(self, company, date_from, date_to, require_full_access=True, stream_cache=None):
        """Serialize Format 606 (23 cols, 10,000 limit, CRLF, no trailing newline)."""
        streams = self._streams()
        anchor, unit_companies, rnc_digits, has_archived = streams.resolve_tax_unit_scope(
            company, require_full_access=require_full_access
        )
        period_code = f"{date_from.year:04d}{date_from.month:02d}"
        file_name = f"dgii_606_{rnc_digits}_{period_code}.txt"
        doc_stream = streams.document_stream(
            unit_companies, date_from, date_to, use_sudo=has_archived, stream_cache=stream_cache
        )
        wh_stream = streams.withholding_stream(
            unit_companies, date_from, date_to, use_sudo=has_archived, stream_cache=stream_cache
        )
        bill_wh = wh_stream.get("bill_withholdings", {})
        prior_bill_ids = set(wh_stream.get("prior_month_606_bill_ids", ()))

        Move = self.env["account.move"].sudo() if has_archived else self.env["account.move"]
        current_moves = doc_stream.get("purchase_moves", Move)
        prior_moves = (
            Move.browse(sorted(prior_bill_ids)).exists().filtered(lambda m: m.company_id in unit_companies)
            if prior_bill_ids
            else Move
        )
        # Never resend B17/E47 in later 606 months even if a withholding event touched them.
        prior_moves = prior_moves.filtered(lambda m: not _is_foreign_voucher(m))

        all_moves = (current_moves | prior_moves).sorted(key=lambda m: (m.invoice_date or date.min, m.id))
        anchor_rnc, anchor_id_type = _domestic_id_and_type(anchor.partner_id)
        if not anchor_rnc:
            anchor_rnc = _digits_only(rnc_digits)
            anchor_id_type = "2" if len(anchor_rnc) == 11 else "1"

        rows = []
        row_dicts = []
        issues = {}
        seen_ids = set()
        seen_supplier_ncfs = {}

        # Pre-index E41/E43 originals in this period so same-period E34 notes net into them (PreValidado rejects E34 -> E41/E43).
        self_issued_e_by_id = {}
        self_issued_e_by_ncf = {}
        for candidate in current_moves:
            if candidate.move_type == "in_invoice" and _doc_prefix(candidate) in ("E41", "E43"):
                self_issued_e_by_id[candidate.id] = candidate
                c_ncf = _full_ncf(candidate)
                if c_ncf:
                    self_issued_e_by_ncf[c_ncf] = candidate
        netted_e41_e43_adjustments = {}
        skipped_self_issued_cn_ids = set()
        for candidate in all_moves:
            if candidate.move_type != "in_refund":
                continue
            c_prefix = _doc_prefix(candidate)
            c_mod_ncf = _modified_ncf(candidate)
            orig_move = (
                self_issued_e_by_id.get(candidate.reversed_entry_id.id)
                if candidate.reversed_entry_id
                else None
            )
            if orig_move is None and c_mod_ncf in self_issued_e_by_ncf:
                orig_move = self_issued_e_by_ncf[c_mod_ncf]
            is_e41_e43_target = (
                orig_move is not None
                or (
                    candidate.reversed_entry_id
                    and _doc_prefix(candidate.reversed_entry_id) in ("E41", "E43")
                )
                or c_mod_ncf.startswith(("E41", "E43"))
            )
            if not (c_prefix == "E34" and is_e41_e43_target):
                continue
            skipped_self_issued_cn_ids.add(candidate.id)
            if orig_move is not None:
                c_svc, c_good = _move_service_goods_split(candidate)
                c_taxes = streams._purchase_tax_amounts(candidate) or {}
                c_curr = candidate.company_id.currency_id
                c_ded = c_curr.round(abs(c_taxes.get("itbis_deductible") or 0.0))
                c_cost = c_curr.round(abs(c_taxes.get("itbis_cost") or 0.0))
                c_prop = c_curr.round(abs(c_taxes.get("itbis_prop") or 0.0))
                c_inv = c_curr.round(abs(c_taxes.get("itbis_invoiced") or 0.0)) or c_curr.round(
                    c_ded + c_cost + c_prop
                )
                adj = netted_e41_e43_adjustments.setdefault(
                    orig_move.id,
                    {
                        "service": 0.0,
                        "good": 0.0,
                        "itbis_invoiced": 0.0,
                        "itbis_deductible": 0.0,
                        "itbis_cost": 0.0,
                        "itbis_prop": 0.0,
                        "isc": 0.0,
                        "other": 0.0,
                        "tip": 0.0,
                    },
                )
                adj["service"] += c_svc
                adj["good"] += c_good
                adj["itbis_invoiced"] += c_inv
                adj["itbis_deductible"] += c_ded
                adj["itbis_cost"] += c_cost
                adj["itbis_prop"] += c_prop
                adj["isc"] += c_curr.round(abs(c_taxes.get("isc") or 0.0))
                adj["other"] += c_curr.round(abs(c_taxes.get("other") or 0.0))
                adj["tip"] += c_curr.round(abs(c_taxes.get("tip") or 0.0))
            else:
                issues[f"606_self_issued_cn_prior_period_{candidate.id}"] = _issue_entry(
                    "warning",
                    self.env._(
                        "Credit note %(bill)s (E34) references a prior-period %(origin)s voucher and was "
                        "omitted from this 606 because DGII rejects E34 notes referencing E41/E43. "
                        "Rectify the original period's 606 instead.",
                        bill=candidate.display_name,
                        origin=c_mod_ncf or "E41/E43",
                    ),
                    record=candidate,
                    action_text=self.env._("Open bill"),
                )

        for raw_issue in [
            *streams._unresolved_eligibility_issues(doc_stream, scope="purchases"),
            *streams._excluded_eligibility_warnings(doc_stream, scope="purchases"),
        ]:
            rec = (
                self.env[raw_issue["model"]].sudo().browse(raw_issue["res_id"]).exists()
                if raw_issue.get("res_id")
                else None
            )
            issues[raw_issue["code"]] = _issue_entry(
                raw_issue["level"],
                raw_issue["message"],
                record=rec,
                action_text=self.env._("Open bill"),
            )

        for non_doc_bill in doc_stream.get("non_document_purchase_moves") or ():
            issues[f"606_non_doc_journal_{non_doc_bill.id}"] = _issue_entry(
                "warning",
                self.env._(
                    "Vendor bill %(bill)s is posted in a journal without fiscal documents "
                    "and will not appear in Format 606.",
                    bill=non_doc_bill.display_name,
                ),
                record=non_doc_bill,
                action_text=self.env._("Open bill"),
            )

        for move in all_moves:
            if move.id in seen_ids or move.id in skipped_self_issued_cn_ids:
                continue
            seen_ids.add(move.id)
            prefix = _doc_prefix(move)
            currency = move.company_id.currency_id
            if prefix in ("B02", "E32"):
                consumer_taxes = streams._purchase_tax_amounts(move) or {}
                consumer_itbis = currency.round(abs(consumer_taxes.get("itbis_invoiced") or 0.0))
                has_itbis = currency.compare_amounts(consumer_itbis, 0.0) > 0
                key = f"606_consumer_purchase_itbis_{move.id}" if has_itbis else f"606_consumer_purchase_{move.id}"
                issues[key] = _issue_entry(
                    "danger" if has_itbis else "warning",
                    self.env._(
                        "This is a Factura de Consumo (%(prefix)s) on %(bill)s. "
                        "Ask your supplier for an invoice with your RNC to claim its ITBIS.",
                        prefix=prefix,
                        bill=move.display_name,
                    ),
                    record=move,
                    action_text=self.env._("Open bill"),
                )
                continue
            ncf = _full_ncf(move)
            is_foreign = _is_foreign_voucher(move)
            is_minor_expense = move.move_type == "in_invoice" and prefix in MINOR_EXPENSE_PREFIXES
            is_resend = move.id in prior_bill_ids and (move.invoice_date and move.invoice_date < date_from)

            partner_country_code = move.commercial_partner_id.country_id.code or ""
            is_foreign_country = bool(partner_country_code and partner_country_code != "DO")

            if is_foreign:
                if is_resend or not streams._is_net_positive_foreign_voucher(move):
                    continue
                tax_id, id_type = anchor_rnc, anchor_id_type
            elif is_minor_expense:
                tax_id, id_type = anchor_rnc, anchor_id_type
            else:
                has_do_ncf = bool(prefix and prefix.startswith(("B", "E")))
                if move.move_type == "in_refund" and (
                    (move.reversed_entry_id and _is_foreign_voucher(move.reversed_entry_id))
                    or (is_foreign_country and not has_do_ncf)
                ):
                    continue
                tax_id, id_type = _domestic_id_and_type(move.partner_id)
                # Skip non-B17/E47 foreign bills ONLY when they carry no Dominican NCF.
                if is_foreign_country and not has_do_ncf:
                    continue
                if not tax_id or not id_type:
                    issues[f"606_bad_id_{move.id}"] = _issue_entry(
                        "danger",
                        self.env._(
                            "Supplier %(partner)s on bill %(bill)s has a missing or invalid Dominican RNC/Cédula.",
                            partner=move.partner_id.display_name,
                            bill=move.name,
                        ),
                        record=move.partner_id,
                        action_text=self.env._("Open supplier"),
                    )
                if prefix not in ("B11", "E41", "B13", "E43", "B17", "E47"):
                    try:
                        move._l10n_do_fiscal_validate_supplier_ncf_format()
                    except ValidationError as err:
                        issues[f"606_invalid_ncf_{move.id}"] = _issue_entry(
                            "danger",
                            str(err),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                if not is_resend and tax_id and ncf:
                    dup_key = (tax_id, ncf)
                    prev_move = seen_supplier_ncfs.get(dup_key)
                    if prev_move and prev_move.id != move.id:
                        issues[f"606_duplicate_ncf_{move.id}"] = _issue_entry(
                            "danger",
                            self.env._(
                                "Duplicate supplier NCF %(ncf)s for RNC/Cédula %(tax_id)s on %(bill)s "
                                "(already on %(other)s).",
                                ncf=ncf,
                                tax_id=tax_id,
                                bill=move.display_name,
                                other=prev_move.display_name,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                    else:
                        seen_supplier_ncfs[dup_key] = move

            purchase_type = _zfill_code(move.l10n_do_purchase_type, 2)
            if not purchase_type:
                issues[f"606_missing_purchase_type_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Bill %(bill)s is missing its 606 purchase category.",
                        bill=move.name,
                    ),
                    record=move,
                    action_text=self.env._("Open bill"),
                )

            service_amt, good_amt = _move_service_goods_split(move)
            currency = move.company_id.currency_id
            taxes = streams._purchase_tax_amounts(move) or {}
            self._record_unmapped_tax_issues(issues, move, taxes, "606")

            itbis_deductible = currency.round(abs(taxes.get("itbis_deductible") or 0.0))
            itbis_cost = currency.round(abs(taxes.get("itbis_cost") or 0.0))
            itbis_prop = currency.round(abs(taxes.get("itbis_prop") or 0.0))
            itbis_invoiced = currency.round(abs(taxes.get("itbis_invoiced") or 0.0)) or currency.round(
                itbis_deductible + itbis_cost + itbis_prop
            )
            isc_amt = currency.round(abs(taxes.get("isc") or 0.0))
            other_tax_amt = currency.round(abs(taxes.get("other") or 0.0))
            tip_amt = currency.round(abs(taxes.get("tip") or 0.0))

            adj = netted_e41_e43_adjustments.get(move.id)
            if adj:
                service_amt = currency.round(max(0.0, service_amt - adj["service"]))
                good_amt = currency.round(max(0.0, good_amt - adj["good"]))
                itbis_invoiced = currency.round(max(0.0, itbis_invoiced - adj["itbis_invoiced"]))
                itbis_deductible = currency.round(max(0.0, itbis_deductible - adj["itbis_deductible"]))
                itbis_cost = currency.round(max(0.0, itbis_cost - adj["itbis_cost"]))
                itbis_prop = currency.round(max(0.0, itbis_prop - adj["itbis_prop"]))
                isc_amt = currency.round(max(0.0, isc_amt - adj["isc"]))
                other_tax_amt = currency.round(max(0.0, other_tax_amt - adj["other"]))
                tip_amt = currency.round(max(0.0, tip_amt - adj["tip"]))
                if currency.compare_amounts(service_amt + good_amt, 0.0) <= 0:
                    adj_wh = bill_wh.get(move.id) or {}
                    rem_itbis = currency.round(abs(adj_wh.get("itbis_withheld") or 0.0))
                    rem_isr = currency.round(abs(adj_wh.get("isr_withheld") or 0.0))
                    if currency.is_zero(rem_itbis) and currency.is_zero(rem_isr):
                        continue
                    issues[f"606_netted_e41_withholding_{move.id}"] = _issue_entry(
                        "danger",
                        self.env._(
                            "Reversed voucher %(bill)s netted to zero after its same-period E34 credit note, "
                            "but still has withholding recorded (ITBIS %(itbis).2f, ISR %(isr).2f). "
                            "Reconcile the withholding before filing 606.",
                            bill=move.name,
                            itbis=rem_itbis,
                            isr=rem_isr,
                        ),
                        record=move,
                        action_text=self.env._("Open bill"),
                    )

            total_amt = currency.round(service_amt + good_amt)
            itbis_advance = currency.round(max(0.0, itbis_invoiced - itbis_cost))

            if is_minor_expense and currency.compare_amounts(itbis_invoiced, 0.0) > 0:
                issues[f"606_minor_itbis_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Minor expense voucher %(bill)s (%(prefix)s) cannot carry invoiced ITBIS.",
                        bill=move.name,
                        prefix=prefix,
                    ),
                    record=move,
                    action_text=self.env._("Open bill"),
                )

            wh = bill_wh.get(move.id) or {}
            if is_foreign:
                # DGII rule: B17/E47 appear once in issue month under Anchor RNC with Cols 17 and 18 strictly blank.
                payment_date = False
                itbis_withheld = 0.0
                isr_type = ""
                isr_withheld = None
                itbis_prop = 0.0
                isc_amt = 0.0
                other_tax_amt = 0.0
                tip_amt = 0.0
            else:
                payment_date = wh.get("payment_date") or False
                itbis_withheld = currency.round(abs(wh.get("itbis_withheld", 0.0)))
                isr_withheld = currency.round(abs(wh.get("isr_withheld", 0.0)))
                isr_type = _zfill_code(wh.get("isr_type"), 2) if isr_withheld else ""

                # PreValidado enforces strict tip <= total * 0.10 (no rounding); cap 1-cent excess safely.
                if currency.compare_amounts(tip_amt, 0.0) > 0 and currency.compare_amounts(total_amt, 0.0) > 0:
                    max_tip = _truncate_cent(Decimal(str(total_amt)) * Decimal("0.10"))
                    if tip_amt - max_tip > 0.0101:
                        issues[f"606_tip_exceeds_10_pct_{move.id}"] = _issue_entry(
                            "danger",
                            self.env._(
                                "Legal tip on %(bill)s (%(tip).2f) exceeds 10%% of the billed amount (%(cap).2f).",
                                bill=move.name,
                                tip=tip_amt,
                                cap=max_tip,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                    elif tip_amt > max_tip + 0.0001:
                        issues[f"606_tip_validator_cap_{move.id}"] = _issue_entry(
                            "warning",
                            self.env._(
                                "Legal tip on %(bill)s was rounded down from %(orig).2f to %(cap).2f in column 22 "
                                "to satisfy DGII's 10%% validator limit.",
                                bill=move.name,
                                orig=tip_amt,
                                cap=max_tip,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                        tip_amt = max_tip

                if isr_type == "09":
                    if period_code < TYPE_09_MIN_PERIOD:
                        issues[f"606_type09_period_{move.id}"] = _issue_entry(
                            "danger",
                            self.env._(
                                "ISR withholding type 09 (Norma 04-25) on %(bill)s applies only from period 202506.",
                                bill=move.name,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                    if prefix not in ("B11", "E41"):
                        issues[f"606_type09_prefix_{move.id}"] = _issue_entry(
                            "danger",
                            self.env._(
                                "ISR withholding type 09 (Norma 04-25) on %(bill)s requires a B11 or E41 voucher.",
                                bill=move.name,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                    if purchase_type != "02":
                        issues[f"606_type09_ptype_{move.id}"] = _issue_entry(
                            "danger",
                            self.env._(
                                "ISR withholding type 09 (Norma 04-25) on %(bill)s requires purchase category 02.",
                                bill=move.name,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                    if currency.compare_amounts(good_amt, 0.0) <= 0:
                        issues[f"606_type09_goods_{move.id}"] = _issue_entry(
                            "danger",
                            self.env._(
                                "ISR withholding type 09 (Norma 04-25) on %(bill)s requires a positive goods amount.",
                                bill=move.name,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                    else:
                        max_bovine_isr = _dotnet_round_2(good_amt, 0.01)
                        if currency.compare_amounts(isr_withheld, max_bovine_isr) > 0:
                            issues[f"bovine_isr_exceeds_1_pct_{move.id}"] = _issue_entry(
                                "danger",
                                self.env._(
                                    "ISR withholding type 09 (Norma 04-25) on %(bill)s (%(withheld).2f) exceeds "
                                    "the DGII validator 1%% half-even ceiling on goods (%(ceiling).2f).",
                                    bill=move.name,
                                    withheld=isr_withheld,
                                    ceiling=max_bovine_isr,
                                ),
                                record=move,
                                action_text=self.env._("Open bill"),
                            )
                elif isr_type and isr_withheld:
                    rate = _prevalidator_isr_rate(isr_type, period_code)
                    if rate is not None:
                        base_for_isr = total_amt if isr_type == "07" else service_amt
                        if currency.compare_amounts(base_for_isr, 0.0) > 0:
                            dotnet_ceiling = _dotnet_round_2(base_for_isr, float(rate))
                            if currency.compare_amounts(isr_withheld, dotnet_ceiling) > 0:
                                issues[f"606_isr_exceeds_validator_ceiling_{move.id}"] = _issue_entry(
                                    "danger",
                                    self.env._(
                                        "ISR withholding type %(isr_type)s on %(bill)s (%(withheld).2f) exceeds "
                                        "the DGII validator half-even ceiling (%(ceiling).2f). Reconcile the "
                                        "rounding difference before filing.",
                                        isr_type=isr_type,
                                        bill=move.name,
                                        withheld=isr_withheld,
                                        ceiling=dotnet_ceiling,
                                    ),
                                    record=move,
                                    action_text=self.env._("Open bill"),
                                )

                has_payment_settlement = bool(payment_date) or any(
                    not line.move_id.is_invoice(include_receipts=True)
                    for line, _amt, _direct in streams._settlements(move, date_to)
                )
                bill_currency = move.currency_id or currency
                payment_settled_cmp = (
                    streams._bill_payment_settlements_in_currency(move, date_to) if has_payment_settlement else 0.0
                )
                net_total_cmp = streams._net_bill_total_in_currency(move, date_to=date_to)
                net_itbis_period = streams._net_bill_itbis(move, date_to=date_to)
                net_itbis_cmp = streams._net_bill_itbis_in_currency(move, date_to=date_to)
                cum_itbis_wh_cmp = (
                    streams._bill_itbis_withheld_up_to(move, date_to, use_sudo=has_archived, in_bill_currency=True)
                    if has_payment_settlement
                    else 0.0
                )
                is_partial_settlement = (
                    bill_currency.compare_amounts(payment_settled_cmp, 0.0) > 0
                    and bill_currency.compare_amounts(payment_settled_cmp, abs(net_total_cmp)) < 0
                )
                line_flat_taxes = move.invoice_line_ids.tax_ids.flatten_taxes_hierarchy()
                has_itbis_wh_tax = any(
                    tax._l10n_do_fiscal_withholding_kind() == "itbis_withholding"
                    for tax in line_flat_taxes
                )
                doc_date = move.invoice_date or move.date
                buyer_is_rst = move.company_id._l10n_do_tax_unit_tax_regime_for_date(doc_date) == "rst"
                if (
                    move.move_type == "in_invoice"
                    and not buyer_is_rst
                    and bill_currency.compare_amounts(net_itbis_cmp, 0.0) > 0
                ):
                    if move.commercial_partner_id.l10n_do_fiscal_tax_regime == "rst":
                        if (
                            has_payment_settlement
                            and bill_currency.compare_amounts(cum_itbis_wh_cmp, net_itbis_cmp) < 0
                        ):
                            if is_partial_settlement and has_itbis_wh_tax:
                                issues[f"606_rst_supplier_missing_itbis_wh_{move.id}"] = _issue_entry(
                                    "warning",
                                    self.env._(
                                        "Partially paid bill %(bill)s from RST supplier %(supplier)s has "
                                        "100%% ITBIS withholding deferred until final settlement.",
                                        bill=move.name,
                                        supplier=move.partner_id.display_name,
                                    ),
                                    record=move,
                                    action_text=self.env._("Open bill"),
                                )
                            else:
                                issues[f"606_rst_supplier_missing_itbis_wh_{move.id}"] = _issue_entry(
                                    "danger",
                                    self.env._(
                                        "RST supplier bill %(bill)s carries %(itbis).2f ITBIS and requires 100%% "
                                        "ITBIS withholding.",
                                        bill=move.name,
                                        itbis=net_itbis_period,
                                    ),
                                    record=move,
                                    action_text=self.env._("Open bill"),
                                )
                        elif not has_payment_settlement and not has_itbis_wh_tax:
                            issues[f"606_rst_supplier_missing_itbis_wh_{move.id}"] = _issue_entry(
                                "danger",
                                self.env._(
                                    "RST supplier bill %(bill)s carries %(itbis).2f ITBIS and requires 100%% "
                                    "ITBIS withholding.",
                                    bill=move.name,
                                    itbis=net_itbis_period,
                                ),
                                record=move,
                                action_text=self.env._("Open bill"),
                            )
                    elif (
                        prefix in ("B11", "E41")
                        and has_payment_settlement
                        and bill_currency.compare_amounts(cum_itbis_wh_cmp, net_itbis_cmp) < 0
                    ):
                        if is_partial_settlement and has_itbis_wh_tax:
                            issues[f"606_informal_missing_itbis_wh_{move.id}"] = _issue_entry(
                                "warning",
                                self.env._(
                                    "Partially paid informal supplier bill %(bill)s (%(prefix)s) has "
                                    "100%% ITBIS withholding deferred until final settlement.",
                                    bill=move.name,
                                    prefix=prefix,
                                ),
                                record=move,
                                action_text=self.env._("Open bill"),
                            )
                        elif bill_currency.compare_amounts(cum_itbis_wh_cmp, 0.0) <= 0:
                            issues[f"606_informal_missing_itbis_wh_{move.id}"] = _issue_entry(
                                "danger",
                                self.env._(
                                    "Paid informal supplier bill %(bill)s (%(prefix)s) carries %(itbis).2f ITBIS "
                                    "without ITBIS withholding.",
                                    bill=move.name,
                                    prefix=prefix,
                                    itbis=net_itbis_period,
                                ),
                                record=move,
                                action_text=self.env._("Open bill"),
                            )

                if (
                    move.move_type == "in_invoice"
                    and len(anchor_rnc) == 9
                    and id_type == "2"
                    and currency.compare_amounts(service_amt, 0.0) > 0
                    and has_payment_settlement
                    and not isr_type
                ):
                    has_isr_wh_tax = any(
                        tax._l10n_do_fiscal_withholding_kind() == "isr_withholding"
                        for tax in line_flat_taxes
                    )
                    is_partial_with_wh = is_partial_settlement and has_isr_wh_tax
                    if is_partial_with_wh:
                        issues[f"missing_606_isr_type_individual_service_{move.id}"] = _issue_entry(
                            "warning",
                            self.env._(
                                "Partially paid service bill %(bill)s from individual %(partner)s has ISR "
                                "withholding deferred until final settlement.",
                                bill=move.name,
                                partner=move.partner_id.display_name,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )
                    else:
                        issues[f"missing_606_isr_type_individual_service_{move.id}"] = _issue_entry(
                            "danger",
                            self.env._(
                                "Paid service bill %(bill)s from individual %(partner)s "
                                "is missing an ISR withholding type.",
                                bill=move.name,
                                partner=move.partner_id.display_name,
                            ),
                            record=move,
                            action_text=self.env._("Open bill"),
                        )

            payment_form = _zfill_code(streams.resolve_606_payment_type(move, date_to), 2) or "04"
            modified_ncf = _modified_ncf(move)
            modified_prefix = modified_ncf[:3] if len(modified_ncf) >= 3 else ""
            if prefix in ("B03", "B04", "E33", "E34") and not modified_ncf:
                issues[f"606_missing_origin_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Purchase note %(bill)s (%(prefix)s) must reference an original NCF.",
                        bill=move.name,
                        prefix=prefix,
                    ),
                    record=move,
                    action_text=self.env._("Open bill"),
                )
            elif prefix in ("B03", "B04") and modified_ncf.startswith("E"):
                note_label = self.env._("Debit Note (B03)") if prefix == "B03" else self.env._("Credit Note (B04)")
                target_label = self.env._("Debit Note (E33)") if prefix == "B03" else self.env._("Credit Note (E34)")
                issues[f"606_cross_series_note_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Non-electronic %(note)s on %(bill)s cannot modify electronic voucher %(origin)s. "
                        "Use %(target)s instead.",
                        note=note_label,
                        bill=move.name,
                        origin=modified_ncf,
                        target=target_label,
                    ),
                    record=move,
                    action_text=self.env._("Open bill"),
                )
            elif prefix in ("B03", "B04") and modified_prefix in _DISALLOWED_606_B_ORIGINS:
                issues[f"606_invalid_origin_type_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Purchase note %(bill)s (%(prefix)s) cannot modify %(origin_type)s voucher %(origin)s in 606.",
                        bill=move.name,
                        prefix=prefix,
                        origin_type=modified_prefix,
                        origin=modified_ncf,
                    ),
                    record=move,
                    action_text=self.env._("Open bill"),
                )
            elif prefix in ("E33", "E34") and (
                (modified_prefix.startswith("E") and modified_prefix not in _ALLOWED_606_E_ORIGINS)
                or modified_prefix in _DISALLOWED_606_EB_ORIGINS
            ):
                issues[f"606_invalid_origin_type_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Purchase note %(bill)s (%(prefix)s) cannot modify %(origin_type)s voucher %(origin)s in 606.",
                        bill=move.name,
                        prefix=prefix,
                        origin_type=modified_prefix,
                        origin=modified_ncf,
                    ),
                    record=move,
                    action_text=self.env._("Open bill"),
                )

            row_vals = [
                tax_id,
                id_type,
                purchase_type,
                ncf,
                modified_ncf,
                _format_date(move.invoice_date),
                _format_date(payment_date),
                _format_amount(service_amt),
                _format_amount(good_amt),
                _format_amount(total_amt),
                _format_amount(itbis_invoiced),
                _format_amount(itbis_withheld),
                _format_amount(itbis_prop),
                _format_amount(itbis_cost),
                _format_amount(itbis_advance),
                "",  # Col 16: ITBIS Percibido en Compras
                "" if is_foreign else isr_type,  # Col 17: strictly blank on B17/E47
                "" if is_foreign else _format_amount(isr_withheld),  # Col 18: strictly blank on B17/E47
                "",  # Col 19: ISR Percibido en Compras
                _format_amount(isc_amt),
                _format_amount(other_tax_amt),
                _format_amount(tip_amt),
                payment_form,
            ]
            rows.append(row_vals)
            row_dicts.append(
                {
                    "sequence": len(rows) * 10,
                    "source_company_id": move.company_id.id,
                    "move_id": move.id,
                    "partner_id": move.partner_id.id,
                    "tax_id": tax_id,
                    "id_type": id_type,
                    "purchase_type": purchase_type,
                    "ncf": ncf,
                    "modified_ncf": modified_ncf,
                    "invoice_date": move.invoice_date,
                    "payment_date": payment_date,
                    "service_amount": service_amt,
                    "good_amount": good_amt,
                    "total_amount": total_amt,
                    "itbis_invoiced": itbis_invoiced,
                    "itbis_withheld": itbis_withheld,
                    "itbis_proportionality": itbis_prop,
                    "itbis_cost": itbis_cost,
                    "itbis_advance": itbis_advance,
                    "itbis_perceived": 0.0,
                    "isr_type": "" if is_foreign else isr_type,
                    "isr_withheld": 0.0 if is_foreign else (isr_withheld or 0.0),
                    "isr_perceived": 0.0,
                    "isc_amount": isc_amt,
                    "other_tax_amount": other_tax_amt,
                    "legal_tip_amount": tip_amt,
                    "payment_form": payment_form,
                    "is_resend": is_resend,
                    "is_foreign_voucher": is_foreign,
                }
            )

        if len(rows) > MAX_606_ROWS:
            issues["606_row_limit"] = _issue_entry(
                "danger",
                self.env._(
                    "Format 606 has %(count)s rows, exceeding the DGII limit of %(limit)s.",
                    count=len(rows),
                    limit=MAX_606_ROWS,
                ),
            )

        header = f"606|{rnc_digits}|{period_code}|{len(rows)}"
        txt_bytes = _encode_txt(header, rows)
        filing_obligation = "zero" if not rows else "required"
        return {
            "rows": rows,
            "row_dicts": row_dicts,
            "txt_bytes": txt_bytes,
            "file_name": file_name,
            "issues": issues,
            "summary": {
                "row_count": len(rows),
                "filing_obligation": filing_obligation,
                "is_zero_filing": filing_obligation == "zero",
                "period_code": period_code,
                "rnc_digits": rnc_digits,
                "has_archived": has_archived,
            },
        }

    @api.model
    def build_607(self, company, date_from, date_to, require_full_access=True, stream_cache=None):
        """Serialize Format 607 (23 cols, 65,000 limit, B-series only, plus 13-field OFV summary)."""
        streams = self._streams()
        _anchor, unit_companies, rnc_digits, has_archived = streams.resolve_tax_unit_scope(
            company, require_full_access=require_full_access
        )
        period_code = f"{date_from.year:04d}{date_from.month:02d}"
        file_name = f"dgii_607_{rnc_digits}_{period_code}.txt"
        doc_stream = streams.document_stream(
            unit_companies, date_from, date_to, use_sudo=has_archived, stream_cache=stream_cache
        )
        wh_stream = streams.withholding_stream(
            unit_companies, date_from, date_to, use_sudo=has_archived, stream_cache=stream_cache
        )
        inv_wh = wh_stream.get("invoice_withholdings", {})
        prior_inv_ids = set(wh_stream.get("prior_month_607_inv_ids", ()))
        all_e_sales_only = bool(doc_stream.get("all_e_sales_only"))

        Move = self.env["account.move"].sudo() if has_archived else self.env["account.move"]
        current_moves = doc_stream.get("sales_moves", Move)
        prior_moves = (
            Move.browse(sorted(prior_inv_ids)).exists().filtered(lambda m: m.company_id in unit_companies)
            if prior_inv_ids
            else Move
        )
        all_moves = (current_moves | prior_moves).sorted(key=lambda m: (m.invoice_date or date.min, m.id))
        # Format 607 TXT carries non-contingency B-series sales only (100% e-CF issuers omit Type B contingency Bs).
        b_moves = all_moves.filtered(
            lambda m: _doc_prefix(m).startswith("B") and not (all_e_sales_only and streams._is_contingency_b_move(m))
        )

        rows = []
        row_dicts = []
        issues = {}
        seen_ids = set()

        for raw_issue in [
            *streams._unresolved_eligibility_issues(doc_stream, scope="sales"),
            *streams._excluded_eligibility_warnings(doc_stream, scope="sales"),
        ]:
            rec = (
                self.env[raw_issue["model"]].sudo().browse(raw_issue["res_id"]).exists()
                if raw_issue.get("res_id")
                else None
            )
            issues[raw_issue["code"]] = _issue_entry(
                raw_issue["level"],
                raw_issue["message"],
                record=rec,
                action_text=self.env._("Open document"),
            )

        for move in b_moves:
            if move.id in seen_ids:
                continue
            seen_ids.add(move.id)
            prefix = _doc_prefix(move)
            ncf = _full_ncf(move)
            currency = move.company_id.currency_id
            untaxed_amt = currency.round(abs(move.amount_untaxed_signed))
            is_resend = move.id in prior_inv_ids and bool(move.invoice_date and move.invoice_date < date_from)

            # NG 10-18 / Pre-Validador: B02 detail only when UNTAXED >= RD$ 250,000.00.
            if prefix == "B02" and currency.compare_amounts(untaxed_amt, CONSUMER_IDENTITY_THRESHOLD_DOP) < 0:
                continue

            buyer_id, id_type = _buyer_id_and_type(move.partner_id)
            if prefix == "B02" and not buyer_id:
                issues[f"607_b02_missing_id_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Consumer invoice %(inv)s at or above RD$ 250,000.00 untaxed requires a buyer ID.",
                        inv=move.name,
                    ),
                    record=move.partner_id,
                    action_text=self.env._("Open customer"),
                )

            income_type = _one_digit_income_type(move.l10n_do_fiscal_income_type) or "1"
            modified_ncf = _modified_ncf(move)
            if prefix in ("B03", "B04") and not modified_ncf:
                issues[f"607_missing_origin_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Note %(inv)s must reference an original NCF.",
                        inv=move.name,
                    ),
                    record=move,
                    action_text=self.env._("Open document"),
                )
            elif prefix in ("B03", "B04") and modified_ncf.startswith("E"):
                note_label = self.env._("Debit Note (B03)") if prefix == "B03" else self.env._("Credit Note (B04)")
                target_label = self.env._("Debit Note (E33)") if prefix == "B03" else self.env._("Credit Note (E34)")
                issues[f"607_cross_series_note_{move.id}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Non-electronic %(note)s on %(inv)s cannot modify electronic voucher %(origin)s. "
                        "Use %(target)s instead.",
                        note=note_label,
                        inv=move.name,
                        origin=modified_ncf,
                        target=target_label,
                    ),
                    record=move,
                    action_text=self.env._("Open document"),
                )

            taxes = streams._sales_tax_amounts(move) or {}
            self._record_unmapped_tax_issues(issues, move, taxes, "607")
            itbis_amt = currency.round(abs(taxes.get("itbis") or 0.0))
            if prefix == "B16" and currency.compare_amounts(itbis_amt, 0.0) > 0:
                issues[f"607_b16_with_itbis_{move.id}"] = _issue_entry(
                    "warning",
                    self.env._(
                        "Export invoice %(inv)s (B16) carries ITBIS (%(itbis).2f). Exports are normally exempt "
                        "or zero-rated; verify the tax before filing.",
                        inv=move.name,
                        itbis=itbis_amt,
                    ),
                    record=move,
                    action_text=self.env._("Open document"),
                )
            isc_amt = currency.round(abs(taxes.get("isc") or 0.0))
            other_tax_amt = currency.round(abs(taxes.get("other") or 0.0))
            tip_amt = currency.round(abs(taxes.get("tip") or 0.0))
            wh = inv_wh.get(move.id) or {}
            wh_date = wh.get("payment_date") or False
            itbis_withheld = currency.round(abs(wh.get("itbis_withheld", 0.0)))
            isr_withheld = currency.round(abs(wh.get("isr_withheld", 0.0)))

            # Freeze settlement cutoff to the original issue month end on later-month withholding resends.
            cutoff = min(date_to, date_utils.get_month(move.invoice_date)[1]) if is_resend else date_to
            tenders = streams.resolve_607_payment_forms(move, cutoff) or {}
            cash_amt = currency.round(abs(tenders.get("cash", 0.0)))
            bank_amt = currency.round(abs(tenders.get("bank", 0.0)))
            card_amt = currency.round(abs(tenders.get("card", 0.0)))
            credit_amt = currency.round(abs(tenders.get("credit", 0.0)))
            gift_amt = currency.round(abs(tenders.get("gift", 0.0)))
            barter_amt = currency.round(abs(tenders.get("barter", 0.0)))
            other_amt = currency.round(abs(tenders.get("other", 0.0)))

            row_vals = [
                buyer_id,
                id_type,
                ncf,
                modified_ncf,
                income_type,
                _format_date(move.invoice_date),
                _format_date(wh_date),
                _format_amount(untaxed_amt),
                _format_amount(itbis_amt),
                _format_amount(itbis_withheld),
                "",  # Col 11: ITBIS Percibido
                _format_amount(isr_withheld),
                "",  # Col 13: ISR Percibido
                _format_amount(isc_amt),
                _format_amount(other_tax_amt),
                _format_amount(tip_amt),
                _format_amount(cash_amt),
                _format_amount(bank_amt),
                _format_amount(card_amt),
                _format_amount(credit_amt),
                _format_amount(gift_amt),
                _format_amount(barter_amt),
                _format_amount(other_amt),
            ]
            rows.append(row_vals)
            row_dicts.append(
                {
                    "sequence": len(rows) * 10,
                    "source_company_id": move.company_id.id,
                    "move_id": move.id,
                    "partner_id": move.partner_id.id,
                    "buyer_id": buyer_id,
                    "id_type": id_type,
                    "ncf": ncf,
                    "modified_ncf": modified_ncf,
                    "income_type": income_type,
                    "invoice_date": move.invoice_date,
                    "withholding_date": wh_date,
                    "untaxed_amount": untaxed_amt,
                    "itbis_amount": itbis_amt,
                    "itbis_withheld": itbis_withheld,
                    "itbis_perceived": 0.0,
                    "isr_withheld": isr_withheld,
                    "isr_perceived": 0.0,
                    "isc_amount": isc_amt,
                    "other_tax_amount": other_tax_amt,
                    "legal_tip_amount": tip_amt,
                    "cash_amount": cash_amt,
                    "bank_amount": bank_amt,
                    "card_amount": card_amt,
                    "credit_amount": credit_amt,
                    "gift_amount": gift_amt,
                    "barter_amount": barter_amt,
                    "other_amount": other_amt,
                    "is_resend": is_resend,
                }
            )

        if len(rows) > MAX_607_ROWS:
            issues["607_row_limit"] = _issue_entry(
                "danger",
                self.env._(
                    "Format 607 has %(count)s rows, exceeding the DGII limit of %(limit)s.",
                    count=len(rows),
                    limit=MAX_607_ROWS,
                ),
            )

        consumer_summary = (
            streams.consumer_summary_607(
                unit_companies,
                date_from,
                date_to,
                use_sudo=has_archived,
                stream_cache=stream_cache,
                exclude_contingency_b=all_e_sales_only,
            )
            or {}
        )
        has_consumer_summary = int(consumer_summary.get("count") or 0) > 0
        header = f"607|{rnc_digits}|{period_code}|{len(rows)}"
        txt_bytes = _encode_txt(header, rows)
        if not rows and not has_consumer_summary:
            filing_obligation = "not_due" if all_e_sales_only else "zero"
        else:
            filing_obligation = "required"
        return {
            "rows": rows,
            "row_dicts": row_dicts,
            "txt_bytes": txt_bytes,
            "file_name": file_name,
            "issues": issues,
            "summary": {
                "row_count": len(rows),
                "filing_obligation": filing_obligation,
                "is_zero_filing": filing_obligation == "zero",
                "all_e_sales_only": all_e_sales_only,
                "consumer_summary": consumer_summary,
                "period_code": period_code,
                "rnc_digits": rnc_digits,
                "has_archived": has_archived,
            },
        }

    @api.model
    def build_608(self, company, date_from, date_to, require_full_access=True, stream_cache=None):
        """Serialize Format 608 (3 cols, MAX_608_ROWS=4,999 cap without auto-splitting)."""
        streams = self._streams()
        _anchor, unit_companies, rnc_digits, has_archived = streams.resolve_tax_unit_scope(
            company, require_full_access=require_full_access
        )
        period_code = f"{date_from.year:04d}{date_from.month:02d}"
        file_name = f"dgii_608_{rnc_digits}_{period_code}.txt"
        doc_stream = streams.document_stream(
            unit_companies, date_from, date_to, use_sudo=has_archived, stream_cache=stream_cache
        )
        all_e_sales_only = bool(doc_stream.get("all_e_sales_only"))
        annul_stream = (
            streams.annulment_stream(
                unit_companies, date_from, date_to, use_sudo=has_archived, stream_cache=stream_cache
            )
            or {}
        )

        rows = []
        row_dicts = []
        issues = {}
        seen_ncfs = set()

        for entry in annul_stream.get("entries", []):
            ncf = _clean_text(entry.get("ncf")).upper().replace("-", "").replace(" ", "")
            if not ncf or not ncf.startswith("B"):
                continue
            if ncf in seen_ncfs:
                continue
            seen_ncfs.add(ncf)
            annulled_on = fields.Date.to_date(entry.get("annulled_on"))
            if not annulled_on or annulled_on < date_from or annulled_on > date_to:
                continue
            reason = _zfill_code(entry.get("annulment_reason"), 2)
            record = None
            if entry.get("ncf_number_id"):
                record = self.env["l10n_do_fiscal.ncf.number"].sudo().browse(entry["ncf_number_id"]).exists()
            elif entry.get("move_id"):
                record = self.env["account.move"].sudo().browse(entry["move_id"]).exists()
            if reason not in _VALID_CANCELLATION_CODES:
                issues[f"608_missing_reason_{ncf}"] = _issue_entry(
                    "danger",
                    self.env._("Voided NCF %(ncf)s is missing a valid DGII annulment reason.", ncf=ncf),
                    record=record,
                    action_text=self.env._("Open record"),
                )
            rows.append([ncf, _format_date(annulled_on), reason])
            row_dicts.append(
                {
                    "sequence": len(rows) * 10,
                    "source_company_id": entry.get("company_id") or False,
                    "ncf_number_id": entry.get("ncf_number_id") or False,
                    "move_id": entry.get("move_id") or False,
                    "ncf": ncf,
                    "annulled_on": annulled_on,
                    "annulment_reason": reason if reason in _VALID_CANCELLATION_CODES else False,
                }
            )

        for idx, raw_issue in enumerate(annul_stream.get("issues", []), start=1):
            if isinstance(raw_issue, dict):
                record = None
                if raw_issue.get("model") and raw_issue.get("res_id"):
                    record = self.env[raw_issue["model"]].sudo().browse(raw_issue["res_id"]).exists()
                issues[raw_issue.get("key") or raw_issue.get("code") or f"608_stream_issue_{idx}"] = _issue_entry(
                    raw_issue.get("level", "danger"),
                    raw_issue.get("message", ""),
                    record=record,
                    action_text=raw_issue.get("action_text"),
                )
            else:
                issues[f"608_stream_issue_{idx}"] = _issue_entry("danger", str(raw_issue))

        if len(rows) > MAX_608_ROWS:
            issues["608_row_limit"] = _issue_entry(
                "danger",
                self.env._(
                    "Format 608 has %(count)s rows, exceeding the DGII limit of %(limit)s. "
                    "Automatic file splitting is disabled pending OFV verification.",
                    count=len(rows),
                    limit=MAX_608_ROWS,
                ),
            )

        header = f"608|{rnc_digits}|{period_code}|{len(rows)}"
        txt_bytes = _encode_txt(header, rows)
        if not rows:
            filing_obligation = "not_due" if all_e_sales_only else "zero"
        else:
            filing_obligation = "required"
        return {
            "rows": rows,
            "row_dicts": row_dicts,
            "txt_bytes": txt_bytes,
            "file_name": file_name,
            "issues": issues,
            "summary": {
                "row_count": len(rows),
                "filing_obligation": filing_obligation,
                "is_zero_filing": filing_obligation == "zero",
                "all_e_sales_only": all_e_sales_only,
                "period_code": period_code,
                "rnc_digits": rnc_digits,
                "has_archived": has_archived,
            },
        }

    @api.model
    def build_609(self, company, date_from, date_to, require_full_access=True, stream_cache=None):
        """Serialize Format 609 (13 cols, 5,000 limit, all foreign service payments incl. ISR == 0)."""
        streams = self._streams()
        anchor, unit_companies, rnc_digits, has_archived = streams.resolve_tax_unit_scope(
            company, require_full_access=require_full_access
        )
        period_code = f"{date_from.year:04d}{date_from.month:02d}"
        file_name = f"dgii_609_{rnc_digits}_{period_code}.txt"
        wh_stream = streams.withholding_stream(
            unit_companies, date_from, date_to, use_sudo=has_archived, stream_cache=stream_cache
        )
        events = wh_stream.get("foreign_609_events", [])

        Move = self.env["account.move"].sudo() if has_archived else self.env["account.move"]
        Partner = self.env["res.partner"].sudo() if has_archived else self.env["res.partner"]
        currency = anchor.currency_id

        rows = []
        row_dicts = []
        issues = {}

        for raw_issue in wh_stream.get("unresolved_609_issues") or ():
            rec = (
                self.env[raw_issue["model"]].sudo().browse(raw_issue["res_id"]).exists()
                if raw_issue.get("res_id")
                else None
            )
            issues[raw_issue["code"]] = _issue_entry(
                raw_issue["level"],
                raw_issue["message"],
                record=rec,
                action_text=self.env._("Open bill"),
            )

        for idx, event in enumerate(events, start=1):
            move = Move.browse(event.get("move_id")).exists() if event.get("move_id") else Move
            partner = (
                Partner.browse(event.get("partner_id")).exists()
                if event.get("partner_id")
                else (move.partner_id if move else Partner)
            )
            if (
                move
                and partner == move.commercial_partner_id
                and move.commercial_partner_id.country_id.code == "DO"
                and move.partner_id.country_id
                and move.partner_id.country_id.code != "DO"
            ):
                partner = move.partner_id
            raw_partner_name, norm_partner_name = _normalize_609_alpha_space(
                event.get("partner_name") or (partner.name if partner else "")
            )
            if not norm_partner_name or len(norm_partner_name) > 50:
                issues[f"609_invalid_name_{idx}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Check Supplier Name on %(bill)s. Format 609 accepts up to 50 letters, numbers, or spaces.",
                        bill=move.name if move else raw_partner_name,
                    ),
                    record=partner or move or None,
                    action_text=self.env._("Open supplier"),
                )
            elif norm_partner_name != raw_partner_name:
                issues[f"609_normalized_name_{idx}"] = _issue_entry(
                    "warning",
                    self.env._(
                        "Supplier Name on %(bill)s was normalized to '%(value)s' for Format 609.",
                        bill=move.name if move else raw_partner_name,
                        value=norm_partner_name,
                    ),
                    record=partner or move or None,
                    action_text=self.env._("Open supplier"),
                )
            partner_name = norm_partner_name[:50].strip()
            explicit_id_type = str(event.get("tax_id_type") or "").strip()
            tax_id_type = (
                explicit_id_type
                if explicit_id_type in ("1", "2")
                else ("1" if partner and not partner.is_company else "2")
            )
            raw_tax_id, norm_tax_id = _normalize_609_alpha_space(
                event["tax_id"]
                if "tax_id" in event
                else (partner._l10n_do_foreign_tax_id() or partner.vat if partner else "")
            )
            if not norm_tax_id or len(norm_tax_id) > 50:
                issues[f"609_invalid_tax_id_{idx}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Check Foreign Tax ID on %(bill)s. Format 609 accepts up to 50 letters, numbers, or spaces. "
                        "If this foreign contact inherits a Dominican parent's RNC, record it as a separate "
                        "foreign supplier with its foreign tax ID.",
                        bill=move.name if move else partner_name,
                    ),
                    record=partner or move or None,
                    action_text=self.env._("Open supplier"),
                )
            elif norm_tax_id != raw_tax_id:
                issues[f"609_normalized_tax_id_{idx}"] = _issue_entry(
                    "warning",
                    self.env._(
                        "Foreign Tax ID on %(bill)s was normalized to '%(value)s' for Format 609.",
                        bill=move.name if move else partner_name,
                        value=norm_tax_id,
                    ),
                    record=partner or move or None,
                    action_text=self.env._("Open supplier"),
                )
            tax_id = norm_tax_id[:50].strip()
            country = partner.country_id if partner else False
            country_code = str(
                event.get("country_code") or (resolve_609_country_code(country) if country else "") or ""
            )
            if not country_code:
                issues[f"609_country_{idx}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Foreign supplier %(partner)s is missing a valid DGII 609 country code.",
                        partner=partner.display_name if partner else partner_name,
                    ),
                    record=partner or move or None,
                    action_text=self.env._("Open supplier"),
                )

            service_type = str(
                event.get("service_type")
                or (move.l10n_do_609_service_type if move else "")
                or (partner.l10n_do_609_default_service_type if partner else "")
                or ""
            ).strip()
            service_detail = str(
                event.get("service_detail")
                or (move.l10n_do_609_service_detail if move else "")
                or (partner.l10n_do_609_default_service_detail if partner else "")
                or ""
            ).strip()
            if not service_type or not service_detail:
                issues[f"609_service_{idx}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Foreign bill %(bill)s is missing a 609 service type or service detail.",
                        bill=move.name if move else partner_name,
                    ),
                    record=move or partner or None,
                    action_text=self.env._("Open bill"),
                )
            elif service_detail in SERVICE_DETAIL_TO_TYPE_609 and str(
                SERVICE_DETAIL_TO_TYPE_609[service_detail]
            ) != service_type.lstrip("0"):
                issues[f"609_service_mismatch_{idx}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Service detail %(detail)s on %(bill)s does not belong to service type %(stype)s.",
                        detail=service_detail,
                        bill=move.name if move else partner_name,
                        stype=service_type,
                    ),
                    record=move or None,
                    action_text=self.env._("Open bill"),
                )

            is_related = bool(
                event.get("is_related_party")
                if "is_related_party" in event
                else (partner.l10n_do_609_is_related_party if partner else False)
            )
            raw_ref = (event.get("document_number") or (move.ref if move else "") or "").strip()
            if not raw_ref:
                issues[f"609_missing_ref_{idx}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Foreign bill %(bill)s is missing the vendor's foreign document number in Reference.",
                        bill=move.name if move else partner_name,
                    ),
                    record=move or None,
                    action_text=self.env._("Open bill"),
                )
                document_number = ""
            elif not _REF_609_RE.fullmatch(raw_ref):
                issues[f"609_invalid_ref_{idx}"] = _issue_entry(
                    "danger",
                    self.env._(
                        "Check the invoice reference on %(bill)s. "
                        "Format 609 accepts up to 30 letters, numbers, or spaces.",
                        bill=move.name if move else partner_name,
                    ),
                    record=move or None,
                    action_text=self.env._("Open bill"),
                )
                document_number = raw_ref[:30]
            else:
                document_number = raw_ref

            invoice_date = fields.Date.to_date(event.get("invoice_date") or (move.invoice_date if move else False))
            withholding_date = fields.Date.to_date(event.get("payment_date") or event.get("withholding_date"))
            raw_untaxed = (
                event["untaxed_amount"]
                if event.get("untaxed_amount") is not None
                else (abs(move.amount_untaxed_signed) if move else 0.0)
            )
            untaxed_amount = currency.round(abs(float(raw_untaxed or 0.0)))
            if event.get("presumed_income") is not None:
                presumed_income = currency.round(float(event["presumed_income"]))
            else:
                presumption_rate = (
                    event["presumption_rate"]
                    if event.get("presumption_rate") is not None
                    else (move.l10n_do_609_presumption_rate if move else 1.0)
                )
                if presumption_rate is None or presumption_rate is False:
                    presumption_rate = 1.0
                presumed_income = currency.round(untaxed_amount * float(presumption_rate))
            isr_withheld = currency.round(abs(float(event.get("isr_withheld") or 0.0)))

            untaxed_str = _format_amount(untaxed_amount)
            presumed_str = _format_amount(presumed_income)
            isr_str = _format_amount(isr_withheld)
            if (
                untaxed_amount >= ONE_BILLION_DOP
                or len(untaxed_str) > 12
                or len(presumed_str) > 12
                or len(isr_str) > 12
            ):
                issues[f"609_width_1b_{idx}"] = _issue_entry(
                    "warning",
                    self.env._(
                        "Foreign bill %(bill)s has an amount exceeding 12 characters (RD$ 1,000,000,000.00), "
                        "incompatible with the DGII 609 Excel workbook check. Verify direct TXT upload in the "
                        "Oficina Virtual.",
                        bill=move.name if move else partner_name,
                    ),
                    record=move or None,
                    action_text=self.env._("Open bill"),
                )

            row_vals = [
                partner_name,
                tax_id_type,
                tax_id,
                country_code,
                service_type,
                service_detail,
                "1" if is_related else "0",
                document_number,
                _format_date(invoice_date),
                untaxed_str,
                _format_date(withholding_date),
                presumed_str,
                isr_str,
            ]
            rows.append(row_vals)
            row_dicts.append(
                {
                    "sequence": len(rows) * 10,
                    "source_company_id": event.get("company_id") or (move.company_id.id if move else False),
                    "move_id": move.id if move else False,
                    "partner_id": partner.id if partner else False,
                    "partner_name": partner_name,
                    "tax_id_type": tax_id_type,
                    "tax_id": tax_id,
                    "country_code": country_code,
                    "service_type": service_type,
                    "service_detail": service_detail,
                    "is_related_party": is_related,
                    "document_number": document_number,
                    "invoice_date": invoice_date,
                    "untaxed_amount": untaxed_amount,
                    "withholding_date": withholding_date,
                    "presumed_income": presumed_income,
                    "isr_withheld": isr_withheld,
                }
            )

        if len(rows) > MAX_609_ROWS:
            issues["609_row_limit"] = _issue_entry(
                "danger",
                self.env._(
                    "Format 609 has %(count)s rows, exceeding the DGII limit of %(limit)s.",
                    count=len(rows),
                    limit=MAX_609_ROWS,
                ),
            )

        header = f"609|{rnc_digits}|{period_code}|{len(rows)}"
        txt_bytes = _encode_txt(header, rows)
        has_blocking = any(isinstance(v, dict) and v.get("level") == "danger" for v in issues.values())
        filing_obligation = "not_due" if (not rows and not has_blocking) else "required"
        return {
            "rows": rows,
            "row_dicts": row_dicts,
            "txt_bytes": txt_bytes,
            "file_name": file_name,
            "issues": issues,
            "summary": {
                "row_count": len(rows),
                "filing_obligation": filing_obligation,
                "is_zero_filing": False,
                "period_code": period_code,
                "rnc_digits": rnc_digits,
                "has_archived": has_archived,
            },
        }

    @api.model
    def build_ir6_csv(self, declaration, stream_cache=None):
        """Serialize UTF-8 CSV supporting schedule listing every IR-17 withholding detail row."""
        declaration.ensure_one()
        streams = self._streams()
        _anchor, unit_companies, rnc_digits, has_archived = streams.resolve_tax_unit_scope(
            declaration.company_id, require_full_access=False
        )
        period_code = declaration.period_code or f"{declaration.date_from.year:04d}{declaration.date_from.month:02d}"
        file_name = f"dgii_ir6_{rnc_digits}_{period_code}.csv"
        wh_stream = streams.withholding_stream(
            unit_companies,
            declaration.date_from,
            declaration.date_to,
            use_sudo=has_archived,
            stream_cache=stream_cache,
        )
        ir6_rows = wh_stream.get("ir6_rows", [])

        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow(
            [
                "RNC o Cédula",
                "Nombre o Razón Social",
                "Dirección",
                "NCF",
                "Fecha de Pago",
                "Referencia de Pago",
                "Monto Pagado",
                "Concepto",
                "Casilla",
                "Base Imponible",
                "Tasa",
                "ISR Retenido",
            ]
        )
        for row in ir6_rows:
            writer.writerow(
                [
                    row.get("partner_tax_id") or "",
                    _clean_text(row.get("partner_name")),
                    _clean_text(row.get("partner_address")),
                    row.get("ncf") or "",
                    _format_date(row.get("payment_date")),
                    _clean_text(row.get("payment_ref")),
                    float_repr(round(float(row.get("paid_amount") or 0.0), 2), 2),
                    _clean_text(row.get("concept")),
                    row.get("box_code") or "",
                    float_repr(round(float(row.get("base_amount") or 0.0), 2), 2),
                    float_repr(float(row.get("rate") or 0.0), 4),
                    float_repr(round(float(row.get("isr_withheld") or 0.0), 2), 2),
                ]
            )
        return {
            "rows": ir6_rows,
            "csv_bytes": buffer.getvalue().encode("utf-8"),
            "file_name": file_name,
        }
