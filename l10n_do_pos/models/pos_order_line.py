# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import Command, api, models
from odoo.exceptions import UserError

_FISCAL_SOURCE_LINE_FIELDS = {
    "discount",
    "full_product_name",
    "order_id",
    "price_subtotal",
    "price_subtotal_incl",
    "price_unit",
    "product_id",
    "product_uom_id",
    "qty",
    "tax_ids",
    "uuid",
}


class PosOrderLine(models.Model):
    _inherit = "pos.order.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search_count([("pos_order_id", "in", lines.order_id.ids)], limit=1)
        ):
            raise UserError(self.env._("A POS sale with an assigned B-series NCF cannot add or change fiscal lines."))
        return lines

    def write(self, vals):
        assigned_orders = (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search([("pos_order_id", "in", self.mapped("order_id").ids)])
            .mapped("pos_order_id")
        )
        assigned_lines = self.filtered(lambda line: line.order_id in assigned_orders)
        fiscal_fields = _FISCAL_SOURCE_LINE_FIELDS.intersection(vals)
        if assigned_lines and fiscal_fields:
            source_values = {name: vals[name] for name in fiscal_fields}
            if not all(self._l10n_do_pos_line_values_match(line, source_values) for line in assigned_lines):
                raise UserError(self.env._("A POS sale with an assigned B-series NCF cannot change fiscal lines."))
        return super().write(vals)

    @api.model
    def _l10n_do_pos_line_values_match(self, line, vals):
        for field_name, value in vals.items():
            field = line._fields.get(field_name)
            if not field:
                return False
            if field.type == "many2one":
                current_value = line[field_name].id or False
                if hasattr(value, "id"):
                    value = value.id
            elif field_name == "tax_ids":
                commands = value
                if commands and isinstance(commands[0], int):
                    commands = [commands]
                if len(commands) != 1 or commands[0][0] != Command.SET:
                    return False
                current_value = set(line[field_name].ids)
                value = set(commands[0][2])
            elif field.type in ("many2many", "one2many"):
                return False
            else:
                current_value = line[field_name]
            if current_value != value:
                return False
        return True

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_assigned_b_pos_lines(self):
        if (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search_count([("pos_order_id", "in", self.mapped("order_id").ids)], limit=1)
        ):
            raise UserError(self.env._("A POS sale with an assigned B-series NCF cannot delete its fiscal lines."))
