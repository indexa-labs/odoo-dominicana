from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_do_fiscal_default_income_type = fields.Selection(
        related="company_id.l10n_do_fiscal_default_income_type",
        readonly=False,
    )
    l10n_do_fiscal_unclassified_tax_count = fields.Integer(related="company_id.l10n_do_fiscal_unclassified_tax_count")

    def action_l10n_do_fiscal_classify_taxes(self):
        return self.company_id.action_l10n_do_fiscal_classify_taxes()
