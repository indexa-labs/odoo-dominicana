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
        help="Contact without an RNC for Facturas de Consumo and point-of-sale sales.",
    )

    l10n_do_fiscal_unclassified_tax_count = fields.Integer(
        string="Sales Taxes to Classify",
        compute="_compute_l10n_do_fiscal_unclassified_tax_count",
    )

    # What a taxpayer lookup on the company form records on the company's contact.
    l10n_do_dgii_status = fields.Char(related="partner_id.l10n_do_dgii_status")
    l10n_do_dgii_checked_on = fields.Date(related="partner_id.l10n_do_dgii_checked_on")
    l10n_do_dgii_payment_regime = fields.Char(related="partner_id.l10n_do_dgii_payment_regime")
    l10n_do_dgii_issued_exception = fields.Boolean(related="partner_id.l10n_do_dgii_issued_exception")
    l10n_do_dgii_electronic_issuer = fields.Boolean(related="partner_id.l10n_do_dgii_electronic_issuer")

    def _l10n_do_fiscal_unclassified_taxes(self):
        """Return the company's sales taxes that have no DGII classification, so an invoice using one is refused.

        A withholding on a sale cannot be classified, and the Dominican chart leaves some of its own taxes
        unclassified for that reason, so neither is listed.
        """
        self.ensure_one()
        domain = [
            ("company_id", "=", self.id),
            ("type_tax_use", "=", "sale"),
            ("amount_type", "!=", "group"),
            ("amount", ">=", 0),
            ("l10n_do_tax_classification", "=", False),
        ]
        if self.chart_template == "do":
            chart_taxes = (
                self.env["ir.model.data"]
                .sudo()
                .search_fetch(
                    [("model", "=", "account.tax"), ("module", "=", "account"), ("name", "=like", f"{self.id}\\_%")],
                    ["res_id"],
                )
            )
            domain.append(("id", "not in", chart_taxes.mapped("res_id")))
        return self.env["account.tax"].search(domain)

    def _compute_l10n_do_fiscal_unclassified_tax_count(self):
        for company in self:
            company.l10n_do_fiscal_unclassified_tax_count = (
                len(company._l10n_do_fiscal_unclassified_taxes())
                if company.account_fiscal_country_id.code == "DO"
                else 0
            )

    def action_l10n_do_fiscal_classify_taxes(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Sales Taxes to Classify"),
            "res_model": "account.tax",
            "views": [(self.env.ref("l10n_do_fiscal.account_tax_view_list_classify").id, "list")],
            "domain": [("id", "in", self._l10n_do_fiscal_unclassified_taxes().ids)],
            "target": "current",
        }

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

    @api.model
    def _l10n_do_fiscal_activate_timbro(self):
        """Install Timbro's electronic invoicing, then land on its settings, where the administrator connects."""
        module = self.env["ir.module.module"]._get("l10n_do_timbro")
        if module.state != "installed":
            module.button_immediate_install()
        # The install adds settings and views, so the client reloads to pick them up.
        return {
            "type": "ir.actions.client",
            "tag": "reload",
            "params": {"action_id": self.env.ref("account.action_account_config").id},
        }

    def _l10n_do_fiscal_issues_ecf(self):
        """Whether the company issues e-CF, so its invoices propose an electronic type before a B series."""
        self.ensure_one()
        return False

    def _l10n_do_fiscal_fill_missing_details(
        self,
        *,
        legal_name=None,
        address=None,
        city=None,
        municipality_code=None,
        phone=None,
        email=None,
        income_type=None,
    ):
        """Fill the company from what its owner already declared elsewhere, keeping the details entered here.

        A DGII municipality code starts with its province's code, which Odoo's Dominican provinces share. The
        declared income type replaces the generic default, as the owner chose it for this business.
        """
        self.ensure_one()
        values = {}
        if legal_name and self.name in (False, "", "My Company"):
            values["name"] = legal_name
        province = municipality_code and self.env.ref(f"base.state_DO_{municipality_code[:2]}", False)
        state_id = province and province.id
        details = {"street": address, "city": city, "state_id": state_id, "phone": phone, "email": email}
        for field, value in details.items():
            if value and not self[field]:
                values[field] = value
        if income_type in dict(INCOME_TYPES):
            values["l10n_do_fiscal_default_income_type"] = income_type
        if values:
            self.write(values)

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

    def _l10n_do_fiscal_default_sales_journal(self):
        """Return the sales journal that Odoo opens a new invoice in."""
        self.ensure_one()
        journals = self.env["account.journal"]
        return journals.search([*journals._check_company_domain(self), ("type", "=", "sale")], limit=1)

    def _l10n_do_fiscal_ensure_sales_journal(self):
        """Make the sales journal that new invoices open in a fiscal one.

        Odoo refuses to turn on documents in a journal with posted entries, so a company whose sales journal
        already has them gets a new fiscal sales journal, ahead of the others, as other localizations do.
        """
        Journal = self.env["account.journal"]
        for company in self.filtered(lambda record: record.account_fiscal_country_id.code == "DO"):
            default = company._l10n_do_fiscal_default_sales_journal()
            if not default or default.l10n_latam_use_documents:
                continue
            taken_codes = set(
                Journal.with_context(active_test=False).search(Journal._check_company_domain(company)).mapped("code")
            )
            Journal.create(
                {
                    "name": "Facturas fiscales",
                    "code": next(c for c in ("FISC", *(f"FISC{n}" for n in range(2, 100))) if c not in taken_codes),
                    "type": "sale",
                    "company_id": company.id,
                    "sequence": default.sequence - 1,
                    "default_account_id": default.default_account_id.id,
                    "l10n_latam_use_documents": True,
                }
            )

    def _l10n_do_fiscal_preset_tax_metadata(self):
        ChartTemplate = self.env["account.chart.template"]
        for company in self.filtered(lambda record: record.account_fiscal_country_id.code == "DO"):
            company_chart = ChartTemplate.with_company(company)
            for xmlid, classification in DO_TAX_METADATA_PRESETS.items():
                tax = company_chart.ref(xmlid, raise_if_not_found=False)
                if tax and not tax.l10n_do_tax_classification:
                    tax._l10n_do_fiscal_preset_classification({"l10n_do_tax_classification": classification})
