from odoo import api, fields, models
from odoo.exceptions import UserError

from .product_template import ITEM_KINDS

_FISCAL_SOURCE_FIELDS = {
    "account_id",
    "display_type",
    "l10n_do_item_kind",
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

    l10n_do_item_kind = fields.Selection(
        ITEM_KINDS,
        string="Fiscal Item Kind",
        compute="_compute_l10n_do_item_kind",
        store=True,
        readonly=False,
        precompute=True,
        help="Classifies this line as a service or goods for Dominican fiscal reporting and electronic invoicing.",
    )

    @api.depends("product_id")
    def _compute_l10n_do_item_kind(self):
        for line in self:
            if line.move_id.state != "draft" or line.move_id.posted_before:
                if not line.l10n_do_item_kind:
                    line.l10n_do_item_kind = line.product_id.product_tmpl_id.l10n_do_item_kind or "service"
                continue
            if line.product_id:
                line.l10n_do_item_kind = line.product_id.product_tmpl_id.l10n_do_item_kind or "service"
            elif not line.l10n_do_item_kind:
                line.l10n_do_item_kind = "service"

    @api.model_create_multi
    def create(self, vals_list):
        move_ids = {vals.get("move_id") for vals in vals_list if vals.get("move_id")}
        if self.env["account.move"].browse(move_ids)._l10n_do_fiscal_with_ncf():
            raise UserError(self.env._("Lines cannot be added to an invoice with an assigned NCF."))
        return super().create(vals_list)

    def write(self, vals):
        if _FISCAL_SOURCE_FIELDS.intersection(vals) and self.move_id._l10n_do_fiscal_with_ncf():
            raise UserError(self.env._("Fiscal invoice lines cannot be changed after an NCF has been assigned."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_assigned_ncf_invoice_line(self):
        if self.move_id._l10n_do_fiscal_with_ncf():
            raise UserError(self.env._("Lines cannot be deleted from an invoice with an assigned NCF."))

    def _reconcile_plan_with_sync(self, plan_list, all_amls):
        all_amls.move_id._l10n_do_fiscal_lock_withholding()
        return super()._reconcile_plan_with_sync(plan_list, all_amls)
