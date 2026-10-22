from . import models, wizards
from .tools.install import refuse_open_pos_sessions


def pre_init_hook(env):
    refuse_open_pos_sessions(env)


def post_init_hook(env):
    """Set up the companies whose chart was loaded before the install. A chart loaded later has all of it from the
    template.

    Odoo refuses fiscal documents in a journal with posted entries, so a company that already invoiced keeps its
    journals and gets a new fiscal sales journal, and a tax configured another way stays as it is.
    """
    companies = env["res.company"].search([("account_fiscal_country_id.code", "=", "DO")])
    companies._l10n_do_fiscal_enable_journal_documents()
    companies._l10n_do_fiscal_ensure_sales_journal()
    env["res.partner"]._l10n_do_fiscal_recompute_company_flag()
    for company in companies.filtered(lambda record: record.chart_template == "do"):
        env["account.chart.template"]._l10n_do_fiscal_adopt_professional_services(company)
    env["account.chart.template"]._l10n_do_fiscal_update_existing_companies()
    companies._l10n_do_fiscal_setup_payment_journals()


def uninstall_hook(env):
    module = env["ir.module.module"]
    module._l10n_do_fiscal_assert_no_retained_history()
    module._l10n_do_fiscal_remove_evidence_free_drafts()
