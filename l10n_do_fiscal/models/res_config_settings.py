from odoo import fields, models

from .ncf_authorization import (
    DAYS_LEFT_ALERT_PARAMETER,
    DEFAULT_DAYS_LEFT_ALERT,
    DEFAULT_NUMBERS_LEFT_ALERT,
    NUMBERS_LEFT_ALERT_PARAMETER,
)


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_do_fiscal_default_income_type = fields.Selection(
        related="company_id.l10n_do_fiscal_default_income_type",
        readonly=False,
    )
    l10n_do_fiscal_unclassified_tax_count = fields.Integer(related="company_id.l10n_do_fiscal_unclassified_tax_count")
    l10n_do_fiscal_ncf_alert_numbers_left = fields.Integer(
        string="NCF Numbers Left Alert",
        default=DEFAULT_NUMBERS_LEFT_ALERT,
        config_parameter=NUMBERS_LEFT_ALERT_PARAMETER,
    )
    l10n_do_fiscal_ncf_alert_days_left = fields.Integer(
        string="B01 Expiry Alert Days",
        default=DEFAULT_DAYS_LEFT_ALERT,
        config_parameter=DAYS_LEFT_ALERT_PARAMETER,
    )

    def action_l10n_do_fiscal_classify_taxes(self):
        return self.company_id.action_l10n_do_fiscal_classify_taxes()
