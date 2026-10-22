from odoo import api, fields, models
from odoo.exceptions import ValidationError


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
