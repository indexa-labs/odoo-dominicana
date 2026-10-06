from . import models, wizards


def post_init_hook(env):
    companies = env["res.company"].search([])
    companies._l10n_do_fiscal_enable_journal_documents()
    companies._l10n_do_fiscal_preset_tax_metadata()
    companies._l10n_do_fiscal_ensure_final_consumer()
    for company in companies.filtered(lambda record: record.chart_template == "do"):
        env["account.chart.template"]._l10n_do_fiscal_load_missing_withholding_data(company)


def uninstall_hook(env):
    module = env["ir.module.module"]
    module._l10n_do_fiscal_assert_no_retained_history()
    module._l10n_do_fiscal_remove_evidence_free_drafts()
