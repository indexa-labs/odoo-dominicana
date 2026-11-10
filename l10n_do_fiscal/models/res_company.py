from datetime import date, timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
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
SETUP_STATES = [("ready", "Ready"), ("missing", "Missing")]
SETUP_FIELDS = (
    "l10n_do_fiscal_setup_identity",
    "l10n_do_fiscal_setup_ecf_only",
    "l10n_do_fiscal_setup_company_state",
    "l10n_do_fiscal_setup_company_hint",
    "l10n_do_fiscal_setup_accounting_state",
    "l10n_do_fiscal_setup_accounting_hint",
    "l10n_do_fiscal_setup_accounting_fix",
    "l10n_do_fiscal_setup_numbering_state",
    "l10n_do_fiscal_setup_numbering_hint",
    "l10n_do_fiscal_setup_numbering_blocked",
    "l10n_do_fiscal_setup_b01_state",
    "l10n_do_fiscal_setup_b02_state",
    "l10n_do_fiscal_setup_b_series_refused",
    "l10n_do_fiscal_setup_has_authorizations",
    "l10n_do_fiscal_setup_next_step",
    "l10n_do_fiscal_setup_ready_message",
)
# The setup page's title replaces the company's name in its breadcrumb. A `show_` key does not reach the actions
# the page opens (CTX_KEY_REGEX in the web client's action service), so other screens keep the company's name.
SETUP_TITLE_CONTEXT_KEY = "show_l10n_do_fiscal_setup_title"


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

    l10n_do_fiscal_issues_ecf = fields.Boolean(string="Issues e-CF", compute="_compute_l10n_do_fiscal_issues_ecf")
    l10n_do_fiscal_setup_identity = fields.Char(string="Company and RNC", compute="_compute_l10n_do_fiscal_setup")
    l10n_do_fiscal_setup_ecf_only = fields.Char(
        string="Electronic invoices only", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_company_state = fields.Selection(
        SETUP_STATES, string="Company details status", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_company_hint = fields.Char(
        string="What the company details lack", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_accounting_state = fields.Selection(
        SETUP_STATES, string="Accounting status", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_accounting_hint = fields.Char(
        string="What the accounting lacks", compute="_compute_l10n_do_fiscal_setup"
    )
    # "tax", "settings", or "journals": the window that fixes the accounting's first problem.
    l10n_do_fiscal_setup_accounting_fix = fields.Char(string="Accounting fix", compute="_compute_l10n_do_fiscal_setup")
    l10n_do_fiscal_setup_numbering_state = fields.Selection(
        SETUP_STATES, string="B-series NCF status", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_numbering_hint = fields.Char(
        string="What the B-series NCFs lack", compute="_compute_l10n_do_fiscal_setup"
    )
    # The authorizations cannot number for a reason that adding NCFs does not fix, which the hint gives.
    l10n_do_fiscal_setup_numbering_blocked = fields.Boolean(
        string="B-series NCFs blocked", compute="_compute_l10n_do_fiscal_setup"
    )
    # A business that sells only to consumers needs no Factura de Crédito Fiscal NCFs.
    l10n_do_fiscal_setup_b01_state = fields.Selection(
        [*SETUP_STATES, ("optional", "Optional")],
        string="Factura de Crédito Fiscal NCF status",
        compute="_compute_l10n_do_fiscal_setup",
    )
    l10n_do_fiscal_setup_b02_state = fields.Selection(
        SETUP_STATES, string="Factura de Consumo NCF status", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_b_series_refused = fields.Boolean(
        string="B-series refused today", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_has_authorizations = fields.Boolean(
        string="Has B-series NCFs", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_next_step = fields.Selection(
        [
            ("company", "Company Details"),
            ("accounting", "Accounting"),
            ("numbering", "B-Series NCFs"),
            ("done", "Ready"),
        ],
        string="Next setup step",
        compute="_compute_l10n_do_fiscal_setup",
    )
    l10n_do_fiscal_setup_ready_message = fields.Char(
        string="Ready to invoice message", compute="_compute_l10n_do_fiscal_setup"
    )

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

    def _l10n_do_fiscal_b_series_refusal(self, document_date=None, numbered_on=None):
        """Return why this company cannot number a B-series document, or False when it can.

        Every day the document touches counts: the Dominican day it is numbered on, today unless given, and, when
        given, its date.
        """
        self.ensure_one()
        ecf_only_from = self._l10n_do_fiscal_ecf_only_date()
        numbered_on = numbered_on or self._l10n_do_fiscal_today()
        days = {numbered_on, document_date or numbered_on}
        if max(days) < ecf_only_from:
            return False
        start, end = self._l10n_do_fiscal_contingency_days()
        if start and all(start <= day <= end for day in days):
            return False
        if start and start <= numbered_on <= end:
            return self.env._(
                "This invoice is dated %(date)s, outside the DGII contingency recorded for %(start)s through %(end)s. "
                "Change the invoice date to one of those days.",
                date=format_date(self.env, document_date),
                start=format_date(self.env, start),
                end=format_date(self.env, end),
            )
        if numbered_on < ecf_only_from:
            return self.env._(
                "This invoice is dated %(date)s, and from %(ecf_only_from)s this company issues only electronic "
                "invoices. Change the invoice date to a day before %(ecf_only_from)s.",
                date=format_date(self.env, document_date),
                ecf_only_from=format_date(self.env, ecf_only_from),
            )
        if start and numbered_on > end:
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

    def _compute_l10n_do_fiscal_issues_ecf(self):
        for company in self:
            company.l10n_do_fiscal_issues_ecf = company._l10n_do_fiscal_issues_ecf()

    @api.depends_context(SETUP_TITLE_CONTEXT_KEY)
    def _compute_display_name(self):
        if not self.env.context.get(SETUP_TITLE_CONTEXT_KEY):
            return super()._compute_display_name()
        for company in self:
            company.display_name = self.env._("Set Up Your Company to Invoice")
        return None

    @api.depends(
        "account_fiscal_country_id",
        "name",
        "vat",
        "partner_id.vat",
        "partner_id.l10n_do_fiscal_tax_regime",
        "account_sale_tax_id",
        "account_purchase_tax_id",
        "l10n_do_fiscal_ecf_only_from",
        "l10n_do_fiscal_contingency_start",
        "l10n_do_fiscal_contingency_reference",
        "l10n_do_fiscal_issues_ecf",
    )
    def _compute_l10n_do_fiscal_setup(self):
        Authorization = self.env["l10n_do_fiscal.ncf.authorization"]
        for company in self:
            if company.account_fiscal_country_id.code != "DO":
                company.update(dict.fromkeys(SETUP_FIELDS, False))
                continue
            company_hint = company._l10n_do_fiscal_setup_company_hint()
            accounting_fix, accounting_hint = company._l10n_do_fiscal_setup_accounting_problem()
            (b01_ready, b01_blocker), (b02_ready, b02_blocker) = (
                company._l10n_do_fiscal_setup_can_number(self.env.ref(xmlid))
                for xmlid in ("l10n_do_fiscal.b01_ncf", "l10n_do_fiscal.b02_ncf")
            )
            blocker = b02_blocker or b01_blocker
            refused = bool(company._l10n_do_fiscal_b_series_refusal())
            if company_hint:
                numbering_hint = self.env._("Complete your company details first.")
            elif refused:
                numbering_hint = self.env._("To invoice, connect an electronic invoicing service.")
            # Every sale to a customer without an RNC takes a Factura de Consumo.
            elif blocker:
                numbering_hint = blocker
            elif not b02_ready:
                numbering_hint = self.env._("Add the NCFs the DGII authorized for you.")
            else:
                numbering_hint = False
            if company_hint:
                next_step = "company"
            elif accounting_hint:
                next_step = "accounting"
            # A company that issues e-CF uses B-series NCFs only during a contingency, so it can invoice without them.
            elif numbering_hint and not company._l10n_do_fiscal_issues_ecf():
                next_step = "numbering"
            else:
                next_step = "done"
            rnc = company.partner_id.commercial_partner_id._l10n_do_domestic_tax_id()
            company.update(
                {
                    "l10n_do_fiscal_setup_identity": " · ".join(filter(None, (company.name, rnc))),
                    "l10n_do_fiscal_setup_ecf_only": company._l10n_do_fiscal_setup_ecf_only_line(),
                    "l10n_do_fiscal_setup_company_state": "missing" if company_hint else "ready",
                    "l10n_do_fiscal_setup_company_hint": company_hint,
                    "l10n_do_fiscal_setup_accounting_state": "missing" if accounting_hint else "ready",
                    "l10n_do_fiscal_setup_accounting_hint": accounting_hint,
                    "l10n_do_fiscal_setup_accounting_fix": accounting_fix,
                    "l10n_do_fiscal_setup_numbering_state": "missing" if numbering_hint else "ready",
                    "l10n_do_fiscal_setup_numbering_hint": numbering_hint,
                    "l10n_do_fiscal_setup_numbering_blocked": bool(blocker),
                    "l10n_do_fiscal_setup_b01_state": (
                        "ready" if b01_ready else "optional" if b02_ready else "missing"
                    ),
                    "l10n_do_fiscal_setup_b02_state": "ready" if b02_ready else "missing",
                    "l10n_do_fiscal_setup_b_series_refused": refused,
                    "l10n_do_fiscal_setup_has_authorizations": bool(
                        Authorization.sudo().search_count([("company_id", "=", company.id)], limit=1)
                    ),
                    "l10n_do_fiscal_setup_next_step": next_step,
                    "l10n_do_fiscal_setup_ready_message": next_step == "done"
                    and company._l10n_do_fiscal_setup_ready_message(),
                }
            )

    def _l10n_do_fiscal_setup_leads_past_refusal(self):
        """Whether the setup page has a step that ends a refusal of B-series numbering after the e-CF only date.

        A refused invoice then leads to the page, instead of to the e-CF only date and contingency window.
        """
        self.ensure_one()
        return False

    def _l10n_do_fiscal_setup_company_hint(self):
        """Say what the company details lack to number fiscal documents, or False."""
        self.ensure_one()
        try:
            self.env["l10n_do_fiscal.ncf.authorization"]._validated_company_rnc(self)
        except (UserError, RedirectWarning):
            return self.env._("Enter your company's RNC or your cédula.")
        if self.name in (False, "", "My Company", self.env._("My Company")):
            return self.env._("Enter your company's name as the DGII has it.")
        if not self.partner_id.l10n_do_fiscal_tax_regime:
            return self.env._("Choose your company's tax regime.")
        return False

    def _l10n_do_fiscal_setup_accounting_problem(self):
        """Return the window that fixes the first thing keeping Odoo from recording a sale, a purchase, or a
        payment, and what to tell the owner about it, or (False, False).
        """
        self.ensure_one()
        Journal = self.env["account.journal"]
        # A branch records its sales and payments in its parent company's journals.
        journals = Journal.search(Journal._check_company_domain(self))
        product_accounts = self.env["product.template"].with_company(self).new({})._get_product_accounts()
        partner = self.partner_id.with_company(self)
        sale_hint = self.env._("Odoo can't record your sales yet. Ask your accountant to review the chart of accounts.")
        sale_tax_hint = self.env._("Choose the ITBIS you charge on your sales.")
        purchase_hint = self.env._(
            "Odoo can't record your purchases yet. Ask your accountant to review the chart of accounts."
        )
        purchase_tax_hint = self.env._("Choose the ITBIS you pay on your purchases.")
        for journal_type, product_account, partner_account, tax, hint, tax_hint in (
            ("sale", "income", "property_account_receivable_id", self.account_sale_tax_id, sale_hint, sale_tax_hint),
            (
                "purchase",
                "expense",
                "property_account_payable_id",
                self.account_purchase_tax_id,
                purchase_hint,
                purchase_tax_hint,
            ),
        ):
            # Odoo opens a new invoice or bill in the first journal of its type.
            journal = journals.filtered_domain([("type", "=", journal_type)])[:1]
            if (
                not journal.l10n_latam_use_documents
                or not journal.default_account_id
                or not product_accounts[product_account]
                or not partner[partner_account]
            ):
                return "settings", hint
            if not tax.active or tax.company_id not in self.parent_ids:
                return "tax", tax_hint
        cash_hint = self.env._("Odoo can't record cash payments yet. Ask your accountant to review the cash journal.")
        bank_hint = self.env._(
            "Odoo can't record transfer payments yet. Ask your accountant to review the transfer journal."
        )
        card_hint = self.env._("Odoo can't record card payments yet. Ask your accountant to review the card journal.")
        for payment_form, hint in (("cash", cash_hint), ("bank", bank_hint), ("card", card_hint)):
            payment_journals = journals.filtered_domain(
                [("type", "in", ("cash", "bank")), ("l10n_do_payment_form", "=", payment_form)]
            )
            if not any(
                journal.default_account_id and journal.inbound_payment_method_line_ids.payment_account_id
                for journal in payment_journals
            ):
                return "journals", hint
        return False, False

    def _l10n_do_fiscal_setup_can_number(self, document_type):
        """Whether an active authorization can number a document of this type dated today, without taking a number.

        Return the pair (can number, why not): the reason only when adding NCFs cannot fix it.
        """
        self.ensure_one()
        try:
            # Like numbering, on the Dominican day.
            self.env["l10n_do_fiscal.ncf.authorization"]._l10n_do_fiscal_check_numbering(
                self, document_type, self._l10n_do_fiscal_today()
            )
        except RedirectWarning:
            return False, False
        except UserError as error:
            return False, error.args[0]
        return True, False

    def _l10n_do_fiscal_setup_ready_message(self):
        """Say that the company can invoice and, while it invoices with B-series NCFs, through which day."""
        self.ensure_one()
        through = not self._l10n_do_fiscal_issues_ecf() and self._l10n_do_fiscal_b_series_allowed_through()
        if not through:
            return self.env._("Your company is ready to invoice")
        return self.env._(
            "Your company can invoice with B-series NCFs through %(date)s. From %(next)s, you will need electronic "
            "invoices.",
            date=format_date(self.env, through),
            next=format_date(self.env, through + timedelta(days=1)),
        )

    def _l10n_do_fiscal_setup_ecf_only_line(self):
        """Say from when the company issues only e-CF, and until when it can use B-series NCFs."""
        self.ensure_one()
        ecf_only_from = self._l10n_do_fiscal_ecf_only_date()
        date = format_date(self.env, ecf_only_from, date_format="long")
        if self._l10n_do_fiscal_b_series_refusal():
            return self.env._(
                "Since %(date)s, you can only issue electronic invoices. You can use B-series NCFs only during a "
                "contingency you declared to the DGII.",
                date=date,
            )
        if self._l10n_do_fiscal_today() >= ecf_only_from:
            return self.env._(
                "Since %(date)s, you can only issue electronic invoices. Because of your contingency, you can use "
                "B-series NCFs until %(end)s.",
                date=date,
                end=format_date(self.env, self._l10n_do_fiscal_contingency_days()[1], date_format="long"),
            )
        if self.l10n_do_fiscal_ecf_only_from:
            return self.env._("From %(date)s, you can only issue electronic invoices", date=date)
        return self.env._(
            "From %(date)s, the DGII's date for most companies, you can only issue electronic invoices", date=date
        )

    @api.model
    def _l10n_do_fiscal_setup_allowed(self):
        """Whether the user can complete the setup page's steps.

        They change the company and the settings, and register NCF authorizations.
        """
        user = self.env.user
        return user.has_group("base.group_system") and user.has_group("account.group_account_manager")

    def action_open_l10n_do_fiscal_setup(self):
        """Open the setup page, a checklist of what the company still needs to invoice."""
        self.ensure_one()
        if not self._l10n_do_fiscal_setup_allowed():
            raise AccessError(
                self.env._("Setting up the company needs the Settings and the Accounting Administrator access rights.")
            )
        if self.account_fiscal_country_id.code != "DO":
            raise UserError(self.env._("Choose a company with Dominican Republic as its fiscal country."))
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Set Up Your Company to Invoice"),
            "res_model": "res.company",
            "res_id": self.id,
            "views": [(self.env.ref("l10n_do_fiscal.view_company_form_l10n_do_fiscal_setup").id, "form")],
            "target": "current",
            "path": "dominican-setup",
            "context": {SETUP_TITLE_CONTEXT_KEY: True},
        }

    def action_l10n_do_fiscal_setup_company(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Company Details"),
            "res_model": "res.company",
            "res_id": self.id,
            "views": [(self.env.ref("account.res_company_form_view_onboarding").id, "form")],
            "target": "new",
        }

    def action_l10n_do_fiscal_setup_itbis(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Choose the ITBIS"),
            "res_model": "res.company",
            "res_id": self.id,
            "views": [(self.env.ref("l10n_do_fiscal.view_company_form_l10n_do_fiscal_itbis").id, "form")],
            "target": "new",
        }

    def action_l10n_do_fiscal_setup_accounting_settings(self):
        self.ensure_one()
        action = self.env.ref("account.action_account_config")._get_action_dict()
        action["context"] = {"module": "account", "default_company_id": self.id}
        return action

    def action_l10n_do_fiscal_setup_journals(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Payment Journals"),
            "res_model": "account.journal",
            "views": [
                (self.env.ref("l10n_do_fiscal.view_l10n_do_fiscal_setup_journal_list").id, "list"),
                (False, "form"),
            ],
            # The journals the accounting step checks: a branch records its payments in its parent's.
            "domain": [*self.env["account.journal"]._check_company_domain(self), ("type", "in", ("cash", "bank"))],
            "context": {"default_company_id": self.id},
            "target": "current",
        }

    def action_l10n_do_fiscal_setup_add_b01_ncfs(self):
        return self._l10n_do_fiscal_setup_add_ncfs(self.env.ref("l10n_do_fiscal.b01_ncf"))

    def action_l10n_do_fiscal_setup_add_b02_ncfs(self):
        return self._l10n_do_fiscal_setup_add_ncfs(self.env.ref("l10n_do_fiscal.b02_ncf"))

    def _l10n_do_fiscal_setup_add_ncfs(self, document_type):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Add NCFs from the DGII"),
            "res_model": "l10n_do_fiscal.ncf.authorization",
            "views": [(self.env.ref("l10n_do_fiscal.view_ncf_authorization_setup_form").id, "form")],
            "context": {
                "default_company_id": self.id,
                "default_document_type_id": document_type.id,
                "dialog_size": "large",
                "l10n_do_fiscal_activate_on_create": True,
            },
            "target": "new",
        }

    def action_l10n_do_fiscal_setup_authorizations(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("NCF Authorizations"),
            "res_model": "l10n_do_fiscal.ncf.authorization",
            "view_mode": "list,form",
            "search_view_id": self.env.ref("l10n_do_fiscal.view_ncf_authorization_search").id,
            "domain": [("company_id", "=", self.id)],
            "context": {"default_company_id": self.id},
            "target": "current",
        }

    def action_l10n_do_fiscal_setup_ecf_contingency(self):
        self.ensure_one()
        action = self.env.ref("l10n_do_fiscal.action_ecf_contingency")._get_action_dict()
        action["context"] = {"default_company_id": self.id}
        return action

    def action_l10n_do_fiscal_create_invoice(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Create Invoice"),
            "res_model": "account.move",
            "views": [(self.env.ref("account.view_move_form").id, "form")],
            "context": {
                "default_move_type": "out_invoice",
                "default_company_id": self.id,
                "default_journal_id": self._l10n_do_fiscal_default_sales_journal().id,
            },
            "target": "current",
        }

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
