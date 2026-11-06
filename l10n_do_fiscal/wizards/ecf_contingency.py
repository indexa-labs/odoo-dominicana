from odoo import api, fields, models

from ..models.res_company import DGII_ECF_ONLY_FROM


class EcfContingency(models.TransientModel):
    """Record a company's e-CF only date and its DGII contingency."""

    _name = "l10n_do_fiscal.ecf.contingency"
    _description = "e-CF only date and DGII contingency"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        domain="[('account_fiscal_country_id.code', '=', 'DO')]",
    )
    ecf_only_from = fields.Date(
        string="e-CF only from",
        compute="_compute_recorded_values",
        store=True,
        readonly=False,
        help="From this date, you can number B-series invoices, in Invoicing and at registers, only during a DGII "
        "contingency recorded here. Leave it empty to use the DGII's general date.",
    )
    general_ecf_only_from = fields.Date(
        string="DGII general date",
        compute="_compute_general_ecf_only_from",
        help="The date the DGII set for small, micro, and unclassified taxpayers. A company without a date of its "
        "own issues only e-CF from it.",
    )
    contingency_start = fields.Date(
        string="Contingency start",
        compute="_compute_recorded_values",
        store=True,
        readonly=False,
        help="The day the company declared, in the Oficina Virtual, that it cannot issue e-CF.",
    )
    contingency_reference = fields.Char(
        string="Oficina Virtual reference",
        compute="_compute_recorded_values",
        store=True,
        readonly=False,
        help="Identifies the declaration in the Oficina Virtual's contingency history.",
    )

    def _compute_general_ecf_only_from(self):
        self.general_ecf_only_from = DGII_ECF_ONLY_FROM

    @api.depends("company_id")
    def _compute_recorded_values(self):
        for wizard in self:
            company = wizard.company_id
            wizard.ecf_only_from = company.l10n_do_fiscal_ecf_only_from
            wizard.contingency_start = company.l10n_do_fiscal_contingency_start
            wizard.contingency_reference = company.l10n_do_fiscal_contingency_reference

    def action_save(self):
        self.ensure_one()
        # The accountant who records these may lack the right to write the company.
        self.company_id.sudo().write(
            {
                "l10n_do_fiscal_ecf_only_from": self.ecf_only_from,
                "l10n_do_fiscal_contingency_start": self.contingency_start,
                "l10n_do_fiscal_contingency_reference": self.contingency_reference,
            }
        )
        # A form button reloads its form when this window closes; an invoice's alert or refusal does not.
        if self.env.context.get("l10n_do_fiscal_reload_on_save"):
            return {"type": "ir.actions.client", "tag": "soft_reload"}
        return {"type": "ir.actions.act_window_close"}
