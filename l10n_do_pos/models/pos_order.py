# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from dataclasses import dataclass
from datetime import date, timedelta

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.res_partner import GOVERNMENT_ENTITY_KINDS, SPECIAL_REGIME_BASIS_KINDS
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tools import format_date

from .pos_order_series import _PROCESS_ORDER_CAPABILITY, _PROCESS_ORDER_CAPABILITY_KEY

# How long after taking a payment the register's request for the sale it still shows may reach Odoo.
LIVE_SYNC_DELAY = timedelta(minutes=10)
# How long a sale paid offline may wait in the register's queue and keep the day of its payment.
QUEUED_SYNC_DELAY = timedelta(hours=24)
_REGISTER_PAYMENT_KEY = "l10n_do_pos_register_payment"


@dataclass(frozen=True)
class _RegisterPayment:
    """The day a register took a sale's payment, which a JSON context cannot forge."""

    uuid: str
    day: date


class PosOrder(models.Model):
    _inherit = "pos.order"

    l10n_do_pos_document_type_id = fields.Many2one(
        "l10n_latam.document.type",
        string="B-series Document Type",
        readonly=True,
        copy=False,
        ondelete="restrict",
        index=True,
        help="Factura de Crédito Fiscal (B01) or Factura de Consumo (B02) for the sale's invoice.",
    )
    l10n_do_pos_fiscal_number = fields.Char(
        string="NCF",
        related="account_move.l10n_do_fiscal_ncf_number_id.fiscal_number",
    )
    l10n_do_pos_fiscal_status_message = fields.Char(compute="_compute_l10n_do_pos_fiscal_status", compute_sudo=True)
    l10n_do_pos_modified_ncf = fields.Char(
        string="Modified NCF",
        compute="_compute_l10n_do_pos_fiscal_status",
        compute_sudo=True,
        help="The NCF of the sale that a return's Nota de Crédito (B04) modifies, printed on its receipt.",
    )
    l10n_do_pos_ncf_valid_through = fields.Date(
        string="NCF valid until",
        related="account_move.l10n_do_fiscal_ncf_valid_through",
        help="The expiry of the B01 sequence that numbered the sale, printed on its ticket.",
    )
    l10n_do_government_entity_kind = fields.Selection(
        selection=GOVERNMENT_ENTITY_KINDS,
        string="Government Entity",
        copy=False,
    )
    l10n_do_government_authority_reference = fields.Char(
        string="Government Authority Reference",
        copy=False,
    )
    l10n_do_special_regime_basis_kind = fields.Selection(
        selection=SPECIAL_REGIME_BASIS_KINDS,
        string="Special Regime Legal Basis",
        copy=False,
    )
    l10n_do_special_regime_authority_reference = fields.Char(
        string="Special Regime Authority Reference",
        copy=False,
    )

    @api.depends(
        "account_move.state",
        "account_move.reversed_entry_id",
        "amount_total",
        "l10n_do_pos_fiscal_family",
        "l10n_do_pos_fiscal_number",
    )
    def _compute_l10n_do_pos_fiscal_status(self):
        for order in self:
            invoice = order.account_move
            order.l10n_do_pos_modified_ncf = invoice and invoice._l10n_do_fiscal_modified_ncf() or False
            is_zero_b = (
                order.l10n_do_pos_fiscal_family == "b"
                and order.currency_id
                and order.currency_id.is_zero(order.amount_total)
            )
            order.l10n_do_pos_fiscal_status_message = (
                False
                if order.l10n_do_pos_fiscal_number or order.l10n_do_pos_fiscal_family != "b" or is_zero_b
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
        b_document_types = self.env["l10n_latam.document.type"]._l10n_do_fiscal_b_document_types()
        for order in self.filtered("l10n_do_pos_document_type_id"):
            if (
                order._l10n_do_pos_is_return()
                or order.l10n_do_pos_fiscal_family != "b"
                or order.l10n_do_pos_document_type_id not in b_document_types
                or order.company_id.account_fiscal_country_id.code != "DO"
            ):
                raise ValidationError(
                    self.env._(
                        "Only a B-series sale takes a document type, either a Factura de Crédito Fiscal (B01) or a Factura de Consumo (B02)."
                    )
                )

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
        session = self._l10n_do_pos_checked_session(incoming.get("session_id"))
        if existing_order:
            session = existing_order.l10n_do_pos_origin_session_id or existing_order.session_id

        document_type_id = incoming.get("l10n_do_pos_document_type_id")
        if hasattr(document_type_id, "id"):
            document_type_id = document_type_id.id
        incoming.pop("l10n_do_pos_document_type_id", None)
        refund = bool(incoming.get("is_refund")) or any(
            len(line) > 2 and line[0] in (0, 1) and line[2].get("refunded_orderline_id")
            for line in incoming.get("lines", [])
        )
        if session.l10n_do_pos_fiscal_family == "b" and not refund:
            b_document_types = self.env["l10n_latam.document.type"]._l10n_do_fiscal_b_document_types()
            document_type = self.env["l10n_latam.document.type"].browse(document_type_id).exists()
            if not document_type:
                partner = self.env["res.partner"].browse(incoming.get("partner_id")).exists()
                prefix = partner._l10n_do_document_prefixes("b")[0] if partner else "B02"
                document_type = b_document_types.filtered(lambda record: record.doc_code_prefix == prefix)
            if document_type not in b_document_types:
                raise UserError(
                    self.env._(
                        "Choose either the Factura de Crédito Fiscal (B01) or the Factura de Consumo (B02) as the document type."
                    )
                )
            incoming["l10n_do_pos_document_type_id"] = document_type.id
        elif document_type_id and session.l10n_do_pos_fiscal_family != "b":
            raise UserError(self.env._("A B-series document type requires a B-series sale."))
        payment = session.l10n_do_pos_fiscal_family == "b" and self._l10n_do_pos_register_payment(incoming, session)
        context = {_REGISTER_PAYMENT_KEY: payment or None}
        # Odoo invoices an order that the register synced unpaid before as that existing record.
        return super(PosOrder, self.with_context(**context))._process_order(
            incoming, existing_order and existing_order.with_context(**context)
        )

    @api.model
    def _l10n_do_pos_register_payment(self, order, session):
        """The payment that the register sends with a sale it took, or None.

        The register's clock dates the payment. It counts only from the session's opening, up to now, and within the
        delay its request may take: Odoo itself dates the sale the register still shows with its own clock.
        """
        if order.get("state") != "paid" or (order.get("source") or "pos") != "pos" or not order.get("date_order"):
            return None
        paid_at = fields.Datetime.to_datetime(order["date_order"])
        now = fields.Datetime.now()
        live = self.env.context.get("current_order_uuid") == order.get("uuid")
        earliest = now - (LIVE_SYNC_DELAY if live else QUEUED_SYNC_DELAY)
        if not session.start_at or not max(session.start_at, earliest) <= paid_at <= now:
            return None
        day = fields.Date.context_today(self.with_context(tz="America/Santo_Domingo"), paid_at)
        return _RegisterPayment(order["uuid"], day)

    def _l10n_do_pos_sale_day(self):
        """The Dominican day on which the sale's B-series NCF counts as numbered.

        A sale the register took keeps the day of its payment, even when it reaches Odoo after midnight. A sale paid
        any other way counts today.
        """
        self.ensure_one()
        payment = self.env.context.get(_REGISTER_PAYMENT_KEY)
        if isinstance(payment, _RegisterPayment) and payment.uuid == self.uuid:
            return payment.day
        return self.company_id._l10n_do_fiscal_today()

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

    def _generate_pos_order_invoice(self):
        if not self.filtered(lambda order: order.l10n_do_pos_fiscal_family == "b"):
            return super()._generate_pos_order_invoice()
        # The company counts Dominican days. In Dominican time, a sale's invoice dated its Dominican day is not after
        # the user's today, so Odoo posts it instead of setting it aside.
        return super(PosOrder, self.with_context(tz="America/Santo_Domingo"))._generate_pos_order_invoice()

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        b_orders = self.filtered(lambda order: order.l10n_do_pos_fiscal_family == "b")
        if not b_orders:
            return vals
        if len(self) != 1:
            raise UserError(self.env._("Invoice B-series POS sales one at a time."))
        sale_day = self._l10n_do_pos_sale_day()
        refusal = self.company_id._l10n_do_pos_b_series_refusal(sale_day)
        if refusal and self._l10n_do_pos_is_return():
            raise UserError(
                self.env._(
                    "From %(date)s this company issues only electronic invoices, so this register cannot issue a credit "
                    "note for a B-series sale. Issue it from the sale's invoice in Invoicing.",
                    date=format_date(self.env, self.company_id._l10n_do_fiscal_ecf_only_date()),
                )
            )
        if refusal:
            raise UserError(refusal)
        # A sale synced after midnight keeps the day of its payment, which the refusal above allowed.
        vals["invoice_date"] = sale_day
        if self._l10n_do_pos_is_return():
            originals = self.lines.refunded_orderline_id.order_id
            # A cashier cannot read NCF assignments; the order's NCF field reads them as superuser.
            if len(originals) != 1 or not originals.l10n_do_pos_fiscal_number:
                raise UserError(self.env._("Return a B-series sale only after its invoice is posted with its NCF."))
            # The credit note reverses the sale's invoice; the allocator gives it its B04 when it posts.
            credit_note_type = self.env["l10n_latam.document.type"]._l10n_do_fiscal_b_credit_note_type()
            vals["l10n_latam_document_type_id"] = credit_note_type.id
            vals["reversed_entry_id"] = originals.account_move.id
            vals["l10n_do_fiscal_income_type"] = originals.account_move.l10n_do_fiscal_income_type
            return vals
        # The invoice allocator assigns the NCF when the invoice posts.
        vals["l10n_latam_document_type_id"] = self.l10n_do_pos_document_type_id.id
        return vals
