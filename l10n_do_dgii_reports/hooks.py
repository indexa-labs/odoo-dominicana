def post_init_hook(env):
    """Ensure existing Dominican companies have Phase 2 concept tax tags and policy flags synced."""
    chart = env["account.chart.template"]
    for company in env["res.company"].sudo().search([("chart_template", "=", "do")]):
        if not company.parent_id or env["account.tax"].sudo().search_count([("company_id", "=", company.id)], limit=1):
            chart._l10n_do_fiscal_sync_tax_policy_flags(company)
