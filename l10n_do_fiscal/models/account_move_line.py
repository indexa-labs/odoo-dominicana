from odoo import api, models
from odoo.exceptions import UserError

_FISCAL_SOURCE_FIELDS = {
    "account_id",
    "display_type",
    "name",
    "product_id",
    "product_uom_id",
    "quantity",
    "price_unit",
    "discount",
    "sequence",
    "tax_ids",
    "tax_line_id",
}


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        move_ids = {vals.get("move_id") for vals in vals_list if vals.get("move_id")}
        moves = self.env["account.move"].browse(move_ids)
        if moves:
            moves.check_access("write")
            if self.env["l10n_do_fiscal.ncf.number"].sudo().search_count([("move_id", "in", moves.ids)]):
                raise UserError(self.env._("Lines cannot be added to an invoice with an assigned NCF."))
        return super().create(vals_list)

    def write(self, vals):
        if _FISCAL_SOURCE_FIELDS.intersection(vals):
            moves = self.mapped("move_id")
            if moves:
                moves.check_access("write")
                if self.env["l10n_do_fiscal.ncf.number"].sudo().search_count([("move_id", "in", moves.ids)]):
                    raise UserError(
                        self.env._("Fiscal invoice lines cannot be changed after an NCF has been assigned.")
                    )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_assigned_ncf_invoice_line(self):
        moves = self.mapped("move_id")
        if moves and self.env["l10n_do_fiscal.ncf.number"].sudo().search_count([("move_id", "in", moves.ids)]):
            raise UserError(self.env._("Lines cannot be deleted from an invoice with an assigned NCF."))

    def _reconcile_plan_with_sync(self, plan_list, all_amls):
        all_amls.move_id.filtered(
            lambda move: move._l10n_do_fiscal_has_professional_withholding()
        )._l10n_do_fiscal_lock_withholding()
        return super()._reconcile_plan_with_sync(plan_list, all_amls)
