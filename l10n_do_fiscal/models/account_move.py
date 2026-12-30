import re
from collections import defaultdict
from contextvars import ContextVar
from datetime import date

import psycopg2.errors
from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import format_date

from .res_company import INCOME_TYPES
from .res_partner import GOVERNMENT_ENTITY_KINDS, L10N_DO_DOCUMENTS, SPECIAL_REGIME_BASIS_KINDS

_NCF_PREFIX_RE = re.compile(r"^([BE]\d{2})")
_SUPPLIER_B_PREFIXES = frozenset({"B01", "B02", "B03", "B04", "B11", "B12", "B13", "B14", "B15", "B16", "B17"})
_SUPPLIER_E_PREFIXES = frozenset({"E31", "E32", "E33", "E34", "E41", "E43", "E44", "E45", "E46", "E47"})
_SUPPLIER_NCF_B_RE = re.compile(r"^B\d{10}$")
_SUPPLIER_NCF_E_RE = re.compile(r"^E\d{12}$")
_LEGACY_NCF_19_RE = re.compile(r"^[AP]\d{18}$")
_LEGACY_NCF_CUTOFF_DATE = date(2018, 5, 1)
_NOTE_PREFIXES = frozenset({"B03", "B04", "E33", "E34"})
_BARE_B_SEQ_RE = re.compile(r"^\d{8}$")
_BARE_E_SEQ_RE = re.compile(r"^\d{10}$")


def _normalize_ncf(value):
    return re.sub(r"[\s-]+", "", (value or "")).upper()


_CONTINGENCY_REPLACEMENT_TWINS = {
    "B01": "E31",
    "B02": "E32",
    "B03": "E33",
    "B04": "E34",
    "B14": "E44",
    "B15": "E45",
    "B16": "E46",
}
_CONTINGENCY_POSTING_IDS: ContextVar[frozenset[int]] = ContextVar(
    "l10n_do_fiscal_contingency_posting_ids",
    default=frozenset(),
)
_CONTINGENCY_PROTECTED_FIELDS = frozenset(
    {
        "l10n_do_contingency_id",
        "l10n_do_contingency_origin_move_id",
        "l10n_do_contingency_offset_move_id",
        "l10n_do_is_contingency_offset",
        "l10n_do_contingency_replacement_ncf",
        "l10n_do_contingency_replacement_ecf_id",
        "l10n_do_contingency_replacement_state",
        "l10n_do_contingency_replacement_accepted_on",
    }
)

# The DGII's table of cancellation reasons for Format 608 (Norma General 07-2018, Annex C).
CANCELLATION_TYPES = [
    ("01", "Deterioration of a pre-printed invoice"),
    ("02", "Printing errors (pre-printed invoice)"),
    ("03", "Defective printing"),
    ("04", "Correction of the information"),
    ("05", "Exchange of products"),
    ("06", "Return of products"),
    ("07", "Omission of products"),
    ("08", "Errors in the NCF sequence"),
    ("09", "Cessation of operations"),
    ("10", "Loss or theft of NCF books"),
]

_NCF_PROTECTED_FIELDS = frozenset(
    {
        "company_id",
        "partner_id",
        "move_type",
        "l10n_latam_document_type_id",
        "l10n_latam_document_number",
        "invoice_date",
        "date",
        "currency_id",
        "name",
        "line_ids",
        "invoice_line_ids",
    }
)


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_latam_document_type_id = fields.Many2one(
        compute="_compute_l10n_latam_document_type", store=True, precompute=True
    )
    # Upstream l10n_do defaults l10n_do_payment_type to cash; leave it blank until a payment form is recorded.
    l10n_do_payment_type = fields.Selection(default=False)
    l10n_do_ncf_placeholder = fields.Char(
        string="NCF Placeholder",
        compute="_compute_l10n_do_ncf_placeholder",
    )

    # Reuse upstream l10n_do's ('1'..'11') selection cleanly and replace its silent default='9' with our cascade.
    l10n_do_purchase_type = fields.Selection(
        compute="_compute_l10n_do_purchase_type",
        store=True,
        readonly=False,
        default=False,
        copy=True,
        help="DGII Format 606 purchase category. Derived automatically from tax rules, supplier default, or expense account.",
    )
    l10n_do_government_entity_kind = fields.Selection(
        GOVERNMENT_ENTITY_KINDS,
        string="Government Entity",
        compute="_compute_l10n_do_government_eligibility",
        store=True,
        readonly=False,
        copy=False,
        init_storage=lambda model: None,
    )
    l10n_do_government_authority_reference = fields.Char(
        string="Government Authority Reference",
        compute="_compute_l10n_do_government_eligibility",
        store=True,
        readonly=False,
        copy=False,
        init_storage=lambda model: None,
    )
    l10n_do_special_regime_basis_kind = fields.Selection(
        SPECIAL_REGIME_BASIS_KINDS,
        string="Special Regime Legal Basis",
        copy=False,
    )
    l10n_do_special_regime_authority_reference = fields.Char(
        string="Special Regime Authority Reference",
        copy=False,
    )
    l10n_do_contingency_id = fields.Many2one(
        "l10n_do_fiscal.contingency",
        string="DGII Contingency",
        readonly=True,
        copy=False,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    l10n_do_contingency_origin_move_id = fields.Many2one(
        "account.move",
        string="Contingency Original Document",
        readonly=True,
        copy=False,
        ondelete="restrict",
        index="btree_not_null",
    )
    l10n_do_contingency_offset_move_id = fields.Many2one(
        "account.move",
        string="Contingency Replacement Offset Entry",
        readonly=True,
        copy=False,
        ondelete="set null",
        index="btree_not_null",
    )
    l10n_do_is_contingency_offset = fields.Boolean(
        string="Contingency Replacement Offset",
        copy=False,
        readonly=True,
        default=False,
        help="Marks journal entries created to offset the general-ledger effect of a code-4 contingency replacement e-CF.",
    )
    l10n_do_contingency_replacement_ncf = fields.Char(
        string="Replacement e-NCF",
        readonly=True,
        copy=False,
    )
    l10n_do_contingency_replacement_ecf_id = fields.Many2one(
        "account.move",
        string="Replacement e-CF",
        readonly=True,
        copy=False,
        ondelete="set null",
        index="btree_not_null",
    )
    l10n_do_contingency_replacement_state = fields.Selection(
        [("none", "None"), ("pending", "Pending"), ("accepted", "Accepted")],
        string="Replacement Status",
        required=True,
        default="none",
        readonly=True,
        copy=False,
        index=True,
    )
    l10n_do_contingency_replacement_accepted_on = fields.Date(
        string="Replacement Accepted On",
        readonly=True,
        copy=False,
    )
    l10n_do_supplier_ncf_key = fields.Char(
        string="Supplier NCF Uniqueness Key",
        readonly=True,
        copy=False,
    )
    l10n_do_external_origin_ncf = fields.Char(
        string="External Original NCF",
        copy=False,
        help="Original NCF referenced by a credit or debit note when the original document was never recorded in Odoo.",
    )
    l10n_do_fiscal_show_external_origin_ncf = fields.Boolean(
        string="Show External Original NCF",
        compute="_compute_l10n_do_fiscal_show_external_origin_ncf",
    )

    def init(self):
        result = super().init()
        self.env.cr.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS account_move_l10n_do_supplier_ncf_key_uniq
                ON account_move (l10n_do_supplier_ncf_key)
             WHERE l10n_do_supplier_ncf_key IS NOT NULL
            """
        )
        return result

    @api.depends("l10n_latam_document_type_id")
    def _compute_l10n_do_ncf_placeholder(self):
        for move in self:
            prefix = move.l10n_latam_document_type_id.doc_code_prefix or ""
            if prefix.startswith("E"):
                move.l10n_do_ncf_placeholder = f"{prefix}0000000001"
            elif prefix.startswith("B"):
                move.l10n_do_ncf_placeholder = f"{prefix}00000001"
            else:
                move.l10n_do_ncf_placeholder = "B0100000001"

    @api.depends("country_code", "move_type", "l10n_latam_document_type_id", "reversed_entry_id", "debit_origin_id")
    def _compute_l10n_do_fiscal_show_external_origin_ncf(self):
        for move in self:
            prefix = (move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
            is_note = prefix in _NOTE_PREFIXES or move.move_type in ("in_refund", "out_refund")
            has_origin = bool(move.reversed_entry_id or move.debit_origin_id)
            move.l10n_do_fiscal_show_external_origin_ncf = move.country_code == "DO" and is_note and not has_origin

    @api.onchange("l10n_latam_document_type_id", "l10n_latam_document_number", "partner_id")
    def _inverse_l10n_latam_document_number(self):
        """Normalize pasted supplier NCFs (uppercase, strip spaces/dashes) and auto-detect document type by prefix."""
        for move in self.filtered(
            lambda record: (
                record.country_code == "DO"
                and record.l10n_latam_use_documents
                and record.is_purchase_document()
                and record.state == "draft"
                and record.l10n_latam_document_number
            )
        ):
            normalized = re.sub(r"[\s-]+", "", move.l10n_latam_document_number).upper()
            if match := _NCF_PREFIX_RE.match(normalized):
                prefix = match.group(1)
                matched = move.l10n_latam_available_document_type_ids._origin.filtered(
                    lambda doc_type, prefix=prefix: doc_type.doc_code_prefix == prefix
                )[:1]
                if matched and matched != move.l10n_latam_document_type_id:
                    move.l10n_latam_document_type_id = matched
            move.l10n_latam_document_number = normalized
        return super()._inverse_l10n_latam_document_number()

    @api.onchange("l10n_latam_document_type_id")
    def _onchange_l10n_latam_document_type_id(self):
        if (
            self.country_code == "DO"
            and self.is_purchase_document()
            and self.l10n_latam_document_number
            and self.l10n_latam_document_type_id.doc_code_prefix
            and self.l10n_latam_document_number.startswith(self.l10n_latam_document_type_id.doc_code_prefix)
        ):
            return None
        return super()._onchange_l10n_latam_document_type_id()

    @api.depends("partner_id", "l10n_latam_document_type_id")
    def _compute_l10n_do_government_eligibility(self):
        for move in self:
            if move.state != "draft" or move.posted_before:
                continue
            prefix = move.l10n_latam_document_type_id.doc_code_prefix or ""
            if move.country_code == "DO" and prefix in ("E45", "B15") and move.partner_id:
                kind, reference = move.partner_id._l10n_do_government_eligibility()
                move.l10n_do_government_entity_kind = kind
                move.l10n_do_government_authority_reference = reference
            else:
                move.l10n_do_government_entity_kind = False
                move.l10n_do_government_authority_reference = False

    @api.depends("journal_id", "l10n_latam_document_type_id")
    def _compute_l10n_latam_manual_document_number(self):
        return super()._compute_l10n_latam_manual_document_number()

    def _is_manual_document_number(self):
        if (
            self.country_code == "DO"
            and self.move_type == "in_invoice"
            and self.l10n_latam_document_type_id.doc_code_prefix in ("B11", "B13", "B17")
        ):
            return False
        return super()._is_manual_document_number()

    @api.depends(
        "partner_id.commercial_partner_id.l10n_do_default_purchase_type",
        "invoice_line_ids.account_id",
        "invoice_line_ids.account_id.l10n_do_purchase_type",
        "invoice_line_ids.tax_ids",
        "invoice_line_ids.price_subtotal",
    )
    def _compute_l10n_do_purchase_type(self):
        """Derive Format 606 purchase category: mandatory tax rule (ISR 09 -> 02) -> supplier default -> dominant
        expense account (blank when unmapped or tied)."""
        for move in self:
            if (move.state != "draft" or move.posted_before) and move.l10n_do_purchase_type:
                continue
            if move.country_code != "DO" or not move.is_purchase_document():
                move.l10n_do_purchase_type = False
                continue
            all_taxes = move.invoice_line_ids.tax_ids.flatten_taxes_hierarchy()
            if any(getattr(tax, "l10n_do_isr_type", False) in ("9", "09") for tax in all_taxes):
                move.l10n_do_purchase_type = "2"
                continue
            if supplier_default := move.partner_id.commercial_partner_id.l10n_do_default_purchase_type:
                move.l10n_do_purchase_type = supplier_default
                continue
            totals = defaultdict(float)
            for line in move.invoice_line_ids.filtered(lambda record: record.display_type == "product"):
                category = line.account_id._l10n_do_effective_purchase_type() if line.account_id else False
                if category:
                    totals[category] += abs(line.price_subtotal)
            if not totals:
                move.l10n_do_purchase_type = False
                continue
            ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
            if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
                move.l10n_do_purchase_type = False
            else:
                move.l10n_do_purchase_type = ranked[0][0]

    l10n_do_fiscal_income_type = fields.Selection(
        INCOME_TYPES,
        string="Income Type",
        compute="_compute_l10n_do_fiscal_income_type",
        store=True,
        precompute=True,
        readonly=False,
        copy=True,
    )

    @api.depends("company_id")
    def _compute_l10n_do_fiscal_income_type(self):
        for move in self:
            move.l10n_do_fiscal_income_type = move.company_id.l10n_do_fiscal_default_income_type

    l10n_do_fiscal_cancellation_type = fields.Selection(
        CANCELLATION_TYPES,
        string="Cancellation Reason",
        copy=False,
        help="Why the fiscal number of this cancelled document is no longer used. "
        "The DGII asks for it on the cancelled numbers report (Format 608).",
    )

    l10n_do_fiscal_ncf_number_ids = fields.One2many(
        "l10n_do_fiscal.ncf.number",
        "move_id",
        string="B NCF assignments",
        copy=False,
        readonly=True,
    )
    l10n_do_fiscal_ncf_number_id = fields.Many2one(
        "l10n_do_fiscal.ncf.number",
        string="B NCF assignment",
        compute="_compute_l10n_do_fiscal_ncf_number_id",
        search="_search_l10n_do_fiscal_ncf_number_id",
        readonly=True,
    )

    l10n_do_fiscal_ncf_valid_through = fields.Date(
        string="Valid Through",
        related="l10n_do_fiscal_ncf_number_id.authorization_id.valid_through",
    )
    l10n_do_fiscal_ncf_state = fields.Selection(
        string="Fiscal Number Status",
        related="l10n_do_fiscal_ncf_number_id.state",
    )
    l10n_do_fiscal_ncf_annulled_on = fields.Date(
        string="Voided On",
        related="l10n_do_fiscal_ncf_number_id.annulled_on",
    )
    l10n_do_fiscal_ncf_annulled_banner = fields.Char(
        string="Voided Notice",
        compute="_compute_l10n_do_fiscal_ncf_annulled_banner",
    )

    @api.depends("l10n_do_fiscal_ncf_state", "l10n_do_fiscal_ncf_annulled_on")
    @api.depends_context("lang")
    def _compute_l10n_do_fiscal_ncf_annulled_banner(self):
        for move in self:
            if move.l10n_do_fiscal_ncf_state == "annulled" and move.l10n_do_fiscal_ncf_annulled_on:
                move.l10n_do_fiscal_ncf_annulled_banner = self.env._(
                    "Fiscal number voided on %(date)s. Reported on Format 608 and excluded from Format 607.",
                    date=format_date(self.env, move.l10n_do_fiscal_ncf_annulled_on),
                )
            else:
                move.l10n_do_fiscal_ncf_annulled_banner = False

    @api.depends("l10n_do_fiscal_ncf_number_ids")
    def _compute_l10n_do_fiscal_ncf_number_id(self):
        for move in self:
            move.l10n_do_fiscal_ncf_number_id = move.l10n_do_fiscal_ncf_number_ids[:1]

    def _search_l10n_do_fiscal_ncf_number_id(self, operator, value):
        # A move holds at most one assignment: its move_id is unique.
        return [("l10n_do_fiscal_ncf_number_ids", operator, value)]

    @api.depends("l10n_do_fiscal_ncf_number_ids", "l10n_do_is_contingency_offset")
    def _compute_show_reset_to_draft_button(self):
        result = super()._compute_show_reset_to_draft_button()
        self._l10n_do_fiscal_with_ncf().show_reset_to_draft_button = False
        self.filtered(lambda move: move.sudo().l10n_do_is_contingency_offset).show_reset_to_draft_button = False
        if self.ids:
            void_ids = set(
                self.env["l10n_do_fiscal.ncf.number"]
                .sudo()
                .search_fetch([("void_move_id", "in", self.ids)], ["void_move_id"])
                .mapped("void_move_id")
                .ids
            )
            if void_ids:
                self.filtered(lambda move: move.id in void_ids).show_reset_to_draft_button = False
            offset_ids = set(
                self.env["account.move"]
                .sudo()
                .search_fetch([("l10n_do_contingency_offset_move_id", "in", self.ids)], ["l10n_do_contingency_offset_move_id"])
                .mapped("l10n_do_contingency_offset_move_id")
                .ids
            )
            if offset_ids:
                self.filtered(lambda move: move.id in offset_ids).show_reset_to_draft_button = False
        return result

    def _l10n_do_fiscal_is_void_reversal(self):
        """Return True if any move in self is the offsetting reversal of a voided B-series NCF."""
        if not self.ids:
            return False
        return bool(
            self.env["l10n_do_fiscal.ncf.number"].sudo().search_count([("void_move_id", "in", self.ids)], limit=1)
        )

    def _l10n_do_fiscal_is_contingency_offset(self):
        """Return True if any move in self is the GL offsetting entry for a code-4 contingency replacement."""
        if not self.ids:
            return False
        if any(self.sudo().mapped("l10n_do_is_contingency_offset")):
            return True
        return bool(
            self.env["account.move"].sudo().search_count([("l10n_do_contingency_offset_move_id", "in", self.ids)], limit=1)
        )

    @api.depends("l10n_do_fiscal_ncf_number_ids.state")
    def _compute_display_send_button(self):
        result = super()._compute_display_send_button()
        for move in self.filtered(lambda record: record.l10n_do_fiscal_ncf_state == "annulled"):
            move.display_send_button = False
        return result

    def _l10n_do_fiscal_with_ncf(self):
        """Return the moves among these that hold a B NCF. Only a move posted once can hold one."""
        return self.sudo().filtered("posted_before").filtered("l10n_do_fiscal_ncf_number_ids").sudo(False)

    def _get_l10n_latam_documents_domain(self):
        domain = Domain(super()._get_l10n_latam_documents_domain())
        if self.country_code != "DO" or not self.l10n_latam_use_documents:
            return list(domain)
        DocumentType = self.env["l10n_latam.document.type"]
        if self.move_type == "out_invoice" and not self.debit_origin_id and self.partner_id:
            # Odoo 20 l10n_do restricts the buyer to E31 or E32 based on strict DO_RNC; widen that condition using
            # the Dominican buyer rule (including cédulas and blank-country contacts) plus B-series sale types.
            ecf_32 = self.env.ref("l10n_do.ecf_32")
            ecf_31 = self.env.ref("l10n_do.ecf_31")
            native_sets = ({ecf_32.id}, {ecf_32.id, ecf_31.id})
            extended = ecf_32 | self._l10n_do_fiscal_sale_document_types()
            if self.partner_id._l10n_do_domestic_tax_id():
                extended |= ecf_31
            domain = domain.map_conditions(
                lambda condition: (
                    Domain("id", "in", extended.ids)
                    if condition.is_condition("id", "in") and set(condition.value) in native_sets
                    else condition
                )
            )
        if self.move_type in {"out_invoice", "out_refund"}:
            b_reversal = self._l10n_do_fiscal_reverses_b_invoice()
            owned_b_types = DocumentType._l10n_do_fiscal_b_sale_document_types(credit_note=b_reversal)
            domain &= Domain("doc_code_prefix", "not =like", "B%") | Domain("id", "in", owned_b_types.ids)
            # DGII Formato e-CF V1.0 fn. 79 allows E34 credit notes (and E33 debit notes) referencing historical
            # B-series NCFModificado, so electronic types owned by an issuer remain eligible on B reversals.
            e_types = self._l10n_do_fiscal_e_document_types()
            domain &= Domain("doc_code_prefix", "not =like", "E%") | Domain("id", "in", e_types.ids)
        return list(domain)

    @api.depends("partner_id", "reversed_entry_id")
    def _compute_l10n_latam_document_type(self):
        result = super()._compute_l10n_latam_document_type()
        for move in self.filtered(
            lambda record: (
                record.state == "draft"
                and not record.posted_before
                and record.country_code == "DO"
                and record.l10n_latam_use_documents
                and (
                    (record.move_type == "out_invoice" and not record.debit_origin_id and record.partner_id)
                    or record._l10n_do_fiscal_reverses_b_invoice()
                )
            )
        ):
            document_type = move._l10n_do_proposed_document_type()
            if document_type:
                move.l10n_latam_document_type_id = document_type
            elif (
                move.move_type == "out_refund"
                and move.l10n_latam_document_type_id.doc_code_prefix == "B04"
                and move.company_id._l10n_do_fiscal_b_series_refusal(
                    move.invoice_date or move.company_id._l10n_do_fiscal_today()
                )
            ):
                # Never propose B04 after the company's e-CF only cutover unless inside an active contingency.
                move.l10n_latam_document_type_id = False
        for bill in self.filtered(
            lambda record: (
                record.state == "draft"
                and record.country_code == "DO"
                and record.l10n_latam_use_documents
                and record.move_type == "in_invoice"
                and not record.debit_origin_id
                and record.partner_id
                and (record.l10n_latam_document_type_id.doc_code_prefix or "") not in ("B11", "B13", "B17")
            )
        ):
            # A supplier's bill carries the series that supplier issues, which the DGII lookup records.
            family = "e" if bill.partner_id.commercial_partner_id.l10n_do_dgii_electronic_issuer else "b"
            prefix = L10N_DO_DOCUMENTS["fiscal_credit"][family]
            document_type = bill.l10n_latam_available_document_type_ids._origin.filtered(
                lambda available, prefix=prefix: available.doc_code_prefix == prefix
            )[:1]
            if document_type:
                bill.l10n_latam_document_type_id = document_type
        return result

    def _l10n_do_proposed_document_type(self):
        """Return the proposed document type among the available ones.

        A company that issues e-CF gets the electronic type unless the user chose a B series; any other company gets
        the B series. After a company's e-CF only cutover (outside contingency), a credit note of a historical
        B-series invoice proposes E34 and never proposes B04.
        """
        self.ensure_one()
        available = self.l10n_latam_available_document_type_ids._origin
        if self.move_type == "out_refund" and self._l10n_do_fiscal_reverses_b_invoice():
            refused = bool(
                self.company_id._l10n_do_fiscal_b_series_refusal(
                    self.invoice_date or self.company_id._l10n_do_fiscal_today()
                )
            )
            if refused:
                prefixes = ("E34",)
            elif self.company_id._l10n_do_fiscal_issues_ecf():
                prefixes = ("E34", "B04")
            else:
                prefixes = ("B04", "E34")
            for prefix in prefixes:
                document_type = available.filtered(lambda record, prefix=prefix: record.doc_code_prefix == prefix)[:1]
                if document_type:
                    return document_type
            return self.env["l10n_latam.document.type"]
        current_prefix = self.l10n_latam_document_type_id.doc_code_prefix or ""
        electronic_first = self.company_id._l10n_do_fiscal_issues_ecf() and not current_prefix.startswith("B")
        for family in ("e", "b") if electronic_first else ("b", "e"):
            prefix = self.partner_id._l10n_do_document_prefixes(family)[0]
            document_type = available.filtered(lambda record, prefix=prefix: record.doc_code_prefix == prefix)[:1]
            if document_type:
                return document_type
        return self.env["l10n_latam.document.type"]

    def _l10n_do_fiscal_sale_document_types(self):
        """Contribute eligible B-series sale types without removing another add-on's restrictions."""
        sale_types = self.env["l10n_latam.document.type"]._l10n_do_fiscal_b_sale_document_types()
        by_prefix = {doc_type.doc_code_prefix: doc_type for doc_type in sale_types}
        document_types = self.env["l10n_latam.document.type"]
        if self.partner_id._l10n_do_domestic_tax_id():
            for prefix in ("B01", "B15"):
                if prefix in by_prefix:
                    document_types |= by_prefix[prefix]
        if self.currency_id.name == "DOP" and "B02" in by_prefix:
            document_types |= by_prefix["B02"]
        if (
            self.partner_id.commercial_partner_id.l10n_do_buyer_identity in ("special_regime", "foreign_diplomat")
            and "B14" in by_prefix
        ):
            document_types |= by_prefix["B14"]
        if self.partner_id._l10n_do_is_foreign_buyer() and "B16" in by_prefix:
            document_types |= by_prefix["B16"]
        return document_types

    def _l10n_do_fiscal_e_document_types(self):
        """Electronic issuers contribute the document types they actually own."""
        return self.env["l10n_latam.document.type"]

    @api.model
    def _l10n_do_fiscal_reverses_b_invoice(self):
        """Whether this is a customer credit note of a B-series sale invoice, which the DGII numbers as a B04."""
        self.ensure_one()
        original = self.reversed_entry_id
        return bool(
            self.move_type == "out_refund"
            and original
            and original.move_type == "out_invoice"
            and original.l10n_latam_document_type_id
            in self.env["l10n_latam.document.type"]._l10n_do_fiscal_b_sale_document_types()
        )

    def _l10n_do_fiscal_is_b_invoice(self):
        """Whether posting this document assigns a B NCF: B-series sales (B01/B02/B14/B15/B16), self-issued
        purchases (B11/B13/B17), or the B04 that credits a B-series sale."""
        self.ensure_one()
        if self.company_id.account_fiscal_country_id.code != "DO" or not self.l10n_latam_use_documents:
            return False
        DocumentType = self.env["l10n_latam.document.type"]
        if self.move_type == "out_refund":
            return (
                self.l10n_latam_document_type_id == DocumentType._l10n_do_fiscal_b_credit_note_type()
                and self._l10n_do_fiscal_reverses_b_invoice()
            )
        if self.move_type == "in_invoice":
            return self.l10n_latam_document_type_id in DocumentType._l10n_do_fiscal_b_purchase_document_types()
        return (
            self.move_type == "out_invoice"
            and not self.debit_origin_id
            and self.l10n_latam_document_type_id in DocumentType._l10n_do_fiscal_b_sale_document_types()
        )

    @api.depends("invoice_date", "l10n_latam_document_type_id", "company_id")
    def _compute_alerts(self):
        return super()._compute_alerts()

    def _get_alerts(self):
        alerts = super()._get_alerts()
        if setup_alert := self._l10n_do_fiscal_setup_alert():
            # The setup page leads to every missing step, so the invoice's own date alert would only repeat it.
            alerts["l10n_do_fiscal_setup"] = setup_alert
        elif (
            self.state == "draft"
            and self._l10n_do_fiscal_is_b_invoice()
            and (
                refusal := self.company_id._l10n_do_fiscal_b_series_refusal(
                    # Confirming an undated invoice dates it today in Dominican time.
                    self.invoice_date or self.company_id._l10n_do_fiscal_today()
                )
            )
        ):
            # Post-cutover manual B04 credit notes outside contingency must use E34; B-series invoices show the refusal.
            message = (
                self.env._(
                    "%(refusal)s Use an electronic Nota de Crédito (E34) outside a declared contingency.",
                    refusal=refusal,
                )
                if self.move_type == "out_refund"
                else refusal
            )
            alerts["l10n_do_fiscal_b_series_date"] = {"level": "danger", "message": message}
            if action := self._l10n_do_fiscal_b_series_date_action():
                alerts["l10n_do_fiscal_b_series_date"].update(
                    action=action, action_text=self._l10n_do_fiscal_b_series_date_action_text()
                )
        # Asking a refused invoice for more B-series numbers would contradict its refusal.
        if (
            self.state == "draft"
            and self._l10n_do_fiscal_is_b_invoice()
            and not self.company_id._l10n_do_fiscal_b_series_refusal(
                self.invoice_date or self.company_id._l10n_do_fiscal_today()
            )
        ):
            authorization = self.env["l10n_do_fiscal.ncf.authorization"]._l10n_do_fiscal_due_authorization(
                self.company_id, self.l10n_latam_document_type_id
            )
            if authorization:
                alerts["l10n_do_fiscal_next_authorization"] = {
                    "level": "warning",
                    "message": authorization._l10n_do_fiscal_renewal_notice(),
                }
        return alerts

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type="form", **options):
        # The customer field's placeholder depends on the current company's fiscal country.
        key = super()._get_view_cache_key(view_id, view_type, **options)
        return (*key, self.env.company.account_fiscal_country_id.code)

    def _get_view_postprocessed(self, view, arch, **options):
        if arch.tag == "form" and self.env.company.account_fiscal_country_id.code == "DO":
            for node in arch.xpath("//field[@name='partner_id'][@widget='res_partner_many2one']"):
                node.set("placeholder", self.env._("Search a name, RNC, or cédula..."))
        return super()._get_view_postprocessed(view, arch, **options)

    def _l10n_do_fiscal_setup_alert(self):
        """Lead an administrator from a draft customer invoice to the company's unfinished setup.

        Return None once the company has posted a customer invoice, even one reset or cancelled since, or when the
        only step left is the B-series refusal of the e-CF only date and the page has no step that ends it: the
        invoice's date alert then explains it and offers to clear it.
        """
        company = self.company_id
        if (
            self.state != "draft"
            or self.move_type != "out_invoice"
            or company.account_fiscal_country_id.code != "DO"
            or not company._l10n_do_fiscal_setup_allowed()
        ):
            return None
        checklist = company._l10n_do_fiscal_setup_checklist()
        next_step = checklist.l10n_do_fiscal_setup_next_step
        if (
            next_step in (False, "done")
            or (
                next_step == "numbering"
                and checklist.l10n_do_fiscal_setup_b_series_refused
                and not company._l10n_do_fiscal_setup_leads_past_refusal()
            )
            or self.search_count(
                [("company_id", "=", company.id), ("move_type", "=", "out_invoice"), ("posted_before", "=", True)],
                limit=1,
            )
        ):
            return None
        return {
            "level": "warning",
            "message": self.env._("Before your first invoice, finish setting up your company."),
            "action": company.action_open_l10n_do_fiscal_setup(),
            "action_text": self.env._("Set Up Your Company"),
        }

    def _l10n_do_get_ncf(self):
        if len(self) == 1 and self.l10n_do_fiscal_ncf_number_id:
            return self.l10n_do_fiscal_ncf_number_id.fiscal_number
        return super()._l10n_do_get_ncf()

    def _l10n_do_dgii_report_eligibility(self):
        """Provider-neutral hook returning ``(status, reason)`` for DGII report inclusion."""
        self.ensure_one()
        return ("include", None)

    def _l10n_do_fiscal_offsetting_journal(self, company=None):
        """Return the Miscellaneous journal used for fiscal offsetting entries in `company`."""
        company = company or self.company_id
        journal = self.env["account.journal"].search(
            [("company_id", "parent_of", company.id), ("type", "=", "general")],
            order="company_id desc, id",
            limit=1,
        )
        if not journal:
            raise UserError(
                self.env._(
                    "Create a Miscellaneous journal in %(company)s to post the offsetting reversal entry.",
                    company=company.name,
                )
            )
        return journal

    def _l10n_do_fiscal_post_offsetting_entry(self, *, entry_date=None, ref=None):
        """Post a balanced Miscellaneous entry mirroring all lines of `self` and reconcile reconcilable accounts."""
        self.ensure_one()
        journal = self._l10n_do_fiscal_offsetting_journal(self.company_id)
        reversal_lines = []
        for line in self.line_ids.filtered(lambda record: record.display_type not in ("line_section", "line_note")):
            line_vals = {
                "account_id": line.account_id.id,
                "partner_id": line.partner_id.id,
                "name": line.name,
                "currency_id": line.currency_id.id,
                "amount_currency": -line.amount_currency,
                "debit": line.credit,
                "credit": line.debit,
                "tax_tag_ids": [Command.set(line.tax_tag_ids.ids)],
            }
            if line.analytic_distribution:
                line_vals["analytic_distribution"] = line.analytic_distribution
            reversal_lines.append(Command.create(line_vals))
        offset = (
            self.env["account.move"]
            .with_company(self.company_id)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": journal.id,
                    "date": entry_date or self.date,
                    "ref": ref or self.env._("Offsetting entry for %s", self.display_name),
                    "line_ids": reversal_lines,
                }
            )
        )
        offset._post(soft=False)
        for account in self.line_ids.filtered(
            lambda record: record.account_id.reconcile and not record.reconciled
        ).account_id:
            to_reconcile = (self.line_ids | offset.line_ids).filtered(
                lambda record, acc=account: record.account_id == acc and not record.reconciled
            )
            if len(to_reconcile) > 1:
                to_reconcile.reconcile()
        return offset

    def _l10n_do_fiscal_ensure_contingency_offset(self, *, validate_already_posted=False):
        """Ensure each posted contingency replacement in `self` owns a posted GL offset entry."""
        for move in self.filtered(
            lambda record: (
                record.state == "posted"
                and record.l10n_do_contingency_origin_move_id
                and record.sudo().l10n_do_contingency_offset_move_id.state != "posted"
            )
        ):
            if validate_already_posted:
                rp_lines = move.sudo().line_ids.filtered(
                    lambda line: line.account_id.account_type in ("asset_receivable", "liability_payable")
                )
                if move.sudo().matched_payment_ids or any(
                    line.matched_debit_ids or line.matched_credit_ids for line in rp_lines
                ):
                    raise ValidationError(
                        self.env._(
                            "Cannot link a posted replacement e-CF that already has payments or reconciliations."
                        )
                    )
                if move._get_violated_lock_dates(move.date, move._affect_tax_report()):
                    raise ValidationError(
                        self.env._(
                            "Cannot post the contingency offset entry because the period of %(date)s is locked.",
                            date=format_date(self.env, move.date),
                        )
                    )
            orig = move.sudo().l10n_do_contingency_origin_move_id
            orig_ref = orig._l10n_do_get_ncf() or orig.display_name
            offset = move.sudo()._l10n_do_fiscal_post_offsetting_entry(
                entry_date=move.date,
                ref=self.env._("Contingency replacement offset for %(orig)s", orig=orig_ref),
            )
            offset.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {"l10n_do_is_contingency_offset": True}
            )
            move.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {"l10n_do_contingency_offset_move_id": offset.id}
            )

    def _l10n_do_fiscal_check_contingency_draftable(self, *, cancelling=False):
        """Block drafting or cancelling accepted replacements and non-cancel drafting of superseded ones."""
        for move in self:
            orig = move.sudo().l10n_do_contingency_origin_move_id
            if not orig:
                continue
            if orig.l10n_do_contingency_replacement_state == "accepted" and (
                orig.l10n_do_contingency_replacement_ecf_id == move
            ):
                raise UserError(
                    self.env._("Cannot reset or cancel an accepted code-4 contingency replacement e-CF.")
                )
            if not cancelling and orig.l10n_do_contingency_replacement_ecf_id != move:
                raise UserError(
                    self.env._("Cannot reset a superseded code-4 contingency replacement e-CF to draft.")
                )

    def _l10n_do_fiscal_cancel_contingency_offset(self):
        """Unreconcile, cancel, and unlink any posted GL offset entry owned by contingency replacements in `self`."""
        for move in self:
            offset = move.sudo().l10n_do_contingency_offset_move_id.filtered(lambda m: m.state == "posted")
            if not offset:
                continue
            partials = (move.sudo().line_ids.matched_debit_ids | move.sudo().line_ids.matched_credit_ids).filtered(
                lambda p, off=offset, mv=move.sudo(): (
                    (p.debit_move_id.move_id == off and p.credit_move_id.move_id == mv)
                    or (p.credit_move_id.move_id == off and p.debit_move_id.move_id == mv)
                )
            )
            if partials:
                partials.sudo().with_context(l10n_do_fiscal_contingency_offset_internal=True).unlink()
            offset_internal = offset.sudo().with_context(l10n_do_fiscal_contingency_offset_internal=True)
            offset_internal.button_draft()
            offset_internal.button_cancel()
            move.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {"l10n_do_contingency_offset_move_id": False}
            )

    def _l10n_do_fiscal_assert_current_contingency_replacement(self):
        """Ensure a move linked to a contingency original is still its active replacement."""
        for move in self:
            orig = move.sudo().l10n_do_contingency_origin_move_id
            if not orig:
                continue
            if orig.l10n_do_fiscal_ncf_state == "annulled":
                raise ValidationError(
                    self.env._("The contingency original document's fiscal number has been voided.")
                )
            if orig.l10n_do_contingency_replacement_state == "accepted" and (
                orig.l10n_do_contingency_replacement_ecf_id != move
            ):
                raise ValidationError(
                    self.env._("The contingency original document already has a different accepted replacement e-CF.")
                )
            if orig.l10n_do_contingency_replacement_ecf_id != move:
                raise ValidationError(
                    self.env._(
                        "This replacement e-CF has been superseded by another replacement for the contingency document."
                    )
                )

    def _l10n_do_fiscal_register_pending_contingency_replacement(self, replacement_move):
        """Register a draft or posted twin E-series code-4 replacement for a contingency B-series move.

        Re-registering a different replacement move is allowed only after the previous linked move was
        cancelled or is posted with DGII report eligibility ``"exclude"`` (such as rejected or closed).
        """
        self.ensure_one()
        replacement_move.ensure_one()
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can register a contingency replacement e-CF."))
        if not self.env.su:
            self.check_access("write")
            replacement_move.check_access("read")
        orig_prefix = (self.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        expected_e_prefix = _CONTINGENCY_REPLACEMENT_TWINS.get(orig_prefix)
        if (
            self.country_code != "DO"
            or self.state != "posted"
            or self.move_type not in ("out_invoice", "out_refund")
            or not expected_e_prefix
            or not self.l10n_do_contingency_id
        ):
            raise ValidationError(
                self.env._("Only a posted outgoing B-series contingency document can register a replacement e-CF.")
            )
        if self.l10n_do_fiscal_ncf_state == "annulled":
            raise ValidationError(self.env._("Cannot register a replacement e-CF for a voided fiscal number."))
        if self.l10n_do_contingency_replacement_state == "accepted":
            raise ValidationError(self.env._("This contingency document already has an accepted replacement e-CF."))
        existing = self.sudo().l10n_do_contingency_replacement_ecf_id
        if replacement_move.sudo().l10n_do_contingency_origin_move_id == self and existing != replacement_move:
            raise ValidationError(
                self.env._(
                    "This replacement e-CF has been superseded by another replacement for the contingency document."
                )
            )
        if existing and existing != replacement_move:
            if existing.state == "draft" or (
                existing.state == "posted" and existing._l10n_do_dgii_report_eligibility()[0] != "exclude"
            ):
                raise ValidationError(
                    self.env._(
                        "This contingency document already has a replacement e-CF in progress. "
                        "Cancel or resolve it before registering another one."
                    )
                )
        if replacement_move == self:
            raise ValidationError(self.env._("A document cannot replace itself."))
        if replacement_move.company_id._l10n_do_tax_unit_anchor_id() != self.company_id._l10n_do_tax_unit_anchor_id():
            raise ValidationError(self.env._("The replacement e-CF must belong to the same tax filing unit."))
        rep_prefix = (replacement_move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        if (
            replacement_move.country_code != "DO"
            or replacement_move.state not in ("draft", "posted")
            or replacement_move.move_type != self.move_type
            or rep_prefix != expected_e_prefix
        ):
            raise ValidationError(
                self.env._(
                    "The replacement for %(orig_prefix)s must be a draft or posted %(expected)s document.",
                    orig_prefix=orig_prefix,
                    expected=expected_e_prefix,
                )
            )
        if self.sudo().search_count(
            [("id", "!=", self.id), ("l10n_do_contingency_replacement_ecf_id", "=", replacement_move.id)],
            limit=1,
        ):
            raise ValidationError(
                self.env._("This replacement e-CF is already linked to another contingency document.")
            )
        if (
            replacement_move.sudo().l10n_do_contingency_origin_move_id
            and replacement_move.sudo().l10n_do_contingency_origin_move_id != self
        ):
            raise ValidationError(
                self.env._("This replacement e-CF is already linked to a different contingency document.")
            )
        with self.env.cr.savepoint():
            if replacement_move.sudo().l10n_do_contingency_origin_move_id != self:
                replacement_move.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                    {"l10n_do_contingency_origin_move_id": self.id}
                )
            self.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {
                    "l10n_do_contingency_replacement_ecf_id": replacement_move.id,
                    "l10n_do_contingency_replacement_state": "pending",
                    "l10n_do_contingency_replacement_ncf": False,
                    "l10n_do_contingency_replacement_accepted_on": False,
                }
            )
            if replacement_move.state == "posted":
                replacement_move._l10n_do_fiscal_ensure_contingency_offset(validate_already_posted=True)
        return True

    def _l10n_do_fiscal_link_contingency_replacement(self, replacement_move, accepted_on=None):
        """Link a posted eligible twin E-series replacement e-CF to a contingency B-series move."""
        self.ensure_one()
        replacement_move.ensure_one()
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can link a contingency replacement e-CF."))
        if not self.env.su:
            self.check_access("write")
            replacement_move.check_access("read")
        orig_prefix = (self.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        expected_e_prefix = _CONTINGENCY_REPLACEMENT_TWINS.get(orig_prefix)
        if (
            self.country_code != "DO"
            or self.state != "posted"
            or self.move_type not in ("out_invoice", "out_refund")
            or not expected_e_prefix
        ):
            raise ValidationError(
                self.env._("Only a posted outgoing B-series contingency document can link a replacement e-CF.")
            )
        if self.l10n_do_fiscal_ncf_state == "annulled":
            raise ValidationError(self.env._("Cannot link a replacement e-CF to a voided fiscal number."))
        if (
            self.l10n_do_contingency_replacement_state == "accepted"
            and self.sudo().l10n_do_contingency_replacement_ecf_id
            and self.sudo().l10n_do_contingency_replacement_ecf_id != replacement_move
        ):
            raise ValidationError(
                self.env._("This contingency document already has an accepted replacement e-CF.")
            )
        if replacement_move == self:
            raise ValidationError(self.env._("A document cannot replace itself."))
        if replacement_move.company_id._l10n_do_tax_unit_anchor_id() != self.company_id._l10n_do_tax_unit_anchor_id():
            raise ValidationError(self.env._("The replacement e-CF must belong to the same tax filing unit."))
        rep_prefix = (replacement_move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        rep_ncf = re.sub(r"[\s-]+", "", (replacement_move._l10n_do_get_ncf() or "")).upper()
        if (
            replacement_move.country_code != "DO"
            or replacement_move.state != "posted"
            or replacement_move.move_type != self.move_type
            or rep_prefix != expected_e_prefix
            or not _SUPPLIER_NCF_E_RE.fullmatch(rep_ncf)
            or not rep_ncf.startswith(expected_e_prefix)
        ):
            raise ValidationError(
                self.env._(
                    "The replacement for %(orig_prefix)s must be a posted %(expected)s with an assigned e-NCF.",
                    orig_prefix=orig_prefix,
                    expected=expected_e_prefix,
                )
            )
        status, reason = replacement_move._l10n_do_dgii_report_eligibility()
        if status != "include":
            raise ValidationError(
                self.env._(
                    "The replacement e-CF is not eligible for DGII reporting (%(reason)s).",
                    reason=reason or status,
                )
            )
        if self.sudo().search_count(
            [("id", "!=", self.id), ("l10n_do_contingency_replacement_ecf_id", "=", replacement_move.id)],
            limit=1,
        ):
            raise ValidationError(
                self.env._("This replacement e-CF is already linked to another contingency document.")
            )
        if (
            replacement_move.sudo().l10n_do_contingency_origin_move_id
            and replacement_move.sudo().l10n_do_contingency_origin_move_id != self
        ):
            raise ValidationError(
                self.env._("This replacement e-CF is already linked to a different contingency document.")
            )
        replacement_move._l10n_do_fiscal_assert_current_contingency_replacement()
        accepted_date = (
            self.company_id._l10n_do_fiscal_today() if accepted_on is None else fields.Date.to_date(accepted_on)
        )
        if not isinstance(accepted_date, date):
            raise ValidationError(self.env._("Enter a valid replacement acceptance date."))
        with self.env.cr.savepoint():
            if replacement_move.sudo().l10n_do_contingency_origin_move_id != self:
                replacement_move.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                    {"l10n_do_contingency_origin_move_id": self.id}
                )
            self.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {
                    "l10n_do_contingency_replacement_ncf": rep_ncf,
                    "l10n_do_contingency_replacement_ecf_id": replacement_move.id,
                    "l10n_do_contingency_replacement_state": "accepted",
                    "l10n_do_contingency_replacement_accepted_on": accepted_date,
                }
            )
            replacement_move._l10n_do_fiscal_ensure_contingency_offset(validate_already_posted=True)
        return True

    def _l10n_do_fiscal_modified_ncf(self):
        """Return the NCF a credit or debit note modifies, which the DGII and the 607 report record with it."""
        self.ensure_one()
        origin = self.reversed_entry_id if self.move_type == "out_refund" else self.debit_origin_id
        return origin._l10n_do_get_ncf() if origin else ""

    def _l10n_do_fiscal_check_post_permissions(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and not self.env.user.has_group("account.group_account_invoice"):
            raise AccessError(self.env._("You cannot post invoices or assign a fiscal number."))

    def _l10n_do_fiscal_find_assigned_number(self):
        self.ensure_one()
        number_model = self.env["l10n_do_fiscal.ncf.number"].sudo()
        existing = number_model.search([("move_id", "=", self.id)], limit=2)
        if len(existing) > 1:
            raise ValidationError(
                self.env._(
                    "This invoice has multiple NCF assignments. Stop and ask a fiscal administrator to review it."
                )
            )
        if not existing:
            return existing

        number = existing
        prefix = self.l10n_latam_document_type_id.doc_code_prefix
        if (
            number.company_id != self.company_id
            or number.document_type_id != self.l10n_latam_document_type_id
            or number.authorization_id.company_id != number.company_id._l10n_do_tax_unit_company()
            or number.authorization_id.document_type_id != number.document_type_id
            or number.authorization_id.issuer_rnc != number.issuer_rnc
            or number.fiscal_number != f"{prefix}{number.sequence_number:08d}"
            or self.l10n_latam_document_number != f"{number.sequence_number:08d}"
        ):
            raise ValidationError(self.env._("The NCF assigned to this invoice no longer matches it."))
        return number

    def _l10n_do_fiscal_numbered_on(self):
        """The Dominican day this document's NCF counts as numbered on, or False for today."""
        return False

    def _l10n_do_fiscal_check_b_series_date(self, soft):
        """Refuse a B-series invoice that the company's e-CF only date does not allow.

        Odoo's auto-post cron and demo posting catch only UserError, so with `soft` a RedirectWarning would stop the
        cron for every company.
        """
        refusal = self.company_id._l10n_do_fiscal_b_series_refusal(
            self.invoice_date, self._l10n_do_fiscal_numbered_on()
        )
        if not refusal:
            return
        action = None if soft else self._l10n_do_fiscal_b_series_date_action()
        if not action:
            raise UserError(refusal)
        raise RedirectWarning(refusal, action, self._l10n_do_fiscal_b_series_date_action_text())

    def _l10n_do_fiscal_b_series_date_action(self):
        """The window that can clear this invoice's refusal: the date and contingency window, or the setup page when
        one of its steps ends the refusal.

        While today is allowed, the invoice's own date is at fault, and neither can change that.
        """
        if self._l10n_do_fiscal_b_series_refusal_leads_to_setup():
            return self.company_id.action_open_l10n_do_fiscal_setup()
        if not self.env["l10n_do_fiscal.ecf.contingency"].has_access("create") or not (
            self.company_id._l10n_do_fiscal_b_series_refusal()
        ):
            return None
        action = self.env.ref("l10n_do_fiscal.action_ecf_contingency")._get_action_dict()
        action["context"] = {"default_company_id": self.company_id.id, "l10n_do_fiscal_reload_on_save": True}
        return action

    def _l10n_do_fiscal_b_series_date_action_text(self):
        if self._l10n_do_fiscal_b_series_refusal_leads_to_setup():
            return self.env._("Set Up Your Company")
        return self.env._("Review the date and contingency")

    def _l10n_do_fiscal_b_series_refusal_leads_to_setup(self):
        # The page also offers the date and contingency window, for a company that technically cannot issue e-CF.
        company = self.company_id
        return bool(
            company._l10n_do_fiscal_setup_allowed()
            and company._l10n_do_fiscal_b_series_refusal()
            and company._l10n_do_fiscal_setup_leads_past_refusal()
        )

    def _l10n_do_fiscal_reserve_number(self, soft):
        """Reserve capacity and set the native LATAM number inside the posting transaction."""
        self.ensure_one()
        existing = self._l10n_do_fiscal_find_assigned_number()
        if existing:
            return False
        if self.posted_before:
            raise UserError(
                self.env._(
                    "This invoice was posted without a B-series assignment. Do not issue another NCF; ask a fiscal administrator to review it."
                )
            )
        if self.l10n_latam_document_number:
            raise UserError(
                self.env._("Clear the manually entered document number before assigning an authorized B-series NCF.")
            )
        if not self.invoice_date:
            # Odoo refuses to post an auto-post move dated after the user's today even outside a soft post.
            self.invoice_date = self.company_id._l10n_do_fiscal_b_series_default_date(soft or self.auto_post != "no")

        if self.move_type == "out_refund":
            if not self.reversed_entry_id.l10n_do_fiscal_ncf_number_id:
                raise UserError(
                    self.env._("Post the original invoice with its B-series NCF before its Nota de Crédito (B04).")
                )
            if refusal := self.company_id._l10n_do_fiscal_b_series_refusal(
                self.invoice_date, self._l10n_do_fiscal_numbered_on()
            ):
                raise UserError(
                    self.env._(
                        "%(refusal)s Use an electronic Nota de Crédito (E34) outside a declared contingency.",
                        refusal=refusal,
                    )
                )
        else:
            self._l10n_do_fiscal_check_b_series_date(soft)
            self.partner_id._l10n_do_fiscal_check_buyer_policy(
                self.l10n_latam_document_type_id,
                self.currency_id,
                self.amount_untaxed,
            )
        eligible_type = self.env["l10n_latam.document.type"].search_count(
            Domain(self._get_l10n_latam_documents_domain()) & Domain("id", "=", self.l10n_latam_document_type_id.id),
            limit=1,
        )
        if not eligible_type:
            raise UserError(
                self.env._("This document type is not eligible for the invoice's customer and configuration.")
            )
        reservation = self.env["l10n_do_fiscal.ncf.authorization"]._l10n_do_fiscal_reserve_next_number(
            self.company_id,
            self.l10n_latam_document_type_id,
            self.invoice_date,
            self._l10n_do_fiscal_numbered_on(),
        )
        self.write({"l10n_latam_document_number": f"{reservation['sequence_number']:08d}"})
        if self.move_type in ("out_invoice", "out_refund"):
            ecf_only_from = self.company_id._l10n_do_fiscal_ecf_only_date()
            numbered_on = self._l10n_do_fiscal_numbered_on() or self.company_id._l10n_do_fiscal_today()
            if (ecf_only_from and max(self.invoice_date, numbered_on) >= ecf_only_from) or (
                self.company_id.l10n_do_dgii_electronic_issuer
            ):
                contingency = self.company_id._l10n_do_fiscal_active_contingency(numbered_on)
                if (
                    contingency
                    and contingency.date_start <= numbered_on <= contingency.date_end
                    and contingency.date_start <= self.invoice_date <= contingency.date_end
                ):
                    cont_vals = {"l10n_do_contingency_id": contingency.id}
                    if self.l10n_do_contingency_replacement_state == "none":
                        cont_vals["l10n_do_contingency_replacement_state"] = "pending"
                    self.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(cont_vals)
        return reservation

    def _l10n_do_fiscal_validate_contingency_assignment(self, contingency):
        self.ensure_one()
        if not contingency:
            return
        if contingency.contingency_type != "b_series_15d":
            raise ValidationError(self.env._("Only a 15-day B-series contingency can be linked to an invoice."))
        if contingency.company_id._l10n_do_tax_unit_company() != self.company_id._l10n_do_tax_unit_company():
            raise ValidationError(self.env._("The contingency must belong to the same tax filing unit."))
        doc_prefix = (self.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        if self.move_type not in ("out_invoice", "out_refund") or not doc_prefix.startswith("B"):
            raise ValidationError(
                self.env._("Only an outgoing B-series document can be linked to a B-series contingency.")
            )
        doc_date = self.invoice_date or self.date
        if (
            not doc_date
            or not contingency.date_start
            or not contingency.date_end
            or not (contingency.date_start <= doc_date <= contingency.date_end)
        ):
            raise ValidationError(self.env._("The document date must fall within the contingency window."))

    @api.model_create_multi
    def create(self, vals_list):
        internal_cont = self.env.su and self.env.context.get("l10n_do_fiscal_contingency_internal")
        internal_key = self.env.su and self.env.context.get("l10n_do_fiscal_supplier_key_internal")
        if not internal_cont:
            for vals in vals_list:
                if (
                    vals.get("l10n_do_contingency_id")
                    or vals.get("l10n_do_contingency_origin_move_id")
                    or vals.get("l10n_do_contingency_offset_move_id")
                    or vals.get("l10n_do_is_contingency_offset")
                    or vals.get("l10n_do_contingency_replacement_ncf")
                    or vals.get("l10n_do_contingency_replacement_ecf_id")
                    or vals.get("l10n_do_contingency_replacement_accepted_on")
                    or vals.get("l10n_do_contingency_replacement_state", "none") != "none"
                ):
                    raise AccessError(
                        self.env._("Use the contingency replacement workflow to record replacement e-CF links.")
                    )
        if not internal_key and any(vals.get("l10n_do_supplier_ncf_key") for vals in vals_list):
            raise AccessError(self.env._("Odoo manages the supplier NCF uniqueness key automatically."))
        normalized_vals_list = []
        for vals in vals_list:
            if "l10n_do_external_origin_ncf" in vals and vals.get("l10n_do_external_origin_ncf"):
                vals = {**vals, "l10n_do_external_origin_ncf": _normalize_ncf(vals["l10n_do_external_origin_ncf"]) or False}
            normalized_vals_list.append(vals)
        vals_list = normalized_vals_list
        moves = super().create(vals_list)
        if not internal_cont and any(
            move.l10n_do_contingency_id
            or move.l10n_do_contingency_origin_move_id
            or move.l10n_do_contingency_offset_move_id
            or move.l10n_do_is_contingency_offset
            or move.l10n_do_contingency_replacement_ncf
            or move.l10n_do_contingency_replacement_ecf_id
            or move.l10n_do_contingency_replacement_accepted_on
            or move.l10n_do_contingency_replacement_state != "none"
            for move in moves
        ):
            raise AccessError(self.env._("Use the contingency replacement workflow to record replacement e-CF links."))
        if not internal_key and any(move.l10n_do_supplier_ncf_key for move in moves):
            raise AccessError(self.env._("Odoo manages the supplier NCF uniqueness key automatically."))
        if internal_cont:
            for move in moves.filtered("l10n_do_contingency_id"):
                move._l10n_do_fiscal_validate_contingency_assignment(move.l10n_do_contingency_id)
        return moves

    def _l10n_do_fiscal_effective_lock_date(self):
        self.ensure_one()
        lock_dates = [
            lock
            for lock in (
                self.company_id._get_user_fiscal_lock_date(self.journal_id),
                self.company_id.user_fiscalyear_lock_date,
                self.company_id.user_tax_lock_date,
                self.company_id.user_hard_lock_date,
            )
            if lock and lock > date.min
        ]
        return max(lock_dates, default=False)

    def write(self, vals):
        internal_cont = self.env.su and self.env.context.get("l10n_do_fiscal_contingency_internal")
        internal_key = self.env.su and self.env.context.get("l10n_do_fiscal_supplier_key_internal")
        if _CONTINGENCY_PROTECTED_FIELDS.intersection(vals) and not internal_cont:
            raise AccessError(self.env._("Use the contingency replacement workflow to record replacement e-CF links."))
        if "l10n_do_supplier_ncf_key" in vals and not internal_key:
            raise AccessError(self.env._("Odoo manages the supplier NCF uniqueness key automatically."))
        if "l10n_do_external_origin_ncf" in vals:
            raw_ext = vals.get("l10n_do_external_origin_ncf")
            normalized_ext = _normalize_ncf(raw_ext) or False if raw_ext else False
            vals = {**vals, "l10n_do_external_origin_ncf": normalized_ext}
            for move in self:
                old_ext = _normalize_ncf(move.l10n_do_external_origin_ncf) or False
                if old_ext == normalized_ext:
                    continue
                if move.country_code == "DO" and move.state == "posted":
                    has_origin = bool(
                        vals["reversed_entry_id"] if "reversed_entry_id" in vals else move.reversed_entry_id
                    ) or bool(vals["debit_origin_id"] if "debit_origin_id" in vals else move.debit_origin_id)
                    if has_origin:
                        raise UserError(
                            self.env._(
                                "Cannot set an external original NCF on %(doc)s because it is already linked to an "
                                "original document in Odoo.",
                                doc=move.display_name,
                            )
                        )
                    effective_lock = move._l10n_do_fiscal_effective_lock_date()
                    if effective_lock and move.date and move.date <= effective_lock:
                        raise UserError(
                            self.env._(
                                "Cannot change the external original NCF on %(doc)s because the period is locked "
                                "through %(lock_date)s.",
                                doc=move.display_name,
                                lock_date=format_date(self.env, effective_lock),
                            )
                        )
        if internal_cont and vals.get("l10n_do_contingency_id"):
            contingency = self.env["l10n_do_fiscal.contingency"].sudo().browse(vals["l10n_do_contingency_id"])
            for move in self:
                move._l10n_do_fiscal_validate_contingency_assignment(contingency)
        if "l10n_do_purchase_type" in vals:
            for move in self:
                if (
                    move.country_code == "DO"
                    and move.is_purchase_document()
                    and move.state == "posted"
                    and move.l10n_do_purchase_type != vals["l10n_do_purchase_type"]
                ):
                    effective_lock = move._l10n_do_fiscal_effective_lock_date()
                    if effective_lock and move.date and move.date <= effective_lock:
                        raise UserError(
                            self.env._(
                                "Cannot change the DGII purchase category on %(bill)s because the period is locked "
                                "through %(lock_date)s.",
                                bill=move.display_name,
                                lock_date=format_date(self.env, effective_lock),
                            )
                        )
        if "l10n_do_fiscal_income_type" in vals and any(
            move.country_code == "DO"
            and (move.posted_before or move.state != "draft")
            and move.l10n_do_fiscal_income_type != vals["l10n_do_fiscal_income_type"]
            for move in self
        ):
            raise UserError(self.env._("The income type of a posted Dominican document cannot change."))
        if (
            _NCF_PROTECTED_FIELDS.intersection(vals) or vals.get("state") == "draft"
        ) and self._l10n_do_fiscal_with_ncf():
            raise UserError(
                self.env._(
                    "An invoice with an assigned NCF cannot be changed or reset to draft. To correct it, issue a credit note."
                )
            )
        if vals.get("state") in {"draft", "cancel"} and self._l10n_do_fiscal_is_void_reversal():
            raise UserError(
                self.env._("The offsetting entry for a voided fiscal number cannot be changed to draft or cancelled.")
            )
        if vals.get("state") == "posted":
            linked = self.filtered(
                lambda move: move.sudo().l10n_do_contingency_origin_move_id and move.state != "posted"
            )
            if linked and not set(linked.ids).issubset(_CONTINGENCY_POSTING_IDS.get()):
                raise UserError(
                    self.env._("Use the standard posting action to post a code-4 contingency replacement e-CF.")
                )
        if vals.get("state") in {"draft", "cancel"}:
            linked = self.filtered(
                lambda move: move.sudo().l10n_do_contingency_origin_move_id and move.state != vals["state"]
            )
            if linked:
                if not self.env.context.get("_l10n_do_fiscal_contingency_state_transition"):
                    raise UserError(
                        self.env._(
                            "Use the document actions to reset or cancel a code-4 contingency replacement e-CF."
                        )
                    )
                linked._l10n_do_fiscal_check_contingency_draftable(
                    cancelling=(
                        vals["state"] == "cancel"
                        or bool(self.env.context.get("_l10n_do_fiscal_cancelling_contingency_replacement"))
                    )
                )
                if any(move.sudo().l10n_do_contingency_offset_move_id.state == "posted" for move in linked):
                    raise UserError(
                        self.env._(
                            "Cannot reset or cancel a code-4 contingency replacement e-CF while its offsetting "
                            "entry is still posted."
                        )
                    )
        internal_offset = self.env.su and self.env.context.get("l10n_do_fiscal_contingency_offset_internal")
        if (
            not internal_offset
            and ("state" in vals or {"line_ids", "date", "partner_id", "currency_id"}.intersection(vals))
            and self._l10n_do_fiscal_is_contingency_offset()
        ):
            raise UserError(
                self.env._("The offsetting entry for a contingency replacement cannot be changed or cancelled.")
            )
        result = super().write(vals)
        if "state" in vals and vals["state"] != "posted":
            keyed = self.filtered("l10n_do_supplier_ncf_key")
            if keyed:
                keyed.sudo().with_context(l10n_do_fiscal_supplier_key_internal=True).write(
                    {"l10n_do_supplier_ncf_key": False}
                )
        if {
            "l10n_do_contingency_id",
            "l10n_do_contingency_replacement_ecf_id",
            "l10n_do_contingency_replacement_state",
            "state",
        }.intersection(vals):
            self.env["l10n_do_fiscal.contingency"].invalidate_model(["pending_replacement_count"], flush=False)
        return result

    def button_draft(self):
        cancelling = bool(self.env.context.get("_l10n_do_fiscal_cancelling_contingency_replacement"))
        self._l10n_do_fiscal_check_contingency_draftable(cancelling=cancelling)
        self._l10n_do_fiscal_cancel_contingency_offset()
        return super(
            AccountMove, self.with_context(_l10n_do_fiscal_contingency_state_transition=True)
        ).button_draft()

    def button_cancel(self):
        self._l10n_do_fiscal_check_contingency_draftable(cancelling=True)
        self._l10n_do_fiscal_cancel_contingency_offset()
        return super(
            AccountMove,
            self.with_context(
                _l10n_do_fiscal_cancelling_contingency_replacement=True,
                _l10n_do_fiscal_contingency_state_transition=True,
            ),
        ).button_cancel()

    def _reverse_moves(self, default_values_list=None, cancel=False):
        if self._l10n_do_fiscal_is_void_reversal():
            raise UserError(self.env._("The offsetting entry for a voided fiscal number cannot be reversed."))
        if (
            not (self.env.su and self.env.context.get("l10n_do_fiscal_contingency_offset_internal"))
            and self._l10n_do_fiscal_is_contingency_offset()
        ):
            raise UserError(self.env._("The offsetting entry for a contingency replacement cannot be reversed."))
        return super()._reverse_moves(default_values_list=default_values_list, cancel=cancel)

    def _check_draftable(self):
        if self._l10n_do_fiscal_with_ncf():
            raise UserError(
                self.env._(
                    "An invoice with an assigned NCF cannot be reset to draft. To correct it, issue a credit note."
                )
            )
        if self._l10n_do_fiscal_is_void_reversal():
            raise UserError(self.env._("The offsetting entry for a voided fiscal number cannot be reset to draft."))
        if (
            not (self.env.su and self.env.context.get("l10n_do_fiscal_contingency_offset_internal"))
            and self._l10n_do_fiscal_is_contingency_offset()
        ):
            raise UserError(
                self.env._("The offsetting entry for a contingency replacement cannot be reset to draft.")
            )
        return super()._check_draftable()

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_assigned_ncf_invoice(self):
        if self._l10n_do_fiscal_with_ncf():
            raise UserError(self.env._("An invoice with an assigned NCF cannot be deleted."))
        if self._l10n_do_fiscal_is_void_reversal():
            raise UserError(self.env._("The offsetting entry for a voided fiscal number cannot be deleted."))
        if (
            not (self.env.su and self.env.context.get("l10n_do_fiscal_contingency_offset_internal"))
            and self._l10n_do_fiscal_is_contingency_offset()
        ):
            raise UserError(self.env._("The offsetting entry for a contingency replacement cannot be deleted."))

    def _l10n_do_fiscal_ensure_exchange_rate(self):
        """Refuse a foreign-currency document whose rate is Odoo's placeholder rather than a real rate.

        Without a rate on or before the document's rate date, Odoo books it at 1 or at a later date's rate, and that
        rate reaches the 606, the 607, and the e-CF. A rate typed on the document is the company's own, except 1.
        """
        for move in self.filtered(
            lambda record: (
                record.country_code == "DO"
                and record.is_invoice(include_receipts=True)
                and record.currency_id != record.company_currency_id
            )
        ):
            rate_date = move._get_invoice_currency_rate_date()
            # The date of the rate Odoo applies, which falls back to a later rate and is empty without any.
            applied_rate_date = (
                move.currency_id.with_company(move.company_id)
                .with_context(date=fields.Date.to_string(rate_date))
                .rate_date
            )
            has_rate = bool(applied_rate_date) and applied_rate_date <= rate_date
            # Odoo stores 1 while the currency has no rate and keeps it once one is registered.
            if has_rate and move.invoice_currency_rate == 1:
                move.refresh_invoice_currency_rate()
            typed = move.invoice_currency_rate != move.expected_currency_rate
            if move.invoice_currency_rate != 1 and (has_rate or typed):
                continue
            action = dict(
                self.env["ir.actions.act_window"]._for_xml_id("base.act_view_currency_rates"),
                domain=[("currency_id", "=", move.currency_id.id)],
                context={
                    "default_currency_id": move.currency_id.id,
                    "default_company_id": move.company_id.root_id.id,
                    "default_name": fields.Date.to_string(rate_date),
                },
            )
            raise RedirectWarning(
                self.env._(
                    "There is no %(currency)s exchange rate for %(date)s. Register the rate to post this document.",
                    currency=move.currency_id.name,
                    date=format_date(self.env, rate_date),
                ),
                action,
                self.env._("Register rate"),
            )

    def _l10n_do_fiscal_is_manual_supplier_ncf(self):
        self.ensure_one()
        return bool(
            self.country_code == "DO"
            and self.l10n_latam_use_documents
            and self.move_type in ("in_invoice", "in_refund")
            and self._is_manual_document_number()
        )

    def _l10n_do_fiscal_normalized_supplier_ncf(self):
        self.ensure_one()
        return re.sub(r"[\s-]+", "", (self.l10n_latam_document_number or "")).upper()

    def _l10n_do_fiscal_validate_supplier_ncf_format(self):
        self.ensure_one()
        normalized = self._l10n_do_fiscal_normalized_supplier_ncf()
        if not normalized:
            return ""
        doc_prefix = (self.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        is_valid_b = bool(_SUPPLIER_NCF_B_RE.fullmatch(normalized) and normalized[:3] in _SUPPLIER_B_PREFIXES)
        is_valid_e = bool(_SUPPLIER_NCF_E_RE.fullmatch(normalized) and normalized[:3] in _SUPPLIER_E_PREFIXES)
        if is_valid_b or is_valid_e:
            if doc_prefix.startswith(("B", "E")) and doc_prefix != normalized[:3]:
                raise ValidationError(
                    self.env._(
                        "Supplier NCF %(ncf)s does not match document type %(prefix)s.",
                        ncf=normalized,
                        prefix=doc_prefix,
                    )
                )
            return normalized
        if _LEGACY_NCF_19_RE.fullmatch(normalized):
            doc_date = self.invoice_date or self.date
            if doc_date and doc_date < _LEGACY_NCF_CUTOFF_DATE:
                return normalized
            raise ValidationError(
                self.env._(
                    "Legacy 19-character NCF %(ncf)s is only valid for documents dated before May 1, 2018.",
                    ncf=normalized,
                )
            )
        raise ValidationError(
            self.env._(
                "Invalid supplier NCF %(ncf)s. Enter a full 11-character B-series NCF, a 13-character e-CF, "
                "or a 19-character legacy NCF dated before May 1, 2018.",
                ncf=normalized,
            )
        )

    def _l10n_do_fiscal_supplier_dedupe_identity(self):
        self.ensure_one()
        partner = self.commercial_partner_id
        if not partner:
            return "", ""
        raw_vat = partner._l10n_do_valid_domestic_tax_id() or partner._l10n_do_domestic_tax_id() or partner.vat or ""
        normalized_vat = re.sub(r"[^A-Z0-9]", "", raw_vat.upper())
        if normalized_vat:
            return f"vat:{normalized_vat}", normalized_vat
        return f"partner:{partner.id}", ""

    def _l10n_do_fiscal_supplier_ncf_scope(self):
        self.ensure_one()
        return str(self.company_id._l10n_do_tax_unit_anchor_id())

    def _l10n_do_fiscal_supplier_ncf_key(self, normalized=None):
        self.ensure_one()
        normalized = normalized if normalized is not None else self._l10n_do_fiscal_normalized_supplier_ncf()
        if not normalized or not self.commercial_partner_id:
            return False
        scope = self._l10n_do_fiscal_supplier_ncf_scope()
        identity, _normalized_vat = self._l10n_do_fiscal_supplier_dedupe_identity()
        return f"{scope}:{identity}:{normalized}"

    def _l10n_do_fiscal_set_supplier_ncf_key(self, key, normalized):
        self.ensure_one()
        if self.l10n_do_supplier_ncf_key == key:
            return
        try:
            with self.env.cr.savepoint():
                self.sudo().with_context(l10n_do_fiscal_supplier_key_internal=True).write(
                    {"l10n_do_supplier_ncf_key": key}
                )
                self.flush_recordset(["l10n_do_supplier_ncf_key"])
        except psycopg2.errors.UniqueViolation as exc:
            raise ValidationError(
                self.env._(
                    "A posted vendor document with NCF %(ncf)s already exists for this supplier in this tax filing unit.",
                    ncf=normalized,
                )
            ) from exc

    def _l10n_do_fiscal_check_supplier_ncf_unique(self, normalized, seen_batch=None):
        self.ensure_one()
        if not normalized or not self.commercial_partner_id:
            return
        scope = self._l10n_do_fiscal_supplier_ncf_scope()
        identity, normalized_vat = self._l10n_do_fiscal_supplier_dedupe_identity()
        key = f"{scope}:{identity}:{normalized}"
        self.env.cr.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"l10n_do_supplier_ncf:{key}",))
        if seen_batch is not None:
            if key in seen_batch:
                raise ValidationError(
                    self.env._(
                        "A posted vendor document with NCF %(ncf)s already exists for this supplier in this tax filing unit.",
                        ncf=normalized,
                    )
                )
            seen_batch.add(key)
        if (
            self.env["account.move"]
            .sudo()
            .search_count(
                [("id", "!=", self.id), ("l10n_do_supplier_ncf_key", "=", key)],
                limit=1,
            )
        ):
            raise ValidationError(
                self.env._(
                    "A posted vendor document with NCF %(ncf)s already exists for this supplier in this tax filing unit.",
                    ncf=normalized,
                )
            )
        if normalized_vat:
            self.env["res.partner"].flush_model(["vat", "commercial_partner_id", "additional_identifiers"])
            self.env.cr.execute(
                """
                SELECT id
                  FROM res_partner
                 WHERE id = commercial_partner_id
                   AND (
                       regexp_replace(upper(COALESCE(vat, '')), '[^A-Z0-9]', '', 'g') = %s
                       OR regexp_replace(upper(COALESCE(additional_identifiers->>'DO_CEDULA', '')), '[^A-Z0-9]', '', 'g') = %s
                   )
                """,
                (normalized_vat, normalized_vat),
            )
            partner_ids = list({row[0] for row in self.env.cr.fetchall()} | {self.commercial_partner_id.id})
        else:
            partner_ids = [self.commercial_partner_id.id]
        unit_company_ids = self.company_id._l10n_do_tax_unit_company_ids()
        candidates = (
            self.env["account.move"]
            .sudo()
            .search_fetch(
                [
                    ("id", "!=", self.id),
                    ("company_id", "in", unit_company_ids),
                    ("commercial_partner_id", "in", partner_ids),
                    ("move_type", "in", ("in_invoice", "in_refund")),
                    ("state", "=", "posted"),
                ],
                ["name", "l10n_latam_document_type_id", "journal_id", "move_type", "company_id"],
            )
        )
        for other in candidates:
            if (
                other.l10n_latam_use_documents
                and other._is_manual_document_number()
                and other._l10n_do_fiscal_normalized_supplier_ncf() == normalized
                and other._l10n_do_fiscal_supplier_ncf_scope() == scope
            ):
                raise ValidationError(
                    self.env._(
                        "A posted vendor document with NCF %(ncf)s already exists for this supplier in this tax filing unit.",
                        ncf=normalized,
                    )
                )

    @api.constrains("l10n_do_external_origin_ncf", "l10n_latam_document_type_id", "name", "move_type", "invoice_date", "date")
    def _check_l10n_do_external_origin_ncf(self):
        for move in self:
            normalized = _normalize_ncf(move.l10n_do_external_origin_ncf)
            if not normalized:
                continue
            doc_prefix = (move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
            if doc_prefix not in _NOTE_PREFIXES and move.move_type not in ("in_refund", "out_refund"):
                raise ValidationError(
                    self.env._("An external original NCF can only be set on a credit or debit note.")
                )
            is_valid_b = bool(_SUPPLIER_NCF_B_RE.fullmatch(normalized) and normalized[:3] in _SUPPLIER_B_PREFIXES)
            is_valid_e = bool(_SUPPLIER_NCF_E_RE.fullmatch(normalized) and normalized[:3] in _SUPPLIER_E_PREFIXES)
            if not (is_valid_b or is_valid_e):
                if _LEGACY_NCF_19_RE.fullmatch(normalized):
                    doc_date = move.invoice_date or move.date
                    if not (doc_date and doc_date < _LEGACY_NCF_CUTOFF_DATE):
                        raise ValidationError(
                            self.env._(
                                "Legacy 19-character original NCF %(ncf)s is only valid for documents dated before "
                                "May 1, 2018.",
                                ncf=normalized,
                            )
                        )
                else:
                    raise ValidationError(
                        self.env._(
                            "Invalid external original NCF %(ncf)s. Enter a full 11-character B-series NCF, a "
                            "13-character e-CF, or a 19-character legacy NCF dated before May 1, 2018.",
                            ncf=normalized,
                        )
                    )
            if doc_prefix in ("B03", "B04") and normalized.startswith("E"):
                raise ValidationError(
                    self.env._(
                        "A %(note)s cannot reference an electronic document (%(origin)s).",
                        note=doc_prefix,
                        origin=normalized,
                    )
                )
            own_ncf = _normalize_ncf(move._l10n_do_get_ncf() or move.l10n_latam_document_number)
            if doc_prefix.startswith("B") and _BARE_B_SEQ_RE.fullmatch(own_ncf):
                own_ncf = f"{doc_prefix}{own_ncf}"
            elif doc_prefix.startswith("E") and _BARE_E_SEQ_RE.fullmatch(own_ncf):
                own_ncf = f"{doc_prefix}{own_ncf}"
            if own_ncf and normalized == own_ncf:
                raise ValidationError(
                    self.env._(
                        "A credit or debit note cannot reference its own NCF (%(ncf)s).",
                        ncf=normalized,
                    )
                )
            origin_prefix = normalized[:3]
            if move.move_type in ("in_invoice", "in_refund"):
                if doc_prefix in ("B03", "B04") and origin_prefix in ("B02", "B03", "B04", "B12", "B13"):
                    raise ValidationError(
                        self.env._(
                            "A %(note)s cannot reference a %(origin_type)s document (%(origin)s).",
                            note=doc_prefix,
                            origin_type=origin_prefix,
                            origin=normalized,
                        )
                    )
                if doc_prefix in ("E33", "E34"):
                    if origin_prefix.startswith("E") and origin_prefix not in (
                        ("E31", "E33", "E44", "E45")
                        if doc_prefix == "E33"
                        else ("E31", "E33", "E41", "E43", "E44", "E45")
                    ):
                        raise ValidationError(
                            self.env._(
                                "A %(note)s cannot reference a %(origin_type)s document (%(origin)s).",
                                note=doc_prefix,
                                origin_type=origin_prefix,
                                origin=normalized,
                            )
                        )
                    if origin_prefix in ("B02", "B04", "B12", "B13"):
                        raise ValidationError(
                            self.env._(
                                "A %(note)s cannot reference a %(origin_type)s document (%(origin)s).",
                                note=doc_prefix,
                                origin_type=origin_prefix,
                                origin=normalized,
                            )
                        )

    @api.constrains("state", "name", "l10n_latam_document_type_id", "invoice_date", "partner_id", "company_id")
    def _check_l10n_do_supplier_ncf(self):
        for move in self:
            if move.state != "posted" or not move._l10n_do_fiscal_is_manual_supplier_ncf():
                if move.l10n_do_supplier_ncf_key:
                    move.sudo().with_context(l10n_do_fiscal_supplier_key_internal=True).write(
                        {"l10n_do_supplier_ncf_key": False}
                    )
                continue
            normalized = move._l10n_do_fiscal_validate_supplier_ncf_format()
            move._l10n_do_fiscal_check_supplier_ncf_unique(normalized)
            key = move._l10n_do_fiscal_supplier_ncf_key(normalized)
            move._l10n_do_fiscal_set_supplier_ncf_key(key, normalized)

    def _l10n_do_fiscal_allows_zero_total(self):
        self.ensure_one()
        return False

    def _post(self, soft=True):
        if (
            not (self.env.su and self.env.context.get("l10n_do_fiscal_contingency_offset_internal"))
            and self._l10n_do_fiscal_is_contingency_offset()
        ):
            raise UserError(
                self.env._("The offsetting entry for a contingency replacement cannot be posted again.")
            )
        for move in self.filtered("l10n_do_contingency_origin_move_id"):
            move._l10n_do_fiscal_assert_current_contingency_replacement()
        for move in self.filtered(lambda record: record.country_code == "DO"):
            if (
                move.l10n_latam_use_documents
                and move.move_type in ("out_invoice", "out_refund", "in_invoice", "in_refund")
                and not move._l10n_do_fiscal_is_contingency_offset()
                and not move._l10n_do_fiscal_allows_zero_total()
                and move.currency_id
                and move.currency_id.is_zero(move.amount_total)
            ):
                raise UserError(
                    self.env._(
                        "Cannot post %(doc)s with a zero total amount. Enter a positive amount or cancel the document.",
                        doc=move.display_name,
                    )
                )
            if move.move_type == "in_invoice" and move.l10n_latam_use_documents:
                doc_date = move.invoice_date or move.date or fields.Date.context_today(self)
                buyer_is_rst = move.company_id._l10n_do_tax_unit_tax_regime_for_date(doc_date) == "rst"
                if not buyer_is_rst:
                    prefix = (move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
                    is_rst_supplier = move.commercial_partner_id.l10n_do_fiscal_tax_regime == "rst"
                    if is_rst_supplier or prefix in ("B11", "E41"):
                        def _is_positive_itbis(tax):
                            return (
                                not tax.is_withholding_tax
                                and tax.amount > 0
                                and tax.l10n_do_additional_tax_code
                                not in ("001", "002", "003", "004", "005", "023", "024", "025", "036", "039")
                                and (
                                    tax.l10n_do_invoicing_indicator in ("1", "2")
                                    or any(
                                        "itbis" in (tag.name or "").lower()
                                        for tag in tax.repartition_line_ids.tag_ids
                                    )
                                    or "itbis" in (tax.name or "").lower()
                                )
                            )

                        active_tax_ids = {
                            line.tax_line_id.id
                            for line in move.line_ids
                            if line.tax_line_id
                            and move.company_id.currency_id.compare_amounts(abs(line.balance), 0.0) > 0
                        }
                        missing_full_itbis_wh = False
                        for inv_line in move.invoice_line_ids.filtered(
                            lambda line: line.display_type == "product"
                            and move.currency_id
                            and not move.currency_id.is_zero(line.price_subtotal)
                        ):
                            line_flat = inv_line.tax_ids.flatten_taxes_hierarchy()
                            line_itbis = line_flat.filtered(
                                lambda tax: tax.id in active_tax_ids and _is_positive_itbis(tax)
                            )
                            if not line_itbis:
                                continue
                            line_wh = line_flat.filtered(
                                lambda tax: tax._l10n_do_fiscal_withholding_kind() == "itbis_withholding"
                            )
                            if not line_wh:
                                missing_full_itbis_wh = True
                                break
                            if all(t.amount_type == "percent" for t in line_itbis | line_wh):
                                itbis_rate = sum(t.amount for t in line_itbis)
                                wh_rate = sum(abs(t.amount) for t in line_wh)
                                if abs(wh_rate - itbis_rate) > 0.01:
                                    missing_full_itbis_wh = True
                                    break
                            else:
                                AccountTax = self.env["account.tax"]
                                base_line = AccountTax._prepare_base_line_for_taxes_computation(
                                    inv_line,
                                    price_unit=inv_line.price_unit,
                                    quantity=inv_line.quantity,
                                    discount=inv_line.discount,
                                    tax_ids=inv_line.tax_ids,
                                    currency_id=move.currency_id,
                                    calculate_withholding_taxes=True,
                                )
                                AccountTax._add_tax_details_in_base_line(base_line, move.company_id)
                                AccountTax._round_base_lines_tax_details([base_line], move.company_id)
                                taxes_data = base_line.get("tax_details", {}).get("taxes_data", [])
                                itbis_tax_ids = set(line_itbis.ids)
                                wh_tax_ids = set(line_wh.ids)
                                itbis_amt = sum(
                                    abs(td.get("tax_amount_currency", 0.0))
                                    for td in taxes_data
                                    if td.get("tax") and td["tax"].id in itbis_tax_ids
                                )
                                wh_amt = sum(
                                    abs(td.get("tax_amount_currency", 0.0))
                                    for td in taxes_data
                                    if td.get("tax") and td["tax"].id in wh_tax_ids
                                )
                                if abs(wh_amt - itbis_amt) > 0.01:
                                    missing_full_itbis_wh = True
                                    break
                        if missing_full_itbis_wh:
                            if is_rst_supplier:
                                raise UserError(
                                    self.env._(
                                        "Vendor bill %(bill)s from RST supplier %(supplier)s carries ITBIS and requires "
                                        "100%% ITBIS withholding before posting.",
                                        bill=move.display_name,
                                        supplier=move.commercial_partner_id.display_name,
                                    )
                                )
                            raise UserError(
                                self.env._(
                                    "Informal supplier bill %(bill)s (%(prefix)s) carries ITBIS and requires "
                                    "100%% ITBIS withholding before posting.",
                                    bill=move.display_name,
                                    prefix=prefix,
                                )
                            )
            origin = move.reversed_entry_id or move.debit_origin_id
            if origin and origin.l10n_do_fiscal_ncf_state == "annulled":
                raise UserError(
                    self.env._(
                        "Cannot issue a credit or debit note for invoice %(invoice)s because its fiscal number was voided.",
                        invoice=origin.display_name,
                    )
                )
            move_prefix = (move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
            if origin and move_prefix in ("B04", "B03"):
                origin_prefix = (origin.l10n_latam_document_type_id.doc_code_prefix or "").upper()
                origin_ncf = (origin._l10n_do_get_ncf() or origin.l10n_latam_document_number or "").strip().upper()
                if origin_prefix.startswith("E") or origin_ncf.startswith("E"):
                    target_code = "E34" if move_prefix == "B04" else "E33"
                    note_name = self.env._("Nota de Crédito") if move_prefix == "B04" else self.env._("Nota de Débito")
                    raise UserError(
                        self.env._(
                            "A %(note)s (%(paper)s) cannot modify an electronic document (%(origin)s). "
                            "Use an electronic %(note)s (%(electronic)s) instead.",
                            note=note_name,
                            paper=move_prefix,
                            origin=origin_ncf or origin.display_name,
                            electronic=target_code,
                        )
                    )
        self._l10n_do_fiscal_ensure_exchange_rate()
        b_invoices = self.filtered(lambda move: move._l10n_do_fiscal_is_b_invoice())
        unissued = (
            self.filtered(
                lambda record: (
                    record.country_code == "DO"
                    and record.l10n_latam_use_documents
                    and record.move_type in {"out_invoice", "out_refund"}
                    and (record.l10n_latam_document_type_id.doc_code_prefix or "").startswith("B")
                )
            )
            - b_invoices
        )
        b04 = self.env["l10n_latam.document.type"]._l10n_do_fiscal_b_credit_note_type()
        if unissued.filtered(lambda record: record.l10n_latam_document_type_id == b04):
            raise UserError(
                self.env._(
                    "A Nota de Crédito (B04) must reverse a Factura de Crédito Fiscal (B01) or a Factura de Consumo (B02)."
                )
            )
        if unissued:
            raise UserError(
                self.env._(
                    "This B document type has no issuer configured. Vendor credit notes can be recorded without issuing a new NCF."
                )
            )
        for move in self.filtered(
            lambda record: (
                record.country_code == "DO"
                and record.l10n_latam_use_documents
                and record.move_type in {"out_invoice", "out_refund"}
                and (record.l10n_latam_document_type_id.doc_code_prefix or "").startswith("E")
            )
        ):
            if move.l10n_latam_document_type_id not in move._l10n_do_fiscal_e_document_types():
                raise UserError(
                    self.env._(
                        "This electronic document type has no issuer. Choose a supported B document "
                        "or install the module that issues this type of document."
                    )
                )
        candidates = b_invoices
        if soft:
            today = fields.Date.context_today(self)
            # Odoo dates an undated invoice today before it sets future moves aside, so that invoice always posts.
            candidates = candidates.filtered(lambda move: not move.invoice_date or move.date <= today)
        reservations = {}
        for move in candidates:
            move._l10n_do_fiscal_check_post_permissions()
            if not move.l10n_latam_use_documents:
                raise UserError(self.env._("Enable LATAM documents on this journal before posting the invoice."))
            locked_move = move.try_lock_for_update()
            if not locked_move:
                raise UserError(self.env._("This invoice is already being posted. Try again when it finishes."))
            locked_move.invalidate_recordset()
            reservation = locked_move._l10n_do_fiscal_reserve_number(soft)
            if reservation:
                reservations[move.id] = reservation

        draft_purchases = self.filtered(
            lambda record: (
                record.country_code == "DO"
                and record.is_purchase_document()
                and record.state == "draft"
                and not record.l10n_do_purchase_type
            )
        )
        if draft_purchases:
            draft_purchases._compute_l10n_do_purchase_type()
        missing_purchase_type = self.filtered(
            lambda record: (
                record.country_code == "DO"
                and record.move_type in ("in_invoice", "in_refund")
                and record.l10n_latam_use_documents
                and record.l10n_latam_document_type_id
                and not record.l10n_do_purchase_type
            )
        )
        if missing_purchase_type:
            raise UserError(
                self.env._(
                    "Choose the DGII Purchase Category on %(bill)s before posting, or set a default category on the "
                    "supplier or expense account.",
                    bill=missing_purchase_type[:1].display_name,
                )
            )

        today = fields.Date.context_today(self)
        seen_supplier_ncfs = set()
        for move in self.filtered(lambda record: record._l10n_do_fiscal_is_manual_supplier_ncf()):
            normalized = move._l10n_do_fiscal_validate_supplier_ncf_format()
            if not soft or not move.invoice_date or move.date <= today:
                move._l10n_do_fiscal_check_supplier_ncf_unique(normalized, seen_batch=seen_supplier_ncfs)

        token = _CONTINGENCY_POSTING_IDS.set(_CONTINGENCY_POSTING_IDS.get() | frozenset(self.ids))
        try:
            posted_moves = super()._post(soft=soft)
        finally:
            _CONTINGENCY_POSTING_IDS.reset(token)
        posted_ids = set(posted_moves.ids)
        if reservations.keys() - posted_ids:
            raise UserError(self.env._("The invoice was not posted, so its NCF is still available. Try again later."))
        vals_list = []
        for move_id, reservation in reservations.items():
            move = posted_moves.browse(move_id)
            move.invalidate_recordset()
            vals_list.append(
                {
                    "authorization_id": reservation["authorization_id"],
                    "move_id": move.id,
                    "sequence_number": reservation["sequence_number"],
                }
            )
        if vals_list:
            self.env["l10n_do_fiscal.ncf.number"].sudo().with_context(l10n_do_fiscal_internal_create=True).create(
                vals_list
            )
        posted_moves._l10n_do_fiscal_ensure_contingency_offset()
        return posted_moves
