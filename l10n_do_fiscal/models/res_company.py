from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .account_tax import DO_TAX_METADATA_PRESETS
from .res_partner import LOOKUP_FIELDS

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
    l10n_do_final_consumer_partner_id = fields.Many2one(
        "res.partner",
        string="Final Consumer",
        readonly=True,
        copy=False,
        help="Contact without an RNC for consumer invoices and point-of-sale sales.",
    )

    # What a taxpayer lookup on the company form records on the company's contact.
    l10n_do_dgii_status = fields.Char(related="partner_id.l10n_do_dgii_status")
    l10n_do_dgii_checked_on = fields.Date(related="partner_id.l10n_do_dgii_checked_on")
    l10n_do_dgii_payment_regime = fields.Char(related="partner_id.l10n_do_dgii_payment_regime")
    l10n_do_dgii_issued_exception = fields.Boolean(related="partner_id.l10n_do_dgii_issued_exception")

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [dict(vals) for vals in vals_list]
        lookups = [self._l10n_do_pop_lookup(vals) for vals in vals_list]
        companies = super().create(vals_list)
        for company, lookup in zip(companies, lookups, strict=True):
            if lookup:
                company.partner_id.write(lookup)
        return companies

    def write(self, vals):
        vals = dict(vals)
        if lookup := self._l10n_do_pop_lookup(vals):
            self.partner_id.write(lookup)
        return super().write(vals)

    @api.model
    def _l10n_do_pop_lookup(self, vals):
        """Take a taxpayer lookup and its tax ID out of company values, to write them on the contact together.

        Odoo's tax ID check must see an issued exception along with the tax ID it applies to, which one write of
        each related field would not do.
        """
        if not set(LOOKUP_FIELDS).intersection(vals):
            return {}
        return {name: vals.pop(name) for name in ("vat", *LOOKUP_FIELDS) if name in vals}

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type="form", **options):
        # The company form's lookup widget depends on the current company's fiscal country.
        key = super()._get_view_cache_key(view_id, view_type, **options)
        return (*key, self.env.company.account_fiscal_country_id.code)

    def _get_view_postprocessed(self, view, arch, **options):
        # As on the contact form, replace Partner Autocomplete's widget after every _get_view override.
        if arch.tag == "form" and self.env.company.account_fiscal_country_id.code == "DO":
            for node in arch.xpath("//field[@name='name' or @name='vat'][not(ancestor::field)]"):
                node.set("widget", "l10n_do_taxpayer_lookup")
        return super()._get_view_postprocessed(view, arch, **options)

    @api.constrains("l10n_do_final_consumer_partner_id")
    def _check_l10n_do_final_consumer(self):
        for company in self:
            partner = company.l10n_do_final_consumer_partner_id
            if partner and (partner.vat or (partner.company_id and partner.company_id != company)):
                raise ValidationError(self.env._("The final consumer must belong to the company and have no tax ID."))

    def _l10n_do_fiscal_ensure_final_consumer(self):
        for company in self.filtered(
            lambda record: (
                record.account_fiscal_country_id.code == "DO" and not record.l10n_do_final_consumer_partner_id
            )
        ):
            company.l10n_do_final_consumer_partner_id = self.env["res.partner"].create(
                {"name": "Consumidor final", "company_id": company.id}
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
