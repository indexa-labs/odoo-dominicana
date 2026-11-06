from datetime import date, timedelta

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import format_date

from .res_partner import LOOKUP_FIELDS

# A contingency without e-CF lasts at most 15 calendar days (Decreto 587-24, art. 40); its start day is the first.
CONTINGENCY_CALENDAR_DAYS = 15
# The DGII's extension for small, micro, and unclassified taxpayers ends on 15 November 2026 (DGII notice of
# 26 August 2026), the latest date it has published. A company without a date of its own uses it.
DGII_ECF_ONLY_FROM = date(2026, 11, 15)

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

    def _l10n_do_fiscal_setup_payment_journals(self):
        """Complete unused Dominican payment journals with Odoo's accounts and manual methods."""
        for company in self.filtered(lambda company: company.chart_template == "do" and not company.parent_id):
            Journal = self.env["account.journal"].with_company(company).with_context(active_test=False)
            chart = self.env["account.chart.template"].with_company(company)
            journals = Journal.search(
                [
                    ("company_id", "=", company.id),
                    ("type", "in", ("cash", "bank")),
                    ("l10n_do_payment_form", "in", ("cash", "bank", "card")),
                    ("currency_id", "in", (False, company.currency_id.id)),
                ]
            )
            for journal in journals:
                # Mapping an old payment's method changes its reporting and reconciliation semantics.
                if (
                    not journal.active
                    or self.env["account.move"].search_count([("journal_id", "=", journal.id)], limit=1)
                    or self.env["account.payment"].search_count([("journal_id", "=", journal.id)], limit=1)
                ):
                    continue
                for direction, account_ref in (("inbound", "debit"), ("outbound", "credit")):
                    lines = journal[f"{direction}_payment_method_line_ids"].filtered(
                        lambda line: line.code == "manual" and not line.payment_account_id
                    )
                    account = (
                        journal.default_account_id
                        if journal.type == "cash"
                        else chart.ref(f"account_journal_payment_{account_ref}_account_id", raise_if_not_found=False)
                    )
                    if lines and account:
                        lines.payment_account_id = account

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

    l10n_do_fiscal_ecf_only_from = fields.Date(string="e-CF only from")
    l10n_do_fiscal_contingency_start = fields.Date(
        string="Contingency start",
        help="The day the company declared, in the Oficina Virtual, that it cannot issue e-CF.",
    )
    l10n_do_fiscal_contingency_reference = fields.Char(
        string="Oficina Virtual reference",
        help="Identifies the declaration in the Oficina Virtual's contingency history.",
    )

    l10n_do_fiscal_unclassified_tax_count = fields.Integer(
        string="Sales Taxes to Classify",
        compute="_compute_l10n_do_fiscal_unclassified_tax_count",
    )

    # What a taxpayer lookup on the company form records on the company's contact.
    l10n_do_dgii_status = fields.Char(related="partner_id.l10n_do_dgii_status")
    l10n_do_dgii_checked_on = fields.Date(related="partner_id.l10n_do_dgii_checked_on")
    l10n_do_dgii_payment_regime = fields.Char(related="partner_id.l10n_do_dgii_payment_regime")
    l10n_do_fiscal_tax_regime = fields.Selection(related="partner_id.l10n_do_fiscal_tax_regime", readonly=False)
    l10n_do_dgii_payment_regime_differs = fields.Boolean(related="partner_id.l10n_do_dgii_payment_regime_differs")
    l10n_do_dgii_issued_exception = fields.Boolean(related="partner_id.l10n_do_dgii_issued_exception")
    l10n_do_dgii_electronic_issuer = fields.Boolean(related="partner_id.l10n_do_dgii_electronic_issuer")

    def _l10n_do_fiscal_unclassified_taxes(self):
        """Return the company's sales taxes that have no DGII classification, leaving out the chart's own taxes."""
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
            if partner and (partner.vat or (partner.company_id and partner.company_id not in company.parent_ids)):
                raise ValidationError(self.env._("The final consumer must belong to the company and have no tax ID."))

    def _l10n_do_fiscal_today(self):
        """Today in Dominican time: for a cron or a public user with no time zone, a date would start the evening before."""
        return fields.Date.context_today(self.with_context(tz="America/Santo_Domingo"))

    def _l10n_do_fiscal_b_series_default_date(self, soft=True):
        """The date of a B-series document that has none, which is today in Dominican time.

        In a soft post, a user behind Dominican time keeps their own today: Odoo would set a later date aside as a
        future move.
        """
        today = self._l10n_do_fiscal_today()
        return today if not soft else min(today, fields.Date.context_today(self))

    def _l10n_do_fiscal_ecf_only_date(self):
        """The date from which the company issues only e-CF: its own, or the DGII's general date."""
        self.ensure_one()
        return self.l10n_do_fiscal_ecf_only_from or DGII_ECF_ONLY_FROM

    def _l10n_do_fiscal_contingency_days(self):
        """The first and last day of the company's recorded contingency, or (False, False) without one.

        A contingency counts only with the reference that identifies its declaration.
        """
        self.ensure_one()
        start = (self.l10n_do_fiscal_contingency_reference or "").strip() and self.l10n_do_fiscal_contingency_start
        if not start:
            return False, False
        return start, start + timedelta(days=CONTINGENCY_CALENDAR_DAYS - 1)

    def _l10n_do_fiscal_b_series_refusal(self, document_date=None):
        """Return why this company cannot number a B-series document today, or False when it can.

        Every day the document touches counts: today and, when given, its date.
        """
        self.ensure_one()
        ecf_only_from = self._l10n_do_fiscal_ecf_only_date()
        today = self._l10n_do_fiscal_today()
        days = {today, document_date or today}
        if max(days) < ecf_only_from:
            return False
        start, end = self._l10n_do_fiscal_contingency_days()
        if start and all(start <= day <= end for day in days):
            return False
        if start and start <= today <= end:
            return self.env._(
                "This invoice is dated %(date)s, outside the DGII contingency recorded for %(start)s through %(end)s. "
                "Change the invoice date to one of those days.",
                date=format_date(self.env, document_date),
                start=format_date(self.env, start),
                end=format_date(self.env, end),
            )
        if today < ecf_only_from:
            return self.env._(
                "This invoice is dated %(date)s, and from %(ecf_only_from)s this company issues only electronic "
                "invoices. Change the invoice date to a day before %(ecf_only_from)s.",
                date=format_date(self.env, document_date),
                ecf_only_from=format_date(self.env, ecf_only_from),
            )
        if start and today > end:
            return self.env._(
                "The DGII contingency declared on %(start)s covered documents through %(end)s, the 15 calendar days "
                "the DGII allows, so this company issues only electronic invoices again. It numbers B-series documents "
                "only during a new contingency that it declares in the DGII's Oficina Virtual because it technically "
                "cannot issue e-CF, and that an accounting manager then records in Invoicing.",
                start=format_date(self.env, start),
                end=format_date(self.env, end),
            )
        return self.env._(
            "From %(date)s this company issues only electronic invoices. It numbers B-series documents only during a "
            "contingency that it declares in the DGII's Oficina Virtual because it technically cannot issue e-CF, "
            "and that an accounting manager then records in Invoicing.",
            date=format_date(self.env, ecf_only_from),
        )

    def _l10n_do_fiscal_b_series_allowed_through(self):
        """The last Dominican day, from today on, on which the company numbers B-series documents dated that day.

        Return False when it cannot today.
        """
        self.ensure_one()
        if self._l10n_do_fiscal_b_series_refusal():
            return False
        ecf_only_from = self._l10n_do_fiscal_ecf_only_date()
        start, end = self._l10n_do_fiscal_contingency_days()
        if self._l10n_do_fiscal_today() >= ecf_only_from:
            return end
        # Days before the date are allowed, and a contingency that starts by then carries on past it.
        if start and start <= ecf_only_from <= end:
            return end
        return ecf_only_from - timedelta(days=1)

    def _l10n_do_fiscal_issues_ecf(self):
        """Whether the company issues e-CF, so its invoices propose an electronic type before a B series."""
        self.ensure_one()
        return False

    def _localization_use_documents(self):
        self.ensure_one()
        return (
            self.chart_template == "do"
            or self.account_fiscal_country_id.code == "DO"
            or super()._localization_use_documents()
        )

    def _l10n_do_fiscal_enable_journal_documents(self):
        journals = self.env["account.journal"].search(
            [
                ("company_id", "in", self.ids),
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
        for company in self:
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
