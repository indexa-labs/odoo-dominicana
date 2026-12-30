# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
import math
from datetime import date

from odoo import Command, api, fields, models
from odoo.addons.account.models.company import MONTH_SELECTION
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import date_utils, float_repr

from ..tools.holidays import compute_due_date
from .event_streams import IR17_2026_START

DECLARATION_TYPES = [
    ("ir17", "IR-17 (Withholdings & R9C)"),
    ("606", "606 (Purchases)"),
    ("607", "607 (Sales)"),
    ("608", "608 (Voided NCFs)"),
    ("609", "609 (Foreign Payments)"),
    ("it1", "IT-1 (ITBIS & Anexo A)"),
]
DECLARATION_STATES = [
    ("draft", "Draft"),
    ("ready", "Ready"),
    ("filed", "Filed"),
    ("amended", "Amended"),
]
FILING_OBLIGATIONS = [
    ("required", "Required"),
    ("zero", "Zero Filing"),
    ("not_due", "Not Required"),
]
CSMR_MONETARY_KEYS = (
    "untaxed",
    "itbis",
    "isc",
    "other_tax",
    "tip",
    "cash",
    "bank",
    "card",
    "credit",
    "gift",
    "barter",
    "other",
)
REMITTANCE_ALLOWED_FIELDS = frozenset({"remitted_on", "evidence_file", "evidence_filename"})
CARD_RETENTION_STATUSES = [
    ("unanswered", "Unanswered"),
    ("confirmed", "Confirmed"),
    ("zero_confirmed", "Confirmed as Zero"),
]
CARD_RETENTION_SOURCES = [
    ("ofv", "DGII Oficina Virtual (Retenciones Compañías Adquirencia)"),
    ("acquirer_statement", "Acquirer Statement"),
    ("exempt_certificate", "Exemption Certificate"),
    ("no_card_sales", "No Card Sales"),
]
_VALID_CARD_RETENTION_SOURCES = frozenset(code for code, _label in CARD_RETENTION_SOURCES)
PROTECTED_LIFECYCLE_FIELDS = frozenset(
    {
        "state",
        "filed_on",
        "dgii_receipt_number",
        "source_fingerprint",
        "attachment_id",
        "ir6_attachment_id",
        "file_sha256",
        "revision",
        "prior_declaration_id",
        "superseded_by_id",
        "card_retention_status",
        "card_retention_source",
        "card_retention_confirmed_amount",
        "card_retention_estimate_amount",
        "card_retention_ledger_amount",
        "card_retention_confirmed_by",
        "card_retention_confirmed_on",
        "card_retention_note",
        "opening_credit_carryforward",
        "opening_credit_note",
        "opening_credit_set_by",
        "opening_credit_set_on",
    }
)


class DgiiDeclaration(models.Model):
    _name = "l10n_do_dgii_reports.declaration"
    _description = "DGII Monthly Declaration"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "period_code desc, declaration_type, revision desc, id desc"

    _unique_period_type_revision = models.Constraint(
        "UNIQUE(company_id, period_code, declaration_type, revision)",
        "A declaration already exists for this company, period, format, and revision.",
    )

    name = fields.Char(string="Reference", compute="_compute_name", store=True)
    company_id = fields.Many2one(
        "res.company",
        string="Tax Filing Unit",
        required=True,
        readonly=True,
        default=lambda self: self._default_anchor_company(),
        index=True,
        ondelete="restrict",
    )
    currency_id = fields.Many2one(
        "res.currency",
        related="company_id.currency_id",
        store=True,
        readonly=True,
    )
    period_year = fields.Integer(
        string="Year",
        required=True,
        default=lambda self: self._default_period().year,
    )
    period_month = fields.Selection(
        MONTH_SELECTION,
        string="Month",
        required=True,
        default=lambda self: str(self._default_period().month),
    )
    period_code = fields.Char(string="Period", compute="_compute_period", store=True, index=True)
    date_from = fields.Date(string="Start Date", compute="_compute_period", store=True)
    date_to = fields.Date(string="End Date", compute="_compute_period", store=True)
    due_date = fields.Date(compute="_compute_due_date", store=True)
    declaration_type = fields.Selection(DECLARATION_TYPES, string="Format", required=True, index=True)
    revision = fields.Integer(required=True, default=1, copy=False)
    state = fields.Selection(
        DECLARATION_STATES,
        string="Status",
        required=True,
        default="draft",
        tracking=True,
        copy=False,
        index=True,
    )
    filing_obligation = fields.Selection(
        FILING_OBLIGATIONS,
        required=True,
        default="required",
        copy=False,
    )
    is_zero_filing = fields.Boolean(string="Zero Filing", compute="_compute_is_zero_filing", store=True)
    row_count = fields.Integer(string="Rows", readonly=True, copy=False)

    file_name = fields.Char(readonly=True, copy=False)
    attachment_id = fields.Many2one("ir.attachment", string="TXT File", readonly=True, copy=False, ondelete="set null")
    file_sha256 = fields.Char(string="SHA-256", readonly=True, copy=False)
    ir6_file_name = fields.Char(string="IR-6 File Name", readonly=True, copy=False)
    ir6_attachment_id = fields.Many2one(
        "ir.attachment",
        string="IR-6 CSV File",
        readonly=True,
        copy=False,
        ondelete="set null",
    )

    source_fingerprint = fields.Char(readonly=True, copy=False)
    source_drifted = fields.Boolean(string="Source Data Changed", compute="_compute_source_drifted")
    actionable_errors = fields.Json(string="Preflight Checks", readonly=True, copy=False)
    has_actionable_errors = fields.Boolean(
        string="Has Issues",
        compute="_compute_has_actionable_errors",
        store=True,
    )
    has_blocking_errors = fields.Boolean(
        compute="_compute_has_blocking_errors",
    )
    evaluator_warnings = fields.Text(string="Return Warnings", readonly=True, copy=False)
    has_box32_warning = fields.Boolean(string="IT-1 Box 32 Warning", readonly=True, copy=False)
    box32_warning_message = fields.Text(string="Box 32 Verification Note", readonly=True, copy=False)

    card_retention_status = fields.Selection(
        CARD_RETENTION_STATUSES,
        required=True,
        default="unanswered",
        tracking=True,
        copy=False,
    )
    card_retention_source = fields.Selection(
        CARD_RETENTION_SOURCES,
        copy=False,
    )
    card_retention_confirmed_amount = fields.Monetary(
        string="Confirmed Card Retention",
        currency_field="currency_id",
        copy=False,
        help=(
            "Total reported under «Consultas» › «Retenciones Compañías Adquirencia» in the DGII Oficina Virtual. "
            "Currently governed by Norma General 06-2023 (2% of card sales excluding ITBIS and legal tip)."
        ),
    )
    card_retention_estimate_amount = fields.Monetary(
        string="Estimated Card Retention (2% Hint)",
        currency_field="currency_id",
        readonly=True,
        copy=False,
        help=(
            "Non-binding 2% reference estimate of card sales excluding ITBIS and legal tip. "
            "Never auto-applied to Anexo A Box 27."
        ),
    )
    card_retention_ledger_amount = fields.Monetary(
        string="Card Retention in Ledger (11080301)",
        currency_field="currency_id",
        readonly=True,
        copy=False,
        help=(
            "Posted balance on account 11080301 tagged tax.wh.itbis.card.n0623 for this period. "
            "Reconciled against your confirmed Box 27 value."
        ),
    )
    card_retention_confirmed_by = fields.Many2one(
        "res.users",
        readonly=True,
        copy=False,
        ondelete="set null",
    )
    card_retention_confirmed_on = fields.Date(
        readonly=True,
        copy=False,
    )
    card_retention_note = fields.Text(
        copy=False,
    )
    opening_credit_carryforward = fields.Monetary(
        string="Opening Credit Carry-Forward",
        currency_field="currency_id",
        copy=False,
        tracking=True,
    )
    opening_credit_note = fields.Text(
        string="Opening Carry-Forward Note",
        copy=False,
    )
    opening_credit_set_by = fields.Many2one(
        "res.users",
        readonly=True,
        copy=False,
        ondelete="set null",
    )
    opening_credit_set_on = fields.Date(
        readonly=True,
        copy=False,
    )

    dgii_receipt_number = fields.Char(string="DGII Receipt Number", readonly=True, tracking=True, copy=False)
    filed_on = fields.Date(readonly=True, tracking=True, copy=False)
    remitted_on = fields.Date(string="Paid to DGII On", tracking=True, copy=False)
    evidence_file = fields.Binary(string="Filing Proof", copy=False, attachment=True)
    evidence_filename = fields.Char(string="Proof File Name", copy=False)

    prior_declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        string="Previous Revision",
        readonly=True,
        copy=False,
        ondelete="set null",
    )
    superseded_by_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        readonly=True,
        copy=False,
        ondelete="set null",
    )

    line_606_ids = fields.One2many("l10n_do_dgii_reports.line_606", "declaration_id", readonly=True, copy=False)
    line_607_ids = fields.One2many("l10n_do_dgii_reports.line_607", "declaration_id", readonly=True, copy=False)
    line_608_ids = fields.One2many("l10n_do_dgii_reports.line_608", "declaration_id", readonly=True, copy=False)
    line_609_ids = fields.One2many("l10n_do_dgii_reports.line_609", "declaration_id", readonly=True, copy=False)
    return_line_ids = fields.One2many("l10n_do_dgii_reports.return_line", "declaration_id", copy=False)
    withholding_summary_ids = fields.One2many(
        "l10n_do_dgii_reports.withholding_summary",
        "declaration_id",
        readonly=True,
        copy=False,
    )

    # 13-field OFV Consumer Summary on Format 607 (all B02 invoices, < 250k and >= 250k untaxed).
    csmr_count = fields.Integer(string="Consumer Receipts Count", readonly=True, copy=False)
    csmr_untaxed = fields.Monetary(string="Untaxed Amount", currency_field="currency_id", readonly=True, copy=False)
    csmr_itbis = fields.Monetary(string="ITBIS Invoiced", currency_field="currency_id", readonly=True, copy=False)
    csmr_isc = fields.Monetary(string="ISC", currency_field="currency_id", readonly=True, copy=False)
    csmr_other_tax = fields.Monetary(string="Other Taxes", currency_field="currency_id", readonly=True, copy=False)
    csmr_tip = fields.Monetary(string="Legal Tip", currency_field="currency_id", readonly=True, copy=False)
    csmr_cash = fields.Monetary(string="Cash", currency_field="currency_id", readonly=True, copy=False)
    csmr_bank = fields.Monetary(string="Bank Transfer", currency_field="currency_id", readonly=True, copy=False)
    csmr_card = fields.Monetary(string="Card", currency_field="currency_id", readonly=True, copy=False)
    csmr_credit = fields.Monetary(string="Credit", currency_field="currency_id", readonly=True, copy=False)
    csmr_gift = fields.Monetary(string="Gift Voucher", currency_field="currency_id", readonly=True, copy=False)
    csmr_barter = fields.Monetary(string="Barter", currency_field="currency_id", readonly=True, copy=False)
    csmr_other = fields.Monetary(string="Other Forms", currency_field="currency_id", readonly=True, copy=False)

    csmr_count_copy = fields.Char(string="Copy Count", compute="_compute_csmr_copy_fields")
    csmr_untaxed_copy = fields.Char(string="Copy Untaxed", compute="_compute_csmr_copy_fields")
    csmr_itbis_copy = fields.Char(string="Copy ITBIS", compute="_compute_csmr_copy_fields")
    csmr_isc_copy = fields.Char(string="Copy ISC", compute="_compute_csmr_copy_fields")
    csmr_other_tax_copy = fields.Char(string="Copy Other Taxes", compute="_compute_csmr_copy_fields")
    csmr_tip_copy = fields.Char(string="Copy Legal Tip", compute="_compute_csmr_copy_fields")
    csmr_cash_copy = fields.Char(string="Copy Cash", compute="_compute_csmr_copy_fields")
    csmr_bank_copy = fields.Char(string="Copy Bank Transfer", compute="_compute_csmr_copy_fields")
    csmr_card_copy = fields.Char(string="Copy Card", compute="_compute_csmr_copy_fields")
    csmr_credit_copy = fields.Char(string="Copy Credit", compute="_compute_csmr_copy_fields")
    csmr_gift_copy = fields.Char(string="Copy Gift Voucher", compute="_compute_csmr_copy_fields")
    csmr_barter_copy = fields.Char(string="Copy Barter", compute="_compute_csmr_copy_fields")
    csmr_other_copy = fields.Char(string="Copy Other Forms", compute="_compute_csmr_copy_fields")

    @api.model
    def _default_period(self):
        return date_utils.subtract(fields.Date.context_today(self), months=1)

    @api.model
    def _default_anchor_company(self):
        company = self.env.company
        return company._l10n_do_tax_unit_anchor_id() if company else False

    @api.depends("declaration_type", "period_code", "revision", "company_id")
    def _compute_name(self):
        labels = {"ir17": "IR-17", "606": "606", "607": "607", "608": "608", "609": "609", "it1": "IT-1"}
        for decl in self:
            label = labels.get(decl.declaration_type, decl.declaration_type or "")
            rev = f" R{decl.revision}" if (decl.revision or 1) > 1 else ""
            decl.name = f"DGII {label} {decl.period_code or ''}{rev}".strip()

    @api.depends("period_year", "period_month")
    def _compute_period(self):
        for decl in self:
            if decl.period_year and decl.period_month:
                start = date(decl.period_year, int(decl.period_month), 1)
                decl.date_from, decl.date_to = date_utils.get_month(start)
                decl.period_code = f"{decl.period_year:04d}{int(decl.period_month):02d}"
            else:
                decl.date_from = decl.date_to = False
                decl.period_code = False

    @api.depends("period_year", "period_month", "declaration_type")
    def _compute_due_date(self):
        for decl in self:
            decl.due_date = compute_due_date(decl.period_year, decl.period_month, decl.declaration_type)

    @api.depends("filing_obligation")
    def _compute_is_zero_filing(self):
        for decl in self:
            decl.is_zero_filing = decl.filing_obligation == "zero"

    @api.depends("actionable_errors")
    def _compute_has_actionable_errors(self):
        for decl in self:
            decl.has_actionable_errors = bool(decl.actionable_errors)

    @api.depends("actionable_errors")
    def _compute_has_blocking_errors(self):
        for decl in self:
            decl.has_blocking_errors = decl._has_blocking_errors(decl.actionable_errors)

    @api.depends("csmr_count", *(f"csmr_{key}" for key in CSMR_MONETARY_KEYS))
    def _compute_csmr_copy_fields(self):
        for decl in self:
            decl.csmr_count_copy = str(decl.csmr_count or 0)
            for key in CSMR_MONETARY_KEYS:
                decl[f"csmr_{key}_copy"] = float_repr(decl[f"csmr_{key}"] or 0.0, 2)

    def _prior_carryforward_amount(self, prior=None):
        """Return prior-month ending carry-forward balance used by IT-1/IR-17 fingerprinting."""
        self.ensure_one()
        if self.declaration_type not in ("it1", "ir17"):
            return 0.0
        prior_decl = self._prior_period_declaration() if prior is None else prior
        if not prior_decl:
            return 0.0
        target_codes = ("IT1_34",) if self.declaration_type == "it1" else ("IR17_34", "IR17_25_31")
        for line in prior_decl.return_line_ids:
            if line.code in target_codes:
                return float(line.amount or 0.0)
        return 0.0

    def _card_retention_fingerprint_state(self):
        self.ensure_one()
        if self.declaration_type != "it1":
            return None
        return (
            self.card_retention_status or "unanswered",
            self.card_retention_source or "",
            float_repr(self.card_retention_confirmed_amount or 0.0, 2),
        )

    def _opening_credit_fingerprint_state(self):
        self.ensure_one()
        if self.declaration_type not in ("it1", "ir17"):
            return None
        if (
            not self.opening_credit_set_on
            and not self.opening_credit_set_by
            and not self.opening_credit_note
            and self.currency_id.is_zero(self.opening_credit_carryforward)
        ):
            return None
        return (
            float_repr(self.opening_credit_carryforward or 0.0, 2),
            self.opening_credit_note or "",
            self.opening_credit_set_by.id or 0,
            str(self.opening_credit_set_on or ""),
        )

    def _external_overrides(self, prior=None):
        self.ensure_one()
        overrides = {}
        if self.declaration_type == "it1":
            if self.card_retention_status in ("confirmed", "zero_confirmed"):
                overrides["ANEXO_A_27"] = float(self.card_retention_confirmed_amount or 0.0)
            else:
                overrides["ANEXO_A_27"] = 0.0
        if self.declaration_type in ("it1", "ir17"):
            prior_decl = self._prior_period_declaration() if prior is None else prior
            has_opening_override = bool(
                self.opening_credit_set_on
                or self.opening_credit_set_by
                or not self.currency_id.is_zero(self.opening_credit_carryforward)
            )
            if not prior_decl and has_opening_override:
                amount = float(self.opening_credit_carryforward or 0.0)
                if self.declaration_type == "it1":
                    overrides["IT1_29"] = amount
                else:
                    overrides["IR17_32"] = amount
                    overrides["IR17_25_29"] = amount
        return overrides

    def _safe_source_fingerprint(
        self,
        streams,
        unit_companies,
        prior=None,
        use_sudo=True,
        stream_cache=None,
        card_retention_state=None,
        opening_credit_state=None,
    ):
        self.ensure_one()
        prior_decl = self._prior_period_declaration() if prior is None else prior
        cf_amount = self._prior_carryforward_amount(prior=prior_decl)
        cr_state = self._card_retention_fingerprint_state() if card_retention_state is None else card_retention_state
        oc_state = self._opening_credit_fingerprint_state() if opening_credit_state is None else opening_credit_state
        return streams.source_fingerprint(
            unit_companies,
            self.declaration_type,
            self.date_from,
            self.date_to,
            use_sudo=use_sudo,
            prior_declaration=prior_decl,
            prior_carryforward_amount=cf_amount,
            stream_cache=stream_cache,
            card_retention_state=cr_state,
            external_overrides=self._external_overrides(prior=prior_decl),
            opening_credit_state=oc_state,
        )

    def _compute_source_drifted(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        for decl in self:
            if not (decl.source_fingerprint and decl.company_id and decl.date_from and decl.date_to):
                decl.source_drifted = False
                continue
            active_ids, _archived_ids = decl.company_id._l10n_do_tax_unit_company_groups()
            if not set(active_ids).issubset(self.env.companies.ids):
                decl.source_drifted = False
                continue
            try:
                _anchor, unit_companies, _rnc, _has_archived = streams.resolve_tax_unit_scope(
                    decl.company_id, require_full_access=True
                )
                current_fp = decl._safe_source_fingerprint(streams, unit_companies, use_sudo=True)
                decl.source_drifted = current_fp != decl.source_fingerprint
            except (AccessError, UserError):
                decl.source_drifted = False

    def _check_anchor_write_access(self):
        """Mirror Phase 1 R5: branch-only managers may read consolidated declarations but never write."""
        if self.env.su:
            return
        allowed_ids = set(self.env.companies.ids)
        for decl in self:
            if decl.company_id.id not in allowed_ids:
                raise AccessError(
                    self.env._(
                        "Only users allowed on Tax Filing Unit %(anchor)s can modify this declaration.",
                        anchor=decl.company_id.name,
                    )
                )

    def _check_mutable(self, vals=None):
        vals = vals or {}
        for decl in self:
            if decl.state in ("filed", "amended"):
                if vals and vals.keys() <= REMITTANCE_ALLOWED_FIELDS:
                    continue
                raise UserError(self.env._("Filed or amended declarations cannot be modified."))

    def _is_internal_write(self):
        return bool(self.env.su and self.env.context.get("l10n_do_dgii_internal_write"))

    def _check_created_lifecycle_fields(self, records):
        for rec in records:
            forbidden = []
            if rec.state != "draft":
                forbidden.append("state")
            if rec.revision != 1:
                forbidden.append("revision")
            if rec.card_retention_status != "unanswered":
                forbidden.append("card_retention_status")
            for field_name in (
                "filed_on",
                "dgii_receipt_number",
                "source_fingerprint",
                "attachment_id",
                "ir6_attachment_id",
                "file_sha256",
                "prior_declaration_id",
                "superseded_by_id",
                "card_retention_source",
                "card_retention_confirmed_amount",
                "card_retention_estimate_amount",
                "card_retention_ledger_amount",
                "card_retention_confirmed_by",
                "card_retention_confirmed_on",
                "card_retention_note",
                "opening_credit_carryforward",
                "opening_credit_note",
                "opening_credit_set_by",
                "opening_credit_set_on",
            ):
                if rec[field_name]:
                    forbidden.append(field_name)
            if forbidden:
                raise UserError(
                    self.env._(
                        "Lifecycle fields cannot be set on create: %(fields)s.",
                        fields=", ".join(sorted(forbidden)),
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        is_internal = self._is_internal_write()
        if not is_internal:
            allowed_ids = set(self.env.companies.ids)
            for vals in vals_list:
                forbidden = []
                if vals.get("state") not in (None, False, "draft"):
                    forbidden.append("state")
                if vals.get("revision") not in (None, False, 1):
                    forbidden.append("revision")
                if vals.get("card_retention_status") not in (None, False, "unanswered"):
                    forbidden.append("card_retention_status")
                for field_name in (
                    "filed_on",
                    "dgii_receipt_number",
                    "source_fingerprint",
                    "attachment_id",
                    "ir6_attachment_id",
                    "file_sha256",
                    "prior_declaration_id",
                    "superseded_by_id",
                    "card_retention_source",
                    "card_retention_confirmed_amount",
                    "card_retention_estimate_amount",
                    "card_retention_ledger_amount",
                    "card_retention_confirmed_by",
                    "card_retention_confirmed_on",
                    "card_retention_note",
                    "opening_credit_carryforward",
                    "opening_credit_note",
                    "opening_credit_set_by",
                    "opening_credit_set_on",
                ):
                    if vals.get(field_name):
                        forbidden.append(field_name)
                if forbidden:
                    raise UserError(
                        self.env._(
                            "Lifecycle fields cannot be set on create: %(fields)s.",
                            fields=", ".join(sorted(forbidden)),
                        )
                    )
                if not self.env.su:
                    company_id = vals.get("company_id") or self._default_anchor_company()
                    if company_id:
                        company = self.env["res.company"].sudo().browse(company_id)
                        anchor_id = company._l10n_do_tax_unit_anchor_id()
                        if anchor_id not in allowed_ids:
                            raise AccessError(
                                self.env._(
                                    "Only users allowed on Tax Filing Unit %(anchor)s can create declarations.",
                                    anchor=company._l10n_do_tax_unit_anchor_name(),
                                )
                            )
        records = super().create(vals_list)
        if not is_internal:
            self._check_created_lifecycle_fields(records)
            if not self.env.su:
                records._check_anchor_write_access()
        return records

    def write(self, vals):
        if self._is_internal_write():
            return super().write(vals)
        self._check_anchor_write_access()
        protected = PROTECTED_LIFECYCLE_FIELDS.intersection(vals)
        if protected:
            raise UserError(
                self.env._(
                    "Lifecycle fields cannot be edited directly: %(fields)s.",
                    fields=", ".join(sorted(protected)),
                )
            )
        self._check_mutable(vals)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_filed(self):
        self._check_anchor_write_access()
        for decl in self:
            if decl.state in ("filed", "amended"):
                raise UserError(self.env._("Filed or amended declarations cannot be deleted."))

    def _prior_period_declaration(self):
        """Return the latest filed/amended prior-month declaration for balance carry-forward."""
        self.ensure_one()
        if not self.date_from:
            return self.browse()
        prev_month = date_utils.subtract(self.date_from, months=1)
        prev_code = f"{prev_month.year:04d}{prev_month.month:02d}"
        return self.search(
            [
                ("company_id", "=", self.company_id.id),
                ("period_code", "=", prev_code),
                ("declaration_type", "=", self.declaration_type),
                ("state", "in", ("filed", "amended")),
            ],
            order="revision desc, id desc",
            limit=1,
        )

    def _prior_period_warnings(self, unit_companies, prior, use_sudo=False):
        """Return non-blocking warning entries for unfiled prior amendments or missing prior returns."""
        self.ensure_one()
        if not self.date_from or self.declaration_type not in ("it1", "ir17"):
            return {}
        prev_month = date_utils.subtract(self.date_from, months=1)
        prev_code = f"{prev_month.year:04d}{prev_month.month:02d}"
        warnings = {}
        unfiled_amendment = self.search(
            [
                ("company_id", "in", unit_companies.ids),
                ("period_code", "=", prev_code),
                ("declaration_type", "=", self.declaration_type),
                ("state", "in", ("draft", "ready")),
            ],
            order="revision desc, id desc",
            limit=1,
        )
        if unfiled_amendment:
            warnings[f"prior_unfiled_{prev_code}"] = {
                "level": "warning",
                "message": self.env._(
                    "Prior period %(period)s has an unfiled draft or ready revision (%(name)s). "
                    "Balances carry forward only from filed returns.",
                    period=prev_code,
                    name=unfiled_amendment.name,
                ),
                "action": {
                    "type": "ir.actions.act_window",
                    "name": unfiled_amendment.name,
                    "res_model": self._name,
                    "res_id": unfiled_amendment.id,
                    "view_mode": "form",
                    "target": "current",
                },
                "action_text": self.env._("Open prior declaration"),
            }
        if not prior:
            prev_start, prev_end = date_utils.get_month(prev_month)
            Move = self.env["account.move"].sudo() if use_sudo else self.env["account.move"]
            has_prior_activity = bool(
                Move.search_count(
                    [
                        ("company_id", "in", unit_companies.ids),
                        ("state", "=", "posted"),
                        ("invoice_date", ">=", prev_start),
                        ("invoice_date", "<=", prev_end),
                        ("move_type", "in", ("out_invoice", "out_refund", "in_invoice", "in_refund")),
                    ],
                    limit=1,
                )
            )
            if has_prior_activity:
                warnings[f"prior_missing_{prev_code}"] = {
                    "level": "warning",
                    "message": self.env._(
                        "No filed %(fmt)s declaration was found for %(period)s even though posted activity exists. "
                        "Verify any carry-forward balance manually.",
                        fmt=self.declaration_type.upper(),
                        period=prev_code,
                    ),
                }
        return warnings

    def _convert_stream_issues(self, raw_issues, prefix):
        converted = {}
        for idx, item in enumerate(raw_issues or (), start=1):
            if isinstance(item, dict):
                key = item.get("key") or item.get("code") or f"{prefix}_{idx}"
                entry = {
                    "level": item.get("level") or "danger",
                    "message": item.get("message") or str(item),
                }
                if item.get("action"):
                    entry["action"] = item["action"]
                    entry["action_text"] = item.get("action_text") or self.env._("Open record")
                elif item.get("model") and item.get("res_id"):
                    rec = self.env[item["model"]].sudo().browse(item["res_id"]).exists()
                    if rec:
                        entry["action"] = {
                            "type": "ir.actions.act_window",
                            "name": rec.display_name or rec._description,
                            "res_model": rec._name,
                            "res_id": rec.id,
                            "view_mode": "form",
                            "target": "current",
                        }
                        entry["action_text"] = item.get("action_text") or self.env._("Open record")
                converted[key] = entry
            else:
                converted[f"{prefix}_{idx}"] = {"level": "danger", "message": str(item)}
        return converted

    def _report_xmlid(self):
        self.ensure_one()
        if self.declaration_type == "it1":
            return "l10n_do_dgii_reports.report_it1"
        if self.declaration_type == "ir17":
            if (self.period_code or "") >= IR17_2026_START:
                return "l10n_do_dgii_reports.report_ir17_2026"
            return "l10n_do_dgii_reports.report_ir17_2025"
        return False

    def _store_attachment(self, name, data_bytes, mimetype, existing=False):
        self.ensure_one()
        vals = {
            "name": name,
            "type": "binary",
            "raw": data_bytes,
            "mimetype": mimetype,
            "res_model": self._name,
            "res_id": self.id,
            "company_id": self.company_id.id,
        }
        if existing and existing.exists():
            existing.sudo().write(vals)
            return existing
        return self.env["ir.attachment"].sudo().create(vals)

    def _apply_consumer_summary(self, consumer_summary):
        vals = {"csmr_count": int(consumer_summary.get("count") or 0)}
        for key in CSMR_MONETARY_KEYS:
            vals[f"csmr_{key}"] = float(consumer_summary.get(key) or 0.0)
        return vals

    def _period_it1_remitted_on(self):
        self.ensure_one()
        it1_decl = (
            self.env["l10n_do_dgii_reports.declaration"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.company_id.id),
                    ("period_code", "=", self.period_code),
                    ("declaration_type", "=", "it1"),
                    ("state", "in", ("filed", "amended")),
                    ("remitted_on", "!=", False),
                ],
                order="revision desc, id desc",
                limit=1,
            )
        )
        return it1_decl.remitted_on if it1_decl else False

    def _pooled_remittance_totals(self, supplier_summaries):
        items = supplier_summaries or ()
        pooled_ir17 = round(sum(float(item.get("isr_withheld") or 0.0) for item in items), 2)
        pooled_itbis = round(sum(float(item.get("itbis_withheld") or 0.0) for item in items), 2)
        return pooled_ir17, pooled_itbis

    def _build_withholding_summary_commands(self, supplier_summaries):
        itbis_remitted_on = self._period_it1_remitted_on()
        pooled_ir17, pooled_itbis = self._pooled_remittance_totals(supplier_summaries)
        commands = [Command.clear()]
        for item in supplier_summaries:
            commands.append(
                Command.create(
                    {
                        "partner_id": item.get("partner_id") or False,
                        "partner_name": item.get("partner_name") or "",
                        "partner_tax_id": item.get("partner_tax_id") or "",
                        "document_count": int(item.get("document_count") or 0),
                        "document_rows": item.get("document_rows") or [],
                        "base_amount": float(item.get("base_amount") or 0.0),
                        "total_paid_amount": float(item.get("total_paid_amount") or 0.0),
                        "itbis_base_amount": float(item.get("itbis_base_amount") or 0.0),
                        "isr_base_amount": float(item.get("isr_base_amount") or 0.0),
                        "itbis_withheld": float(item.get("itbis_withheld") or 0.0),
                        "isr_withheld": float(item.get("isr_withheld") or 0.0),
                        "total_withheld": float(item.get("total_withheld") or 0.0),
                        "itbis_remitted_on": itbis_remitted_on,
                        "pooled_ir17_total": pooled_ir17,
                        "pooled_itbis_total": pooled_itbis,
                    }
                )
            )
        return commands

    def _parse_evaluator_warnings(self, warnings):
        has_box32 = False
        box32_msgs = []
        all_msgs = []
        for item in warnings or []:
            if isinstance(item, dict):
                msg = item.get("message") or str(item)
                if (
                    item.get("code") in ("IT1_32", "it1_box32_sign")
                    or "box 32" in msg.lower()
                    or "casilla 32" in msg.lower()
                ):
                    has_box32 = True
                    box32_msgs.append(msg)
            else:
                msg = str(item)
                if "box 32" in msg.lower() or "casilla 32" in msg.lower():
                    has_box32 = True
                    box32_msgs.append(msg)
            all_msgs.append(msg)
        return "\n".join(all_msgs), has_box32, "\n".join(box32_msgs)

    def _has_blocking_errors(self, issues):
        return any(isinstance(item, dict) and item.get("level") == "danger" for item in (issues or {}).values())

    def _build_return_declaration_vals(
        self, unit_companies, has_archived, prior, replace_return_lines=True, stream_cache=None
    ):
        """Evaluate an IT-1 or IR-17 declaration, run all blocking checks, and return write values."""
        self.ensure_one()
        cache = {} if stream_cache is None else stream_cache
        serializer = self.env["l10n_do_dgii_reports.serializer"]
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        evaluator = self.env["l10n_do_dgii_reports.report.evaluator"]

        report_xmlid = self._report_xmlid()
        report_result = evaluator.evaluate_report(
            report_xmlid,
            self.company_id,
            self.date_from,
            self.date_to,
            prior_declaration=prior,
            use_sudo=has_archived,
            external_overrides=self._external_overrides(prior=prior),
            stream_cache=cache,
        )
        lines = report_result.get("lines") or []
        warnings_text, has_box32, box32_text = self._parse_evaluator_warnings(report_result.get("warnings"))
        if replace_return_lines:
            create_lines = [
                {**line, "ratio_value": line["amount"]} if line.get("code") == "ANEXO_A_54" else line for line in lines
            ]
            return_update = {"return_line_ids": [Command.clear(), *(Command.create(line) for line in create_lines)]}
        else:
            by_code = {line["code"]: line for line in lines if line.get("code")}
            for existing in self.return_line_ids:
                updated = by_code.get(existing.code)
                if updated is not None:
                    write_vals = {"amount": updated["amount"], "quantity": int(updated.get("quantity", 0))}
                    if existing.code == "ANEXO_A_54":
                        write_vals["ratio_value"] = updated["amount"]
                    existing.sudo().with_context(l10n_do_dgii_internal_write=True).write(write_vals)
            return_update = {}

        has_nonzero = any(abs(float(line.get("amount") or 0.0)) > 0.004 for line in lines)
        wh_stream = streams.withholding_stream(
            unit_companies, self.date_from, self.date_to, use_sudo=has_archived, stream_cache=cache
        )
        issues = self._convert_stream_issues(wh_stream.get("issues"), f"{self.declaration_type}_wh")
        issues.update(self._prior_period_warnings(unit_companies, prior, use_sudo=has_archived))
        is_rst = self.company_id._l10n_do_tax_unit_tax_regime_for_date(self.date_to) == "rst"
        extra_vals = {}
        if self.declaration_type == "it1":
            values_by_code = {line["code"]: float(line.get("amount") or 0.0) for line in lines if line.get("code")}
            it1_issues = streams.it1_preflight_issues(
                unit_companies,
                self.date_from,
                self.date_to,
                values_by_code,
                use_sudo=has_archived,
                stream_cache=cache,
            )
            issues.update(self._convert_stream_issues(it1_issues, "it1_preflight"))
            card_summary = streams.card_sales_summary(
                unit_companies, self.date_from, self.date_to, use_sudo=has_archived, stream_cache=cache
            )
            estimate = float(card_summary.get("estimate_amount") or 0.0)
            tx_count = int(card_summary.get("tx_count") or 0)
            card_gross = float(card_summary.get("card_gross") or 0.0)
            ledger_amount = float(
                streams.card_retention_ledger_total(
                    unit_companies, self.date_from, self.date_to, use_sudo=has_archived, stream_cache=cache
                )
                or 0.0
            )
            extra_vals["card_retention_estimate_amount"] = estimate
            extra_vals["card_retention_ledger_amount"] = ledger_amount
            if is_rst:
                issues["rst_monthly_not_due"] = {
                    "level": "info",
                    "message": self.env._(
                        "Under the Simplified Tax Regime (RST, Ley 30-26), monthly IT-1 filing is not required. "
                        "Card ITBIS retention (Norma General 06-2023) is not automatically recoverable through "
                        "IT-1 Box 27 under RST; refer to DGII Consulta 16-2024 and await the implementing "
                        "regulation for Ley 30-26 Art. 25."
                    ),
                }
            else:
                if self.card_retention_status == "unanswered":
                    anexo_27_line = self.env.ref("l10n_do_dgii_reports.anexo_a_27", raise_if_not_found=False)
                    anexo_27_exprs = (
                        anexo_27_line.expression_ids.filtered(lambda e: e.label == "balance")
                        if anexo_27_line
                        else self.env["account.report.expression"]
                    )
                    if anexo_27_exprs:
                        legacy_ext = (
                            self.env["account.report.external.value"]
                            .sudo()
                            .search(
                                [
                                    ("company_id", "=", self.company_id.id),
                                    ("date", "=", self.date_to),
                                    ("target_report_expression_id", "in", anexo_27_exprs.ids),
                                    ("value", "!=", 0.0),
                                ],
                                limit=1,
                            )
                        )
                        if legacy_ext:
                            issues["legacy_box27_external_value"] = {
                                "level": "warning",
                                "message": self.env._(
                                    "A legacy manual Box 27 value (%(amount)s) exists for this period "
                                    "and is not applied. Confirm the figure using «Confirm Card Retention».",
                                    amount=self.currency_id.format(legacy_ext.value),
                                ),
                            }
                if card_gross > 0.0 and self.card_retention_status == "unanswered":
                    issues["card_retention_unanswered"] = {
                        "level": "danger",
                        "message": self.env._(
                            "Card sales were recorded this month. Enter the withholding total from "
                            "«Consultas» › «Retenciones Compañías Adquirencia» "
                            "in the DGII Oficina Virtual (or confirm RD$ 0.00)."
                        ),
                    }
                elif self.card_retention_status in ("confirmed", "zero_confirmed") and tx_count > 0:
                    confirmed = float(self.card_retention_confirmed_amount or 0.0)
                    threshold = max(tx_count * 1.0, estimate * 0.05)
                    if abs(confirmed - estimate) > threshold:
                        currency = self.currency_id
                        issues["card_retention_variance"] = {
                            "level": "warning",
                            "message": self.env._(
                                "Confirmed card retention (%(confirmed)s) differs from the 2%% reference estimate "
                                "(%(estimate)s). Verify the figure against your DGII Oficina Virtual "
                                "«Consultas» › «Retenciones Compañías Adquirencia» "
                                "report or acquirer statements.",
                                confirmed=currency.format(confirmed),
                                estimate=currency.format(estimate),
                            ),
                        }
                if self.currency_id.compare_amounts(ledger_amount, 0.0) > 0:
                    confirmed_val = (
                        float(self.card_retention_confirmed_amount or 0.0)
                        if self.card_retention_status in ("confirmed", "zero_confirmed")
                        else 0.0
                    )
                    if not self.currency_id.is_zero(ledger_amount - confirmed_val):
                        currency = self.currency_id
                        issues["card_retention_ledger_mismatch"] = {
                            "level": "warning",
                            "message": self.env._(
                                "Posted card retention in account 11080301 (%(ledger)s) differs from confirmed "
                                "Box 27 (%(confirmed)s). Reconcile deposit entries against your DGII Oficina "
                                "Virtual «Retenciones Compañías Adquirencia» report.",
                                ledger=currency.format(ledger_amount),
                                confirmed=currency.format(confirmed_val),
                            ),
                        }
        elif self.declaration_type == "ir17":
            ir17_issues = streams.ir17_preflight_issues(
                unit_companies,
                self.date_from,
                self.date_to,
                report_xmlid=report_xmlid,
                use_sudo=has_archived,
                stream_cache=cache,
            )
            issues.update(self._convert_stream_issues(ir17_issues, "ir17_preflight"))

        blocking = self._has_blocking_errors(issues)
        filing_obligation = (
            "not_due" if (is_rst and self.declaration_type == "it1") else ("required" if has_nonzero else "zero")
        )
        vals = {
            **return_update,
            **extra_vals,
            "row_count": len(lines),
            "filing_obligation": filing_obligation,
            "actionable_errors": issues,
            "evaluator_warnings": warnings_text or False,
            "has_box32_warning": has_box32,
            "box32_warning_message": box32_text or False,
            "withholding_summary_ids": self._build_withholding_summary_commands(
                wh_stream.get("supplier_summaries") or []
            ),
            "state": "draft" if blocking else "ready",
            "source_fingerprint": self._safe_source_fingerprint(
                streams, unit_companies, prior=prior, use_sudo=True, stream_cache=cache
            ),
        }
        if self.declaration_type == "ir17":
            ir6 = serializer.build_ir6_csv(self, stream_cache=cache)
            ir6_att = self._store_attachment(
                ir6["file_name"], ir6["csv_bytes"], "text/csv", existing=self.ir6_attachment_id
            )
            vals.update(
                {
                    "ir6_file_name": ir6["file_name"],
                    "ir6_attachment_id": ir6_att.id,
                }
            )
        return vals

    def action_generate(self, stream_cache=None):
        """Generate persisted declaration lines, TXT/CSV artifacts, return boxes, and preflight checks."""
        self._check_anchor_write_access()
        cache = {} if stream_cache is None else stream_cache
        serializer = self.env["l10n_do_dgii_reports.serializer"]
        streams = self.env["l10n_do_dgii_reports.event.streams"]

        for decl in self:
            if decl.state in ("filed", "amended"):
                raise UserError(self.env._("Filed or amended declarations cannot be regenerated."))
            if not decl.date_from or not decl.date_to:
                raise UserError(self.env._("Select a valid filing month and year."))

            _anchor, unit_companies, _rnc, has_archived = streams.resolve_tax_unit_scope(
                decl.company_id, require_full_access=True
            )
            prior = decl._prior_period_declaration()
            if decl.declaration_type in ("606", "607", "608", "609"):
                fingerprint = decl._safe_source_fingerprint(
                    streams, unit_companies, prior=prior, use_sudo=True, stream_cache=cache
                )
                builder = getattr(serializer, f"build_{decl.declaration_type}")
                result = builder(
                    decl.company_id, decl.date_from, decl.date_to, require_full_access=True, stream_cache=cache
                )
                issues = dict(result.get("issues") or {})
                summary = result.get("summary") or {}
                row_count = summary.get("row_count", len(result["rows"]))
                is_rst_not_due = decl.company_id._l10n_do_tax_unit_tax_regime_for_date(
                    decl.date_to
                ) == "rst" and decl.declaration_type in ("606", "607", "608")
                filing_obligation = "not_due" if is_rst_not_due else summary.get("filing_obligation", "required")
                if is_rst_not_due:
                    issues["rst_monthly_not_due"] = {
                        "level": "info",
                        "message": self.env._(
                            "Under the Simplified Tax Regime (RST, Ley 30-26), monthly %(fmt)s filing is not required.",
                            fmt=decl.declaration_type.upper(),
                        ),
                    }
                if row_count == 0 or is_rst_not_due:
                    if decl.attachment_id:
                        decl.attachment_id.sudo().unlink()
                    file_vals = {
                        "file_name": False,
                        "attachment_id": False,
                        "file_sha256": False,
                    }
                else:
                    txt_bytes = result["txt_bytes"]
                    attachment = decl._store_attachment(
                        result["file_name"], txt_bytes, "text/plain", existing=decl.attachment_id
                    )
                    file_vals = {
                        "file_name": result["file_name"],
                        "attachment_id": attachment.id,
                        "file_sha256": hashlib.sha256(txt_bytes).hexdigest(),
                    }
                line_field = f"line_{decl.declaration_type}_ids"
                vals = {
                    line_field: [Command.clear(), *(Command.create(d) for d in result["row_dicts"])],
                    "row_count": row_count,
                    "filing_obligation": filing_obligation,
                    **file_vals,
                    "actionable_errors": issues,
                    "evaluator_warnings": False,
                    "has_box32_warning": False,
                    "box32_warning_message": False,
                    "source_fingerprint": fingerprint,
                    "state": "draft" if decl._has_blocking_errors(issues) else "ready",
                }
                if decl.declaration_type == "607":
                    vals.update(decl._apply_consumer_summary(summary.get("consumer_summary") or {}))
            else:
                vals = decl._build_return_declaration_vals(
                    unit_companies, has_archived, prior, replace_return_lines=True, stream_cache=cache
                )

            decl.sudo().with_context(l10n_do_dgii_internal_write=True).write(vals)
        return True

    @api.onchange("return_line_ids")
    def _onchange_return_line_ids(self):
        """Preview derived return box totals and Box 32 warnings live before saving inline box edits."""
        if (
            self.declaration_type not in ("it1", "ir17")
            or self.state in ("filed", "amended")
            or not (self.company_id and self.date_from and self.date_to)
        ):
            return
        prior = self._prior_period_declaration() if self._origin.id else self.browse()
        overrides = {
            line.code: float(line.amount or 0.0) for line in self.return_line_ids if line.is_editable and line.code
        }
        overrides.update(self._external_overrides(prior=prior))
        if not overrides:
            return
        evaluator = self.env["l10n_do_dgii_reports.report.evaluator"]
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        try:
            _anchor, _unit_companies, _rnc, has_archived = streams.resolve_tax_unit_scope(
                self.company_id, require_full_access=True
            )
        except UserError as err:
            return {
                "warning": {
                    "title": self.env._("Missing branch access"),
                    "message": str(err),
                }
            }
        report_result = evaluator.evaluate_report(
            self._report_xmlid(),
            self.company_id,
            self.date_from,
            self.date_to,
            prior_declaration=prior,
            use_sudo=has_archived,
            external_overrides=overrides,
        )
        warnings_text, has_box32, box32_text = self._parse_evaluator_warnings(report_result.get("warnings"))
        by_code = {line["code"]: line for line in (report_result.get("lines") or []) if line.get("code")}
        for line in self.return_line_ids:
            if not line.is_editable and line.code in by_code:
                line.sudo().with_context(l10n_do_dgii_internal_write=True).amount = by_code[line.code]["amount"]
        self.evaluator_warnings = warnings_text or False
        self.has_box32_warning = has_box32
        self.box32_warning_message = box32_text or False

    def action_open_card_retention_wizard(self):
        self.ensure_one()
        self._check_anchor_write_access()
        if self.declaration_type != "it1":
            raise UserError(self.env._("Card retention confirmation applies only to IT-1 declarations."))
        if self.state in ("filed", "amended"):
            raise UserError(self.env._("Filed or amended declarations cannot be modified."))
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Confirm Card Retention"),
            "res_model": "l10n_do_dgii_reports.card.retention.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_declaration_id": self.id,
                "default_company_id": self.company_id.id,
            },
        }

    def action_confirm_card_retention(self, amount, source, note=None):
        """Confirm card retention credit for Anexo A Box 27 with provenance and re-evaluate the IT-1 declaration."""
        self.ensure_one()
        self._check_anchor_write_access()
        if self.declaration_type != "it1":
            raise UserError(self.env._("Card retention confirmation applies only to IT-1 declarations."))
        if self.state in ("filed", "amended"):
            raise UserError(self.env._("Filed or amended declarations cannot be modified."))
        if isinstance(amount, bool):
            raise ValidationError(self.env._("Enter a valid non-negative card retention amount."))
        try:
            numeric_amount = float(amount)
        except (TypeError, ValueError) as err:
            raise ValidationError(self.env._("Enter a valid non-negative card retention amount.")) from err
        if not math.isfinite(numeric_amount) or numeric_amount < 0.0:
            raise ValidationError(self.env._("Card retention amount must be zero or positive."))
        if source not in _VALID_CARD_RETENTION_SOURCES:
            raise ValidationError(self.env._("Select a valid card retention source."))
        rounded_amount = self.currency_id.round(numeric_amount)
        is_zero = self.currency_id.is_zero(rounded_amount)
        if source == "no_card_sales" and not is_zero:
            raise ValidationError(self.env._("Card retention must be 0.00 when the source is no card sales."))

        new_status = "zero_confirmed" if is_zero else "confirmed"
        self.sudo().with_context(l10n_do_dgii_internal_write=True).write(
            {
                "card_retention_status": new_status,
                "card_retention_source": source,
                "card_retention_confirmed_amount": rounded_amount,
                "card_retention_confirmed_by": self.env.user.id,
                "card_retention_confirmed_on": fields.Date.context_today(self),
                "card_retention_note": note or False,
            }
        )
        return self._refresh_return_evaluation()

    def action_set_opening_carryforward(self, amount, note=None):
        """Record an opening credit carry-forward when no prior filed return exists and re-evaluate."""
        self.ensure_one()
        self._check_anchor_write_access()
        if self.declaration_type not in ("it1", "ir17"):
            raise UserError(self.env._("Opening credit carry-forward applies only to IT-1 and IR-17 declarations."))
        if self.state in ("filed", "amended"):
            raise UserError(self.env._("Filed or amended declarations cannot be modified."))
        if self._prior_period_declaration():
            raise UserError(
                self.env._(
                    "Cannot set an opening credit carry-forward when a filed prior-period %(fmt)s declaration exists.",
                    fmt=self.declaration_type.upper(),
                )
            )
        if isinstance(amount, bool):
            raise ValidationError(self.env._("Enter a valid non-negative opening carry-forward amount."))
        try:
            numeric_amount = float(amount)
        except (TypeError, ValueError) as err:
            raise ValidationError(self.env._("Enter a valid non-negative opening carry-forward amount.")) from err
        if not math.isfinite(numeric_amount) or numeric_amount < 0.0:
            raise ValidationError(self.env._("Opening carry-forward amount must be zero or positive."))
        rounded_amount = self.currency_id.round(numeric_amount)
        self.sudo().with_context(l10n_do_dgii_internal_write=True).write(
            {
                "opening_credit_carryforward": rounded_amount,
                "opening_credit_note": note or False,
                "opening_credit_set_by": self.env.user.id,
                "opening_credit_set_on": fields.Date.context_today(self),
            }
        )
        return self._refresh_return_evaluation()

    def _refresh_return_evaluation(self, stream_cache=None):
        """Re-evaluate IT-1 / IR-17 boxes, checks, certificates, IR-6 CSV, state, and fingerprint in place."""
        cache = {} if stream_cache is None else stream_cache
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        for decl in self:
            if decl.declaration_type not in ("it1", "ir17"):
                continue
            if decl.state in ("filed", "amended"):
                continue
            _anchor, unit_companies, _rnc, has_archived = streams.resolve_tax_unit_scope(
                decl.company_id, require_full_access=True
            )
            prior = decl._prior_period_declaration()
            vals = decl._build_return_declaration_vals(
                unit_companies,
                has_archived,
                prior,
                replace_return_lines=not bool(decl.return_line_ids),
                stream_cache=cache,
            )
            decl.sudo().with_context(l10n_do_dgii_internal_write=True).write(vals)
        return True

    def action_open_lines(self):
        """Open persisted declaration lines or return boxes in a top-level list view with native Export/XLSX."""
        self.ensure_one()
        model_map = {
            "606": ("l10n_do_dgii_reports.line_606", self.env._("Purchases (606) Lines")),
            "607": ("l10n_do_dgii_reports.line_607", self.env._("Sales (607) Lines")),
            "608": ("l10n_do_dgii_reports.line_608", self.env._("Voided Numbers (608) Lines")),
            "609": ("l10n_do_dgii_reports.line_609", self.env._("Foreign Payments (609) Lines")),
            "it1": ("l10n_do_dgii_reports.return_line", self.env._("IT-1 & Anexo A Boxes")),
            "ir17": ("l10n_do_dgii_reports.return_line", self.env._("IR-17 & R9C Boxes")),
        }
        res_model, name = model_map[self.declaration_type]
        return {
            "type": "ir.actions.act_window",
            "name": name,
            "res_model": res_model,
            "view_mode": "list,form",
            "domain": [("declaration_id", "=", self.id)],
            "context": {"create": False, "delete": False},
            "target": "current",
        }

    def action_open_file_wizard(self):
        self.ensure_one()
        self._check_anchor_write_access()
        if self.filing_obligation == "not_due":
            raise UserError(self.env._("This declaration is not required for the selected period."))
        if self.state != "ready":
            raise UserError(self.env._("Only ready declarations without blocking issues can be filed."))
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Mark Declaration as Filed"),
            "res_model": "l10n_do_dgii_reports.declaration.file.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_declaration_id": self.id,
                "default_company_id": self.company_id.id,
                "default_mode": "file",
            },
        }

    def _finalize_filing(
        self,
        dgii_receipt_number,
        filed_on,
        evidence_file=False,
        evidence_filename=False,
        lock_tax_period=False,
    ):
        """Freeze declaration as filed and lock tax_lock_date only on Day-20 IT-1 when requested."""
        self.ensure_one()
        self._check_anchor_write_access()
        if self.filing_obligation == "not_due":
            raise UserError(self.env._("This declaration is not required for the selected period."))
        if self.state != "ready":
            raise UserError(self.env._("Only ready declarations can be finalized as filed."))
        if self.has_actionable_errors and self._has_blocking_errors(self.actionable_errors):
            raise UserError(self.env._("Resolve all blocking issues before filing this declaration."))
        if not dgii_receipt_number or not str(dgii_receipt_number).strip():
            raise ValidationError(self.env._("Enter the DGII receipt number."))
        filed_date = fields.Date.to_date(filed_on)
        if not filed_date:
            raise ValidationError(self.env._("Enter a valid filing date."))

        streams = self.env["l10n_do_dgii_reports.event.streams"]
        _anchor, unit_companies, _rnc, _has_archived = streams.resolve_tax_unit_scope(
            self.company_id, require_full_access=True
        )
        if self.source_fingerprint:
            live_fp = self._safe_source_fingerprint(
                streams, unit_companies, prior=self._prior_period_declaration(), use_sudo=True
            )
            if live_fp != self.source_fingerprint:
                raise UserError(
                    self.env._(
                        "Source records changed since this declaration was generated. "
                        "Regenerate it before marking it as filed."
                    )
                )

        vals = {
            "state": "filed",
            "dgii_receipt_number": str(dgii_receipt_number).strip(),
            "filed_on": filed_date,
        }
        if evidence_file:
            vals["evidence_file"] = evidence_file
            vals["evidence_filename"] = evidence_filename or False
        self.sudo().with_context(l10n_do_dgii_internal_write=True).write(vals)

        # Update tax_lock_date strictly on Day-20 IT-1 finalization across active and archived unit companies.
        if self.declaration_type == "it1" and lock_tax_period and self.date_to:
            for comp in unit_companies.sudo():
                if not comp.tax_lock_date or comp.tax_lock_date < self.date_to:
                    comp.write({"tax_lock_date": self.date_to})
        return True

    def action_record_remittance(self, remitted_on=None, evidence_file=False, evidence_filename=False):
        """Record payment date to DGII (upgrades Art. 77 PDF from provisional to official)."""
        self.ensure_one()
        self._check_anchor_write_access()
        if remitted_on is None:
            return {
                "type": "ir.actions.act_window",
                "name": self.env._("Record Payment to DGII"),
                "res_model": "l10n_do_dgii_reports.declaration.file.wizard",
                "view_mode": "form",
                "target": "new",
                "context": {
                    "default_declaration_id": self.id,
                    "default_company_id": self.company_id.id,
                    "default_mode": "remittance",
                },
            }
        remit_date = fields.Date.to_date(remitted_on)
        if not remit_date:
            raise ValidationError(self.env._("Enter a valid payment date."))
        vals = {"remitted_on": remit_date}
        if evidence_file:
            vals["evidence_file"] = evidence_file
            vals["evidence_filename"] = evidence_filename or self.evidence_filename or False
        self.sudo().with_context(l10n_do_dgii_internal_write=True).write(vals)
        if self.declaration_type == "it1":
            ir17_summaries = (
                self.env["l10n_do_dgii_reports.withholding_summary"]
                .sudo()
                .search(
                    [
                        ("company_id", "=", self.company_id.id),
                        ("declaration_id.period_code", "=", self.period_code),
                        ("declaration_id.declaration_type", "=", "ir17"),
                    ]
                )
            )
            if ir17_summaries:
                ir17_summaries.with_context(l10n_do_dgii_internal_write=True).write({"itbis_remitted_on": remit_date})
        return True

    def action_create_amendment(self):
        """Mark the filed declaration as amended and open a new draft revision."""
        self.ensure_one()
        self._check_anchor_write_access()
        if self.state != "filed":
            raise UserError(self.env._("Only filed declarations can be amended."))
        if self.superseded_by_id:
            raise UserError(self.env._("This declaration has already been superseded by a newer revision."))
        create_vals = {
            "company_id": self.company_id.id,
            "period_year": self.period_year,
            "period_month": self.period_month,
            "declaration_type": self.declaration_type,
            "revision": (self.revision or 1) + 1,
            "prior_declaration_id": self.id,
            "state": "draft",
        }
        if self.declaration_type == "it1" and self.card_retention_status in ("confirmed", "zero_confirmed"):
            create_vals.update(
                {
                    "card_retention_status": self.card_retention_status,
                    "card_retention_source": self.card_retention_source,
                    "card_retention_confirmed_amount": self.card_retention_confirmed_amount,
                    "card_retention_confirmed_by": self.card_retention_confirmed_by.id,
                    "card_retention_confirmed_on": self.card_retention_confirmed_on,
                    "card_retention_note": self.card_retention_note,
                }
            )
        if self.declaration_type in ("it1", "ir17") and (
            not self.currency_id.is_zero(self.opening_credit_carryforward)
            or self.opening_credit_note
            or self.opening_credit_set_by
            or self.opening_credit_set_on
        ):
            create_vals.update(
                {
                    "opening_credit_carryforward": self.opening_credit_carryforward,
                    "opening_credit_note": self.opening_credit_note,
                    "opening_credit_set_by": self.opening_credit_set_by.id,
                    "opening_credit_set_on": self.opening_credit_set_on,
                }
            )
        new_decl = self.sudo().with_context(l10n_do_dgii_internal_write=True).create(create_vals)
        self.sudo().with_context(l10n_do_dgii_internal_write=True).write(
            {
                "state": "amended",
                "superseded_by_id": new_decl.id,
            }
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": new_decl.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_download_txt(self):
        self.ensure_one()
        if not self.attachment_id:
            raise UserError(self.env._("Generate the declaration before downloading its TXT file."))
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{self.attachment_id.id}?download=true",
            "target": "self",
        }

    def action_download_ir6_csv(self):
        self.ensure_one()
        if not self.ir6_attachment_id:
            raise UserError(self.env._("Generate the IR-17 declaration before downloading its IR-6 CSV file."))
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{self.ir6_attachment_id.id}?download=true",
            "target": "self",
        }

    def action_print_all_certificates(self):
        self.ensure_one()
        if not self.withholding_summary_ids:
            raise UserError(self.env._("No supplier withholdings were found for this declaration."))
        return self.env.ref("l10n_do_dgii_reports.action_report_carta_retencion").report_action(
            self.withholding_summary_ids
        )
