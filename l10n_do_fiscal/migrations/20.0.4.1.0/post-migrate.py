from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Sync Phase 2 concept tags and inactive statutory taxes onto existing DO companies."""
    env = api.Environment(cr, SUPERUSER_ID, {"tracking_disable": True})
    env["account.chart.template"]._l10n_do_fiscal_update_existing_companies()
