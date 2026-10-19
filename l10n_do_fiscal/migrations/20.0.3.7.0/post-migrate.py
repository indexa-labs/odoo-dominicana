from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["account.chart.template"]._l10n_do_fiscal_use_core_professional_services()
