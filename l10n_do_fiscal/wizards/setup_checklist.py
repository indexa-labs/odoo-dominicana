# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date, timedelta

from odoo import api, fields, models
from odoo.exceptions import RedirectWarning, UserError
from odoo.tools import format_date

SETUP_STATES = [("ready", "Ready"), ("missing", "Missing")]
SETUP_FIELDS = (
    "l10n_do_fiscal_issues_ecf",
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


class SetupChecklist(models.TransientModel):
    """Live Dominican invoicing setup checklist, kept off res.company to avoid company-table bloat."""

    _name = "l10n_do_fiscal.setup.checklist"
    _description = "Dominican Company Setup Checklist"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        readonly=True,
        default=lambda self: self.env.company,
    )
    l10n_do_fiscal_issues_ecf = fields.Boolean(string="Issues e-CF", compute="_compute_l10n_do_fiscal_setup")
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
    l10n_do_fiscal_setup_accounting_fix = fields.Char(string="Accounting fix", compute="_compute_l10n_do_fiscal_setup")
    l10n_do_fiscal_setup_numbering_state = fields.Selection(
        SETUP_STATES, string="B-series NCF status", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_numbering_hint = fields.Char(
        string="What the B-series NCFs lack", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_fiscal_setup_numbering_blocked = fields.Boolean(
        string="B-series NCFs blocked", compute="_compute_l10n_do_fiscal_setup"
    )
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

    @api.depends("company_id")
    def _compute_display_name(self):
        title = self.env._("Set Up Your Company to Invoice")
        for checklist in self:
            checklist.display_name = title

    @api.depends("company_id")
    def _compute_l10n_do_fiscal_setup(self):
        Authorization = self.env["l10n_do_fiscal.ncf.authorization"]
        for checklist in self:
            company = checklist.company_id
            if not company or company.account_fiscal_country_id.code != "DO":
                checklist.update(dict.fromkeys(SETUP_FIELDS, False))
                continue
            anchor = company._l10n_do_tax_unit_company()
            company_hint = checklist._l10n_do_fiscal_setup_company_hint(company)
            accounting_fix, accounting_hint = checklist._l10n_do_fiscal_setup_accounting_problem(company)
            (b01_ready, b01_blocker), (b02_ready, b02_blocker) = (
                checklist._l10n_do_fiscal_setup_can_number(company, self.env.ref(xmlid))
                for xmlid in ("l10n_do_fiscal.b01_ncf", "l10n_do_fiscal.b02_ncf")
            )
            blocker = b02_blocker or b01_blocker
            refused = bool(company._l10n_do_fiscal_b_series_refusal())
            issues_ecf = company._l10n_do_fiscal_issues_ecf()
            if company_hint:
                numbering_hint = self.env._("Complete your company details first.")
            elif refused:
                numbering_hint = self.env._("To invoice, connect an electronic invoicing service.")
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
            elif numbering_hint and not issues_ecf:
                next_step = "numbering"
            else:
                next_step = "done"
            rnc = anchor.partner_id.commercial_partner_id._l10n_do_domestic_tax_id()
            checklist.update(
                {
                    "l10n_do_fiscal_issues_ecf": issues_ecf,
                    "l10n_do_fiscal_setup_identity": " · ".join(filter(None, (company.name, rnc))),
                    "l10n_do_fiscal_setup_ecf_only": checklist._l10n_do_fiscal_setup_ecf_only_line(company),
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
                        Authorization.sudo().search_count([("company_id", "in", (company | anchor).ids)], limit=1)
                    ),
                    "l10n_do_fiscal_setup_next_step": next_step,
                    "l10n_do_fiscal_setup_ready_message": (
                        checklist._l10n_do_fiscal_setup_ready_message(company) if next_step == "done" else False
                    ),
                }
            )

    def _l10n_do_fiscal_setup_company_hint(self, company):
        try:
            self.env["l10n_do_fiscal.ncf.authorization"]._validated_company_rnc(company)
        except (UserError, RedirectWarning):
            return self.env._("Enter your company's RNC or your cédula.")
        if company.name in (False, "", "My Company", self.env._("My Company")):
            return self.env._("Enter your company's name as the DGII has it.")
        if not company.partner_id.l10n_do_fiscal_tax_regime:
            return self.env._("Choose your company's tax regime.")
        return False

    def _l10n_do_fiscal_setup_accounting_problem(self, company):
        Journal = self.env["account.journal"]
        journals = Journal.search(Journal._check_company_domain(company))
        product_accounts = self.env["product.template"].with_company(company).new({})._get_product_accounts()
        partner = company.partner_id.with_company(company)
        sale_hint = self.env._("Odoo can't record your sales yet. Ask your accountant to review the chart of accounts.")
        sale_tax_hint = self.env._("Choose the ITBIS you charge on your sales.")
        purchase_hint = self.env._(
            "Odoo can't record your purchases yet. Ask your accountant to review the chart of accounts."
        )
        purchase_tax_hint = self.env._("Choose the ITBIS you pay on your purchases.")
        for journal_type, product_account, partner_account, tax, hint, tax_hint in (
            (
                "sale",
                "income",
                "property_account_receivable_id",
                company.account_sale_tax_id,
                sale_hint,
                sale_tax_hint,
            ),
            (
                "purchase",
                "expense",
                "property_account_payable_id",
                company.account_purchase_tax_id,
                purchase_hint,
                purchase_tax_hint,
            ),
        ):
            journal = journals.filtered_domain([("type", "=", journal_type)])[:1]
            if (
                not journal.l10n_latam_use_documents
                or not journal.default_account_id
                or not product_accounts[product_account]
                or not partner[partner_account]
            ):
                return "settings", hint
            if not tax.active or tax.company_id not in company.parent_ids:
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

    def _l10n_do_fiscal_setup_can_number(self, company, document_type):
        try:
            self.env["l10n_do_fiscal.ncf.authorization"]._l10n_do_fiscal_check_numbering(
                company, document_type, company._l10n_do_fiscal_today()
            )
        except RedirectWarning:
            return False, False
        except UserError as error:
            return False, error.args[0]
        return True, False

    def _l10n_do_fiscal_setup_ready_message(self, company):
        """Say that the company can invoice; avoid duplicating a contingency deadline already shown above."""
        through = not company._l10n_do_fiscal_issues_ecf() and company._l10n_do_fiscal_b_series_allowed_through()
        ecf_only_from = company._l10n_do_fiscal_ecf_only_date()
        in_post_cutover_contingency = bool(ecf_only_from and company._l10n_do_fiscal_today() >= ecf_only_from)
        if not through or through == date.max or in_post_cutover_contingency:
            return self.env._("Your company is ready to invoice")
        return self.env._(
            "Your company can invoice with B-series NCFs through %(date)s. From %(next)s, you will need electronic "
            "invoices.",
            date=format_date(self.env, through),
            next=format_date(self.env, through + timedelta(days=1)),
        )

    def _l10n_do_fiscal_setup_ecf_only_line(self, company):
        ecf_only_from = company._l10n_do_fiscal_ecf_only_date()
        if not ecf_only_from:
            return self.env._("No e-CF only date recorded")
        formatted_date = format_date(self.env, ecf_only_from, date_format="long")
        if company._l10n_do_fiscal_b_series_refusal():
            return self.env._(
                "Since %(date)s, you can only issue electronic invoices. You can use B-series NCFs only during a "
                "contingency you declared to the DGII.",
                date=formatted_date,
            )
        if company._l10n_do_fiscal_today() >= ecf_only_from:
            return self.env._(
                "Since %(date)s, you can only issue electronic invoices. Because of your contingency, you can use "
                "B-series NCFs until %(end)s.",
                date=formatted_date,
                end=format_date(self.env, company._l10n_do_fiscal_contingency_days()[1], date_format="long"),
            )
        return self.env._("From %(date)s, you can only issue electronic invoices", date=formatted_date)

    @api.model
    def action_open_for_route(self, res_id=None, company_id=None):
        """Resolve `/odoo/dominican-setup[/<id>]` reloads without interpreting an expired checklist ID as a company ID."""
        allowed = self.env.user.company_ids
        company = self.env["res.company"]
        if res_id:
            checklist = self.browse(res_id).exists()
            company = checklist.company_id & allowed if checklist else self.env["res.company"]
        if not company and company_id:
            company = self.env["res.company"].browse(company_id).exists() & allowed
        if not company:
            company = self.env.company
        return company.action_open_l10n_do_fiscal_setup()

    def action_l10n_do_fiscal_setup_company(self):
        return self.company_id.action_l10n_do_fiscal_setup_company()

    def action_l10n_do_fiscal_setup_itbis(self):
        return self.company_id.action_l10n_do_fiscal_setup_itbis()

    def action_l10n_do_fiscal_setup_accounting_settings(self):
        return self.company_id.action_l10n_do_fiscal_setup_accounting_settings()

    def action_l10n_do_fiscal_setup_journals(self):
        return self.company_id.action_l10n_do_fiscal_setup_journals()

    def action_l10n_do_fiscal_setup_add_b01_ncfs(self):
        return self.company_id.action_l10n_do_fiscal_setup_add_b01_ncfs()

    def action_l10n_do_fiscal_setup_add_b02_ncfs(self):
        return self.company_id.action_l10n_do_fiscal_setup_add_b02_ncfs()

    def action_l10n_do_fiscal_setup_authorizations(self):
        return self.company_id.action_l10n_do_fiscal_setup_authorizations()

    def action_l10n_do_fiscal_setup_ecf_contingency(self):
        return self.company_id.action_l10n_do_fiscal_setup_ecf_contingency()

    def action_l10n_do_fiscal_create_invoice(self):
        return self.company_id.action_l10n_do_fiscal_create_invoice()
