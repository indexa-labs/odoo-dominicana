# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import UserError


class PosSession(models.Model):
    _inherit = "pos.session"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal series",
        readonly=True,
        copy=False,
        index=True,
    )

    @api.model
    def _get_default_session_vals(self, config_id):
        values = super()._get_default_session_vals(config_id)
        config = self.env["pos.config"].browse(config_id)
        # Pairs with the lock in pos.config.write so a session never opens with a family that is being changed.
        if not config.try_lock_for_update():
            raise UserError(self.env._("Another POS configuration update is in progress. Open the session again."))
        config.invalidate_recordset()
        values["l10n_do_pos_fiscal_family"] = config.l10n_do_pos_fiscal_family or False
        return values

    def write(self, vals):
        if "l10n_do_pos_fiscal_family" in vals:
            raise UserError(self.env._("A POS session keeps the fiscal series selected when it was opened."))
        return super().write(vals)

    @api.model
    def _load_pos_data_fields(self, config):
        fields_to_load = super()._load_pos_data_fields(config)
        return [*fields_to_load, "l10n_do_pos_fiscal_family"]

    @api.model
    def _load_pos_data_models(self, config):
        models_to_load = super()._load_pos_data_models(config)
        return [*models_to_load, "l10n_latam.document.type"]

    def _prepare_session_move_vals(self, orders):
        values = super()._prepare_session_move_vals(orders)
        # The session's aggregate move only accounts for sales whose invoices carry the fiscal numbers.
        if orders and self.l10n_do_pos_fiscal_family:
            if orders[0].is_refund_or_negative():
                values["pos_session_refunds_id"] = self.id
            else:
                values["pos_session_sales_id"] = self.id
            values["l10n_latam_document_type_id"] = False
        return values

    def _create_session_account_move(self, orders):
        if (
            orders
            and self.l10n_do_pos_fiscal_family == "b"
            and all(
                order.currency_id
                and order.currency_id.is_zero(order.amount_total)
                and all(order.currency_id.is_zero(line.price_subtotal_incl) for line in order.lines)
                and all(order.currency_id.is_zero(payment.amount) for payment in order.payment_ids)
                for order in orders
            )
            and not self._prepare_session_closing_extra_line_commands(
                orders, orders[0].is_refund_or_negative(), []
            )
        ):
            return self.env["account.move"]
        return super()._create_session_account_move(orders)
