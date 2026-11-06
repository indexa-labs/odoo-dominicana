from dateutil.relativedelta import relativedelta
from odoo import SUPERUSER_ID, api, fields


def migrate(cr, version):
    # On update, Odoo skips demo records that already exist, such as this company, and the hosted demo restores a saved
    # baseline and upgrades on each deploy. Any other company's date is the merchant's legal position, so it stays empty.
    env = api.Environment(cr, SUPERUSER_ID, {})
    company = env.ref("base.demo_company_do", raise_if_not_found=False)
    if company and not company.l10n_do_fiscal_ecf_only_from:
        company.l10n_do_fiscal_ecf_only_from = fields.Date.today() + relativedelta(years=10)
