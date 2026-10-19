import hashlib
import json
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import format_date

from .res_company import INCOME_TYPES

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

_B_DOCUMENT_TYPE_XMLIDS = ("l10n_do_fiscal.b01_ncf", "l10n_do_fiscal.b02_ncf")
_B_CREDIT_NOTE_XMLID = "l10n_do_fiscal.b04_ncf"


class AccountMove(models.Model):
    _inherit = "account.move"

    # The fiscal position stays precomputed only while its dependencies are precomputed or behind a many2one. Norma
    # 02-2026 reads the document type, so it is precomputed too, and reaches the supplier through partner_id.
    l10n_latam_document_type_id = fields.Many2one(
        compute="_compute_l10n_latam_document_type", store=True, precompute=True
    )

    l10n_do_fiscal_income_type = fields.Selection(
        INCOME_TYPES,
        string="Income Type",
        compute="_compute_l10n_do_fiscal_income_type",
        store=True,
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
        readonly=True,
    )

    l10n_do_fiscal_ncf_valid_through = fields.Date(
        string="Valid Through",
        compute="_compute_l10n_do_fiscal_ncf_valid_through",
    )

    @api.depends("l10n_do_fiscal_ncf_number_ids")
    def _compute_l10n_do_fiscal_ncf_number_id(self):
        for move in self:
            move.l10n_do_fiscal_ncf_number_id = move.l10n_do_fiscal_ncf_number_ids[:1]

    @api.depends("l10n_do_fiscal_ncf_number_ids.authorization_id.valid_through")
    def _compute_l10n_do_fiscal_ncf_valid_through(self):
        for move in self:
            authorization = move.l10n_do_fiscal_ncf_number_ids[:1].authorization_id
            move.l10n_do_fiscal_ncf_valid_through = authorization.valid_through

    @api.depends("l10n_do_fiscal_ncf_number_ids")
    def _compute_show_reset_to_draft_button(self):
        result = super()._compute_show_reset_to_draft_button()
        numbered_ids = set(
            self.env["l10n_do_fiscal.ncf.number"].sudo().search([("move_id", "in", self.ids)]).move_id.ids
        )
        self.filtered(lambda move: move.id in numbered_ids).show_reset_to_draft_button = False
        return result

    def _get_l10n_latam_documents_domain(self):
        domain = super()._get_l10n_latam_documents_domain()
        if (
            self.country_code == "DO"
            and self.l10n_latam_use_documents
            and self.move_type == "out_invoice"
            and not self.debit_origin_id
            and self.partner_id
        ):
            # Odoo 20 l10n_do appends one buyer-specific E31/E32 restriction.
            # Extend only that exact leaf; other inherited ID restrictions stay intact.
            native_types = self.env.ref("l10n_do.ecf_32")
            if self.partner_id._l10n_do_has_rnc():
                native_types |= self.env.ref("l10n_do.ecf_31")
            native_leaves = [
                index
                for index, leaf in enumerate(domain)
                if isinstance(leaf, (list, tuple))
                and len(leaf) == 3
                and tuple(leaf[:2]) == ("id", "in")
                and set(leaf[2]) == set(native_types.ids)
            ]
            if len(native_leaves) == 1:
                domain = list(domain)
                domain[native_leaves[0]] = (
                    "id",
                    "in",
                    (native_types | self._l10n_do_fiscal_sale_document_types()).ids,
                )
        if (
            self.country_code == "DO"
            and self.l10n_latam_use_documents
            and self.move_type in {"out_invoice", "out_refund"}
        ):
            b_types = self.env["l10n_latam.document.type"].search(
                [
                    ("country_id.code", "=", "DO"),
                    ("doc_code_prefix", "=like", "B%"),
                ]
            )
            owned_b_types = self.env["l10n_latam.document.type"].browse(
                [self.env.ref(xmlid).id for xmlid in _B_DOCUMENT_TYPE_XMLIDS]
            )
            b_reversal = self._l10n_do_fiscal_reverses_b_invoice()
            if b_reversal:
                owned_b_types |= self.env.ref(_B_CREDIT_NOTE_XMLID)
            domain = list(Domain(domain) & Domain("id", "not in", (b_types - owned_b_types).ids))
            electronic_types = self.env["l10n_latam.document.type"].search(
                [("country_id.code", "=", "DO"), ("doc_code_prefix", "=like", "E%")]
            )
            # A B invoice is corrected with a B04, never with an electronic note.
            unowned_types = (
                electronic_types if b_reversal else electronic_types - self._l10n_do_fiscal_e_document_types()
            )
            domain = list(Domain(domain) & Domain("id", "not in", unowned_types.ids))
        return domain

    @api.depends("partner_id")
    def _compute_l10n_latam_document_type(self):
        result = super()._compute_l10n_latam_document_type()
        for move in self.filtered(
            lambda record: (
                record.state == "draft"
                and not record.posted_before
                and record.country_code == "DO"
                and record.l10n_latam_use_documents
                and record.move_type == "out_invoice"
                and not record.debit_origin_id
                and record.partner_id
            )
        ):
            document_type = move._l10n_do_proposed_document_type()
            if document_type:
                move.l10n_latam_document_type_id = document_type
        for bill in self.filtered(
            lambda record: (
                record.state == "draft"
                and record.country_code == "DO"
                and record.l10n_latam_use_documents
                and record.move_type == "in_invoice"
                and record.partner_id
            )
        ):
            # A supplier's bill carries the series that supplier issues, which the DGII lookup records.
            prefix = "E31" if bill.partner_id.commercial_partner_id.l10n_do_dgii_electronic_issuer else "B01"
            document_type = bill.l10n_latam_available_document_type_ids._origin.filtered(
                lambda available, prefix=prefix: available.doc_code_prefix == prefix
            )[:1]
            if document_type:
                bill.l10n_latam_document_type_id = document_type
        return result

    @api.depends("l10n_latam_document_type_id", "partner_id.commercial_partner_id.l10n_do_dgii_electronic_issuer")
    def _compute_fiscal_position_id(self):
        # The supplier's e-CF flag can change after posting; an issued document keeps the position it was issued with.
        issued = self.filtered(lambda record: record.id and record.state != "draft")
        for move in issued:
            move.fiscal_position_id = move.fiscal_position_id
        drafts = self - issued
        result = super(AccountMove, drafts)._compute_fiscal_position_id()
        for move in drafts.filtered(lambda record: record.fiscal_position_id and record.is_purchase_document()):
            if move._l10n_do_fiscal_exempt_from_norma_02_05():
                move.fiscal_position_id = False
        return result

    def _l10n_do_fiscal_exempt_from_norma_02_05(self):
        """Norma General 02-2026: a company paying a company authorized to issue e-CF, for an operation invoiced by
        e-CF, does not apply the ITBIS withholdings of Norma General 02-05 (legal and security services)."""
        chart = self.env["account.chart.template"].with_company(self.company_id)
        norma_02_05 = {
            chart.ref(xmlid, raise_if_not_found=False)
            for xmlid in ("position_service_moral", "position_security_moral")
        }
        supplier = self.partner_id.commercial_partner_id
        return (
            self.fiscal_position_id in norma_02_05
            and supplier.is_company
            and supplier.l10n_do_dgii_electronic_issuer
            and (self.l10n_latam_document_type_id.doc_code_prefix or "").startswith("E")
        )

    def _l10n_do_proposed_document_type(self):
        """Return the customer's proposed document type among the available ones.

        A company that issues e-CF gets the electronic type unless the user chose a B series; any other company gets
        the B series.
        """
        self.ensure_one()
        available = self.l10n_latam_available_document_type_ids._origin
        current_prefix = self.l10n_latam_document_type_id.doc_code_prefix or ""
        electronic_first = self.company_id._l10n_do_fiscal_issues_ecf() and not current_prefix.startswith("B")
        for family in ("e", "b") if electronic_first else ("b", "e"):
            prefix = self.partner_id._l10n_do_document_prefixes(family)[0]
            document_type = available.filtered(lambda record, prefix=prefix: record.doc_code_prefix == prefix)[:1]
            if document_type:
                return document_type
        return self.env["l10n_latam.document.type"]

    def _l10n_do_fiscal_sale_document_types(self):
        """Contribute eligible sale types without removing another add-on's restrictions."""
        document_types = self.env["l10n_latam.document.type"]
        if self.partner_id._l10n_do_has_rnc():
            document_types |= self.env.ref("l10n_do_fiscal.b01_ncf")
        if self.currency_id.name == "DOP":
            document_types |= self.env.ref("l10n_do_fiscal.b02_ncf")
        return document_types

    def _l10n_do_fiscal_e_document_types(self):
        """Electronic issuers contribute the document types they actually own."""
        return self.env["l10n_latam.document.type"]

    @api.model
    def _l10n_do_fiscal_decimal(self, value):
        return format(Decimal(str(value or 0)), "f")

    @api.model
    def _l10n_do_fiscal_partner_payload(self, partner):
        return {
            "id": partner.id,
            "name": partner.name or "",
            "vat": partner.vat or "",
            "identifiers": dict(sorted(partner._get_all_identifiers().items())),
            "street": partner.street or "",
            "street2": partner.street2 or "",
            "city": partner.city or "",
            "zip": partner.zip or "",
            "state_code": partner.state_id.code or "",
            "country_code": partner.country_id.code or "",
        }

    def _l10n_do_fiscal_source_payload(self, fiscal_number):
        self.ensure_one()
        issuer = self.company_id.partner_id.commercial_partner_id
        issuer_rnc = self.env["l10n_do_fiscal.ncf.authorization"]._validated_company_rnc(self.company_id)
        payload = {
            "version": 1,
            "company_id": self.company_id.id,
            "issuer_rnc": issuer_rnc,
            "issuer": self._l10n_do_fiscal_partner_payload(issuer),
            "customer": self._l10n_do_fiscal_partner_payload(self.partner_id),
            "move_type": self.move_type,
            "document_type": {
                "id": self.l10n_latam_document_type_id.id,
                "code": self.l10n_latam_document_type_id.code,
                "prefix": self.l10n_latam_document_type_id.doc_code_prefix,
            },
            "fiscal_number": fiscal_number,
            "invoice_date": fields.Date.to_string(self.invoice_date) if self.invoice_date else None,
            "accounting_date": fields.Date.to_string(self.date) if self.date else None,
            "currency": self.currency_id.name,
            "amount_untaxed": self._l10n_do_fiscal_decimal(self.amount_untaxed),
            "amount_tax": self._l10n_do_fiscal_decimal(self.amount_tax),
            "amount_total": self._l10n_do_fiscal_decimal(self.amount_total),
            "income_type": self.l10n_do_fiscal_income_type,
            "lines": [],
        }
        if self.move_type == "out_refund":
            payload["modified_ncf"] = self._l10n_do_fiscal_modified_ncf()
        for line in self.invoice_line_ids.sorted(lambda item: (item.sequence, item.id)):
            taxes = sorted(line.tax_ids, key=lambda tax: tax.id)
            payload["lines"].append(
                {
                    "sequence": line.sequence,
                    "display_type": line.display_type or "",
                    "name": line.name or "",
                    "product_id": line.product_id.id or None,
                    "uom_id": line.product_uom_id.id or None,
                    "quantity": self._l10n_do_fiscal_decimal(line.quantity),
                    "price_unit": self._l10n_do_fiscal_decimal(line.price_unit),
                    "discount": self._l10n_do_fiscal_decimal(line.discount),
                    "taxes": [
                        {
                            "id": tax.id,
                            "amount": self._l10n_do_fiscal_decimal(tax.amount),
                            "amount_type": tax.amount_type,
                            "price_include": tax.price_include,
                            "include_base_amount": tax.include_base_amount,
                        }
                        for tax in taxes
                    ],
                    "subtotal": self._l10n_do_fiscal_decimal(line.price_subtotal),
                    "total": self._l10n_do_fiscal_decimal(line.price_total),
                }
            )
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return serialized, hashlib.sha256(serialized.encode()).hexdigest()

    def _l10n_do_fiscal_reverses_b_invoice(self):
        """Whether this is a customer credit note of a B01 or B02 invoice, which the DGII numbers as a B04."""
        self.ensure_one()
        original = self.reversed_entry_id
        return bool(
            self.move_type == "out_refund"
            and original
            and original.move_type == "out_invoice"
            and original.l10n_latam_document_type_id.id in [self.env.ref(xmlid).id for xmlid in _B_DOCUMENT_TYPE_XMLIDS]
        )

    def _l10n_do_fiscal_is_b_invoice(self):
        """Whether posting this document assigns a B NCF: a B01 or B02 invoice, or the B04 that credits one."""
        self.ensure_one()
        b_document_type_ids = [self.env.ref(xmlid).id for xmlid in _B_DOCUMENT_TYPE_XMLIDS]
        if self.company_id.account_fiscal_country_id.code != "DO":
            return False
        if self.move_type == "out_refund":
            return (
                self.l10n_latam_document_type_id == self.env.ref(_B_CREDIT_NOTE_XMLID)
                and self._l10n_do_fiscal_reverses_b_invoice()
            )
        return (
            self.move_type == "out_invoice"
            and not self.debit_origin_id
            and self.l10n_latam_document_type_id.id in b_document_type_ids
        )

    def _l10n_do_get_ncf(self):
        if len(self) == 1 and self.l10n_do_fiscal_ncf_number_id:
            return self.l10n_do_fiscal_ncf_number_id.fiscal_number
        return super()._l10n_do_get_ncf()

    def _l10n_do_fiscal_modified_ncf(self):
        """Return the NCF a credit note modifies, which the DGII and the 607 report record with it."""
        self.ensure_one()
        return self.reversed_entry_id._l10n_do_get_ncf() if self.move_type == "out_refund" else ""

    def _l10n_do_fiscal_check_post_permissions(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and not self.env.user.has_group("account.group_account_invoice"):
            raise AccessError(self.env._("You cannot post invoices or assign a fiscal number."))

    def _l10n_do_fiscal_check_assignment_access(self):
        self._l10n_do_fiscal_check_post_permissions()
        if not self._l10n_do_fiscal_is_b_invoice():
            raise UserError(
                self.env._(
                    "B-series NCFs are assigned only to a Factura de Crédito Fiscal (B01), a Factura de Consumo (B02), or the Nota de Crédito (B04) that reverses one of them."
                )
            )
        if not self.l10n_latam_use_documents:
            raise UserError(self.env._("Enable LATAM documents on this journal before posting the invoice."))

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
        serialized_payload = number.payload_json
        try:
            payload = json.loads(serialized_payload)
        except (TypeError, ValueError):
            payload = None
        document_type = payload.get("document_type") if isinstance(payload, dict) else None
        customer = payload.get("customer") if isinstance(payload, dict) else None
        if (
            not isinstance(serialized_payload, str)
            or hashlib.sha256(serialized_payload.encode()).hexdigest() != number.source_digest
            or not isinstance(document_type, dict)
            or not isinstance(customer, dict)
            or number.move_id != self
            or self.state != "posted"
            or self.move_type not in ("out_invoice", "out_refund")
            or number.state != "assigned"
            or number.company_id != self.company_id
            or number.document_type_id != self.l10n_latam_document_type_id
            or number.authorization_id.company_id != number.company_id
            or number.authorization_id.document_type_id != number.document_type_id
            or number.authorization_id.issuer_rnc != number.issuer_rnc
            or payload.get("company_id") != self.company_id.id
            or payload.get("issuer_rnc") != number.issuer_rnc
            or payload.get("move_type") != self.move_type
            or document_type.get("id") != self.l10n_latam_document_type_id.id
            or customer.get("id") != self.partner_id.id
            or payload.get("fiscal_number") != number.fiscal_number
            or not document_type.get("prefix")
            or number.fiscal_number != f"{document_type.get('prefix')}{number.sequence_number:08d}"
            or self.l10n_latam_document_number != f"{number.sequence_number:08d}"
        ):
            raise ValidationError(self.env._("The saved copy of the NCF no longer matches the invoice."))
        return number

    def _l10n_do_fiscal_reserve_number(self):
        """Reserve capacity and set the native LATAM number inside the posting transaction."""
        self.ensure_one()
        self._l10n_do_fiscal_check_assignment_access()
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
            self.invoice_date = fields.Date.context_today(self)

        if self.move_type == "out_refund":
            if not self.reversed_entry_id.l10n_do_fiscal_ncf_number_id:
                raise UserError(
                    self.env._("Post the original invoice with its B-series NCF before its Nota de Crédito (B04).")
                )
        else:
            self.partner_id._l10n_do_fiscal_check_buyer_policy(
                self.l10n_latam_document_type_id,
                self.currency_id,
                self.amount_total,
            )
        eligible_type = self.env["l10n_latam.document.type"].search_count(
            Domain(self._get_l10n_latam_documents_domain()) & Domain("id", "=", self.l10n_latam_document_type_id.id),
            limit=1,
        )
        if not eligible_type:
            raise UserError(
                self.env._("This document type is not eligible for the invoice's customer and configuration.")
            )
        authorization_model = self.env["l10n_do_fiscal.ncf.authorization"]
        reservation = authorization_model._l10n_do_fiscal_reserve_next_number(
            self.company_id,
            self.l10n_latam_document_type_id,
            self.invoice_date,
        )
        self.write({"l10n_latam_document_number": f"{reservation['sequence_number']:08d}"})
        return reservation

    def write(self, vals):
        if "l10n_do_fiscal_income_type" in vals and any(
            move.country_code == "DO"
            and (move.posted_before or move.state != "draft")
            and move.l10n_do_fiscal_income_type != vals["l10n_do_fiscal_income_type"]
            for move in self
        ):
            raise UserError(self.env._("The income type of a posted Dominican document cannot change."))
        if vals:
            self.check_access("write")
            protected_moves = (
                self.env["l10n_do_fiscal.ncf.number"].sudo().search([("move_id", "in", self.ids)]).mapped("move_id")
            )
            protected_fields = {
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
            if protected_moves and (protected_fields.intersection(vals) or vals.get("state") == "draft"):
                raise UserError(
                    self.env._(
                        "An invoice with an assigned NCF cannot be changed or reset to draft. To correct it, issue a credit note."
                    )
                )
        return super().write(vals)

    def button_draft(self):
        self.check_access("write")
        if self.env["l10n_do_fiscal.ncf.number"].sudo().search_count([("move_id", "in", self.ids)]):
            raise UserError(
                self.env._(
                    "An invoice with an assigned NCF cannot be reset to draft. To correct it, issue a credit note."
                )
            )
        return super().button_draft()

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_assigned_ncf_invoice(self):
        if self.env["l10n_do_fiscal.ncf.number"].sudo().search_count([("move_id", "in", self.ids)]):
            raise UserError(self.env._("An invoice with an assigned NCF cannot be deleted."))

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

    def _post(self, soft=True):
        self._l10n_do_fiscal_ensure_exchange_rate()
        unissued = self.filtered(
            lambda record: (
                record.country_code == "DO"
                and record.l10n_latam_use_documents
                and record.move_type in {"out_invoice", "out_refund"}
                and (record.l10n_latam_document_type_id.doc_code_prefix or "").startswith("B")
                and not record._l10n_do_fiscal_is_b_invoice()
            )
        )
        if unissued.filtered(lambda record: record.l10n_latam_document_type_id == self.env.ref(_B_CREDIT_NOTE_XMLID)):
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
        candidates = self.filtered(lambda move: move._l10n_do_fiscal_is_b_invoice())
        if soft:
            today = fields.Date.context_today(self)
            candidates = candidates.filtered(lambda move: move.date <= today)
        reservations = {}
        for move in candidates:
            move._l10n_do_fiscal_check_post_permissions()
            locked_move = move.try_lock_for_update()
            if not locked_move:
                raise UserError(self.env._("This invoice is already being posted. Try again when it finishes."))
            locked_move.invalidate_recordset()
            reservation = locked_move._l10n_do_fiscal_reserve_number()
            if reservation:
                reservations[move.id] = reservation

        posted_moves = super()._post(soft=soft)
        posted_ids = set(posted_moves.ids)
        if reservations.keys() - posted_ids:
            raise UserError(self.env._("The invoice was not posted, so its NCF is still available. Try again later."))
        for move_id, reservation in reservations.items():
            move = posted_moves.browse(move_id)
            move.invalidate_recordset()
            self.env["l10n_do_fiscal.ncf.number"].sudo().with_context(l10n_do_fiscal_internal_create=True).create(
                {
                    "authorization_id": reservation["authorization_id"],
                    "move_id": move.id,
                    "sequence_number": reservation["sequence_number"],
                }
            )
        return posted_moves
