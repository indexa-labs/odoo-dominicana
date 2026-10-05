# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import UserError


class PosPayment(models.Model):
    _inherit = "pos.payment"

    @api.model_create_multi
    def create(self, vals_list):
        payments = super().create(vals_list)
        if (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search_count([("pos_order_id", "in", payments.mapped("pos_order_id").ids)], limit=1)
        ):
            raise UserError(self.env._("A POS sale with an assigned B-series NCF cannot add payment lines."))
        return payments

    def write(self, vals):
        assigned_orders = (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search([("pos_order_id", "in", self.mapped("pos_order_id").ids)])
            .mapped("pos_order_id")
        )
        if assigned_orders:
            if all(self._l10n_do_pos_payment_values_match(payment, vals) for payment in self):
                return True
            raise UserError(self.env._("A POS sale with an assigned B-series NCF cannot change payment lines."))
        return super().write(vals)

    @api.model
    def _l10n_do_pos_payment_values_match(self, payment, vals):
        for field_name, value in vals.items():
            field = payment._fields.get(field_name)
            if not field:
                return False
            if field.type == "many2one":
                current_value = payment[field_name].id or False
                if hasattr(value, "id"):
                    value = value.id
            elif field.type in ("many2many", "one2many"):
                return False
            else:
                current_value = payment[field_name]
            if current_value != value:
                return False
        return True

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_assigned_b_pos_payments(self):
        if (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search_count([("pos_order_id", "in", self.mapped("pos_order_id").ids)], limit=1)
        ):
            raise UserError(self.env._("A POS sale with an assigned B-series NCF cannot delete payment lines."))
