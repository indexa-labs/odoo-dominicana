# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import UserError

_PROTECTED_POS_INVOICE_FIELDS = {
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


class AccountMove(models.Model):
    _inherit = "account.move"

    @api.depends(
        "l10n_do_fiscal_ncf_number_ids",
        "pos_order_ids.is_singly_invoiced",
        "pos_order_ids.l10n_do_pos_ncf_number_ids",
    )
    def _compute_l10n_do_fiscal_ncf_number_id(self):
        result = super()._compute_l10n_do_fiscal_ncf_number_id()
        for move in self:
            if move.l10n_do_fiscal_ncf_number_id:
                continue
            orders = move.sudo().pos_order_ids
            if len(orders) != 1 or not orders.is_singly_invoiced or orders.l10n_do_pos_fiscal_family != "b":
                continue
            numbers = self.env["l10n_do_fiscal.ncf.number"].sudo().search([("pos_order_id", "=", orders.id)], limit=2)
            if len(numbers) == 1:
                move.l10n_do_fiscal_ncf_number_id = numbers
        return result

    def _l10n_do_fiscal_is_b_invoice(self):
        self.ensure_one()
        if self.sudo().pos_order_ids.filtered(lambda order: order.l10n_do_pos_fiscal_family == "b"):
            return False
        return super()._l10n_do_fiscal_is_b_invoice()

    def _l10n_do_pos_b_number(self):
        self.ensure_one()
        orders = self.sudo().pos_order_ids
        if len(orders) != 1 or not orders.is_singly_invoiced or orders.l10n_do_pos_fiscal_family != "b":
            return self.env["l10n_do_fiscal.ncf.number"]
        return self.env["l10n_do_fiscal.ncf.number"].sudo().search([("pos_order_id", "=", orders.id)], limit=1)

    def write(self, vals):
        if vals:
            self.check_access("write")
            for move in self:
                if move._l10n_do_pos_b_number() and (
                    _PROTECTED_POS_INVOICE_FIELDS.intersection(vals) or vals.get("state") == "draft"
                ):
                    raise UserError(
                        self.env._(
                            "An invoice representing a POS-origin B-series NCF cannot change fiscal identity or content."
                        )
                    )
        return super().write(vals)

    def button_draft(self):
        self.check_access("write")
        if any(move._l10n_do_pos_b_number() for move in self):
            raise UserError(self.env._("An invoice representing a POS-origin B-series NCF cannot be reset to draft."))
        return super().button_draft()

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_pos_b_ncf_invoice(self):
        if any(move._l10n_do_pos_b_number() for move in self):
            raise UserError(self.env._("An invoice representing a POS-origin B-series NCF cannot be deleted."))
