# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from odoo import api, models
from odoo.addons.l10n_do_fiscal.models.account_tax import DO_ISC_ADDITIONAL_TAX_CODES
from odoo.addons.l10n_do_fiscal.tools.payment_forms import resolve_payment_form, to_606_code, to_607_column
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.tools import float_repr

FOREIGN_VOUCHER_PREFIXES = ("B17", "E47")
IR17_2026_START = "202607"
_CONSUMER_DOCUMENT_PREFIXES = ("B02", "E32")
_DOMESTIC_NON_FOREIGN_PREFIXES = ("B0", "B11", "B13", "B14", "B15", "E3", "E41", "E43", "E44", "E45")
_PAYMENT_FORM_COLUMNS = ("cash", "bank", "card", "credit", "gift", "barter", "other")

# Canonical per-journal-item alias groups resolving both Phase 2 concept tags and pre-upgrade upstream tags.
CONCEPT_TAG_ALIASES = {
    "base.itbis.18.sale": ("base.itbis.18.sale", "base.18%"),
    "tax.itbis.18.sale": ("tax.itbis.18.sale", "tax.18%"),
    "base.itbis.16.sale": ("base.itbis.16.sale", "base.16%"),
    "tax.itbis.16.sale": ("tax.itbis.16.sale", "tax.16%"),
    "base.itbis.9.sale": ("base.itbis.9.sale",),
    "tax.itbis.9.sale": ("tax.itbis.9.sale",),
    "base.itbis.8.sale": ("base.itbis.8.sale",),
    "tax.itbis.8.sale": ("tax.itbis.8.sale",),
    "base.itbis.0.sale": ("base.itbis.0.sale",),
    "tax.itbis.0.sale": ("tax.itbis.0.sale",),
    "base.itbis.exempt.sale": ("base.itbis.exempt.sale", "base.untaxed.sales.services"),
    "tax.itbis.purchase.goods": ("tax.itbis.purchase.goods", "tax.paid.purchase"),
    "tax.itbis.purchase.services": ("tax.itbis.purchase.services", "tax.paid.service"),
    "tax.itbis.purchase.imports": ("tax.itbis.purchase.imports", "tax.paid.imports"),
    "tax.itbis.cost.purchase": ("tax.itbis.cost.purchase", "tax.cost.purchase"),
    "tax.itbis.prop.purchase": ("tax.itbis.prop.purchase", "tax.prop.purchase"),
    "tax.other.purchase": ("tax.other.purchase", "tax.cdt.purchase"),
    "tax.wh.isr.other_services": ("tax.wh.isr.other_services", "tax.isr.purchase"),
}

_ALL_ITBIS_SALE_BASE_TAGS = frozenset(
    {
        "base.itbis.18.sale",
        "base.18%",
        "base.itbis.16.sale",
        "base.16%",
        "base.itbis.9.sale",
        "base.itbis.8.sale",
        "base.itbis.0.sale",
        "base.itbis.exempt.sale",
        "base.untaxed.sales.services",
        "base.untaxed.sales",
        "base.untaxed.sales.destination",
        "base.untaxed.construction.service",
        "base.untaxed.commissions",
        "base.good.export",
        "base.service.export",
    }
)
_KNOWN_ITBIS_RATES = (18.0, 16.0, 9.0, 8.0, 1.8, 0.0)

# Concept tax tags used for classification.
_ITBIS_SALE_TAGS = frozenset(
    {
        "tax.itbis.18.sale",
        "tax.itbis.16.sale",
        "tax.itbis.9.sale",
        "tax.itbis.8.sale",
        "tax.itbis.0.sale",
        "tax.18%",
        "tax.16%",
    }
)
_ITBIS_PURCHASE_GOODS_TAGS = frozenset({"tax.itbis.purchase.goods", "tax.paid.purchase"})
_ITBIS_PURCHASE_SERVICES_TAGS = frozenset({"tax.itbis.purchase.services", "tax.paid.service"})
_ITBIS_PURCHASE_IMPORTS_TAGS = frozenset({"tax.itbis.purchase.imports", "tax.paid.imports"})
_BASE_ITBIS_PURCHASE_IMPORTS_TAGS = frozenset({"base.itbis.18.purchase.imports", "base.imports"})
_ITBIS_COST_PURCHASE_TAGS = frozenset({"tax.itbis.cost.purchase", "tax.cost.purchase"})
_ITBIS_PROP_PURCHASE_TAGS = frozenset({"tax.itbis.prop.purchase", "tax.prop.purchase"})

_ISC_PURCHASE_TAGS = frozenset({"tax.isc.purchase"})
_CDT_PURCHASE_TAGS = frozenset({"tax.cdt.purchase"})
_OTHER_PURCHASE_TAGS = frozenset({"tax.other.purchase", "tax.cdt.purchase"})
_TIP_PURCHASE_TAGS = frozenset({"tax.tip.purchase"})

_ISC_SALE_TAGS = frozenset({"tax.isc.sale"})
_OTHER_SALE_TAGS = frozenset({"tax.other.sale"})
_TIP_SALE_TAGS = frozenset({"tax.tip.sale"})

_WH_ITBIS_PURCHASE_TAGS = frozenset(
    {
        "tax.wh.itbis.individual",
        "tax.wh.itbis.nonprofit",
        "tax.wh.itbis.security",
        "tax.wh.itbis.services_30",
        "tax.wh.itbis.informal",
        "tax.wh.itbis.informal_16",
        "tax.wh.itbis.rst_18",
        "tax.wh.itbis.rst_16",
        "A.50",
    }
)
_WH_ISR_PURCHASE_TAGS = frozenset(
    {
        "tax.wh.isr.fees",
        "tax.wh.isr.rent",
        "tax.wh.isr.dividend",
        "tax.wh.isr.other_services",
        "tax.wh.isr.bovine",
        "tax.wh.isr.foreign_27",
        "tax.wh.isr.foreign_royalties_15",
        "tax.wh.isr.foreign_tech_15",
        "tax.wh.isr.foreign_30",
        "tax.wh.isr.treaty_es",
        "tax.wh.isr.treaty_ca",
        "tax.isr.purchase",
    }
)
_WH_ITBIS_SALE_TAGS = frozenset({"tax.wh.itbis.sale"})
_WH_ITBIS_CARD_TAGS = frozenset({"tax.wh.itbis.card.n0623"})
_WH_ISR_SALE_TAGS = frozenset({"tax.wh.isr.sale"})
_CARD_RETENTION_ACCOUNT_CODE = "11080301"
_RST_INCOME_GENERAL_THRESHOLD = Decimal("30000000.00")
_RST_INCOME_PROFESSIONAL_THRESHOLD = Decimal("15000000.00")
_RST_PURCHASES_THRESHOLD = Decimal("60000000.00")
_RST_QUANT_TWO = Decimal("0.01")
_RST_ZERO = Decimal("0.00")

_WH_ITBIS_BASE_TO_IT1_BOX = {
    "base.wh.itbis.individual": "IT1_39",
    "base.wh.itbis.nonprofit": "IT1_40",
    "base.wh.itbis.security": "IT1_42",
    "base.wh.itbis.services_30": "IT1_43",
    "base.wh.itbis.rst_18": "IT1_44",
    "base.wh.itbis.rst_16": "IT1_45",
    "base.wh.itbis.informal": "IT1_47",
    "base.wh.itbis.informal_16": "IT1_48",
}

_WH_ITBIS_TAX_TO_IT1_BOX = {
    "tax.wh.itbis.individual": ("IT1_39", 0.18),
    "tax.wh.itbis.nonprofit": ("IT1_40", 0.18),
    "tax.wh.itbis.security": ("IT1_42", 0.18),
    "tax.wh.itbis.services_30": ("IT1_43", 0.054),
    "tax.wh.itbis.rst_18": ("IT1_44", 0.18),
    "tax.wh.itbis.rst_16": ("IT1_45", 0.16),
    "tax.wh.itbis.informal": ("IT1_47", 0.18),
    "tax.wh.itbis.informal_16": ("IT1_48", 0.16),
}

_WH_ISR_TAG_TO_IR17_BOX = {
    "tax.wh.isr.rent": "01",
    "tax.wh.isr.fees": "02",
    "tax.wh.isr.dividend": "05",
    "tax.wh.isr.foreign_27": "10",
    "tax.wh.isr.bovine": "21",
    "tax.wh.isr.foreign_royalties_15": "22",
    "tax.wh.isr.foreign_tech_15": "23",
    "tax.wh.isr.foreign_30": "24",
}

_IR17_BOX_CONCEPT_LABELS = {
    "01": "Alquileres",
    "02": "Honorarios por servicios independientes",
    "04": "Transferencia de título y propiedades",
    "05": "Dividendos",
    "10": "Remesas al exterior (27%)",
    "17": "Otras rentas (Decreto 139-98 Art. 70)",
    "18": "Otras retenciones (Norma 07-2007)",
    "21": "Ganadería de carne bovina (Norma 04-25)",
    "22": "Regalías o derechos al exterior (Art. 305-1)",
    "23": "Software, publicidad en línea y datos al exterior (Art. 305-2)",
    "24": "Remesas al exterior (> RD$1,000M)",
    "26": "Convenios internacionales (R9C)",
}

_EXTERNAL_FINGERPRINT_REPORTS = {
    "it1": (
        "l10n_do_dgii_reports.report_anexo_a",
        "l10n_do_dgii_reports.report_it1_main",
    ),
    "ir17": (
        "l10n_do_dgii_reports.report_r9c",
        "l10n_do_dgii_reports.report_ir17_2026_main",
        "l10n_do_dgii_reports.report_ir17_2025_main",
    ),
}

_TAG_EXPR_TERM_RE = re.compile(r"([+-]?)\s*([^+\-\s][^+\-]*?)(?=\s*[+-]|$)")


_EXCLUDED_WARNING_REASONS = frozenset({"rejected", "authority_rejected", "closed"})
_CONTINGENCY_TWIN_PREFIX = {
    "B01": "E31",
    "B02": "E32",
    "B03": "E33",
    "B04": "E34",
    "B14": "E44",
    "B15": "E45",
    "B16": "E46",
}


class DgiiEventStreams(models.AbstractModel):
    _name = "l10n_do_dgii_reports.event.streams"
    _description = "DGII Disjoint Fiscal Event Streams"

    @api.model
    def _model(self, model_name, use_sudo=False):
        model = self.env[model_name]
        return model.sudo() if use_sudo else model

    @api.model
    def resolve_tax_unit_scope(self, company, require_full_access=True):
        """Return ``(anchor_company, unit_companies, rnc_digits, has_archived)`` for ``company``'s Tax Unit.

        Raises ``UserError`` naming any missing active branch when ``require_full_access=True`` and
        ``self.env.companies`` lacks access to all active Tax-Unit branches.
        """
        company = company or self.env.company
        anchor_id = company._l10n_do_tax_unit_anchor_id()
        active_ids, archived_ids = company._l10n_do_tax_unit_company_groups()
        if require_full_access:
            missing_ids = [cid for cid in active_ids if cid not in self.env.companies.ids]
            if missing_ids:
                missing_names = [
                    row["name"]
                    for row in self.env["res.company"].sudo().browse(missing_ids).read(["name"])
                    if row.get("name")
                ]
                raise UserError(
                    self.env._(
                        "Cannot access the full Tax Filing Unit without enabling all active branches: %(branches)s.",
                        branches=", ".join(missing_names),
                    )
                )
        fiscal_country_code, _partner_country_code, raw_vat, valid_rnc = company._l10n_do_tax_unit_rnc_info()
        rnc_digits = valid_rnc or re.sub(r"\D", "", raw_vat or "")
        if require_full_access:
            if fiscal_country_code != "DO":
                raise UserError(self.env._("DGII declarations apply only to companies in the Dominican Republic."))
            if len(rnc_digits) not in (9, 11):
                raise UserError(self.env._("Enter a valid RNC or cédula on the Tax Filing Unit company first."))
        if require_full_access:
            unit_ids = active_ids + archived_ids
        else:
            unit_ids = [cid for cid in active_ids if cid in self.env.companies.ids] + archived_ids
            if not unit_ids:
                unit_ids = [company.id]
        anchor_company = self.env["res.company"].browse(anchor_id)
        unit_companies = self.env["res.company"].with_context(active_test=False).browse(unit_ids)
        return anchor_company, unit_companies, rnc_digits, bool(archived_ids)

    @api.model
    def _annulled_move_ids(self, unit_companies, use_sudo=False):
        NcfNumber = self._model("l10n_do_fiscal.ncf.number", use_sudo)
        rows = NcfNumber.search_fetch(
            [
                ("company_id", "in", unit_companies.ids),
                ("state", "=", "annulled"),
                ("move_id", "!=", False),
            ],
            ["move_id"],
        )
        return {rec.move_id.id for rec in rows}

    @api.model
    def _is_accounting_only_pos_move(self, move):
        checker = getattr(move, "_l10n_do_pos_is_accounting_only", None)
        return bool(checker and checker())

    @api.model
    def _move_prefix(self, move):
        if move.l10n_latam_document_type_id and move.l10n_latam_document_type_id.doc_code_prefix:
            return move.l10n_latam_document_type_id.doc_code_prefix.upper()
        ncf = (move._l10n_do_get_ncf() or "").strip().upper()
        return ncf[:3] if len(ncf) >= 3 and ncf[0] in ("B", "E") else ""

    @api.model
    def _is_matching_contingency_pair(self, orig, repl, annulled_ids=None):
        if not orig or not repl or orig.state != "posted" or repl.state != "posted":
            return False
        if annulled_ids and (orig.id in annulled_ids or repl.id in annulled_ids):
            return False
        if orig.move_type not in ("out_invoice", "out_refund") or repl.move_type != orig.move_type:
            return False
        expected_repl = _CONTINGENCY_TWIN_PREFIX.get(self._move_prefix(orig))
        if not expected_repl or self._move_prefix(repl) != expected_repl:
            return False
        return repl.company_id._l10n_do_tax_unit_anchor_id() == orig.company_id._l10n_do_tax_unit_anchor_id()

    @api.model
    def _has_validated_contingency_replacement(self, move, annulled_ids=None):
        repl = move.l10n_do_contingency_replacement_ecf_id
        if move.l10n_do_contingency_replacement_state != "accepted":
            return False
        if not self._is_matching_contingency_pair(move, repl, annulled_ids=annulled_ids):
            return False
        if move._l10n_do_dgii_report_eligibility()[0] != "include":
            return False
        return repl._l10n_do_dgii_report_eligibility()[0] == "include"

    @api.model
    def _is_contingency_b_move(self, move, annulled_ids=None):
        if not self._move_prefix(move).startswith("B"):
            return False
        return bool(move.l10n_do_contingency_id) or self._has_validated_contingency_replacement(
            move, annulled_ids=annulled_ids
        )

    @api.model
    def _contingency_replacement_ecf_ids(self, unit_companies, annulled_ids=None, use_sudo=False):
        Move = self._model("account.move", use_sudo)
        unit_ids = set(unit_companies.ids)
        base_domain = [
            ("company_id", "in", list(unit_ids)),
            ("state", "=", "posted"),
            ("move_type", "in", ("out_invoice", "out_refund")),
        ]
        if annulled_ids:
            base_domain.append(("id", "not in", list(annulled_ids)))
        originals = Move.search([*base_domain, ("l10n_do_contingency_replacement_ecf_id", "!=", False)])
        ids = {
            orig.l10n_do_contingency_replacement_ecf_id.id
            for orig in originals
            if self._is_matching_contingency_pair(
                orig, orig.l10n_do_contingency_replacement_ecf_id, annulled_ids=annulled_ids
            )
        }
        origin_linked = Move.search([*base_domain, ("l10n_do_contingency_origin_move_id", "!=", False)])
        for repl in origin_linked:
            orig = repl.l10n_do_contingency_origin_move_id
            if orig.company_id.id in unit_ids and self._is_matching_contingency_pair(
                orig, repl, annulled_ids=annulled_ids
            ):
                ids.add(repl.id)
        return ids

    @api.model
    def _unresolved_move_issue(self, move):
        amount_str = move.company_id.currency_id.format(abs(move.amount_total_signed))
        return {
            "level": "danger",
            "code": f"unresolved_ecf_{move.id}",
            "model": "account.move",
            "res_id": move.id,
            "message": self.env._(
                "DGII has not responded yet for document %(move)s (%(amount)s). Wait for its response before filing.",
                move=move.display_name,
                amount=amount_str,
            ),
        }

    @api.model
    def _excluded_move_warning(self, move):
        return {
            "level": "warning",
            "code": f"excluded_ecf_{move.id}",
            "model": "account.move",
            "res_id": move.id,
            "message": self.env._(
                "DGII did not accept document %(move)s, so it was not included.",
                move=move.display_name,
            ),
        }

    @api.model
    def _unresolved_eligibility_issues(self, docs, scope="all"):
        entries = []
        if scope in ("all", "sales"):
            entries.extend(docs.get("unresolved_sales") or ())
        if scope in ("all", "purchases"):
            entries.extend(docs.get("unresolved_purchases") or ())
        return [self._unresolved_move_issue(move) for move, _reason in entries]

    @api.model
    def _excluded_eligibility_warnings(self, docs, scope="all"):
        entries = []
        if scope in ("all", "sales"):
            entries.extend(docs.get("excluded_warning_sales") or ())
        if scope in ("all", "purchases"):
            entries.extend(docs.get("excluded_warning_purchases") or ())
        return [self._excluded_move_warning(move) for move, _reason in entries]

    @api.model
    def _eligible_posted_reversals(self, bill, wh_issues=None, seen_unresolved=None, date_to=None):
        eligible = bill.env["account.move"].browse()
        for rev in bill.reversal_move_ids.filtered(lambda r: r.state == "posted"):
            if date_to and (rev.invoice_date or rev.date) and (rev.invoice_date or rev.date) > date_to:
                continue
            status, _reason = rev._l10n_do_dgii_report_eligibility()
            if status == "include":
                eligible |= rev
            elif status == "unresolved" and wh_issues is not None:
                if seen_unresolved is None or rev.id not in seen_unresolved:
                    if seen_unresolved is not None:
                        seen_unresolved.add(rev.id)
                    wh_issues.append(self._unresolved_move_issue(rev))
        return eligible

    @api.model
    def _stream_cache_key(self, stream_name, unit_companies, date_from, date_to, use_sudo, extra=None):
        return (
            stream_name,
            tuple(sorted(unit_companies.ids)),
            date_from,
            date_to,
            bool(use_sudo),
            bool(self.env.su),
            self.env.uid,
            self.env.lang or "en_US",
            extra,
        )

    @api.model
    def document_stream(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Return posted, eligible, non-annulled documents dated by ``invoice_date`` in ``[date_from, date_to]``."""
        cache_key = None
        if stream_cache is not None:
            cache_key = self._stream_cache_key("doc", unit_companies, date_from, date_to, use_sudo)
            if cache_key in stream_cache:
                return stream_cache[cache_key]
        Move = self._model("account.move", use_sudo)
        annulled_ids = self._annulled_move_ids(unit_companies, use_sudo=use_sudo)
        replacement_ecf_ids = self._contingency_replacement_ecf_ids(
            unit_companies, annulled_ids=annulled_ids, use_sudo=use_sudo
        )
        base_domain = Domain(
            [
                ("company_id", "in", unit_companies.ids),
                ("state", "=", "posted"),
                ("invoice_date", ">=", date_from),
                ("invoice_date", "<=", date_to),
                ("l10n_latam_use_documents", "=", True),
                ("l10n_latam_document_type_id", "!=", False),
            ]
        )
        if annulled_ids:
            base_domain &= Domain("id", "not in", list(annulled_ids))

        sales_raw = Move.search(
            base_domain & Domain("move_type", "in", ("out_invoice", "out_refund")), order="invoice_date, id"
        )
        sales_moves = Move.browse()
        unresolved_sales = []
        excluded_warning_sales = []
        excluded_move_ids = set()
        for move in sales_raw:
            if self._is_accounting_only_pos_move(move):
                continue
            status, reason = move._l10n_do_dgii_report_eligibility()
            if status == "unresolved":
                unresolved_sales.append((move, reason))
                continue
            if status == "exclude":
                excluded_move_ids.add(move.id)
                if reason in _EXCLUDED_WARNING_REASONS:
                    excluded_warning_sales.append((move, reason))
                continue
            if move.id in replacement_ecf_ids:
                continue
            if move._l10n_do_get_ncf():
                sales_moves |= move

        purchase_raw = Move.search(
            base_domain & Domain("move_type", "in", ("in_invoice", "in_refund")), order="invoice_date, id"
        )
        purchase_moves = Move.browse()
        unresolved_purchases = []
        excluded_warning_purchases = []
        for move in purchase_raw:
            if self._is_accounting_only_pos_move(move):
                continue
            status, reason = move._l10n_do_dgii_report_eligibility()
            if status == "unresolved":
                unresolved_purchases.append((move, reason))
                continue
            if status == "exclude":
                excluded_move_ids.add(move.id)
                if reason in _EXCLUDED_WARNING_REASONS:
                    excluded_warning_purchases.append((move, reason))
                continue
            if move._l10n_do_get_ncf() or move.l10n_latam_document_number:
                purchase_moves |= move

        non_doc_domain = Domain(
            [
                ("company_id", "in", unit_companies.ids),
                ("state", "=", "posted"),
                ("move_type", "in", ("in_invoice", "in_refund")),
                ("invoice_date", ">=", date_from),
                ("invoice_date", "<=", date_to),
                ("l10n_latam_use_documents", "=", False),
            ]
        )
        if annulled_ids:
            non_doc_domain &= Domain("id", "not in", list(annulled_ids))
        non_document_purchase_moves = Move.search(non_doc_domain, order="invoice_date, id").filtered(
            lambda m: not self._is_accounting_only_pos_move(m) and m._l10n_do_dgii_report_eligibility()[0] == "include"
        )

        b02_consumer_moves = sales_moves.filtered(
            lambda m: m.move_type == "out_invoice" and not m.debit_origin_id and self._move_prefix(m) == "B02"
        )
        accepted_e32_moves = sales_moves.filtered(
            lambda m: m.move_type == "out_invoice" and not m.debit_origin_id and self._move_prefix(m) == "E32"
        )
        art_338_cn_moves = sales_moves.filtered(
            lambda m: m.move_type == "out_refund" and m._l10n_do_fiscal_is_credit_note_over_30_days()
        )
        anchor = (unit_companies[:1] or self.env.company)._l10n_do_tax_unit_company().sudo()
        ecf_only_from = anchor.l10n_do_effective_ecf_only_from
        ordinary_b_sales = sales_moves.filtered(
            lambda m: (
                self._move_prefix(m).startswith("B") and not self._is_contingency_b_move(m, annulled_ids=annulled_ids)
            )
        )
        if ecf_only_from:
            all_e_sales_only = ecf_only_from <= date_from and not ordinary_b_sales
        else:
            all_e_sales_only = (bool(anchor.l10n_do_dgii_electronic_issuer) and not ordinary_b_sales) or (
                bool(sales_moves)
                and not ordinary_b_sales
                and all(
                    self._move_prefix(m).startswith("E") or self._is_contingency_b_move(m, annulled_ids=annulled_ids)
                    for m in sales_moves
                )
            )
        result = {
            "sales_moves": sales_moves,
            "purchase_moves": purchase_moves,
            "b02_consumer_moves": b02_consumer_moves,
            "accepted_e32_moves": accepted_e32_moves,
            "art_338_cn_moves": art_338_cn_moves,
            "all_e_sales_only": all_e_sales_only,
            "unresolved_sales": unresolved_sales,
            "unresolved_purchases": unresolved_purchases,
            "excluded_warning_sales": excluded_warning_sales,
            "excluded_warning_purchases": excluded_warning_purchases,
            "excluded_move_ids": excluded_move_ids,
            "contingency_replacement_ecf_ids": replacement_ecf_ids,
            "non_document_purchase_moves": non_document_purchase_moves,
        }
        if cache_key is not None:
            stream_cache[cache_key] = result
        return result

    # ------------------------------------------------------------------
    # Tag reading (strictly via tax_tag_ids)
    # ------------------------------------------------------------------

    @api.model
    def move_tag_amounts(self, moves):
        """Return ``{move_id: {tag_name_en: signed_balance}}`` across posted ``moves``."""
        result = {}
        if not moves:
            return result
        for move in moves:
            per_tag = defaultdict(float)
            currency = move.company_id.currency_id
            for line in move.line_ids:
                if not line.tax_tag_ids:
                    continue
                for tag in line.tax_tag_ids:
                    name = tag.with_context(lang="en_US").name
                    if name:
                        per_tag[name] += line.balance
            result[move.id] = {name: currency.round(amt) for name, amt in per_tag.items()}
        return result

    @api.model
    def _aml_tag_names(self, line):
        if not line.tax_tag_ids:
            return set()
        return {tag.with_context(lang="en_US").name for tag in line.tax_tag_ids if tag.with_context(lang="en_US").name}

    @api.model
    def _parse_tag_formula(self, formula):
        terms = []
        cleaned = (formula or "").strip()
        if not cleaned:
            return terms
        for match in _TAG_EXPR_TERM_RE.finditer(cleaned):
            sign = -1.0 if match.group(1) == "-" else 1.0
            tag_name = match.group(2).strip()
            if tag_name:
                terms.append((sign, tag_name))
        return terms

    @api.model
    def _accumulate_tagged_lines(self, lines, terms, totals_by_term):
        """Accumulate line balances per formula term, counting each journal item at most once per term."""
        for line in lines:
            if not line.tax_tag_ids:
                continue
            line_tags = self._aml_tag_names(line)
            if not line_tags:
                continue
            for idx, (_sign, tag_name) in enumerate(terms):
                alias_set = set(CONCEPT_TAG_ALIASES.get(tag_name, (tag_name,)))
                if line_tags & alias_set:
                    totals_by_term[idx] += line.balance

    @api.model
    def tag_sum(
        self,
        unit_companies,
        date_from,
        date_to,
        formula,
        use_sudo=False,
        scope="all",
        exclude_move_ids=None,
        stream_cache=None,
    ):
        """Sum posted ``account.move.line`` balances matching signed ``formula`` (e.g. ``'-base.itbis.18.sale'``).

        Each journal item matches both Phase 2 concept tags and pre-upgrade upstream aliases via
        ``CONCEPT_TAG_ALIASES`` and is counted at most once per formula term.
        Document lines are filtered strictly by ``invoice_date`` (excluding annulled NCFs); payment withholding lines
        are filtered strictly by ``payment.date`` (immune to ``tax_lock_date`` re-dating).
        """
        terms = self._parse_tag_formula(formula)
        if not terms:
            return 0.0
        exclude_ids = set(exclude_move_ids or ())
        totals_by_term = defaultdict(float)

        if scope in ("all", "documents"):
            docs = self.document_stream(
                unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
            )
            doc_moves = docs["sales_moves"] | docs["purchase_moves"]
            if exclude_ids:
                doc_moves = doc_moves.filtered(lambda m: m.id not in exclude_ids)
            self._accumulate_tagged_lines(doc_moves.line_ids, terms, totals_by_term)

        if scope in ("all", "payments"):
            Payment = self._model("account.payment", use_sudo)
            payments = Payment.search(
                [
                    ("company_id", "in", unit_companies.ids),
                    ("move_id.state", "=", "posted"),
                    ("date", ">=", date_from),
                    ("date", "<=", date_to),
                    ("withhold", "!=", "payment"),
                    ("withholding_line_ids", "!=", False),
                ]
            )
            pay_moves = payments.mapped("move_id")
            if exclude_ids:
                pay_moves = pay_moves.filtered(lambda m: m.id not in exclude_ids)
            self._accumulate_tagged_lines(pay_moves.line_ids, terms, totals_by_term)

        total = sum(sign * totals_by_term[idx] for idx, (sign, _tag_name) in enumerate(terms))
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    # ------------------------------------------------------------------
    # Tax kind / classification purely from tax_tag_ids & explicit fields
    # ------------------------------------------------------------------

    @api.model
    def _classify_tax_line_606(self, line):
        """Classify a purchase tax line via concept tags, upstream tags, additional code, or known ITBIS rate."""
        tags = self._aml_tag_names(line)
        tax = line.tax_line_id
        add_code = getattr(tax, "l10n_do_additional_tax_code", False) or ""
        if tags & _WH_ITBIS_PURCHASE_TAGS:
            return "itbis_withheld"
        if tags & _WH_ISR_PURCHASE_TAGS:
            return "isr_withheld"
        if tags & _ITBIS_PROP_PURCHASE_TAGS:
            return "itbis_prop"
        if tags & _ITBIS_COST_PURCHASE_TAGS:
            return "itbis_cost"
        if tags & (_ITBIS_PURCHASE_GOODS_TAGS | _ITBIS_PURCHASE_SERVICES_TAGS | _ITBIS_PURCHASE_IMPORTS_TAGS):
            return "itbis_deductible"
        if (tags & _TIP_PURCHASE_TAGS) or add_code == "001":
            return "tip"
        if (tags & _ISC_PURCHASE_TAGS) or add_code in DO_ISC_ADDITIONAL_TAX_CODES:
            return "isc"
        if (tags & _OTHER_PURCHASE_TAGS) or add_code in {"002", "005"}:
            return "other"
        if tax and tax.is_withholding_tax:
            return (
                "isr_withheld"
                if (tax.l10n_do_isr_type or round(abs(tax.amount), 2) in (1.0, 2.0, 3.0, 5.0, 10.0, 15.0, 27.0, 30.0))
                else "itbis_withheld"
            )
        if tax and not tax.is_withholding_tax and tax.amount_type == "percent":
            if round(abs(tax.amount), 2) in _KNOWN_ITBIS_RATES:
                return "itbis_deductible"
        return "unmapped"

    @api.model
    def _classify_tax_line_607(self, line):
        """Classify a sales tax line via concept tags, upstream tags, additional code, or known ITBIS rate."""
        tags = self._aml_tag_names(line)
        tax = line.tax_line_id
        add_code = getattr(tax, "l10n_do_additional_tax_code", False) or ""
        if tags & _WH_ITBIS_SALE_TAGS:
            return "itbis_withheld"
        if tags & _WH_ISR_SALE_TAGS:
            return "isr_withheld"
        if tags & _ITBIS_SALE_TAGS:
            return "itbis"
        if (tags & _TIP_SALE_TAGS) or add_code == "001":
            return "tip"
        if (tags & _ISC_SALE_TAGS) or add_code in DO_ISC_ADDITIONAL_TAX_CODES:
            return "isc"
        if (tags & _OTHER_SALE_TAGS) or add_code in {"002", "005"}:
            return "other"
        if tax and tax.is_withholding_tax:
            return (
                "isr_withheld"
                if (tax.l10n_do_isr_type or round(abs(tax.amount), 2) in (5.0, 10.0, 15.0))
                else "itbis_withheld"
            )
        if tax and not tax.is_withholding_tax and tax.amount_type == "percent":
            if round(abs(tax.amount), 2) in _KNOWN_ITBIS_RATES:
                return "itbis"
        return "unmapped"

    @api.model
    def _classify_wh_tax_kind(self, tax, tags):
        """Return ``'itbis_withheld'`` or ``'isr_withheld'`` from ``tax_tag_ids`` and explicit tax fields."""
        if tags & _WH_ITBIS_PURCHASE_TAGS or tags & _WH_ITBIS_SALE_TAGS:
            return "itbis_withheld"
        if tags & _WH_ISR_PURCHASE_TAGS or tags & _WH_ISR_SALE_TAGS:
            return "isr_withheld"
        if tax.l10n_do_isr_type:
            return "isr_withheld"
        if tax.l10n_do_exempt_ng0226 or "itbis" in (tax.name or "").lower():
            return "itbis_withheld"
        if abs(tax.amount) in (5.4, 13.5, 16.0, 18.0):
            return "itbis_withheld"
        return "isr_withheld"

    @api.model
    def _sales_tax_amounts(self, move):
        """Return positive-for-charged sales tax buckets and ``unmapped_taxes`` on ``move`` in company currency."""
        sign = -1 if move.move_type == "out_invoice" else 1
        totals = defaultdict(float)
        unmapped = []
        seen_unmapped = set()
        for line in move.line_ids.filtered("tax_line_id"):
            if self._aml_tag_names(line) & _WH_ITBIS_CARD_TAGS:
                continue
            bucket = self._classify_tax_line_607(line)
            if bucket == "unmapped":
                tax = line.tax_line_id
                if tax and tax.id not in seen_unmapped:
                    seen_unmapped.add(tax.id)
                    unmapped.append((move, tax))
                continue
            totals[bucket] += sign * line.balance
        currency = move.company_id.currency_id
        amounts = {kind: currency.round(totals[kind]) for kind in ("itbis", "tip", "isc", "other")}
        for kind in ("itbis_withheld", "isr_withheld"):
            amounts[kind] = currency.round(-totals[kind])
        amounts["invoice_withheld"] = any(amounts[kind] for kind in ("itbis_withheld", "isr_withheld"))
        amounts["unmapped_taxes"] = unmapped
        return amounts

    @api.model
    def _purchase_tax_amounts(self, move):
        """Return positive-for-charged purchase tax buckets and ``unmapped_taxes`` on ``move`` in company currency."""
        sign = 1 if move.move_type == "in_invoice" else -1
        totals = defaultdict(float)
        unmapped = []
        seen_unmapped = set()
        for line in move.line_ids.filtered("tax_line_id"):
            bucket = self._classify_tax_line_606(line)
            if bucket == "unmapped":
                tax = line.tax_line_id
                if tax and tax.id not in seen_unmapped:
                    seen_unmapped.add(tax.id)
                    unmapped.append((move, tax))
                continue
            totals[bucket] += sign * line.balance
        currency = move.company_id.currency_id
        itbis_deductible = currency.round(totals["itbis_deductible"])
        itbis_cost = currency.round(totals["itbis_cost"])
        itbis_prop = currency.round(totals["itbis_prop"])
        itbis_invoiced = currency.round(itbis_deductible + itbis_cost + itbis_prop)
        itbis_advance = currency.round(max(0.0, itbis_invoiced - itbis_cost))
        return {
            "itbis_deductible": itbis_deductible,
            "itbis_cost": itbis_cost,
            "itbis_prop": itbis_prop,
            "itbis_invoiced": itbis_invoiced,
            "itbis_advance": itbis_advance,
            "isc": currency.round(totals["isc"]),
            "other": currency.round(totals["other"]),
            "tip": currency.round(totals["tip"]),
            "itbis_withheld": currency.round(-totals["itbis_withheld"]),
            "isr_withheld": currency.round(-totals["isr_withheld"]),
            "unmapped_taxes": unmapped,
        }

    # ------------------------------------------------------------------
    # Settlements and payment forms (cutoff <= date_to)
    # ------------------------------------------------------------------

    @api.model
    def _settlements(self, move, date_to):
        """Return ``[(counterpart_line, dop_amount, direct)]`` settled on ``move`` with ``line.date <= date_to``."""
        partials, _exchange_moves = move._get_reconciled_invoices_partials()
        cause = {partial.exchange_move_id: line for partial, _amount, line in partials if partial.exchange_move_id}
        settlements = []
        for partial, _amount, line in partials:
            direct = line.move_id not in cause
            resolved_line = line if direct else cause[line.move_id]
            eff_date = resolved_line.payment_id.date if resolved_line.payment_id else resolved_line.date
            if eff_date and eff_date <= date_to:
                settlements.append((resolved_line, partial.amount, direct))
        return settlements

    @api.model
    def _settlement_payment_form(self, line):
        if line.move_id.is_invoice(include_receipts=True):
            return "other"
        if line.payment_id:
            source = line.payment_id
        elif pos_payments := getattr(line.move_id, "pos_payment_ids", False):
            source = pos_payments[0]
        else:
            source = line.statement_line_id or line.move_id
        return resolve_payment_form(source) or "other"

    @api.model
    def resolve_607_payment_forms(self, move, date_to):
        """Resolve Format 607 columns 17..23 (gross tender buckets) with settlement cutoff ``<= date_to``."""
        currency = move.company_id.currency_id
        forms = dict.fromkeys(_PAYMENT_FORM_COLUMNS, 0.0)
        if move.move_type == "out_refund":
            return forms
        amounts = self._sales_tax_amounts(move)
        untaxed = currency.round(abs(move.amount_untaxed_signed))
        gross_total = currency.round(untaxed + amounts["itbis"] + amounts["isc"] + amounts["other"] + amounts["tip"])
        total = currency.round(abs(move.amount_total_signed))
        settlements = self._settlements(move, date_to)
        for line, amount, direct in settlements:
            retained = 0.0
            if (
                direct
                and line.payment_id
                and line.payment_id.withhold != "payment"
                and line.payment_id.withholding_line_ids
            ):
                matched = line.matched_debit_ids | line.matched_credit_ids
                share = amount / (sum(matched.mapped("amount")) or amount)
                for wh in line.payment_id.withholding_line_ids:
                    retained += (
                        line.payment_id.currency_id._convert(
                            wh.amount, move.company_id.currency_id, move.company_id, line.payment_id.date
                        )
                        * share
                    )
            col = to_607_column(self._settlement_payment_form(line))
            forms[col] += amount - retained
            forms["other"] += retained
        paid_net = sum(amount for _line, amount, _direct in settlements)
        real_payment_settlements = [
            (line, amount, direct)
            for line, amount, direct in settlements
            if not line.move_id.is_invoice(include_receipts=True)
        ]
        if real_payment_settlements and amounts["invoice_withheld"] and not currency.compare_amounts(total, paid_net):
            forms["other"] += amounts["itbis_withheld"] + amounts["isr_withheld"]
        forms["credit"] += max(gross_total - sum(forms.values()), 0.0)
        return {col: currency.round(val) for col, val in forms.items()}

    @api.model
    def resolve_606_payment_type(self, move, date_to):
        """Resolve Format 606 column 23 (``'01'..'07'``) with settlement cutoff ``<= date_to``."""
        if move.move_type == "in_refund":
            return "06"
        currency = move.company_id.currency_id
        total = currency.round(abs(move.amount_total_signed))
        settlements = self._settlements(move, date_to)
        if not settlements:
            return "04"
        paid_net = currency.round(sum(amount for _line, amount, _direct in settlements))
        if currency.compare_amounts(paid_net, 0.0) <= 0:
            return "04"
        distinct_forms = set()
        for line, _amount, _direct in settlements:
            if line.move_id.is_invoice(include_receipts=True):
                distinct_forms.add("credit_note")
            else:
                distinct_forms.add(self._settlement_payment_form(line))
        has_credit_remainder = currency.compare_amounts(total - paid_net, 0.0) > 0
        if has_credit_remainder or len(distinct_forms) > 1:
            return "07"
        only_form = next(iter(distinct_forms))
        return to_606_code(only_form) or "07"

    # ------------------------------------------------------------------
    # Withholding Stream (keyed strictly on payment.date; weighted attribution)
    # ------------------------------------------------------------------

    @api.model
    def _payment_reconciled_moves(
        self, payment, move_types, unit_company_ids, annulled_move_ids, replacement_ecf_ids=None
    ):
        """Return ``(eligible_moves, reconciled_amounts, dropped_moves)`` for ``payment``."""
        account_types = ("liability_payable",) if payment.payment_type == "outbound" else ("asset_receivable",)
        reconciled_amounts = defaultdict(float)
        moves = payment.env["account.move"].browse()
        dropped_by_id = {}
        skip_ids = replacement_ecf_ids or set()
        pay_lines = payment.move_id.line_ids.filtered(lambda aml: aml.account_id.account_type in account_types)
        for line in pay_lines:
            for partial in line.matched_debit_ids | line.matched_credit_ids:
                counterpart_line = partial.debit_move_id + partial.credit_move_id - line
                cmove = counterpart_line.move_id
                if (
                    cmove.company_id.id not in unit_company_ids
                    or cmove.state != "posted"
                    or cmove.move_type not in move_types
                    or cmove.id in annulled_move_ids
                ):
                    continue
                status, reason = cmove._l10n_do_dgii_report_eligibility()
                if status != "include" or cmove.id in skip_ids:
                    eff_status = status if status != "include" else "exclude"
                    eff_reason = reason if status != "include" else "contingency_replacement"
                    prev = dropped_by_id.get(cmove.id)
                    if prev:
                        dropped_by_id[cmove.id] = (cmove, eff_status, eff_reason, prev[3] + partial.amount)
                    else:
                        dropped_by_id[cmove.id] = (cmove, eff_status, eff_reason, partial.amount)
                    continue
                moves |= cmove
                reconciled_amounts[cmove.id] += partial.amount
        return moves, reconciled_amounts, list(dropped_by_id.values())

    @api.model
    def _net_bill_amounts(self, bill, wh_issues=None, seen_unresolved=None, credits=None, date_to=None):
        """Return ``(net_untaxed, net_total)`` for ``bill`` after subtracting eligible posted credit notes."""
        currency = bill.company_id.currency_id
        if credits is None:
            credits = self._eligible_posted_reversals(
                bill, wh_issues=wh_issues, seen_unresolved=seen_unresolved, date_to=date_to
            )
        net_untaxed = currency.round(
            abs(bill.amount_untaxed_signed) - sum(abs(c.amount_untaxed_signed) for c in credits)
        )
        net_total = currency.round(abs(bill.amount_total_signed) - sum(abs(c.amount_total_signed) for c in credits))
        return net_untaxed, net_total

    @api.model
    def _net_bill_itbis(self, bill, date_to=None, wh_issues=None, seen_unresolved=None, credits=None):
        """Return ITBIS charged on ``bill`` net of eligible posted credit notes up to ``date_to``."""
        currency = bill.company_id.currency_id
        if credits is None:
            credits = self._eligible_posted_reversals(
                bill, wh_issues=wh_issues, seen_unresolved=seen_unresolved, date_to=date_to
            )
        gross_itbis = abs((self._purchase_tax_amounts(bill) or {}).get("itbis_invoiced") or 0.0)
        credit_itbis = sum(
            abs((self._purchase_tax_amounts(credit) or {}).get("itbis_invoiced") or 0.0)
            for credit in credits
        )
        return max(0.0, currency.round(gross_itbis - credit_itbis))

    @api.model
    def _bill_payment_settlements_dop(self, bill, date_to):
        """Sum non-invoice payment settlements applied to ``bill`` up to ``date_to``."""
        currency = bill.company_id.currency_id
        return currency.round(
            sum(
                amt
                for line, amt, _direct in self._settlements(bill, date_to)
                if not line.move_id.is_invoice(include_receipts=True)
            )
        )

    @api.model
    def _move_itbis_invoiced_in_currency(self, move, target_currency):
        """Return positive ITBIS charged on ``move`` in ``target_currency``."""
        if move.currency_id == target_currency:
            sign = 1 if move.move_type == "in_invoice" else -1
            total = sum(
                sign * line.amount_currency
                for line in move.line_ids.filtered("tax_line_id")
                if self._classify_tax_line_606(line) in ("itbis_deductible", "itbis_cost", "itbis_prop")
            )
            return target_currency.round(abs(total))
        dop_itbis = abs((self._purchase_tax_amounts(move) or {}).get("itbis_invoiced") or 0.0)
        return move.company_id.currency_id._convert(
            dop_itbis, target_currency, move.company_id, move.invoice_date or move.date
        )

    @api.model
    def _net_bill_itbis_in_currency(self, bill, date_to=None, wh_issues=None, seen_unresolved=None, credits=None):
        """Return ITBIS charged on ``bill`` net of eligible credits up to ``date_to`` in ``bill.currency_id``."""
        if not bill.currency_id or bill.currency_id == bill.company_id.currency_id:
            return self._net_bill_itbis(
                bill, date_to=date_to, wh_issues=wh_issues, seen_unresolved=seen_unresolved, credits=credits
            )
        target_currency = bill.currency_id
        if credits is None:
            credits = self._eligible_posted_reversals(
                bill, wh_issues=wh_issues, seen_unresolved=seen_unresolved, date_to=date_to
            )
        gross_itbis = self._move_itbis_invoiced_in_currency(bill, target_currency)
        credit_itbis = sum(self._move_itbis_invoiced_in_currency(credit, target_currency) for credit in credits)
        return max(0.0, target_currency.round(gross_itbis - credit_itbis))

    @api.model
    def _net_bill_total_in_currency(self, bill, date_to=None, wh_issues=None, seen_unresolved=None, credits=None):
        """Return total of ``bill`` net of eligible credits up to ``date_to`` in ``bill.currency_id``."""
        if not bill.currency_id or bill.currency_id == bill.company_id.currency_id:
            return abs(
                self._net_bill_amounts(
                    bill, wh_issues=wh_issues, seen_unresolved=seen_unresolved, date_to=date_to
                )[1]
            )
        target_currency = bill.currency_id
        if credits is None:
            credits = self._eligible_posted_reversals(
                bill, wh_issues=wh_issues, seen_unresolved=seen_unresolved, date_to=date_to
            )
        gross_total = abs(bill.amount_total_in_currency_signed)
        credit_total = 0.0
        for credit in credits:
            if credit.currency_id == target_currency:
                credit_total += abs(credit.amount_total_in_currency_signed)
            else:
                credit_total += credit.company_id.currency_id._convert(
                    abs(credit.amount_total_signed),
                    target_currency,
                    credit.company_id,
                    credit.invoice_date or credit.date,
                )
        return max(0.0, target_currency.round(gross_total - credit_total))

    @api.model
    def _bill_payment_settlements_in_currency(self, bill, date_to):
        """Sum non-invoice payment settlements applied to ``bill`` up to ``date_to`` in ``bill.currency_id``."""
        if not bill.currency_id or bill.currency_id == bill.company_id.currency_id:
            return self._bill_payment_settlements_dop(bill, date_to)
        target_currency = bill.currency_id
        partials, _exchange_moves = bill._get_reconciled_invoices_partials()
        cause = {partial.exchange_move_id: line for partial, _amount, line in partials if partial.exchange_move_id}
        total = 0.0
        for partial, _amount, line in partials:
            if line.move_id in cause:
                continue
            if line.move_id.is_invoice(include_receipts=True):
                continue
            eff_date = line.payment_id.date if line.payment_id else line.date
            if eff_date and eff_date <= date_to:
                amt = (
                    partial.credit_amount_currency
                    if partial.credit_move_id.move_id == bill
                    else partial.debit_amount_currency
                )
                total += abs(amt)
        return target_currency.round(total)

    @api.model
    def _bill_itbis_withheld_up_to(self, bill, date_to, use_sudo=False, in_bill_currency=False):
        """Return cumulative ITBIS withheld on ``bill`` from direct lines and outbound payments up to ``date_to``."""
        if not bill or not date_to:
            return 0.0
        currency = bill.company_id.currency_id
        target_currency = (
            bill.currency_id
            if (in_bill_currency and bill.currency_id and bill.currency_id != currency)
            else currency
        )
        use_bill_curr = target_currency != currency
        total = 0.0
        credits = self._eligible_posted_reversals(bill, date_to=date_to)
        for move in bill | credits:
            m_date = move.invoice_date or move.date
            if m_date and m_date > date_to:
                continue
            for line in move.line_ids.filtered("tax_line_id"):
                tax = line.tax_line_id
                if tax.is_withholding_tax:
                    continue
                tags = self._aml_tag_names(line)
                if tags & _WH_ITBIS_PURCHASE_TAGS:
                    if use_bill_curr:
                        if move.currency_id == target_currency:
                            total += target_currency.round(-line.amount_currency)
                        else:
                            total += currency._convert(-line.balance, target_currency, bill.company_id, m_date)
                    else:
                        total += currency.round(-line.balance)
        unit_companies = bill.company_id._l10n_do_tax_unit_companies()
        unit_company_ids = set(unit_companies.ids)
        annulled_ids = self._annulled_move_ids(unit_companies, use_sudo=use_sudo)
        replacement_ecf_ids = self._contingency_replacement_ecf_ids(
            unit_companies, annulled_ids=annulled_ids, use_sudo=use_sudo
        )
        seen_payments = set()
        for line, _amt, _direct in self._settlements(bill, date_to):
            payment = line.payment_id
            if (
                not payment
                or payment.id in seen_payments
                or payment.payment_type != "outbound"
                or payment.move_id.state != "posted"
                or not payment.date
                or payment.date > date_to
                or payment.withhold == "payment"
                or not payment.withholding_line_ids
            ):
                continue
            seen_payments.add(payment.id)
            p_bills, reconciled_amounts, dropped_moves = self._payment_reconciled_moves(
                payment,
                ("in_invoice", "in_refund"),
                unit_company_ids,
                annulled_ids,
                replacement_ecf_ids=replacement_ecf_ids,
            )
            eligible_bills = p_bills.filtered(
                lambda b: self._is_net_positive_foreign_voucher(b)
            )
            ordered_bill_ids = [b.id for b in eligible_bills]
            bill_by_id = {b.id: b for b in eligible_bills}
            dropped_by_id = {dmove.id: (dmove, damt) for dmove, _ds, _dr, damt in dropped_moves}
            all_ordered_ids = ordered_bill_ids + list(dropped_by_id)
            all_bill_by_id = {**bill_by_id, **{bid: pair[0] for bid, pair in dropped_by_id.items()}}
            all_reconciled = {**reconciled_amounts, **{bid: pair[1] for bid, pair in dropped_by_id.items()}}
            if bill.id not in bill_by_id:
                continue
            p_currency = payment.company_id.currency_id
            for wh_entry in self._extract_payment_wh_tax_entries(payment):
                tax = wh_entry["tax"]
                tax_tags = wh_entry["tax_tags"]
                if not (tax_tags & (_WH_ITBIS_PURCHASE_TAGS | _WH_ISR_PURCHASE_TAGS)):
                    continue
                if self._classify_wh_tax_kind(tax, tax_tags) != "itbis_withheld":
                    continue
                tax_weights = {}
                for bid in all_ordered_ids:
                    w_tax, _w_base = self._bill_eligible_tax_weight(
                        all_bill_by_id[bid], tax, payment.date, target_currency=payment.currency_id
                    )
                    tax_weights[bid] = w_tax
                if sum(tax_weights.values()) <= 0.0:
                    tax_weights = {
                        bid: (
                            0.0
                            if tax.l10n_do_exempt_ng0226
                            and all_bill_by_id[bid]._l10n_do_fiscal_is_ng0226_exempt(payment_date=payment.date)
                            else all_reconciled.get(bid, 0.0)
                        )
                        for bid in all_ordered_ids
                    }
                if use_bill_curr and payment.currency_id == target_currency:
                    alloc_tax_curr = self._allocate_by_weights(
                        wh_entry["tax_amount_currency"], all_ordered_ids, tax_weights, target_currency
                    )
                    total += alloc_tax_curr.get(bill.id, 0.0)
                else:
                    alloc_tax = self._allocate_by_weights(
                        wh_entry["tax_amount"], all_ordered_ids, tax_weights, p_currency
                    )
                    amt = alloc_tax.get(bill.id, 0.0)
                    if use_bill_curr:
                        total += p_currency._convert(amt, target_currency, bill.company_id, payment.date)
                    else:
                        total += amt
        return max(0.0, target_currency.round(total))

    @api.model
    def _is_net_positive_foreign_voucher(self, bill, wh_issues=None, seen_unresolved=None):
        """Exclude B17/E47 only when eligible linked posted credit notes reduce net untaxed or total to <= 0."""
        prefix = self._move_prefix(bill)
        if prefix not in FOREIGN_VOUCHER_PREFIXES:
            return True
        currency = bill.company_id.currency_id
        net_untaxed, net_total = self._net_bill_amounts(bill, wh_issues=wh_issues, seen_unresolved=seen_unresolved)
        return currency.compare_amounts(net_untaxed, 0.0) > 0 and currency.compare_amounts(net_total, 0.0) > 0

    @api.model
    def _is_foreign_609_bill(self, bill):
        if bill.move_type != "in_invoice":
            return False
        prefix = self._move_prefix(bill)
        if prefix in FOREIGN_VOUCHER_PREFIXES:
            return True
        if getattr(bill, "l10n_do_is_foreign_609", False):
            return True
        if prefix.startswith(_DOMESTIC_NON_FOREIGN_PREFIXES):
            return False
        return bool(bill.commercial_partner_id._l10n_do_is_foreign_buyer())

    @api.model
    def _bill_eligible_tax_weight(
        self, bill, tax, payment_date, wh_issues=None, seen_unresolved=None, target_currency=None
    ):
        """Return ``(eligible_tax_amount, eligible_base_amount)`` for ``tax`` on ``bill`` at ``payment_date``.

        Weights are converted to ``target_currency`` (defaulting to company currency) at ``payment_date``
        so grouped payments across bills issued at different historical FX rates allocate consistently.
        Exempt ``E31`` bills under NG 02-2026 return ``(0.0, 0.0)`` for ``l10n_do_exempt_ng0226`` taxes.
        """
        if tax.l10n_do_exempt_ng0226 and bill._l10n_do_fiscal_is_ng0226_exempt(payment_date=payment_date):
            return 0.0, 0.0
        documents = bill | self._eligible_posted_reversals(
            bill,
            wh_issues=wh_issues,
            seen_unresolved=seen_unresolved,
            date_to=payment_date,
        )
        weight_currency = target_currency or bill.company_id.currency_id
        tax_sum = 0.0
        base_sum = 0.0
        WithholdingLine = bill.env["account.withholding.line"]
        Currency = bill.env["res.currency"]
        for doc in documents:
            sign = 1.0 if doc == bill else -1.0
            base_lines, _tax_lines = doc._get_rounded_base_and_tax_lines()
            commands = WithholdingLine._prepare_withholding_lines_commands(base_lines, bill.company_id)
            for _cmd, _rid, vals in commands:
                if vals["tax_id"] != tax.id:
                    continue
                src_curr = (
                    Currency.browse(vals["source_currency_id"])
                    if vals.get("source_currency_id")
                    else doc.currency_id
                )
                src_tax = vals.get("source_tax_amount_currency")
                src_base = vals.get("source_base_amount_currency")
                if src_curr and src_tax is not None and src_base is not None:
                    if src_curr == weight_currency:
                        tax_sum += sign * src_tax
                        base_sum += sign * src_base
                    else:
                        tax_sum += sign * src_curr._convert(
                            src_tax, weight_currency, bill.company_id, payment_date, round=False
                        )
                        base_sum += sign * src_curr._convert(
                            src_base, weight_currency, bill.company_id, payment_date, round=False
                        )
                else:
                    tax_sum += sign * vals["source_tax_amount"]
                    base_sum += sign * vals["source_base_amount"]
        return max(weight_currency.round(tax_sum), 0.0), max(weight_currency.round(base_sum), 0.0)

    @api.model
    def _allocate_by_weights(self, total_amount, ordered_ids, weights, currency):
        """Proportionally allocate ``total_amount`` across ``ordered_ids`` without penny drift."""
        total_weight = sum(weights.get(bid, 0.0) for bid in ordered_ids)
        if not ordered_ids or currency.is_zero(total_amount) or total_weight <= 0.0:
            return {bid: 0.0 for bid in ordered_ids}
        allocated = {}
        nonzero_ids = [bid for bid in ordered_ids if weights.get(bid, 0.0) > 0.0]
        running = 0.0
        for idx, bid in enumerate(nonzero_ids):
            if idx == len(nonzero_ids) - 1:
                allocated[bid] = currency.round(total_amount - running)
            else:
                share = currency.round(total_amount * (weights[bid] / total_weight))
                allocated[bid] = share
                running = currency.round(running + share)
        for bid in ordered_ids:
            allocated.setdefault(bid, 0.0)
        return allocated

    @api.model
    def _resolve_ir17_box_for_tax(self, tax, tags):
        if tags & {"tax.wh.isr.treaty_es", "tax.wh.isr.treaty_ca"}:
            return "26"
        for tag, box in _WH_ISR_TAG_TO_IR17_BOX.items():
            if tag in tags:
                return box
        if "tax.wh.isr.other_services" in tags or "tax.isr.purchase" in tags:
            if abs(tax.amount) == 2.0:
                return "04"
            if tax.l10n_do_isr_type == "4":
                return "17"
            if tax.l10n_do_isr_type == "2":
                return "18"
            if tax.l10n_do_isr_type == "1":
                return "01"
            if tax.l10n_do_isr_type == "3":
                return "05"
            return "18"
        return "18"

    @api.model
    def _extract_payment_wh_tax_entries(self, payment):
        """Extract posted ``WH Tax`` and ``WH Base Counterpart`` DOP totals from ``payment.move_id``."""
        currency = payment.company_id.currency_id
        tax_totals = defaultdict(float)
        tax_totals_currency = defaultdict(float)
        base_totals = defaultdict(float)
        tax_tags_map = defaultdict(set)
        base_tags_map = defaultdict(set)
        sign = -1.0 if payment.payment_type == "outbound" else 1.0

        for line in payment.move_id.line_ids:
            if line.tax_line_id and line.tax_line_id.is_withholding_tax:
                tid = line.tax_line_id.id
                tax_totals[tid] += sign * line.balance
                if line.currency_id == payment.currency_id:
                    tax_totals_currency[tid] += sign * line.amount_currency
                else:
                    tax_totals_currency[tid] += currency._convert(
                        sign * line.balance, payment.currency_id, payment.company_id, payment.date, round=False
                    )
                tax_tags_map[tid] |= self._aml_tag_names(line)
            elif line.tax_ids and line.tax_tag_ids:
                for tax in line.tax_ids.filtered("is_withholding_tax"):
                    tid = tax.id
                    # WH Base Counterpart AML balance carries -sign relative to WH Tax balance
                    # (positive on outbound payments, negative on inbound payments).
                    base_totals[tid] += -sign * line.balance
                    base_tags_map[tid] |= self._aml_tag_names(line)

        if not tax_totals and payment.withholding_line_ids:
            for wh in payment.withholding_line_ids:
                tid = wh.tax_id.id
                tax_totals[tid] += payment.currency_id._convert(wh.amount, currency, payment.company_id, payment.date)
                tax_totals_currency[tid] += wh.amount
                base_totals[tid] += payment.currency_id._convert(
                    wh.base_amount, currency, payment.company_id, payment.date
                )
                for rep in wh.tax_id.repartition_line_ids:
                    names = {t.with_context(lang="en_US").name for t in rep.tag_ids}
                    if rep.repartition_type == "tax":
                        tax_tags_map[tid] |= names
                    else:
                        base_tags_map[tid] |= names

        entries = []
        for tid, tax_amt in tax_totals.items():
            tax_tags = tax_tags_map.get(tid, set())
            if tax_tags & _WH_ITBIS_CARD_TAGS:
                continue
            tax = payment.env["account.tax"].browse(tid)
            entries.append(
                {
                    "tax": tax,
                    "tax_amount": currency.round(tax_amt),
                    "tax_amount_currency": payment.currency_id.round(tax_totals_currency.get(tid, 0.0)),
                    "base_amount": currency.round(base_totals.get(tid, 0.0)),
                    "tax_tags": tax_tags,
                    "base_tags": base_tags_map.get(tid, set()),
                }
            )
        return entries

    @api.model
    def withholding_stream(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Return all withholding events keyed strictly on ``payment.date`` inside ``[date_from, date_to]``."""
        cache_key = None
        if stream_cache is not None:
            cache_key = self._stream_cache_key("wh", unit_companies, date_from, date_to, use_sudo)
            if cache_key in stream_cache:
                return stream_cache[cache_key]
        unit_company_ids = set(unit_companies.ids)
        annulled_ids = self._annulled_move_ids(unit_companies, use_sudo=use_sudo)
        replacement_ecf_ids = self._contingency_replacement_ecf_ids(
            unit_companies, annulled_ids=annulled_ids, use_sudo=use_sudo
        )
        Payment = self._model("account.payment", use_sudo)
        Move = self._model("account.move", use_sudo)

        bill_withholdings = {}
        invoice_withholdings = {}
        prior_month_606_bill_ids = set()
        prior_month_607_inv_ids = set()
        foreign_events_by_bill = {}
        ir6_rows = []
        ir6_direct_agg = {}
        ir17_boxes = defaultdict(float)
        r9c_boxes = defaultdict(float)
        it1_section_a = defaultdict(float)
        supplier_agg = {}
        wh_issues = []
        unresolved_609_issues = []
        seen_unresolved_ids = set()
        seen_excluded_ids = set()
        seen_609_issue_codes = set()

        def _ensure_bill_entry(bill, pay_date, update_date=True):
            entry = bill_withholdings.setdefault(
                bill.id,
                {
                    "itbis_withheld": 0.0,
                    "isr_withheld": 0.0,
                    "isr_type": "",
                    "payment_date": pay_date if update_date else False,
                    "per_tax": [],
                },
            )
            if update_date and pay_date and (not entry["payment_date"] or pay_date > entry["payment_date"]):
                entry["payment_date"] = pay_date
            return entry

        def _accumulate_it1_section_a(kind, base_tags, tax_tags, base_amt, tax_amt, tax=None):
            if kind != "itbis_withheld":
                return
            matched_base_box = False
            for btag, it1_box in _WH_ITBIS_BASE_TO_IT1_BOX.items():
                if btag in base_tags:
                    it1_section_a[it1_box] += base_amt
                    matched_base_box = True
            if not matched_base_box:
                matched_tax_box = False
                for ttag, (it1_box, rate) in _WH_ITBIS_TAX_TO_IT1_BOX.items():
                    if ttag in tax_tags and rate:
                        it1_section_a[it1_box] += tax_amt / rate
                        matched_tax_box = True
                if not matched_tax_box and "A.50" in tax_tags and tax:
                    rate = round(abs(tax.amount), 2)
                    if abs(rate - 5.4) < 0.01:
                        it1_section_a["IT1_43"] += tax_amt / 0.054
                    elif abs(rate - 18.0) < 0.01:
                        it1_section_a["IT1_39"] += tax_amt / 0.18
                    elif abs(rate - 16.0) < 0.01:
                        it1_section_a["IT1_48"] += tax_amt / 0.16

        def _record_supplier(
            partner,
            bill,
            kind,
            base_amt,
            itbis_amt,
            isr_amt,
            event_date,
            concept="",
            paid_amt=0.0,
            payment_id=False,
            source_move_id=False,
        ):
            if not partner:
                return
            comm = partner.commercial_partner_id
            agg = supplier_agg.setdefault(
                comm.id,
                {
                    "partner_id": comm.id,
                    "partner_name": comm.name or "",
                    "partner_tax_id": comm._l10n_do_valid_domestic_tax_id() or comm.vat or "",
                    "bill_ids": set(),
                    "itbis_base_by_bill": defaultdict(float),
                    "isr_base_by_bill": defaultdict(float),
                    "paid_by_event": {},
                    "itbis_withheld": 0.0,
                    "isr_withheld": 0.0,
                    "doc_rows": {},
                },
            )
            agg["bill_ids"].add(bill.id)
            if kind == "itbis_withheld":
                agg["itbis_base_by_bill"][bill.id] += base_amt
            else:
                agg["isr_base_by_bill"][bill.id] += base_amt
            agg["itbis_withheld"] += itbis_amt
            agg["isr_withheld"] += isr_amt
            ev_key = (bill.id, ("payment", payment_id) if payment_id else ("direct", source_move_id or bill.id))
            agg["paid_by_event"].setdefault(ev_key, float(paid_amt))
            row_key = (bill.id, str(event_date or ""))
            doc_row = agg["doc_rows"].setdefault(
                row_key,
                {
                    "ncf": bill._l10n_do_get_ncf() or bill.l10n_latam_document_number or bill.ref or "",
                    "invoice_date": str(bill.invoice_date or ""),
                    "payment_date": str(event_date or ""),
                    "concepts": [],
                    "itbis_base": 0.0,
                    "isr_base": 0.0,
                    "paid_amount": 0.0,
                    "paid_events": set(),
                    "itbis_withheld": 0.0,
                    "isr_withheld": 0.0,
                },
            )
            if ev_key not in doc_row["paid_events"]:
                doc_row["paid_events"].add(ev_key)
                doc_row["paid_amount"] += float(paid_amt)
            if concept and concept not in doc_row["concepts"]:
                doc_row["concepts"].append(concept)
            if kind == "itbis_withheld":
                doc_row["itbis_base"] += base_amt
            else:
                doc_row["isr_base"] += base_amt
            doc_row["itbis_withheld"] += itbis_amt
            doc_row["isr_withheld"] += isr_amt

        def _record_bill_withholding(
            bill,
            tax,
            tax_tags,
            base_tags,
            kind,
            b_base,
            b_tax,
            event_date,
            payment_id=False,
            is_credit_note=False,
            paid_amt=0.0,
            source_move_id=False,
        ):
            currency = bill.company_id.currency_id
            entry = _ensure_bill_entry(bill, event_date, update_date=not is_credit_note)
            if kind == "itbis_withheld":
                entry["itbis_withheld"] = currency.round(entry["itbis_withheld"] + b_tax)
            else:
                entry["isr_withheld"] = currency.round(entry["isr_withheld"] + b_tax)
                if tax.l10n_do_isr_type and not entry["isr_type"]:
                    entry["isr_type"] = str(tax.l10n_do_isr_type).zfill(2)
            per_tax_row = {
                "tax_id": tax.id,
                "kind": kind,
                "tax_tags": sorted(tax_tags),
                "base_tags": sorted(base_tags),
                "base_amount": b_base,
                "tax_amount": b_tax,
                "payment_date": event_date,
            }
            if payment_id:
                per_tax_row["payment_id"] = payment_id
            entry["per_tax"].append(per_tax_row)
            prefix = self._move_prefix(bill)
            if (
                bill.invoice_date
                and bill.invoice_date < date_from
                and prefix not in FOREIGN_VOUCHER_PREFIXES
                and b_tax > 0.0
            ):
                prior_month_606_bill_ids.add(bill.id)

            concept_label = tax.name or ("ITBIS" if kind == "itbis_withheld" else "ISR")
            if kind == "isr_withheld" and not currency.is_zero(b_tax):
                bill_treaty = getattr(bill, "l10n_do_r9c_treaty", False) or ""
                r9c_box = getattr(bill, "l10n_do_r9c_box", False) or ""
                has_treaty_tag = bool(tax_tags & {"tax.wh.isr.treaty_es", "tax.wh.isr.treaty_ca"})
                # Route each allocated ISR withholding ONCE: exclusively R9C OR exclusively IR-17 (B4).
                if bill_treaty and r9c_box:
                    box_num = str(r9c_box).zfill(2)
                    r9c_boxes[f"{bill_treaty}:{box_num}"] += b_tax
                    ir17_box = "26"
                elif has_treaty_tag or bill_treaty:
                    if b_tax > 0.0:
                        wh_issues.append(
                            {
                                "level": "danger",
                                "code": f"missing_r9c_box_{bill.id}_{tax.id}",
                                "model": "account.move",
                                "res_id": bill.id,
                                "message": self.env._(
                                    "Foreign bill %(bill)s applies a tax treaty withholding without an R9C Treaty Box.",
                                    bill=bill.display_name,
                                ),
                            }
                        )
                    ir17_box = "26"
                else:
                    ir17_box = self._resolve_ir17_box_for_tax(tax, tax_tags)
                    ir17_boxes[ir17_box] += b_tax
                    if ir17_box == "24" and b_tax > 0.0 and b_base <= 1_000_000_000.0:
                        wh_issues.append(
                            {
                                "level": "warning",
                                "code": f"ir17_box24_below_threshold_{bill.id}_{tax.id}",
                                "model": "account.move",
                                "res_id": bill.id,
                                "message": self.env._(
                                    "Withholding on %(bill)s routes to IR-17 Box 24 (30%% remittance over "
                                    "RD$ 1,000,000,000.00) with a base of %(base).2f. Confirm eligibility before "
                                    "filing.",
                                    bill=bill.display_name,
                                    base=b_base,
                                ),
                            }
                        )
                concept_label = _IR17_BOX_CONCEPT_LABELS.get(ir17_box, tax.name or "")
                comm_partner = bill.commercial_partner_id
                partner_addr = ", ".join(
                    part.strip()
                    for part in (
                        comm_partner.street,
                        comm_partner.street2,
                        comm_partner.city,
                        comm_partner.state_id.name if comm_partner.state_id else "",
                        comm_partner.country_id.name if comm_partner.country_id else "",
                    )
                    if part and part.strip()
                )
                pay_rec = Payment.browse(payment_id).exists() if payment_id else Payment
                payment_ref = (pay_rec.memo or pay_rec.name or "") if pay_rec else (bill.ref or bill.name or "")
                row_data = {
                    "partner_tax_id": comm_partner._l10n_do_valid_domestic_tax_id()
                    or comm_partner.vat
                    or "",
                    "partner_name": comm_partner.name or "",
                    "partner_address": partner_addr,
                    "ncf": bill._l10n_do_get_ncf() or bill.l10n_latam_document_number or bill.ref or "",
                    "payment_date": event_date,
                    "paid_amount": float(paid_amt or 0.0),
                    "payment_ref": payment_ref,
                    "concept": concept_label,
                    "box_code": ir17_box,
                    "base_amount": b_base,
                    "rate": abs(tax.amount),
                    "isr_withheld": b_tax,
                }
                if payment_id:
                    if b_tax > 0.0:
                        ir6_rows.append(row_data)
                else:
                    src_id = source_move_id or bill.id
                    agg_key = (bill.id, tax.id, ir17_box)
                    existing_ir6 = ir6_direct_agg.get(agg_key)
                    if existing_ir6 is None:
                        entry_row = dict(row_data)
                        entry_row["_seen_moves"] = {src_id}
                        ir6_direct_agg[agg_key] = entry_row
                    else:
                        existing_ir6["base_amount"] = currency.round(existing_ir6["base_amount"] + b_base)
                        existing_ir6["isr_withheld"] = currency.round(existing_ir6["isr_withheld"] + b_tax)
                        if src_id not in existing_ir6["_seen_moves"]:
                            existing_ir6["_seen_moves"].add(src_id)
                            existing_ir6["paid_amount"] = currency.round(
                                existing_ir6["paid_amount"] + float(paid_amt or 0.0)
                            )
                        if b_tax > 0.0 and (
                            not existing_ir6["payment_date"] or event_date < existing_ir6["payment_date"]
                        ):
                            existing_ir6["payment_date"] = event_date
            _record_supplier(
                bill.commercial_partner_id,
                bill,
                kind,
                b_base,
                b_tax if kind == "itbis_withheld" else 0.0,
                b_tax if kind == "isr_withheld" else 0.0,
                event_date,
                concept=concept_label,
                paid_amt=paid_amt,
                payment_id=payment_id,
                source_move_id=source_move_id,
            )

        # 1. All posted outbound payments keyed strictly on payment.date (immune to tax_lock_date move.date).
        outbound_payments = Payment.search(
            [
                ("company_id", "in", list(unit_company_ids)),
                ("move_id.state", "=", "posted"),
                ("payment_type", "=", "outbound"),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
            ],
            order="date, id",
        )
        for payment in outbound_payments:
            currency = payment.company_id.currency_id
            bills, reconciled_amounts, dropped_moves = self._payment_reconciled_moves(
                payment,
                ("in_invoice", "in_refund"),
                unit_company_ids,
                annulled_ids,
                replacement_ecf_ids=replacement_ecf_ids,
            )
            for dmove, dstatus, _dreason, _damt in dropped_moves:
                if dstatus == "unresolved" and dmove.id not in seen_unresolved_ids:
                    seen_unresolved_ids.add(dmove.id)
                    wh_issues.append(self._unresolved_move_issue(dmove))
            eligible_bills = bills.filtered(
                lambda b: self._is_net_positive_foreign_voucher(
                    b, wh_issues=wh_issues, seen_unresolved=seen_unresolved_ids
                )
            )
            ordered_bill_ids = [b.id for b in eligible_bills]
            bill_by_id = {b.id: b for b in eligible_bills}

            if payment.withhold == "payment" or not payment.withholding_line_ids:
                continue

            for dmove, dstatus, dreason, _damt in dropped_moves:
                if dstatus == "exclude" and dreason in _EXCLUDED_WARNING_REASONS and dmove.id not in seen_excluded_ids:
                    seen_excluded_ids.add(dmove.id)
                    wh_issues.append(self._excluded_move_warning(dmove))

            if not ordered_bill_ids and dropped_moves:
                continue

            dropped_by_id = {dmove.id: (dmove, damt) for dmove, _dstatus, _dreason, damt in dropped_moves}
            all_ordered_ids = ordered_bill_ids + list(dropped_by_id)
            all_bill_by_id = {**bill_by_id, **{bid: pair[0] for bid, pair in dropped_by_id.items()}}
            all_reconciled = {**reconciled_amounts, **{bid: pair[1] for bid, pair in dropped_by_id.items()}}

            allocated_entries = []
            bill_wh_total = defaultdict(float)
            for wh_entry in self._extract_payment_wh_tax_entries(payment):
                tax = wh_entry["tax"]
                tax_amt = wh_entry["tax_amount"]
                base_amt = wh_entry["base_amount"]
                tax_tags = wh_entry["tax_tags"]
                base_tags = wh_entry["base_tags"]
                if not (tax_tags & (_WH_ITBIS_PURCHASE_TAGS | _WH_ISR_PURCHASE_TAGS)):
                    wh_kind = tax._l10n_do_fiscal_withholding_kind() or (
                        "isr_withholding" if tax.is_withholding_tax else False
                    )
                    if wh_kind:
                        prefix_key = "it1" if wh_kind == "itbis_withholding" else "ir17"
                        wh_issues.append(
                            {
                                "level": "danger",
                                "code": f"{prefix_key}_untagged_withholding_{payment.move_id.id}_{tax.id}",
                                "model": "account.payment",
                                "res_id": payment.id,
                                "message": self.env._(
                                    "Withholding tax %(tax)s on %(doc)s has no recognized DGII withholding tag. "
                                    "Add the matching concept tax tag to the tax before filing; for already-posted "
                                    "entries, reset to draft, remove and re-add the tax on the line, and repost.",
                                    tax=tax.name,
                                    doc=payment.display_name,
                                ),
                            }
                        )
                        continue
                kind = self._classify_wh_tax_kind(tax, tax_tags)

                if not ordered_bill_ids:
                    _accumulate_it1_section_a(kind, base_tags, tax_tags, base_amt, tax_amt, tax=tax)
                    if currency.is_zero(tax_amt):
                        continue
                    # Advance payment with no reconciled bill: route once or flag treaty advance (S9).
                    if kind == "isr_withheld":
                        if tax_tags & {"tax.wh.isr.treaty_es", "tax.wh.isr.treaty_ca"}:
                            wh_issues.append(
                                {
                                    "level": "danger",
                                    "code": f"treaty_advance_{payment.id}_{tax.id}",
                                    "model": "account.payment",
                                    "res_id": payment.id,
                                    "message": self.env._(
                                        "Payment %(payment)s withholds treaty ISR without a reconciled bill. "
                                        "Reconcile it to a foreign bill with an R9C Treaty Box before filing.",
                                        payment=payment.display_name,
                                    ),
                                }
                            )
                        else:
                            ir17_box = self._resolve_ir17_box_for_tax(tax, tax_tags)
                            ir17_boxes[ir17_box] += tax_amt
                    continue

                # Allocate across all reconciled bills (eligible + dropped), then accumulate only eligible shares.
                tax_weights = {}
                base_weights = {}
                for bid in all_ordered_ids:
                    w_tax, w_base = self._bill_eligible_tax_weight(
                        all_bill_by_id[bid],
                        tax,
                        payment.date,
                        wh_issues=wh_issues if bid in bill_by_id else None,
                        seen_unresolved=seen_unresolved_ids,
                        target_currency=payment.currency_id,
                    )
                    tax_weights[bid] = w_tax
                    base_weights[bid] = w_base
                if sum(tax_weights.values()) <= 0.0:
                    fallback_weights = {}
                    for bid in all_ordered_ids:
                        bill = all_bill_by_id[bid]
                        if tax.l10n_do_exempt_ng0226 and bill._l10n_do_fiscal_is_ng0226_exempt(
                            payment_date=payment.date
                        ):
                            fallback_weights[bid] = 0.0
                        else:
                            fallback_weights[bid] = all_reconciled.get(bid, 0.0)
                    tax_weights = fallback_weights
                    base_weights = fallback_weights

                alloc_tax = self._allocate_by_weights(tax_amt, all_ordered_ids, tax_weights, currency)
                alloc_base = self._allocate_by_weights(base_amt, all_ordered_ids, base_weights, currency)
                for bid in ordered_bill_ids:
                    bill_wh_total[bid] += alloc_tax[bid]
                allocated_entries.append((tax, tax_tags, base_tags, kind, alloc_tax, alloc_base))

            for tax, tax_tags, base_tags, kind, alloc_tax, alloc_base in allocated_entries:
                for bid in ordered_bill_ids:
                    b_tax = alloc_tax[bid]
                    b_base = alloc_base[bid]
                    if currency.is_zero(b_tax) and currency.is_zero(b_base):
                        continue
                    _accumulate_it1_section_a(kind, base_tags, tax_tags, b_base, b_tax, tax=tax)
                    bill = bill_by_id[bid]
                    cash_paid = (
                        0.0
                        if payment.withhold == "withhold"
                        else max(0.0, currency.round(all_reconciled.get(bid, 0.0) - bill_wh_total.get(bid, 0.0)))
                    )
                    _record_bill_withholding(
                        bill,
                        tax,
                        tax_tags,
                        base_tags,
                        kind,
                        b_base,
                        b_tax,
                        payment.date,
                        payment_id=payment.id,
                        paid_amt=cash_paid,
                    )

        # 2. Direct non-payment-time withholdings on posted bills and credit notes dated inside [date_from, date_to].
        # Later-month credit notes reduce withholding totals in the credit note's filing period.
        direct_bill_domain = Domain(
            [
                ("company_id", "in", list(unit_company_ids)),
                ("move_type", "in", ("in_invoice", "in_refund")),
                ("state", "=", "posted"),
                ("invoice_date", ">=", date_from),
                ("invoice_date", "<=", date_to),
                ("line_ids.tax_line_id.is_withholding_tax", "=", False),
                ("line_ids.tax_line_id.amount", "<", 0),
            ]
        )
        if annulled_ids:
            direct_bill_domain &= Domain("id", "not in", list(annulled_ids))
        for move in Move.search(direct_bill_domain):
            if move.id in replacement_ecf_ids or move._l10n_do_dgii_report_eligibility()[0] != "include":
                continue
            target_bill = move.reversed_entry_id if move.move_type == "in_refund" and move.reversed_entry_id else move
            is_cn = move.move_type == "in_refund"
            currency = move.company_id.currency_id
            sign = 1.0 if move.move_type == "in_invoice" else -1.0
            for line in move.line_ids.filtered("tax_line_id"):
                tax = line.tax_line_id
                if tax.is_withholding_tax:
                    continue
                tags = self._aml_tag_names(line)
                if not (tags & (_WH_ITBIS_PURCHASE_TAGS | _WH_ISR_PURCHASE_TAGS)):
                    if tax.amount < 0:
                        wh_kind = tax._l10n_do_fiscal_withholding_kind()
                        if wh_kind:
                            prefix_key = "it1" if wh_kind == "itbis_withholding" else "ir17"
                            wh_issues.append(
                                {
                                    "level": "danger",
                                    "code": f"{prefix_key}_untagged_withholding_{move.id}_{tax.id}",
                                    "model": "account.move",
                                    "res_id": move.id,
                                    "message": self.env._(
                                        "Withholding tax %(tax)s on %(doc)s has no recognized DGII withholding tag. "
                                        "Add the matching concept tax tag to the tax before filing; for already-posted "
                                        "entries, reset to draft, remove and re-add the tax on the line, and repost.",
                                        tax=tax.name,
                                        doc=move.display_name,
                                    ),
                                }
                            )
                    continue
                kind = self._classify_wh_tax_kind(tax, tags)
                # Tax line balance is negative on bills (credit) and positive on credit notes (debit).
                tax_amt = currency.round(-line.balance)
                if currency.is_zero(tax_amt):
                    continue
                base_tags = set()
                for inv_line in move.invoice_line_ids:
                    if tax in inv_line.tax_ids.flatten_taxes_hierarchy():
                        base_tags |= self._aml_tag_names(inv_line)
                if line.tax_base_amount:
                    base_amt = sign * currency.round(abs(line.tax_base_amount))
                elif tax.amount_type == "percent" and tax.amount:
                    base_amt = sign * currency.round(abs(tax_amt) / (abs(tax.amount) / 100.0))
                else:
                    base_amt = 0.0
                _accumulate_it1_section_a(kind, base_tags, tags, base_amt, tax_amt, tax=tax)
                _record_bill_withholding(
                    target_bill,
                    tax,
                    tags,
                    base_tags,
                    kind,
                    base_amt,
                    tax_amt,
                    move.invoice_date,
                    is_credit_note=is_cn,
                    paid_amt=sign * currency.round(abs(move.amount_total_signed)),
                    source_move_id=move.id,
                )

        currency_ir6 = unit_companies[:1].currency_id
        for row in ir6_direct_agg.values():
            row.pop("_seen_moves", None)
            net_isr = currency_ir6.round(row["isr_withheld"]) if currency_ir6 else round(row["isr_withheld"], 2)
            if abs(net_isr) > 0.004:
                ir6_rows.append(row)

        # 3. Inbound payments (customer withholdings on 607 & IT-1 Anexo A Boxes 29/31), keyed on payment.date.
        inbound_payments = Payment.search(
            [
                ("company_id", "in", list(unit_company_ids)),
                ("move_id.state", "=", "posted"),
                ("payment_type", "=", "inbound"),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
                ("withhold", "!=", "payment"),
                ("withholding_line_ids", "!=", False),
            ],
            order="date, id",
        )
        for payment in inbound_payments:
            currency = payment.company_id.currency_id
            invoices, reconciled_amounts, dropped_in = self._payment_reconciled_moves(
                payment,
                ("out_invoice",),
                unit_company_ids,
                annulled_ids,
                replacement_ecf_ids=replacement_ecf_ids,
            )
            for dmove, dstatus, dreason, _damt in dropped_in:
                if dstatus == "unresolved" and dmove.id not in seen_unresolved_ids:
                    seen_unresolved_ids.add(dmove.id)
                    wh_issues.append(self._unresolved_move_issue(dmove))
                elif (
                    dstatus == "exclude" and dreason in _EXCLUDED_WARNING_REASONS and dmove.id not in seen_excluded_ids
                ):
                    seen_excluded_ids.add(dmove.id)
                    wh_issues.append(self._excluded_move_warning(dmove))
            if not invoices:
                continue
            ordered_inv_ids = [inv.id for inv in invoices]
            inv_by_id = {inv.id: inv for inv in invoices}
            # Allocate across all reconciled invoices (eligible + dropped), then accumulate only eligible shares.
            dropped_in_by_id = {dmove.id: damt for dmove, _dstatus, _dreason, damt in dropped_in}
            all_ordered_inv_ids = ordered_inv_ids + list(dropped_in_by_id)
            all_reconciled_in = {**reconciled_amounts, **dropped_in_by_id}
            for wh_entry in self._extract_payment_wh_tax_entries(payment):
                tax = wh_entry["tax"]
                tax_amt = wh_entry["tax_amount"]
                kind = self._classify_wh_tax_kind(tax, wh_entry["tax_tags"])
                alloc = self._allocate_by_weights(tax_amt, all_ordered_inv_ids, all_reconciled_in, currency)
                for iid in ordered_inv_ids:
                    i_tax = alloc[iid]
                    if currency.is_zero(i_tax):
                        continue
                    inv = inv_by_id[iid]
                    ientry = invoice_withholdings.setdefault(
                        iid,
                        {"itbis_withheld": 0.0, "isr_withheld": 0.0, "payment_date": payment.date, "per_payment": []},
                    )
                    if payment.date > ientry["payment_date"]:
                        ientry["payment_date"] = payment.date
                    if kind == "itbis_withheld":
                        ientry["itbis_withheld"] = currency.round(ientry["itbis_withheld"] + i_tax)
                    else:
                        ientry["isr_withheld"] = currency.round(ientry["isr_withheld"] + i_tax)
                    ientry["per_payment"].append(
                        {"payment_id": payment.id, "payment_date": payment.date, "kind": kind, "amount": i_tax}
                    )
                    if inv.invoice_date and inv.invoice_date < date_from and not self._move_prefix(inv).startswith("E"):
                        prior_month_607_inv_ids.add(iid)

        # Direct invoice-level sales withholdings settled by real payments in [date_from, date_to].
        sale_wh_domain = Domain(
            [
                ("company_id", "in", list(unit_company_ids)),
                ("move_type", "=", "out_invoice"),
                ("state", "=", "posted"),
                ("invoice_date", "<=", date_to),
                ("l10n_latam_document_type_id", "!=", False),
                ("payment_state", "!=", "not_paid"),
                ("line_ids.tax_line_id.amount", "<", 0),
            ]
        )
        if annulled_ids:
            sale_wh_domain &= Domain("id", "not in", list(annulled_ids))
        for inv in Move.search(sale_wh_domain):
            if inv.id in replacement_ecf_ids or inv._l10n_do_dgii_report_eligibility()[0] != "include":
                continue
            amounts = self._sales_tax_amounts(inv)
            if not amounts["invoice_withheld"]:
                continue
            settlements = self._settlements(inv, date_to)
            if not settlements:
                continue
            currency = inv.company_id.currency_id
            total = currency.round(abs(inv.amount_total_signed))
            paid_up_to_end = sum(amt for _line, amt, _direct in settlements)
            paid_before_start = sum(
                amt
                for line, amt, _direct in settlements
                if (line.payment_id.date if line.payment_id else line.date) < date_from
            )
            period_payments = [
                line.payment_id.date if line.payment_id else line.date
                for line, _amt, _direct in settlements
                if not line.move_id.is_invoice(include_receipts=True)
                and date_from <= (line.payment_id.date if line.payment_id else line.date) <= date_to
            ]
            if (
                period_payments
                and not currency.compare_amounts(total, paid_up_to_end)
                and (inv.invoice_date >= date_from or currency.compare_amounts(total, paid_before_start) > 0)
            ):
                pdate = max(period_payments)
                ientry = invoice_withholdings.setdefault(
                    inv.id,
                    {"itbis_withheld": 0.0, "isr_withheld": 0.0, "payment_date": pdate, "per_payment": []},
                )
                ientry["itbis_withheld"] = currency.round(ientry["itbis_withheld"] + amounts["itbis_withheld"])
                ientry["isr_withheld"] = currency.round(ientry["isr_withheld"] + amounts["isr_withheld"])
                if pdate > ientry["payment_date"]:
                    ientry["payment_date"] = pdate
                if inv.invoice_date < date_from and not self._move_prefix(inv).startswith("E"):
                    prior_month_607_inv_ids.add(inv.id)

        currency = unit_companies[:1].currency_id
        supplier_summaries = []
        for agg in sorted(supplier_agg.values(), key=lambda row: (row["partner_name"], row["partner_id"])):
            itbis_w = currency.round(agg["itbis_withheld"]) if currency else round(agg["itbis_withheld"], 2)
            isr_w = currency.round(agg["isr_withheld"]) if currency else round(agg["isr_withheld"], 2)
            total_w = currency.round(itbis_w + isr_w) if currency else round(itbis_w + isr_w, 2)
            if total_w <= 0.0:
                continue
            itbis_base_raw = sum(agg["itbis_base_by_bill"].values())
            isr_base_raw = sum(agg["isr_base_by_bill"].values())
            total_base_raw = sum(
                max(agg["itbis_base_by_bill"].get(bid, 0.0), agg["isr_base_by_bill"].get(bid, 0.0))
                for bid in agg["bill_ids"]
            )
            round_fn = currency.round if currency else (lambda v: round(v, 2))
            doc_rows = []
            for drow in agg["doc_rows"].values():
                d_itbis = round_fn(drow["itbis_withheld"])
                d_isr = round_fn(drow["isr_withheld"])
                if not d_itbis and not d_isr:
                    continue
                doc_rows.append(
                    {
                        "ncf": drow["ncf"],
                        "invoice_date": drow["invoice_date"],
                        "payment_date": drow["payment_date"],
                        "concept": ", ".join(drow["concepts"]),
                        "paid_amount": round_fn(drow["paid_amount"]),
                        "base_amount": round_fn(max(drow["itbis_base"], drow["isr_base"])),
                        "itbis_withheld": d_itbis,
                        "isr_withheld": d_isr,
                    }
                )
            doc_rows.sort(key=lambda r: (r["payment_date"], r["ncf"]))
            total_paid_raw = sum(agg["paid_by_event"].values())
            supplier_summaries.append(
                {
                    "partner_id": agg["partner_id"],
                    "partner_name": agg["partner_name"],
                    "partner_tax_id": agg["partner_tax_id"],
                    "document_count": len(agg["bill_ids"]),
                    "document_rows": doc_rows,
                    "base_amount": currency.round(total_base_raw) if currency else round(total_base_raw, 2),
                    "total_paid_amount": currency.round(total_paid_raw) if currency else round(total_paid_raw, 2),
                    "itbis_base_amount": currency.round(itbis_base_raw) if currency else round(itbis_base_raw, 2),
                    "isr_base_amount": currency.round(isr_base_raw) if currency else round(isr_base_raw, 2),
                    "itbis_withheld": itbis_w,
                    "isr_withheld": isr_w,
                    "total_withheld": total_w,
                }
            )

        # Build foreign 609 events from reconciled partials (account.payment + direct bank statement / JE, B5 + S2).
        candidate_foreign_domain = Domain(
            [
                ("company_id", "in", list(unit_company_ids)),
                ("move_type", "=", "in_invoice"),
                ("state", "=", "posted"),
                ("payment_state", "!=", "not_paid"),
            ]
        ) & (
            Domain("commercial_partner_id.country_id.code", "!=", "DO")
            | Domain("l10n_latam_document_type_id.doc_code_prefix", "in", FOREIGN_VOUCHER_PREFIXES)
            | Domain("commercial_partner_id.l10n_do_buyer_identity", "in", ("foreign", "foreign_diplomat"))
            | Domain("l10n_do_is_foreign_609", "=", True)
        )
        if annulled_ids:
            candidate_foreign_domain &= Domain("id", "not in", list(annulled_ids))

        def _bill_level_isr_withheld(bill_rec, eligible_reversals=None):
            bc = bill_rec.company_id.currency_id
            reversals = (
                eligible_reversals
                if eligible_reversals is not None
                else self._eligible_posted_reversals(bill_rec, wh_issues=wh_issues, seen_unresolved=seen_unresolved_ids)
            )
            docs = bill_rec | reversals
            total = 0.0
            for doc in docs:
                for line in doc.line_ids.filtered("tax_line_id"):
                    tax = line.tax_line_id
                    if tax.is_withholding_tax:
                        continue
                    tags = self._aml_tag_names(line)
                    if not (tags & (_WH_ITBIS_PURCHASE_TAGS | _WH_ISR_PURCHASE_TAGS)):
                        continue
                    if self._classify_wh_tax_kind(tax, tags) == "isr_withheld":
                        total += -line.balance
            return max(bc.round(total), 0.0)

        for bill in Move.search(candidate_foreign_domain, order="invoice_date, id"):
            if bill.id in replacement_ecf_ids or not self._is_foreign_609_bill(bill):
                continue
            bill_status, bill_reason = bill._l10n_do_dgii_report_eligibility()
            if bill_status == "exclude" and bill_reason not in _EXCLUDED_WARNING_REASONS:
                continue
            b_currency = bill.company_id.currency_id
            partials, _exchange = bill._get_reconciled_invoices_partials()
            cause = {partial.exchange_move_id: line for partial, _amount, line in partials if partial.exchange_move_id}
            settled_before = 0.0
            settled_in_period = 0.0
            last_pay_date = None
            for partial, _amount, line in partials:
                direct = line.move_id not in cause
                resolved_line = line if direct else cause[line.move_id]
                if resolved_line.move_id.is_invoice(include_receipts=True):
                    continue
                eff_date = resolved_line.payment_id.date if resolved_line.payment_id else resolved_line.date
                if not eff_date:
                    continue
                if eff_date < date_from:
                    settled_before += partial.amount
                elif eff_date <= date_to:
                    settled_in_period += partial.amount
                    if last_pay_date is None or eff_date > last_pay_date:
                        last_pay_date = eff_date
            settled_before = b_currency.round(settled_before)
            settled_in_period = b_currency.round(settled_in_period)
            if b_currency.compare_amounts(settled_in_period, 0.0) <= 0:
                continue
            if bill_status == "exclude":
                warn = self._excluded_move_warning(bill)
                if warn["code"] not in seen_609_issue_codes:
                    seen_609_issue_codes.add(warn["code"])
                    unresolved_609_issues.append(warn)
                if bill.id not in seen_excluded_ids:
                    seen_excluded_ids.add(bill.id)
                    wh_issues.append(warn)
                continue
            if bill_status == "unresolved":
                issue = self._unresolved_move_issue(bill)
                if issue["code"] not in seen_609_issue_codes:
                    seen_609_issue_codes.add(issue["code"])
                    unresolved_609_issues.append(issue)
                if bill.id not in seen_unresolved_ids:
                    seen_unresolved_ids.add(bill.id)
                    wh_issues.append(issue)
                continue

            rev_issues = []
            eligible_reversals = self._eligible_posted_reversals(bill, wh_issues=rev_issues)
            for rev_issue in rev_issues:
                if rev_issue["code"] not in seen_609_issue_codes:
                    seen_609_issue_codes.add(rev_issue["code"])
                    unresolved_609_issues.append(rev_issue)
                if rev_issue["res_id"] not in seen_unresolved_ids:
                    seen_unresolved_ids.add(rev_issue["res_id"])
                    wh_issues.append(rev_issue)
            net_untaxed, net_total = self._net_bill_amounts(bill, credits=eligible_reversals)
            if b_currency.compare_amounts(net_untaxed, 0.0) <= 0 or b_currency.compare_amounts(net_total, 0.0) <= 0:
                continue

            ratio_before = min(1.0, settled_before / net_total)
            ratio_up_to = min(1.0, (settled_before + settled_in_period) / net_total)
            ratio = min(1.0, settled_in_period / net_total)
            presumption = getattr(bill, "l10n_do_609_presumption_rate", 1.0)
            if presumption is False or presumption is None:
                presumption = 1.0
            presumed_income = b_currency.round(
                b_currency.round(net_untaxed * ratio_up_to * presumption)
                - b_currency.round(net_untaxed * ratio_before * presumption)
            )
            wh_entry = bill_withholdings.get(bill.id, {})
            pay_time_isr = sum(
                pt["tax_amount"]
                for pt in wh_entry.get("per_tax", ())
                if pt.get("kind") == "isr_withheld" and pt.get("payment_id")
            )
            bill_level_isr = b_currency.round(
                _bill_level_isr_withheld(bill, eligible_reversals=eligible_reversals) * ratio
            )
            total_isr_609 = b_currency.round(pay_time_isr + bill_level_isr)
            is_foreign_contact_under_do = (
                bill.commercial_partner_id.country_id.code == "DO"
                and bill.partner_id.country_id
                and bill.partner_id.country_id.code != "DO"
            )
            event_partner = bill.partner_id if is_foreign_contact_under_do else bill.commercial_partner_id
            if is_foreign_contact_under_do:
                child_vat = (bill.partner_id.vat or "").strip()
                parent_vat = (bill.commercial_partner_id.vat or "").strip()
                event_tax_id = (
                    "" if child_vat == parent_vat else (bill.partner_id._l10n_do_foreign_tax_id() or child_vat)
                )
            else:
                event_tax_id = event_partner._l10n_do_foreign_tax_id() or event_partner.vat or ""
            foreign_events_by_bill[bill.id] = {
                "move_id": bill.id,
                "move": bill,
                "company_id": bill.company_id.id,
                "partner_id": event_partner.id,
                "partner": event_partner,
                "partner_name": event_partner.name or "",
                "tax_id": event_tax_id,
                "document_number": bill.ref or "",
                "ncf": bill._l10n_do_get_ncf() or bill.l10n_latam_document_number or "",
                "invoice_date": bill.invoice_date,
                "payment_date": last_pay_date,
                "untaxed_amount": net_untaxed,
                "presumption_rate": presumption,
                "presumed_income": presumed_income,
                "isr_withheld": total_isr_609,
                "service_type": getattr(bill, "l10n_do_609_service_type", False) or "",
                "service_detail": getattr(bill, "l10n_do_609_service_detail", False) or "",
                "is_related_party": bool(
                    getattr(event_partner, "l10n_do_609_is_related_party", False)
                    or getattr(bill.commercial_partner_id, "l10n_do_609_is_related_party", False)
                ),
                "r9c_treaty": getattr(bill, "l10n_do_r9c_treaty", False) or "",
                "r9c_box": getattr(bill, "l10n_do_r9c_box", False) or "",
                "per_tax": [pt for pt in wh_entry.get("per_tax", ()) if pt.get("kind") == "isr_withheld"],
            }

        result = {
            "bill_withholdings": bill_withholdings,
            "invoice_withholdings": invoice_withholdings,
            "foreign_609_events": sorted(
                foreign_events_by_bill.values(), key=lambda row: (row["payment_date"], row["move_id"])
            ),
            "supplier_summaries": supplier_summaries,
            "ir6_rows": ir6_rows,
            "prior_month_606_bill_ids": prior_month_606_bill_ids,
            "prior_month_607_inv_ids": prior_month_607_inv_ids,
            "ir17_boxes": {k: (currency.round(v) if currency else round(v, 2)) for k, v in ir17_boxes.items()},
            "r9c_boxes": {k: (currency.round(v) if currency else round(v, 2)) for k, v in r9c_boxes.items()},
            "it1_section_a_bases": {
                k: (currency.round(v) if currency else round(v, 2)) for k, v in it1_section_a.items()
            },
            "issues": wh_issues,
            "unresolved_609_issues": unresolved_609_issues,
        }
        if cache_key is not None:
            stream_cache[cache_key] = result
        return result

    # ------------------------------------------------------------------
    # Annulment Stream (Format 608)
    # ------------------------------------------------------------------

    @api.model
    def annulment_stream(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Return B-series annulment entries dated by ``annulled_on`` in ``[date_from, date_to]`` and issues."""
        cache_key = None
        if stream_cache is not None:
            cache_key = self._stream_cache_key("annul", unit_companies, date_from, date_to, use_sudo)
            if cache_key in stream_cache:
                return stream_cache[cache_key]
        NcfNumber = self._model("l10n_do_fiscal.ncf.number", use_sudo)
        Move = self._model("account.move", use_sudo)
        annulled = NcfNumber.search(
            [
                ("company_id", "in", unit_companies.ids),
                ("state", "=", "annulled"),
                ("annulled_on", ">=", date_from),
                ("annulled_on", "<=", date_to),
                ("document_type_id.doc_code_prefix", "not =like", "E%"),
            ],
            order="annulled_on, fiscal_number, id",
        )
        entries, issues, seen_ncfs = [], [], set()
        for number in annulled:
            ncf = number.fiscal_number
            if not ncf:
                continue
            seen_ncfs.add(ncf)
            if not number.annulment_reason:
                issues.append(
                    {
                        "level": "danger",
                        "code": f"missing_reason_{number.id}",
                        "model": "l10n_do_fiscal.ncf.number",
                        "res_id": number.id,
                        "ncf": ncf,
                        "message": self.env._("%(ncf)s: choose a void reason.", ncf=ncf),
                    }
                )
                continue
            entries.append(
                {
                    "ncf_number_id": number.id,
                    "move_id": number.move_id.id if number.move_id else False,
                    "company_id": number.company_id.id,
                    "ncf": ncf,
                    "annulled_on": number.annulled_on,
                    "annulment_reason": number.annulment_reason,
                }
            )

        document_date = Domain("invoice_date", ">=", date_from) & Domain("invoice_date", "<=", date_to)
        accounting_date = (
            Domain("invoice_date", "=", False) & Domain("date", ">=", date_from) & Domain("date", "<=", date_to)
        )
        legacy_cancelled = Move.search(
            Domain(
                [
                    ("company_id", "in", unit_companies.ids),
                    ("state", "=", "cancel"),
                    ("l10n_do_fiscal_ncf_number_ids", "=", False),
                ]
            )
            & (
                Domain("move_type", "in", ("out_invoice", "out_refund"))
                | (
                    Domain("move_type", "=", "in_invoice")
                    & Domain("l10n_latam_document_type_id.doc_code_prefix", "in", ("B11", "B13", "B17"))
                )
            )
            & (document_date | accounting_date)
        )
        legacy_with_ncf = []
        for move in legacy_cancelled:
            if move.l10n_latam_document_type_id and (move.l10n_latam_document_type_id.doc_code_prefix or "").startswith(
                "E"
            ):
                continue
            ncf = (move._l10n_do_get_ncf() or move.l10n_latam_document_number or "").strip()
            if not ncf:
                continue
            if not re.match(r"^B\d{10}$", ncf.upper()):
                if move.l10n_latam_document_number and not move.l10n_latam_document_type_id:
                    issues.append(
                        {
                            "level": "danger",
                            "code": f"prefixless_cancel_{move.id}",
                            "model": "account.move",
                            "res_id": move.id,
                            "ncf": ncf,
                            "message": self.env._(
                                "Cancelled entry %(name)s has an incomplete NCF %(ncf)s without document type.",
                                name=move.display_name,
                                ncf=ncf,
                            ),
                        }
                    )
                continue
            legacy_with_ncf.append((move, ncf.upper()))

        if legacy_with_ncf:
            covered_ncfs = seen_ncfs | set(
                NcfNumber.search(
                    [
                        ("company_id", "in", unit_companies.ids),
                        ("fiscal_number", "in", [ncf for _move, ncf in legacy_with_ncf]),
                    ]
                ).mapped("fiscal_number")
            )
            for move, ncf in legacy_with_ncf:
                if ncf in covered_ncfs:
                    continue
                covered_ncfs.add(ncf)
                if not move.l10n_do_fiscal_cancellation_type:
                    issues.append(
                        {
                            "level": "danger",
                            "code": f"legacy_missing_reason_{move.id}",
                            "model": "account.move",
                            "res_id": move.id,
                            "ncf": ncf,
                            "message": self.env._("%(ncf)s: choose a void reason.", ncf=ncf),
                        }
                    )
                    continue
                entries.append(
                    {
                        "ncf_number_id": False,
                        "move_id": move.id,
                        "company_id": move.company_id.id,
                        "ncf": ncf,
                        "annulled_on": move.invoice_date or move.date,
                        "annulment_reason": move.l10n_do_fiscal_cancellation_type,
                    }
                )

        entries.sort(key=lambda item: (item["annulled_on"], item["ncf"]))
        result = {"entries": entries, "issues": issues}
        if cache_key is not None:
            stream_cache[cache_key] = result
        return result

    # ------------------------------------------------------------------
    # OFV Consumer Summary (607)
    # ------------------------------------------------------------------

    @api.model
    def consumer_summary_607(
        self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None, exclude_contingency_b=False
    ):
        """Return the 13-field OFV Consumer Summary covering B02 invoices (< 250k AND >= 250k untaxed)."""
        cache_key = None
        if stream_cache is not None:
            cache_key = self._stream_cache_key(
                "csmr", unit_companies, date_from, date_to, use_sudo, extra=bool(exclude_contingency_b)
            )
            if cache_key in stream_cache:
                return stream_cache[cache_key]
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        b02_moves = docs["b02_consumer_moves"]
        if exclude_contingency_b:
            b02_moves = b02_moves.filtered(lambda m: not self._is_contingency_b_move(m))
        currency = unit_companies[:1].currency_id
        summary = {
            "count": len(b02_moves),
            "untaxed": 0.0,
            "itbis": 0.0,
            "isc": 0.0,
            "other_tax": 0.0,
            "tip": 0.0,
            "cash": 0.0,
            "bank": 0.0,
            "card": 0.0,
            "credit": 0.0,
            "gift": 0.0,
            "barter": 0.0,
            "other": 0.0,
        }
        for move in b02_moves:
            amounts = self._sales_tax_amounts(move)
            forms = self.resolve_607_payment_forms(move, date_to)
            summary["untaxed"] += abs(move.amount_untaxed_signed)
            summary["itbis"] += amounts["itbis"]
            summary["isc"] += amounts["isc"]
            summary["other_tax"] += amounts["other"]
            summary["tip"] += amounts["tip"]
            for col in _PAYMENT_FORM_COLUMNS:
                summary[col] += forms[col]
        for key in list(summary):
            if key != "count":
                summary[key] = currency.round(summary[key]) if currency else round(summary[key], 2)
        if cache_key is not None:
            stream_cache[cache_key] = summary
        return summary

    # ------------------------------------------------------------------
    # Source Fingerprint (SHA-256 drift detection)
    # ------------------------------------------------------------------

    @api.model
    def _anexo_a_doc_bucket(self, move):
        """Classify an outgoing sales document into Anexo A rows 1 to 8."""
        prefix = self._move_prefix(move)
        if move.move_type == "out_refund":
            return "ANEXO_A_04" if prefix in ("B04", "E34") else None
        if move.debit_origin_id or prefix in ("B03", "E33"):
            return "ANEXO_A_03" if prefix in ("B03", "E33") else None
        if prefix in ("B01", "E31"):
            return "ANEXO_A_01"
        if prefix in ("B02", "E32"):
            return "ANEXO_A_02"
        if prefix == "B12":
            return "ANEXO_A_05"
        if prefix in ("B14", "E44"):
            return "ANEXO_A_06"
        if prefix in ("B15", "E45"):
            return "ANEXO_A_07"
        if prefix in ("B16", "E46"):
            return "ANEXO_A_08"
        return None

    @api.model
    def anexo_a_quantities(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Return document counts for Anexo A rows 1 through 10."""
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        counts = {f"ANEXO_A_{idx:02d}": 0 for idx in range(1, 11)}
        for move in docs["sales_moves"]:
            bucket = self._anexo_a_doc_bucket(move)
            if bucket:
                counts[bucket] += 1
        counts["ANEXO_A_09"] = len(docs["art_338_cn_moves"])
        return counts

    @api.model
    def card_sales_summary(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Return card settlement totals (ex-ITBIS/tip) keyed by payment/settlement date in ``[date_from, date_to]``."""
        unit_company_ids = set(unit_companies.ids)
        annulled_ids = self._annulled_move_ids(unit_companies, use_sudo=use_sudo)
        replacement_ecf_ids = self._contingency_replacement_ecf_ids(
            unit_companies, annulled_ids=annulled_ids, use_sudo=use_sudo
        )
        Payment = self._model("account.payment", use_sudo)
        MoveLine = self._model("account.move.line", use_sudo)
        currency = unit_companies[:1].currency_id
        round_fn = currency.round if currency else (lambda v: round(v, 2))

        card_lines = []
        payments = Payment.search(
            [
                ("company_id", "in", list(unit_company_ids)),
                ("move_id.state", "=", "posted"),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
            ]
        )
        for payment in payments:
            if resolve_payment_form(payment) != "card":
                continue
            for line in payment.move_id.line_ids:
                if line.account_id.account_type == "asset_receivable":
                    card_lines.append((line, payment.id))

        direct_lines = MoveLine.search(
            [
                ("company_id", "in", list(unit_company_ids)),
                ("parent_state", "=", "posted"),
                ("payment_id", "=", False),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
                ("account_id.account_type", "=", "asset_receivable"),
            ]
        )
        for line in direct_lines:
            if line.move_id.is_invoice(include_receipts=True):
                continue
            if self._settlement_payment_form(line) == "card":
                card_lines.append((line, line.move_id.id))

        seen_partial_ids = set()
        seen_tx_keys = set()
        card_gross_total = 0.0
        card_base_total = 0.0
        for line, source_key in card_lines:
            for partial in line.matched_debit_ids | line.matched_credit_ids:
                if partial.id in seen_partial_ids:
                    continue
                seen_partial_ids.add(partial.id)
                counterpart_line = partial.debit_move_id + partial.credit_move_id - line
                cmove = counterpart_line.move_id
                if (
                    cmove.company_id.id not in unit_company_ids
                    or cmove.state != "posted"
                    or cmove.move_type not in ("out_invoice", "out_refund")
                    or cmove.id in annulled_ids
                    or cmove.id in replacement_ecf_ids
                    or cmove._l10n_do_dgii_report_eligibility()[0] != "include"
                ):
                    continue
                amounts = self._sales_tax_amounts(cmove)
                untaxed = abs(cmove.amount_untaxed_signed)
                gross_total = untaxed + amounts["itbis"] + amounts["isc"] + amounts["other"] + amounts["tip"]
                if gross_total <= 0.0:
                    continue
                base_share = untaxed * min(1.0, partial.amount / gross_total)
                sign = -1.0 if partial.debit_move_id == line else 1.0
                card_gross_total += sign * partial.amount
                card_base_total += sign * base_share
                seen_tx_keys.add((source_key, cmove.id))

        card_gross_rounded = max(0.0, round_fn(card_gross_total))
        card_base_rounded = max(0.0, round_fn(card_base_total))
        return {
            "card_gross": card_gross_rounded,
            "card_base_ex_itbis_tip": card_base_rounded,
            "tx_count": len(seen_tx_keys),
            "estimate_amount": round_fn(card_base_rounded * 0.02),
        }

    @api.model
    def card_retention_ledger_total(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Sum posted account 11080301 lines tagged ``tax.wh.itbis.card.n0623`` in ``[date_from, date_to]``."""
        cache_key = None
        if stream_cache is not None:
            cache_key = self._stream_cache_key(
                "card_retention_ledger_total", unit_companies, date_from, date_to, use_sudo
            )
            if cache_key in stream_cache:
                return stream_cache[cache_key]
        MoveLine = self._model("account.move.line", use_sudo)
        lines = MoveLine.search(
            [
                ("company_id", "in", list(unit_companies.ids)),
                ("parent_state", "=", "posted"),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
                ("tax_tag_ids.name", "=", "tax.wh.itbis.card.n0623"),
            ]
        )
        total = 0.0
        for line in lines:
            if line.account_id.with_company(line.company_id).code == _CARD_RETENTION_ACCOUNT_CODE:
                total += line.balance
        currency = unit_companies[:1].currency_id
        rounded = currency.round(total) if currency else round(total, 2)
        if cache_key is not None:
            stream_cache[cache_key] = rounded
        return rounded

    @api.model
    def rst_annual_summary(self, unit_companies, year, use_sudo=False, stream_cache=None):
        """Compute YTD untaxed sales and purchases against post-Ley 30-26 RST statutory ceilings."""
        if isinstance(year, bool) or not isinstance(year, int) or year < 1900 or year > 9999:
            raise UserError(self.env._("Provide a valid calendar year for the RST annual summary."))
        date_from = date(year, 1, 1)
        date_to = date(year, 12, 31)
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)

        ytd_sales = _RST_ZERO
        for move in docs["sales_moves"]:
            sign = Decimal("-1") if move.move_type == "out_refund" else Decimal("1")
            ytd_sales += sign * Decimal(str(abs(move.amount_untaxed_signed)))

        ytd_purchases = _RST_ZERO
        for move in docs["purchase_moves"]:
            sign = Decimal("-1") if move.move_type == "in_refund" else Decimal("1")
            ytd_purchases += sign * Decimal(str(abs(move.amount_untaxed_signed)))

        sales_q = ytd_sales.quantize(_RST_QUANT_TWO, rounding=ROUND_HALF_UP)
        if sales_q == _RST_ZERO:
            sales_q = _RST_ZERO
        purchases_q = ytd_purchases.quantize(_RST_QUANT_TWO, rounding=ROUND_HALF_UP)
        if purchases_q == _RST_ZERO:
            purchases_q = _RST_ZERO

        return {
            "year": year,
            "ytd_sales_untaxed": f"{sales_q:.2f}",
            "ytd_purchases_untaxed": f"{purchases_q:.2f}",
            "thresholds_ley_30_26": {
                "income_general": f"{_RST_INCOME_GENERAL_THRESHOLD:.2f}",
                "income_professional": f"{_RST_INCOME_PROFESSIONAL_THRESHOLD:.2f}",
                "purchases": f"{_RST_PURCHASES_THRESHOLD:.2f}",
            },
            "exceeds_income_professional": sales_q > _RST_INCOME_PROFESSIONAL_THRESHOLD,
            "exceeds_income_general": sales_q > _RST_INCOME_GENERAL_THRESHOLD,
            "exceeds_purchases": purchases_q > _RST_PURCHASES_THRESHOLD,
            "card_retention_note": self.env._(
                "Under RST, card ITBIS retention (Norma General 06-2023) is not automatically recoverable "
                "through IT-1 Box 27. Refer to DGII Consulta 16-2024 and await the implementing regulation "
                "for Ley 30-26 Art. 25."
            ),
        }

    @api.model
    def source_fingerprint(
        self,
        unit_companies,
        declaration_type,
        date_from,
        date_to,
        use_sudo=False,
        prior_carryforward_amount=0.0,
        prior_declaration=False,
        stream_cache=None,
        card_retention_state=None,
        card_retention_overrides=None,
        external_overrides=None,
        opening_credit_state=None,
    ):
        """Return a deterministic SHA-256 hex digest over actual reported outputs for ``declaration_type``."""
        if external_overrides is None:
            external_overrides = card_retention_overrides
        anchor = (unit_companies[:1] or self.env.company)._l10n_do_tax_unit_company()
        active_ids, _archived = anchor._l10n_do_tax_unit_company_groups()
        if not active_ids:
            active_ids = [anchor.id]
        env_det = (
            self.sudo()
            .with_context(
                lang="en_US",
                tz="UTC",
                allowed_company_ids=sorted(active_ids),
                active_test=True,
            )
            .env
        )
        anchor_det = env_det["res.company"].browse(anchor.id)
        prior_det = prior_declaration.with_env(env_det) if prior_declaration else False
        payload = {
            "type": declaration_type,
            "from": str(date_from),
            "to": str(date_to),
            "anchor": anchor_det.id,
        }
        tax_regime = anchor_det._l10n_do_tax_unit_tax_regime_for_date(date_to)
        if tax_regime and tax_regime != "ordinary":
            payload["tax_regime"] = tax_regime
        if declaration_type in ("606", "607", "608", "609"):
            serializer = env_det["l10n_do_dgii_reports.serializer"]
            builder = getattr(serializer, f"build_{declaration_type}")
            res = builder(anchor_det, date_from, date_to, require_full_access=False, stream_cache=stream_cache)
            payload["rows"] = res.get("rows", [])
            summary = res.get("summary", {})
            if declaration_type in ("607", "608"):
                payload["summary"] = summary
            else:
                payload["filing_obligation"] = summary.get("filing_obligation", "")
            payload["issues"] = sorted(
                (str(key), str((entry or {}).get("level", ""))) for key, entry in (res.get("issues") or {}).items()
            )
        else:
            full_ids = anchor._l10n_do_tax_unit_company_ids(include_archived=True) or [anchor.id]
            full_unit = env_det["res.company"].with_context(active_test=False).browse(sorted(full_ids))
            streams_det = self.with_env(env_det)
            wh = streams_det.withholding_stream(full_unit, date_from, date_to, use_sudo=True, stream_cache=stream_cache)
            evaluator = env_det["l10n_do_dgii_reports.report.evaluator"]
            if declaration_type == "ir17":
                period_code = f"{date_from.year:04d}{date_from.month:02d}"
                xmlid = (
                    "l10n_do_dgii_reports.report_ir17_2026"
                    if period_code >= IR17_2026_START
                    else "l10n_do_dgii_reports.report_ir17_2025"
                )
                eval_res = evaluator.evaluate_report(
                    xmlid,
                    anchor_det,
                    date_from,
                    date_to,
                    prior_declaration=prior_det,
                    use_sudo=True,
                    external_overrides=external_overrides,
                    stream_cache=stream_cache,
                )
                pre_issues = streams_det.ir17_preflight_issues(
                    full_unit,
                    date_from,
                    date_to,
                    report_xmlid=xmlid,
                    use_sudo=True,
                    stream_cache=stream_cache,
                )
                issues = list(wh.get("issues", [])) + list(pre_issues)
                payload["ir6_rows"] = sorted(
                    (
                        r.get("partner_tax_id", ""),
                        r.get("ncf", ""),
                        str(r.get("payment_date", "")),
                        r.get("box_code", ""),
                        float_repr(r.get("base_amount", 0.0), 2),
                        float_repr(r.get("isr_withheld", 0.0), 2),
                    )
                    for r in wh.get("ir6_rows", [])
                )
            else:
                eval_res = evaluator.evaluate_report(
                    "l10n_do_dgii_reports.report_it1",
                    anchor_det,
                    date_from,
                    date_to,
                    prior_declaration=prior_det,
                    use_sudo=True,
                    external_overrides=external_overrides,
                    stream_cache=stream_cache,
                )
                docs_det = streams_det.document_stream(
                    full_unit, date_from, date_to, use_sudo=True, stream_cache=stream_cache
                )
                values_by_code = {line["code"]: line["amount"] for line in eval_res["lines"] if line.get("code")}
                pre_issues = streams_det.it1_preflight_issues(
                    full_unit,
                    date_from,
                    date_to,
                    values_by_code,
                    use_sudo=True,
                    stream_cache=stream_cache,
                )
                issues = list(wh.get("issues", [])) + list(pre_issues)
                card_sum = streams_det.card_sales_summary(
                    full_unit, date_from, date_to, use_sudo=True, stream_cache=stream_cache
                )
                payload["excluded_move_ids"] = sorted(docs_det.get("excluded_move_ids", ()))
                payload["anexo_quantities"] = sorted(
                    streams_det.anexo_a_quantities(
                        full_unit, date_from, date_to, use_sudo=True, stream_cache=stream_cache
                    ).items()
                )
                payload["card_sales_summary"] = [
                    float_repr(float(card_sum.get("card_gross", 0.0)), 2),
                    float_repr(float(card_sum.get("card_base_ex_itbis_tip", 0.0)), 2),
                    int(card_sum.get("tx_count", 0)),
                    float_repr(float(card_sum.get("estimate_amount", 0.0)), 2),
                ]
                if card_retention_state is not None:
                    payload["card_retention"] = list(card_retention_state)
                ledger_total = streams_det.card_retention_ledger_total(
                    full_unit, date_from, date_to, use_sudo=True, stream_cache=stream_cache
                )
                if not anchor_det.currency_id.is_zero(ledger_total):
                    payload["card_retention_ledger_amount"] = float_repr(float(ledger_total), 2)
                payload["warnings"] = sorted(
                    (str(w.get("code", "")), float_repr(float(w.get("guide_diff", 0.0)), 2))
                    for w in eval_res.get("warnings", [])
                )
            payload["boxes"] = [
                (line.get("code", ""), float_repr(float(line.get("amount", 0.0)), 6))
                for line in eval_res.get("lines", [])
            ]
            payload["supplier_summaries"] = [
                (
                    s.get("partner_id"),
                    s.get("partner_tax_id", ""),
                    s.get("partner_name", ""),
                    s.get("document_count", 0),
                    float_repr(float(s.get("base_amount", 0.0)), 2),
                    float_repr(float(s.get("itbis_withheld", 0.0)), 2),
                    float_repr(float(s.get("isr_withheld", 0.0)), 2),
                    [
                        (
                            r.get("ncf", ""),
                            r.get("invoice_date", ""),
                            r.get("payment_date", ""),
                            r.get("concept", ""),
                            float_repr(float(r.get("base_amount", 0.0)), 2),
                            float_repr(float(r.get("itbis_withheld", 0.0)), 2),
                            float_repr(float(r.get("isr_withheld", 0.0)), 2),
                        )
                        for r in (s.get("document_rows") or [])
                    ],
                )
                for s in wh.get("supplier_summaries", [])
            ]
            payload["carry_forward"] = float_repr(float(prior_carryforward_amount or 0.0), 2)
            if opening_credit_state is not None:
                payload["opening_credit"] = list(opening_credit_state)
            payload["issues"] = sorted((str(i.get("code", "")), str(i.get("level", ""))) for i in issues)
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    # ------------------------------------------------------------------
    # Custom report expression methods (allowlisted by report_evaluator)
    # ------------------------------------------------------------------

    @api.model
    def _eval_sales_by_prefix(
        self,
        unit_companies,
        date_from,
        date_to,
        prefixes,
        use_sudo=False,
        include_credit=False,
        stream_cache=None,
    ):
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        expected_bucket = {
            ("B01", "E31"): "ANEXO_A_01",
            ("B02", "E32"): "ANEXO_A_02",
            ("B03", "E33"): "ANEXO_A_03",
            ("B04", "E34"): "ANEXO_A_04",
            ("B12",): "ANEXO_A_05",
            ("B14", "E44"): "ANEXO_A_06",
            ("B15", "E45"): "ANEXO_A_07",
            ("B16", "E46"): "ANEXO_A_08",
        }.get(prefixes)
        total = 0.0
        for move in docs["sales_moves"]:
            if expected_bucket is not None:
                if self._anexo_a_doc_bucket(move) != expected_bucket:
                    continue
            else:
                if self._move_prefix(move) not in prefixes:
                    continue
                if include_credit:
                    if move.move_type != "out_refund":
                        continue
                elif move.move_type != "out_invoice":
                    continue
                if not include_credit and move.debit_origin_id and prefixes != ("B03", "E33"):
                    continue
            total += abs(move.amount_untaxed_signed)
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_anexo_a_ncf_01_31(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self._eval_sales_by_prefix(
            unit_companies, date_from, date_to, ("B01", "E31"), use_sudo=use_sudo, stream_cache=stream_cache
        )

    @api.model
    def _custom_anexo_a_ncf_02_32(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        """Anexo A Box 2 = OFV_Consumer_Summary.untaxed + accepted_E32.untaxed (zero double-counting)."""
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        csmr = self.consumer_summary_607(
            unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        e32_untaxed = sum(abs(m.amount_untaxed_signed) for m in docs["accepted_e32_moves"])
        currency = unit_companies[:1].currency_id
        return currency.round(csmr["untaxed"] + e32_untaxed) if currency else round(csmr["untaxed"] + e32_untaxed, 2)

    @api.model
    def _custom_anexo_a_ncf_03_33(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self._eval_sales_by_prefix(
            unit_companies, date_from, date_to, ("B03", "E33"), use_sudo=use_sudo, stream_cache=stream_cache
        )

    @api.model
    def _custom_anexo_a_ncf_04_34(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self._eval_sales_by_prefix(
            unit_companies,
            date_from,
            date_to,
            ("B04", "E34"),
            use_sudo=use_sudo,
            include_credit=True,
            stream_cache=stream_cache,
        )

    @api.model
    def _custom_anexo_a_ncf_12(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self._eval_sales_by_prefix(
            unit_companies, date_from, date_to, ("B12",), use_sudo=use_sudo, stream_cache=stream_cache
        )

    @api.model
    def _custom_anexo_a_ncf_14_44(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self._eval_sales_by_prefix(
            unit_companies, date_from, date_to, ("B14", "E44"), use_sudo=use_sudo, stream_cache=stream_cache
        )

    @api.model
    def _custom_anexo_a_ncf_15_45(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self._eval_sales_by_prefix(
            unit_companies, date_from, date_to, ("B15", "E45"), use_sudo=use_sudo, stream_cache=stream_cache
        )

    @api.model
    def _custom_anexo_a_ncf_16_46(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self._eval_sales_by_prefix(
            unit_companies, date_from, date_to, ("B16", "E46"), use_sudo=use_sudo, stream_cache=stream_cache
        )

    @api.model
    def _custom_anexo_a_art338_over_30_days(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        currency = unit_companies[:1].currency_id
        total = sum(abs(m.amount_untaxed_signed) for m in docs["art_338_cn_moves"])
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_anexo_a_pay_bucket(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        bucket = (subformula or "other").strip()
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        total = sum(self.resolve_607_payment_forms(m, date_to).get(bucket, 0.0) for m in docs["sales_moves"])
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_anexo_a_income_bucket(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        income_code = (subformula or "01").strip()
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        art338_ids = set(docs["art_338_cn_moves"].ids)
        total = 0.0
        for move in docs["sales_moves"]:
            if move.id in art338_ids:
                continue
            code = move.l10n_do_fiscal_income_type or move.company_id.l10n_do_fiscal_default_income_type or "01"
            if code != income_code:
                continue
            sign = -1.0 if move.move_type == "out_refund" else 1.0
            total += sign * abs(move.amount_untaxed_signed)
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_anexo_a_itbis_withheld_others(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        wh = self.withholding_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        Move = self._model("account.move", use_sudo)
        total = 0.0
        for iid, info in wh.get("invoice_withholdings", {}).items():
            inv = Move.browse(iid)
            if self._move_prefix(inv) in ("B15", "E45"):
                continue
            total += info.get("itbis_withheld", 0.0)
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_anexo_a_itbis_withheld_state(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        wh = self.withholding_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        Move = self._model("account.move", use_sudo)
        total = 0.0
        for iid, info in wh.get("invoice_withholdings", {}).items():
            inv = Move.browse(iid)
            if self._move_prefix(inv) in ("B15", "E45"):
                total += info.get("itbis_withheld", 0.0)
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_anexo_a_606_special_regimes(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        total = 0.0
        for move in docs["purchase_moves"]:
            if self._move_prefix(move) in ("B14", "E44"):
                sign = -1.0 if move.move_type == "in_refund" else 1.0
                total += sign * abs(move.amount_untaxed_signed)
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _untagged_purchase_itbis_totals(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Sum untagged deductible purchase ITBIS (e.g., user 18% or pre-upgrade 1.8%) without double-counting."""
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        eligible_moves = self._rst_deductible_purchase_moves(
            unit_companies, docs, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        totals = {"goods": 0.0, "services": 0.0}
        tagged_purchase_tags = (
            _ITBIS_PURCHASE_GOODS_TAGS
            | _ITBIS_PURCHASE_SERVICES_TAGS
            | _ITBIS_PURCHASE_IMPORTS_TAGS
            | _ITBIS_COST_PURCHASE_TAGS
            | _ITBIS_PROP_PURCHASE_TAGS
        )
        for move in eligible_moves:
            for line in move.line_ids.filtered("tax_line_id"):
                if self._aml_tag_names(line) & tagged_purchase_tags:
                    continue
                if self._classify_tax_line_606(line) != "itbis_deductible":
                    continue
                tax = line.tax_line_id
                if round(abs(tax.amount), 2) == 1.8:
                    totals["services"] += line.balance
                    continue
                matching_lines = [pl for pl in move.invoice_line_ids if tax in pl.tax_ids.flatten_taxes_hierarchy()]
                has_service = any(getattr(pl, "l10n_do_item_kind", False) == "service" for pl in matching_lines)
                has_goods = any(getattr(pl, "l10n_do_item_kind", False) in ("goods", "asset") for pl in matching_lines)
                if has_service and not has_goods:
                    totals["services"] += line.balance
                else:
                    totals["goods"] += line.balance
        return totals

    @api.model
    def _custom_anexo_a_itbis_deductible(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        bucket = (subformula or "goods").strip()
        untagged = self._untagged_purchase_itbis_totals(
            unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        direct = self._direct_deductible_purchase_itbis(
            unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        if bucket == "services":
            total = direct["services"] + untagged["services"]
        else:
            total = direct["goods"] + direct["imports"] + untagged["goods"]
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_anexo_a_prop_amount(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        return self.tag_sum(
            unit_companies,
            date_from,
            date_to,
            "tax.itbis.prop.purchase",
            use_sudo=use_sudo,
            scope="documents",
            stream_cache=stream_cache,
        )

    @api.model
    def _custom_anexo_a_prop_coeff(
        self,
        unit_companies,
        date_from,
        date_to,
        subformula=None,
        use_sudo=False,
        evaluator_ctx=None,
        stream_cache=None,
        rounded=True,
        **_kw,
    ):
        prop_base = self._custom_anexo_a_prop_amount(
            unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        if not prop_base or not evaluator_ctx:
            return 0.0
        b1 = evaluator_ctx.get("ANEXO_A_11", 0.0)
        b2 = evaluator_ctx.get("IT1_02", 0.0)
        b5 = evaluator_ctx.get("IT1_05", 0.0)
        b10 = evaluator_ctx.get("IT1_10", 0.0)
        if not b1:
            return 0.0
        ratio = max(0.0, min(1.0, (b2 + b5 + b10) / b1))
        return round(ratio, 6) if rounded else ratio

    @api.model
    def _custom_it1_exempt_bucket(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        """Split IT-1 non-taxable sales into export goods (Box 2), export services (Box 3), and local exempt (Box 4)."""
        bucket = (subformula or "local_exempt").strip()
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        art338_ids = set(docs["art_338_cn_moves"].ids)
        total = 0.0
        for move in docs["sales_moves"]:
            if move.id in art338_ids:
                continue
            prefix = self._move_prefix(move)
            is_export = prefix in ("B16", "E46") or move.commercial_partner_id._l10n_do_is_foreign_buyer()
            sign = -1.0 if move.move_type == "out_refund" else 1.0
            for line in move.invoice_line_ids.filtered(lambda inv_line: inv_line.display_type == "product"):
                tags = self._aml_tag_names(line)
                is_exempt_tax = bool(
                    tags
                    & {
                        "base.itbis.exempt.sale",
                        "base.untaxed.sales.services",
                        "base.good.export",
                        "base.service.export",
                    }
                )
                if not is_exempt_tax and line.tax_ids:
                    flat = line.tax_ids.flatten_taxes_hierarchy()
                    is_exempt_tax = all(t.amount == 0.0 and not t.is_withholding_tax for t in flat)
                if not is_exempt_tax:
                    continue
                item_kind = getattr(line, "l10n_do_item_kind", False) or (
                    "service" if (not line.product_id or line.product_id.type == "service") else "goods"
                )
                if bucket == "export_goods" and is_export and item_kind == "goods":
                    total += sign * abs(line.balance)
                elif bucket == "export_services" and is_export and item_kind != "goods":
                    total += sign * abs(line.balance)
                elif bucket == "local_exempt" and not is_export:
                    total += sign * abs(line.balance)
        currency = unit_companies[:1].currency_id
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_it1_taxed_base(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        """IT-1 Boxes 11-14: resolve concept + upstream base tags per item plus untagged ITBIS lines."""
        rate = float((subformula or "18").strip())
        rate_int = int(round(rate))
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        art338_ids = set(docs["art_338_cn_moves"].ids)
        tagged = self.tag_sum(
            unit_companies,
            date_from,
            date_to,
            f"-base.itbis.{rate_int}.sale",
            use_sudo=use_sudo,
            scope="documents",
            exclude_move_ids=art338_ids,
            stream_cache=stream_cache,
        )
        untagged = 0.0
        currency = unit_companies[:1].currency_id
        for move in docs["sales_moves"]:
            if move.id in art338_ids:
                continue
            for line in move.invoice_line_ids.filtered(lambda inv_line: inv_line.display_type == "product"):
                tags = self._aml_tag_names(line)
                if tags & (_ALL_ITBIS_SALE_BASE_TAGS | {"base.depreciable"}):
                    continue
                if not line.tax_ids:
                    continue
                flat = line.tax_ids.flatten_taxes_hierarchy().filtered(
                    lambda t: not t.is_withholding_tax and t.amount_type == "percent"
                )
                if any(round(abs(t.amount), 2) == rate for t in flat):
                    untagged += -line.balance
                elif rate_int == 18 and any(round(abs(t.amount), 2) == 1.8 for t in flat):
                    # 18% on 10% of the total amount corresponds to 10% taxed at 18%.
                    untagged += (-line.balance) * 0.10
        total = tagged + untagged
        return currency.round(total) if currency else round(total, 2)

    @api.model
    def _custom_it1_tax_charged(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        """IT-1 Boxes 16-19: resolve concept + upstream tax tags per item plus untagged ITBIS / 1.8% lines."""
        rate = float((subformula or "18").strip())
        rate_int = int(round(rate))
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        art338_ids = set(docs["art_338_cn_moves"].ids)
        tagged = self.tag_sum(
            unit_companies,
            date_from,
            date_to,
            f"-tax.itbis.{rate_int}.sale",
            use_sudo=use_sudo,
            scope="documents",
            exclude_move_ids=art338_ids,
            stream_cache=stream_cache,
        )
        untagged = 0.0
        currency = unit_companies[:1].currency_id
        for move in docs["sales_moves"]:
            if move.id in art338_ids:
                continue
            for line in move.line_ids.filtered("tax_line_id"):
                if self._aml_tag_names(line) & _ITBIS_SALE_TAGS:
                    continue
                tax = line.tax_line_id
                if tax.is_withholding_tax or tax.amount_type != "percent":
                    continue
                tax_rate = round(abs(tax.amount), 2)
                if tax_rate == rate or (rate_int == 18 and tax_rate == 1.8):
                    untagged += -line.balance
        total = tagged + untagged
        return currency.round(total) if currency else round(total, 2)

    def _is_ordinary_buyer_rst_supplier_bill(self, move):
        if move.move_type != "in_invoice":
            return False
        doc_date = move.invoice_date or move.date
        if move.commercial_partner_id.l10n_do_fiscal_tax_regime != "rst":
            return False
        if move.company_id._l10n_do_tax_unit_tax_regime_for_date(doc_date) == "rst":
            return False
        currency = move.company_id.currency_id
        gross_itbis = currency.round(abs((self._purchase_tax_amounts(move) or {}).get("itbis_invoiced") or 0.0))
        return currency.compare_amounts(gross_itbis, 0.0) > 0

    def _rst_deductible_purchase_moves(self, unit_companies, docs, date_from, date_to, use_sudo=False, stream_cache=None):
        """Tie RST-supplier ITBIS deductibility to the period in which net 100% ITBIS withholding occurred."""
        purchase_moves = docs["purchase_moves"]
        wh = self.withholding_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        bill_wh = wh.get("bill_withholdings", {})
        Move = self._model("account.move", use_sudo)
        prior_moves = (
            Move.browse(sorted(wh.get("prior_month_606_bill_ids", ()))).exists().filtered(
                lambda m: m.company_id in unit_companies
            )
        )
        prev_day = date_from - timedelta(days=1)
        eligible = Move
        eligible_rst_bill_ids = set()
        seen = set()
        rst_deferred_refunds = []

        for move in purchase_moves | prior_moves:
            if move.id in seen:
                continue
            seen.add(move.id)
            if self._is_ordinary_buyer_rst_supplier_bill(move):
                currency = move.company_id.currency_id
                bill_currency = move.currency_id or currency
                net_itbis_cmp = self._net_bill_itbis_in_currency(move, date_to=date_to)
                if bill_currency.compare_amounts(net_itbis_cmp, 0.0) <= 0:
                    continue
                period_wh = currency.round(abs((bill_wh.get(move.id) or {}).get("itbis_withheld") or 0.0))
                if currency.compare_amounts(period_wh, 0.0) <= 0:
                    continue
                cum_wh_cmp = self._bill_itbis_withheld_up_to(move, date_to, use_sudo=use_sudo, in_bill_currency=True)
                if bill_currency.compare_amounts(cum_wh_cmp, net_itbis_cmp) < 0:
                    continue
                eligible |= move
                eligible_rst_bill_ids.add(move.id)
                # Include prior-period linked credit notes that waited for the bill's withholding settlement.
                for credit in self._eligible_posted_reversals(move, date_to=date_to):
                    c_date = credit.invoice_date or credit.date
                    if c_date and c_date < date_from and credit.id not in seen:
                        seen.add(credit.id)
                        eligible |= credit
                continue
            if move not in purchase_moves:
                continue
            if (
                move.move_type == "in_refund"
                and move.reversed_entry_id
                and self._is_ordinary_buyer_rst_supplier_bill(move.reversed_entry_id)
            ):
                rst_deferred_refunds.append(move)
                continue
            eligible |= move

        for refund in rst_deferred_refunds:
            orig = refund.reversed_entry_id
            if orig.id in eligible_rst_bill_ids:
                eligible |= refund
                continue
            orig_date = orig.invoice_date or orig.date
            if orig_date and orig_date < date_from:
                orig_currency = orig.currency_id or orig.company_id.currency_id
                orig_net_before = self._net_bill_itbis_in_currency(orig, date_to=prev_day)
                if orig_currency.compare_amounts(orig_net_before, 0.0) > 0:
                    orig_wh_before = self._bill_itbis_withheld_up_to(
                        orig, prev_day, use_sudo=use_sudo, in_bill_currency=True
                    )
                    if (
                        orig_currency.compare_amounts(orig_wh_before, 0.0) > 0
                        and orig_currency.compare_amounts(orig_wh_before, orig_net_before) >= 0
                    ):
                        eligible |= refund
        return eligible

    @api.model
    def _direct_deductible_purchase_itbis(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Sum direct deductible purchase ITBIS strictly from tax lines, excluding proportional-tagged lines."""
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        eligible_moves = self._rst_deductible_purchase_moves(
            unit_companies, docs, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        totals = {"goods": 0.0, "services": 0.0, "imports": 0.0}
        for move in eligible_moves:
            for line in move.line_ids.filtered("tax_line_id"):
                tags = self._aml_tag_names(line)
                if tags & _ITBIS_PROP_PURCHASE_TAGS:
                    continue
                amt = line.balance
                if tags & _ITBIS_PURCHASE_IMPORTS_TAGS:
                    totals["imports"] += amt
                elif tags & _ITBIS_PURCHASE_SERVICES_TAGS:
                    totals["services"] += amt
                elif tags & _ITBIS_PURCHASE_GOODS_TAGS:
                    totals["goods"] += amt
        return totals

    @api.model
    def _proportional_itbis_split(self, unit_companies, date_from, date_to, use_sudo=False, stream_cache=None):
        """Split proportional ITBIS (tax.itbis.prop.purchase) into goods, services, and imports."""
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        eligible_moves = self._rst_deductible_purchase_moves(
            unit_companies, docs, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        split = {"goods": 0.0, "services": 0.0, "imports": 0.0}
        for move in eligible_moves:
            for line in move.line_ids.filtered("tax_line_id"):
                line_tags = self._aml_tag_names(line)
                if not (line_tags & _ITBIS_PROP_PURCHASE_TAGS):
                    continue
                tax = line.tax_line_id
                tax_amt = line.balance
                if line_tags & _ITBIS_PURCHASE_IMPORTS_TAGS:
                    split["imports"] += tax_amt
                    continue
                matching_lines = [
                    pl
                    for pl in move.invoice_line_ids
                    if pl.display_type == "product" and tax in pl.tax_ids.flatten_taxes_hierarchy()
                ]
                if not matching_lines:
                    split["goods"] += tax_amt
                    continue
                total_base = sum(abs(pl.balance) for pl in matching_lines)
                if total_base <= 0.0:
                    split["goods"] += tax_amt
                    continue
                for pl in matching_lines:
                    share = tax_amt * (abs(pl.balance) / total_base)
                    pl_tags = self._aml_tag_names(pl)
                    kind = getattr(pl, "l10n_do_item_kind", False)
                    if pl_tags & (_BASE_ITBIS_PURCHASE_IMPORTS_TAGS | _ITBIS_PURCHASE_IMPORTS_TAGS):
                        split["imports"] += share
                    elif kind == "service" or (not kind and (not pl.product_id or pl.product_id.type == "service")):
                        split["services"] += share
                    else:
                        split["goods"] += share
        return split

    @api.model
    def _custom_it1_deductible_bucket(
        self,
        unit_companies,
        date_from,
        date_to,
        subformula=None,
        use_sudo=False,
        evaluator_ctx=None,
        stream_cache=None,
        **_kw,
    ):
        bucket = (subformula or "goods").strip()
        currency = unit_companies[:1].currency_id
        untagged = self._untagged_purchase_itbis_totals(
            unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        direct = self._direct_deductible_purchase_itbis(
            unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        prop_split = self._proportional_itbis_split(
            unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache
        )
        coeff = self._custom_anexo_a_prop_coeff(
            unit_companies,
            date_from,
            date_to,
            use_sudo=use_sudo,
            evaluator_ctx=evaluator_ctx,
            stream_cache=stream_cache,
            rounded=False,
        )
        admitted_raw = {key: prop_split[key] * coeff for key in ("goods", "services", "imports")}
        round_fn = currency.round if currency else (lambda v: round(v, 2))
        total_admitted = round_fn(sum(admitted_raw.values()))
        admitted_rounded = {key: round_fn(val) for key, val in admitted_raw.items()}
        residual = round_fn(total_admitted - sum(admitted_rounded.values()))
        if residual:
            nonzero = [key for key, val in admitted_raw.items() if abs(val) > 0.0]
            if nonzero:
                largest = max(nonzero, key=lambda key: (abs(admitted_raw[key]), key == "goods", key == "services"))
                admitted_rounded[largest] = round_fn(admitted_rounded[largest] + residual)
        untagged_amt = untagged.get(bucket, 0.0)
        total = direct[bucket] + untagged_amt + admitted_rounded[bucket]
        return round_fn(total)

    @api.model
    def ir17_preflight_issues(
        self, unit_companies, date_from, date_to, report_xmlid=None, use_sudo=False, stream_cache=None
    ):
        """Return blocking IR-17 issues for withheld amounts mapping to boxes absent from the period's form."""
        period_code = f"{date_from.year:04d}{date_from.month:02d}"
        if not report_xmlid:
            report_xmlid = (
                "l10n_do_dgii_reports.report_ir17_2026"
                if period_code >= IR17_2026_START
                else "l10n_do_dgii_reports.report_ir17_2025"
            )
        wh = self.withholding_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        report = self.env.ref(report_xmlid, raise_if_not_found=False)
        if not report:
            return []
        report = report.sudo() if use_sudo else report
        sections = report.section_report_ids if report.section_report_ids else report
        valid_boxes = set()
        for sec in sections:
            for expr in sec.line_ids.expression_ids:
                if expr.engine == "custom" and (expr.formula or "").strip() == "ir17_box_amount":
                    valid_boxes.add((expr.subformula or "").strip().zfill(2))
        issues = list(self._unresolved_eligibility_issues(docs, scope="purchases")) + list(
            self._excluded_eligibility_warnings(docs, scope="purchases")
        )
        for box_code, amount in sorted((wh.get("ir17_boxes") or {}).items()):
            norm_code = str(box_code).strip().zfill(2)
            if amount and norm_code not in valid_boxes:
                label = _IR17_BOX_CONCEPT_LABELS.get(norm_code, norm_code)
                issues.append(
                    {
                        "level": "danger",
                        "code": f"ir17_unmapped_box_{norm_code}",
                        "message": self.env._(
                            "Withheld ISR of %(amount).2f maps to IR-17 Box %(box)s (%(label)s), "
                            "which does not exist on the %(period)s IR-17 form.",
                            amount=amount,
                            box=norm_code,
                            label=label,
                            period=period_code,
                        ),
                    }
                )
            elif amount < -0.004 and norm_code in valid_boxes:
                label = _IR17_BOX_CONCEPT_LABELS.get(norm_code, norm_code)
                issues.append(
                    {
                        "level": "warning",
                        "code": f"ir17_negative_box_{norm_code}",
                        "message": self.env._(
                            "IR-17 Box %(box)s (%(label)s) is negative (%(amount).2f) due to credit notes "
                            "exceeding withholdings. Verify treatment in the Oficina Virtual before filing.",
                            box=norm_code,
                            label=label,
                            amount=amount,
                        ),
                    }
                )
        return issues

    @api.model
    def it1_preflight_issues(
        self, unit_companies, date_from, date_to, values_by_code, use_sudo=False, stream_cache=None
    ):
        """Return blocking IT-1 preflight issues across eligibility, purchases, sales, taxes, and Box 10."""
        docs = self.document_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        issues = list(self._unresolved_eligibility_issues(docs, scope="all")) + list(
            self._excluded_eligibility_warnings(docs, scope="all")
        )
        for move in docs["sales_moves"]:
            currency = move.company_id.currency_id
            if any(
                line.display_type == "product" and not currency.is_zero(line.balance) and not line.tax_ids
                for line in move.invoice_line_ids
            ):
                issues.append(
                    {
                        "level": "danger",
                        "code": f"it1_untaxed_sale_line_{move.id}",
                        "model": "account.move",
                        "res_id": move.id,
                        "message": self.env._(
                            "Invoice %(move)s has a product line without any tax. "
                            "Assign ITBIS or an exempt tax before filing IT-1.",
                            move=move.display_name,
                        ),
                    }
                )
            for um_move, um_tax in self._sales_tax_amounts(move)["unmapped_taxes"]:
                issues.append(
                    {
                        "level": "danger",
                        "code": f"it1_unmapped_sale_tax_{um_move.id}_{um_tax.id}",
                        "model": "account.move",
                        "res_id": um_move.id,
                        "message": self.env._(
                            "Tax %(tax)s on %(move)s has no e-CF invoicing indicator or concept tax tags. "
                            "Configure it before filing IT-1.",
                            tax=um_tax.name,
                            move=um_move.display_name,
                        ),
                    }
                )
        for move in docs["purchase_moves"]:
            p_taxes = self._purchase_tax_amounts(move)
            prefix = self._move_prefix(move)
            currency = move.company_id.currency_id
            if (
                prefix in _CONSUMER_DOCUMENT_PREFIXES
                and currency.compare_amounts(abs(p_taxes.get("itbis_invoiced") or 0.0), 0.0) > 0
            ):
                issues.append(
                    {
                        "level": "danger",
                        "code": f"it1_consumer_purchase_itbis_{move.id}",
                        "model": "account.move",
                        "res_id": move.id,
                        "message": self.env._(
                            "This is a Factura de Consumo (%(prefix)s) on %(bill)s. "
                            "Ask your supplier for an invoice with your RNC to claim its ITBIS.",
                            prefix=prefix,
                            bill=move.display_name,
                        ),
                    }
                )
            for um_move, um_tax in p_taxes["unmapped_taxes"]:
                issues.append(
                    {
                        "level": "danger",
                        "code": f"it1_unmapped_purchase_tax_{um_move.id}_{um_tax.id}",
                        "model": "account.move",
                        "res_id": um_move.id,
                        "message": self.env._(
                            "Tax %(tax)s on %(move)s has no e-CF invoicing indicator or concept tax tags. "
                            "Configure it before filing IT-1.",
                            tax=um_tax.name,
                            move=um_move.display_name,
                        ),
                    }
                )
        values = values_by_code or {}
        art338_ids = set(docs["art_338_cn_moves"].ids)
        rounding_delta = 0.0
        has_18of10_sale = False
        for move in docs["sales_moves"]:
            if move.id in art338_ids:
                continue
            for line in move.line_ids:
                if line.display_type == "rounding" and not line.tax_repartition_line_id:
                    rounding_delta += -line.balance
                elif (
                    line.tax_line_id
                    and not line.tax_line_id.is_withholding_tax
                    and line.tax_line_id.amount_type == "percent"
                    and round(abs(line.tax_line_id.amount), 2) == 1.8
                ):
                    has_18of10_sale = True

        if "IT1_01" in values or "IT1_09" in values:
            unfloored_box10 = float(values.get("IT1_01", 0.0) or 0.0) - float(values.get("IT1_09", 0.0) or 0.0)
        else:
            unfloored_box10 = float(values.get("IT1_10", 0.0) or 0.0)
        unfloored_box10 -= rounding_delta
        taxed_sum = sum(
            float(values.get(code, 0.0) or 0.0) for code in ("IT1_11", "IT1_12", "IT1_13", "IT1_14", "IT1_15")
        )
        if abs(unfloored_box10 - taxed_sum) > 0.05:
            first_sale = docs["sales_moves"][:1]
            anexo_38 = float(values.get("ANEXO_A_38", 0.0) or 0.0)
            if has_18of10_sale and abs(anexo_38) <= 0.005:
                msg = self.env._(
                    "IT-1 Box 10 (%(box10).2f) does not equal the sum of Boxes 11 to 15 (%(taxed).2f). "
                    "Complete Anexo A boxes 34 to 38 (non-subject construction amount) for 1.8%% sales.",
                    box10=unfloored_box10,
                    taxed=taxed_sum,
                )
            else:
                msg = self.env._(
                    "IT-1 Box 10 (%(box10).2f) does not equal the sum of Boxes 11 to 15 (%(taxed).2f). "
                    "Check untaxed or misclassified sales lines.",
                    box10=unfloored_box10,
                    taxed=taxed_sum,
                )
            issues.append(
                {
                    "level": "danger",
                    "code": "it1_box10_mismatch",
                    "model": "account.move" if first_sale else False,
                    "res_id": first_sale.id if first_sale else False,
                    "message": msg,
                }
            )
        neg_bases = [
            f"{code}={float(values.get(code, 0.0) or 0.0):.2f}"
            for code in ("IT1_11", "IT1_12", "IT1_13", "IT1_14", "IT1_15")
            if float(values.get(code, 0.0) or 0.0) < -0.005
        ]
        if neg_bases:
            issues.append(
                {
                    "level": "warning",
                    "code": "it1_negative_taxable_base",
                    "message": self.env._(
                        "Negative taxable base detected (%(boxes)s). The DGII IT-1 Excel workbook applies ABS to "
                        "negative bases; verify sign treatment in the Oficina Virtual before filing.",
                        boxes=", ".join(neg_bases),
                    ),
                }
            )
        prop_itbis = float(values.get("ANEXO_A_53", 0.0) or 0.0)
        # Match DGII IT-1 workbook cell W85 (excludes Box 2 export goods and Box 5 exempt by destination).
        exempt_sales = sum(
            float(values.get(code, 0.0) or 0.0) for code in ("IT1_03", "IT1_04", "IT1_06", "IT1_07", "IT1_08")
        )
        if prop_itbis > 0.004 and abs(exempt_sales) <= 0.005:
            issues.append(
                {
                    "level": "warning",
                    "code": "it1_prop_no_exempt_sales",
                    "message": self.env._(
                        "Anexo A Box 53 (%(prop).2f) has ITBIS subject to proportionality with zero exempt sales. "
                        "The DGII IT-1 workbook returns 0 in W85 when there are no exempt operations; reclassify "
                        "this purchase ITBIS as directly deductible if all sales are taxable.",
                        prop=prop_itbis,
                    ),
                }
            )
        return issues

    @api.model
    def _custom_it1_section_a_box(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        box_code = (subformula or "").strip()
        wh = self.withholding_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        return wh.get("it1_section_a_bases", {}).get(box_code, 0.0)

    @api.model
    def _custom_ir17_box_amount(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        box_code = (subformula or "").strip().zfill(2)
        wh = self.withholding_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        return wh.get("ir17_boxes", {}).get(box_code, 0.0)

    @api.model
    def _custom_r9c_box_amount(
        self, unit_companies, date_from, date_to, subformula=None, use_sudo=False, stream_cache=None, **_kw
    ):
        key = (subformula or "").strip()
        wh = self.withholding_stream(unit_companies, date_from, date_to, use_sudo=use_sudo, stream_cache=stream_cache)
        return wh.get("r9c_boxes", {}).get(key, 0.0)
