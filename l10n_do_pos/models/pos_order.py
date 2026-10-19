# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tools import format_date

from .pos_order_series import _PROCESS_ORDER_CAPABILITY, _PROCESS_ORDER_CAPABILITY_KEY

_B_DOCUMENT_XMLIDS = ("l10n_do_fiscal.b01_ncf", "l10n_do_fiscal.b02_ncf")
_B_CREDIT_NOTE_XMLID = "l10n_do_fiscal.b04_ncf"


class PosOrder(models.Model):
    _inherit = "pos.order"

    l10n_do_pos_document_type_id = fields.Many2one(
        "l10n_latam.document.type",
        string="B-series Document Type",
        readonly=True,
        copy=False,
        ondelete="restrict",
        index=True,
        help="Factura de Crédito Fiscal (B01) or Factura de Consumo (B02) for the sale's invoice; Nota de Crédito (B04) for a return's credit note.",
    )
    l10n_do_pos_fiscal_number = fields.Char(
        string="NCF",
        compute="_compute_l10n_do_pos_fiscal_number",
        compute_sudo=True,
    )
    l10n_do_pos_fiscal_status_message = fields.Char(compute="_compute_l10n_do_pos_fiscal_number", compute_sudo=True)
    l10n_do_pos_modified_ncf = fields.Char(
        string="Modified NCF",
        compute="_compute_l10n_do_pos_fiscal_number",
        compute_sudo=True,
        help="The NCF of the sale that a return's Nota de Crédito (B04) modifies, printed on its receipt.",
    )
    l10n_do_pos_ncf_valid_through = fields.Date(
        string="NCF valid until",
        compute="_compute_l10n_do_pos_fiscal_number",
        compute_sudo=True,
        help="The expiry of the B01 sequence that numbered the sale, printed on its ticket.",
    )

    @api.depends("account_move.state", "account_move.l10n_do_fiscal_ncf_number_id", "account_move.reversed_entry_id")
    def _compute_l10n_do_pos_fiscal_number(self):
        for order in self:
            invoice = order.account_move
            number = invoice.l10n_do_fiscal_ncf_number_id.fiscal_number
            order.l10n_do_pos_fiscal_number = number or False
            order.l10n_do_pos_ncf_valid_through = invoice.l10n_do_fiscal_ncf_number_id.authorization_id.valid_through
            order.l10n_do_pos_modified_ncf = invoice and invoice._l10n_do_fiscal_modified_ncf() or False
            order.l10n_do_pos_fiscal_status_message = (
                False
                if number or order.l10n_do_pos_fiscal_family != "b"
                else self.env._("This sale has no B-series NCF yet, so this receipt is not valid as an invoice.")
            )

    @api.model_create_multi
    def create(self, vals_list):
        trusted_process = self.env.context.get(_PROCESS_ORDER_CAPABILITY_KEY) is _PROCESS_ORDER_CAPABILITY
        if not trusted_process and any("l10n_do_pos_document_type_id" in vals for vals in vals_list):
            raise AccessError(self.env._("Select the B-series document type in the POS, during the sale."))
        return super().create(vals_list)

    def write(self, vals):
        trusted_process = self.env.context.get(_PROCESS_ORDER_CAPABILITY_KEY) is _PROCESS_ORDER_CAPABILITY
        if "l10n_do_pos_document_type_id" in vals and not trusted_process:
            raise AccessError(self.env._("Select the B-series document type in the POS, during the sale."))
        return super().write(vals)

    @api.constrains("l10n_do_pos_document_type_id", "l10n_do_pos_fiscal_family", "company_id")
    def _check_l10n_do_pos_b_document_type(self):
        for order in self:
            document_type = order.l10n_do_pos_document_type_id
            allowed = (
                self.env.ref(_B_CREDIT_NOTE_XMLID)
                if order._l10n_do_pos_is_return()
                else order._l10n_do_pos_b_document_types()
            )
            if document_type and (
                order.l10n_do_pos_fiscal_family != "b"
                or document_type not in allowed
                or order.company_id.account_fiscal_country_id.code != "DO"
            ):
                raise ValidationError(
                    self.env._(
                        "A B-series sale takes a Factura de Crédito Fiscal (B01) or a Factura de Consumo (B02), and a B-series return a Nota de Crédito (B04)."
                    )
                )

    @api.model
    def _l10n_do_pos_b_document_types(self):
        return self.env["l10n_latam.document.type"].browse([self.env.ref(xmlid).id for xmlid in _B_DOCUMENT_XMLIDS])

    @api.model
    def _process_order(self, order, existing_order):
        incoming = dict(order)
        for field_name in (
            "l10n_do_pos_fiscal_number",
            "l10n_do_pos_fiscal_status_message",
            "l10n_do_pos_modified_ncf",
            "l10n_do_pos_ncf_valid_through",
        ):
            incoming.pop(field_name, None)
        session = self.env["pos.session"].browse(incoming.get("session_id")).exists()
        if len(session) != 1:
            raise UserError(self.env._("Select a valid POS session for the B-series sale."))
        session.check_access("read")
        if existing_order:
            existing_order.check_access("write")
            session = existing_order.l10n_do_pos_origin_session_id or existing_order.session_id

        document_type_id = incoming.get("l10n_do_pos_document_type_id")
        if hasattr(document_type_id, "id"):
            document_type_id = document_type_id.id
        incoming.pop("l10n_do_pos_document_type_id", None)
        refund = bool(incoming.get("is_refund")) or any(
            len(line) > 2 and line[0] in (0, 1) and line[2].get("refunded_orderline_id")
            for line in incoming.get("lines", [])
        )
        if session.l10n_do_pos_fiscal_family == "b" and refund:
            # A return is always credited with a B04, whatever document the register sent.
            incoming["l10n_do_pos_document_type_id"] = self.env.ref(_B_CREDIT_NOTE_XMLID).id
        elif session.l10n_do_pos_fiscal_family == "b":
            document_type = self.env["l10n_latam.document.type"].browse(document_type_id).exists()
            if not document_type:
                partner = self.env["res.partner"].browse(incoming.get("partner_id")).exists()
                prefix = partner._l10n_do_document_prefixes("b")[0] if partner else "B02"
                document_type = self._l10n_do_pos_b_document_types().filtered(
                    lambda record: record.doc_code_prefix == prefix
                )
            if document_type not in self._l10n_do_pos_b_document_types():
                raise UserError(
                    self.env._(
                        "Choose either the Factura de Crédito Fiscal (B01) or the Factura de Consumo (B02) as the document type."
                    )
                )
            incoming["l10n_do_pos_document_type_id"] = document_type.id
        elif document_type_id:
            raise UserError(self.env._("A B-series document type requires a B-series sale."))
        return super()._process_order(incoming, existing_order)

    @api.model
    def sync_from_ui(self, orders):
        try:
            return super().sync_from_ui(orders)
        except RedirectWarning as warning:
            # The register shows only an error's message, so the warning's action would print as raw text.
            raise UserError(warning.args[0]) from warning

    def _get_common_extra_data(self):
        self.ensure_one()
        extra_data = super()._get_common_extra_data()
        if self.l10n_do_pos_fiscal_family == "b":
            extra_data.update(
                {
                    "l10n_do_pos_fiscal_number": self.l10n_do_pos_fiscal_number,
                    "l10n_do_pos_fiscal_status_message": self.l10n_do_pos_fiscal_status_message,
                    "l10n_do_pos_modified_ncf": self.l10n_do_pos_modified_ncf,
                    "l10n_do_pos_ncf_valid_through": self.l10n_do_pos_ncf_valid_through
                    and format_date(self.env, self.l10n_do_pos_ncf_valid_through),
                }
            )
        return extra_data

    @api.model
    def _load_pos_data_read(self, records, config):
        # Native pos.order keeps _load_pos_data_fields empty to preserve the complete
        # order shape. Add only the fiscal values the receipt and later order reload need.
        result = super()._load_pos_data_read(records, config)
        if not result:
            return result
        extra_fields = (
            "l10n_do_pos_document_type_id",
            "l10n_do_pos_fiscal_family",
            "l10n_do_pos_fiscal_number",
            "l10n_do_pos_fiscal_status_message",
            "l10n_do_pos_modified_ncf",
            "l10n_do_pos_ncf_valid_through",
        )
        extra_by_id = {values["id"]: values for values in records.read(list(extra_fields), load=False)}
        for values in result:
            values.update(extra_by_id.get(values["id"], {}))
        return result

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        b_orders = self.filtered(lambda order: order.l10n_do_pos_fiscal_family == "b")
        if not b_orders:
            return vals
        if len(self) != 1:
            raise UserError(self.env._("Invoice B-series POS sales one at a time."))
        refusal = self.company_id._l10n_do_pos_b_series_refusal(fields.Date.context_today(self))
        if refusal and self._l10n_do_pos_is_return():
            raise UserError(
                self.env._(
                    "From %(date)s this company issues only electronic invoices, so this register cannot issue a credit "
                    "note for a B-series sale. Issue it from the sale's invoice in Invoicing.",
                    date=format_date(self.env, self.company_id.l10n_do_pos_ecf_only_from),
                )
            )
        if refusal:
            raise UserError(refusal)
        if self._l10n_do_pos_is_return():
            originals = self.lines.refunded_orderline_id.order_id
            # A cashier cannot read NCF assignments; the order's NCF field reads them as superuser.
            if len(originals) != 1 or not originals.l10n_do_pos_fiscal_number:
                raise UserError(self.env._("Return a B-series sale only after its invoice is posted with its NCF."))
            # The credit note reverses the sale's invoice; the allocator gives it its B04 when it posts.
            vals["l10n_latam_document_type_id"] = self.env.ref(_B_CREDIT_NOTE_XMLID).id
            vals["reversed_entry_id"] = originals.account_move.id
            return vals
        # The invoice allocator assigns the NCF when the invoice posts.
        vals["l10n_latam_document_type_id"] = self.l10n_do_pos_document_type_id.id
        return vals

    def _refund(self):
        refunds = super()._refund()
        b_refunds = refunds.filtered(lambda order: order.l10n_do_pos_fiscal_family == "b")
        if b_refunds:
            b_refunds.with_context(**{_PROCESS_ORDER_CAPABILITY_KEY: _PROCESS_ORDER_CAPABILITY}).write(
                {"l10n_do_pos_document_type_id": self.env.ref(_B_CREDIT_NOTE_XMLID).id}
            )
        return refunds
