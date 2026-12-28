from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Apply NG 02-2026 exemption flags and clear domestic 606 ISR types on foreign taxes."""
    env = api.Environment(cr, SUPERUSER_ID, {"tracking_disable": True})
    chart = env["account.chart.template"]
    for company in env["res.company"].search([("chart_template", "=", "do")]):
        chart._l10n_do_fiscal_sync_tax_policy_flags(company)
