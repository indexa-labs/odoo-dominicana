from odoo import api, fields, models
from odoo.exceptions import RedirectWarning, UserError, ValidationError
from odoo.tools import format_date


class L10nDoFiscalSetup(models.TransientModel):
    _name = "l10n_do_fiscal.setup"
    _description = "Dominican Accounting Setup"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        domain="[('account_fiscal_country_id.code', '=', 'DO')]",
    )
    company_name = fields.Char(compute="_compute_setup_records")
    company_rnc = fields.Char(compute="_compute_setup_records")
    authorization_ids = fields.Many2many("l10n_do_fiscal.ncf.authorization", compute="_compute_setup_records")

    company_status = fields.Char(compute="_compute_readiness")
    purchase_status = fields.Char(compute="_compute_readiness")
    sales_status = fields.Char(compute="_compute_readiness")
    cash_status = fields.Char(compute="_compute_readiness")
    bank_status = fields.Char(compute="_compute_readiness")
    card_status = fields.Char(compute="_compute_readiness")
    b01_status = fields.Char(compute="_compute_readiness")
    b02_status = fields.Char(compute="_compute_readiness")
    ecf_only_status = fields.Char(compute="_compute_readiness")

    @api.depends(
        "company_id",
        "company_id.name",
        "company_id.vat",
        "company_id.partner_id.vat",
        "company_id.partner_id.l10n_do_fiscal_tax_regime",
        "company_id.account_sale_tax_id",
        "company_id.account_purchase_tax_id",
        "company_id.l10n_do_fiscal_ecf_only_from",
        "company_id.l10n_do_fiscal_contingency_start",
        "company_id.l10n_do_fiscal_contingency_reference",
    )
    def _compute_readiness(self):
        for setup in self:
            company = setup.company_id
            partner = company.partner_id
            try:
                self.env["l10n_do_fiscal.ncf.authorization"]._validated_company_rnc(company)
            except (UserError, RedirectWarning):
                issuer_rnc_valid = False
            else:
                issuer_rnc_valid = True
            if not issuer_rnc_valid:
                setup.company_status = self.env._("Enter the company RNC.")
            elif company.name in (False, "", "My Company", self.env._("My Company")):
                setup.company_status = self.env._("Enter the company legal name.")
            elif not partner.l10n_do_fiscal_tax_regime:
                setup.company_status = self.env._("Confirm the Dominican tax regime.")
            else:
                setup.company_status = self.env._("Company identity configured")
            journals = self.env["account.journal"].search([("company_id", "=", company.id)])
            product_accounts = self.env["product.template"].with_company(company).new({})._get_product_accounts()
            for operation, journal_type, tax in (
                ("purchase", "purchase", company.account_purchase_tax_id),
                ("sales", "sale", company.account_sale_tax_id),
            ):
                default_journal = journals.filtered_domain([("type", "=", journal_type)])[:1]
                if (
                    not default_journal
                    or not default_journal.l10n_latam_use_documents
                    or not default_journal.default_account_id
                ):
                    status = (
                        self.env._("Configure a fiscal purchase journal.")
                        if operation == "purchase"
                        else self.env._("Configure a fiscal sales journal.")
                    )
                elif not product_accounts["expense" if operation == "purchase" else "income"]:
                    status = self.env._("Configure the default product income and expense accounts.")
                elif not tax or not tax.active:
                    status = (
                        self.env._("Choose the default purchase tax in Accounting settings.")
                        if operation == "purchase"
                        else self.env._("Choose the default sales tax in Accounting settings.")
                    )
                elif not partner.with_company(company)[
                    "property_account_payable_id" if operation == "purchase" else "property_account_receivable_id"
                ]:
                    status = self.env._("Configure the default receivable and payable accounts.")
                else:
                    status = self.env._("Accounting defaults configured")
                setup[f"{operation}_status"] = status
            for payment_form in ("cash", "bank", "card"):
                candidates = journals.filtered_domain(
                    [("type", "in", ("cash", "bank")), ("l10n_do_payment_form", "=", payment_form)]
                )
                configured = candidates.filtered(
                    lambda journal: (
                        journal.default_account_id
                        and any(line.payment_account_id for line in journal.inbound_payment_method_line_ids)
                    )
                )
                setup[f"{payment_form}_status"] = (
                    self.env._("Journal configured")
                    if configured
                    else self.env._("Configure a journal and its payment account.")
                )
            for prefix in ("b01", "b02"):
                try:
                    self.env["l10n_do_fiscal.ncf.authorization"]._l10n_do_fiscal_check_numbering(
                        company, self.env.ref(f"l10n_do_fiscal.{prefix}_ncf"), fields.Date.context_today(setup)
                    )
                except (UserError, RedirectWarning):
                    setup[f"{prefix}_status"] = self.env._("Register a valid authorization.")
                else:
                    setup[f"{prefix}_status"] = self.env._("Authorization available")
            ecf_only_from = format_date(self.env, company._l10n_do_fiscal_ecf_only_date())
            if company._l10n_do_fiscal_b_series_refusal():
                setup.ecf_only_status = self.env._(
                    "e-CF only since %(date)s. B-series only during a recorded DGII contingency.", date=ecf_only_from
                )
            elif company._l10n_do_fiscal_today() >= company._l10n_do_fiscal_ecf_only_date():
                setup.ecf_only_status = self.env._(
                    "e-CF only since %(date)s. DGII contingency through %(end)s.",
                    date=ecf_only_from,
                    end=format_date(self.env, company._l10n_do_fiscal_contingency_days()[1]),
                )
            elif company.l10n_do_fiscal_ecf_only_from:
                setup.ecf_only_status = self.env._("e-CF only from %(date)s", date=ecf_only_from)
            else:
                setup.ecf_only_status = self.env._(
                    "e-CF only from %(date)s, the DGII's general date", date=ecf_only_from
                )

    def action_open_accounting_settings(self):
        self.ensure_one()
        action = self.env.ref("account.action_account_config")._get_action_dict()
        action["context"] = {"module": "account", "default_company_id": self.company_id.id}
        return action

    @api.depends("company_id")
    def _compute_setup_records(self):
        Authorization = self.env["l10n_do_fiscal.ncf.authorization"]
        for setup in self:
            company = setup.company_id
            partner = company.partner_id.commercial_partner_id
            setup.company_name = company.name
            setup.company_rnc = partner._l10n_do_domestic_tax_id()
            setup.authorization_ids = Authorization.search(
                [("company_id", "=", company.id)], order="document_type_id, authorized_on desc, id desc"
            )

    @api.constrains("company_id")
    def _check_company_country(self):
        if self.filtered(lambda setup: setup.company_id.account_fiscal_country_id.code != "DO"):
            raise ValidationError(self.env._("Choose a company with Dominican Republic as its fiscal country."))

    def action_open_company(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Company Details"),
            "res_model": "res.company",
            "res_id": self.company_id.id,
            "views": [(self.env.ref("account.res_company_form_view_onboarding").id, "form")],
            "target": "new",
        }

    def action_open_payment_journals(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Payment Journals"),
            "res_model": "account.journal",
            "view_mode": "list,form",
            "views": [
                (self.env.ref("l10n_do_fiscal.view_l10n_do_fiscal_setup_journal_list").id, "list"),
                (False, "form"),
            ],
            "domain": [
                ("company_id", "=", self.company_id.id),
                ("type", "in", ("cash", "bank")),
            ],
            "context": {"default_company_id": self.company_id.id},
            "target": "current",
        }

    def action_open_authorizations(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("NCF Authorizations"),
            "res_model": "l10n_do_fiscal.ncf.authorization",
            "view_mode": "list,form",
            "search_view_id": self.env.ref("l10n_do_fiscal.view_ncf_authorization_search").id,
            "domain": [("company_id", "=", self.company_id.id)],
            "context": {"default_company_id": self.company_id.id},
            "target": "current",
        }

    def action_open_ecf_contingency(self):
        self.ensure_one()
        action = self.env.ref("l10n_do_fiscal.action_ecf_contingency")._get_action_dict()
        action["context"] = {"default_company_id": self.company_id.id}
        return action

    def action_register_authorization(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Register NCF Authorization"),
            "res_model": "l10n_do_fiscal.ncf.authorization",
            "view_mode": "form",
            "views": [(self.env.ref("l10n_do_fiscal.view_ncf_authorization_setup_form").id, "form")],
            "context": {"default_company_id": self.company_id.id, "dialog_size": "large"},
            "target": "new",
        }
