from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_do_fiscal_default_income_type = fields.Selection(
        related="company_id.l10n_do_fiscal_default_income_type",
        readonly=False,
    )
