from odoo import fields, models

from .account_tax import DO_TAX_METADATA_PRESETS

INCOME_TYPES = [
    ("01", "Operating income (non-financial)"),
    ("02", "Financial income"),
    ("03", "Extraordinary income"),
    ("04", "Rental income"),
    ("05", "Income from sale of depreciable assets"),
    ("06", "Other income"),
]


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_do_fiscal_default_income_type = fields.Selection(
        INCOME_TYPES,
        string="Default Income Type",
        default="01",
        required=True,
        copy=False,
    )

    def _localization_use_documents(self):
        self.ensure_one()
        return (
            self.chart_template == "do"
            or self.account_fiscal_country_id.code == "DO"
            or super()._localization_use_documents()
        )

    def _l10n_do_fiscal_enable_journal_documents(self):
        companies = self.filtered(lambda company: company.account_fiscal_country_id.code == "DO")
        journals = self.env["account.journal"].search(
            [
                ("company_id", "in", companies.ids),
                ("type", "in", ("sale", "purchase")),
                ("l10n_latam_use_documents", "=", False),
            ]
        )
        used_journal_ids = {
            journal.id
            for journal, _count in self.env["account.move"]._read_group(
                [
                    ("journal_id", "in", journals.ids),
                    ("posted_before", "=", True),
                ],
                ["journal_id"],
                ["__count"],
            )
        }
        journals.filtered(lambda journal: journal.id not in used_journal_ids).write({"l10n_latam_use_documents": True})

    def _l10n_do_fiscal_preset_tax_metadata(self):
        ChartTemplate = self.env["account.chart.template"]
        for company in self.filtered(lambda record: record.account_fiscal_country_id.code == "DO"):
            company_chart = ChartTemplate.with_company(company)
            for xmlid, classification in DO_TAX_METADATA_PRESETS.items():
                tax = company_chart.ref(xmlid, raise_if_not_found=False)
                if tax and not tax.l10n_do_tax_classification:
                    tax._l10n_do_fiscal_preset_classification({"l10n_do_tax_classification": classification})
