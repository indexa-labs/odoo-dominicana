from odoo.exceptions import ValidationError
from odoo.tests.common import HttpCase, TransactionCase, tagged


@tagged("post_install", "-at_install")
class DominicanSetupTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Dominican setup",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.company = company
        cls.setup = cls.env["l10n_do_fiscal.setup"].create({"company_id": company.id})

    def test_setup_actions_open_the_native_company_payment_and_ncf_records(self):
        company_action = self.setup.action_open_company()
        self.assertEqual(company_action["res_model"], "res.company")
        self.assertEqual(company_action["res_id"], self.company.id)
        self.assertEqual(company_action["target"], "new")

        payment_action = self.setup.action_open_payment_journals()
        self.assertEqual(payment_action["res_model"], "account.journal")
        self.assertEqual(
            payment_action["domain"], [("company_id", "=", self.company.id), ("type", "in", ("cash", "bank"))]
        )
        self.assertEqual(
            payment_action["views"][0][0], self.env.ref("l10n_do_fiscal.view_l10n_do_fiscal_setup_journal_list").id
        )

        authorization_action = self.setup.action_open_authorizations()
        self.assertEqual(authorization_action["res_model"], "l10n_do_fiscal.ncf.authorization")
        self.assertEqual(authorization_action["domain"], [("company_id", "=", self.company.id)])
        self.assertEqual(authorization_action["context"]["default_company_id"], self.company.id)

        register_action = self.setup.action_register_authorization()
        self.assertEqual(register_action["view_mode"], "form")
        self.assertEqual(register_action["target"], "new")
        self.assertEqual(register_action["context"]["default_company_id"], self.company.id)

    def test_setup_shows_saved_records_without_claiming_issuance_readiness(self):
        self.assertEqual(self.setup.company_name, self.company.name)
        self.assertFalse(self.setup.company_rnc)
        self.assertFalse(self.setup.authorization_ids)

    def test_readiness_uses_saved_company_and_accounting_configuration(self):
        self.assertEqual(self.setup.company_status, "Enter the company RNC.")
        self.company.vat = "133662574"
        self.assertEqual(self.company.partner_id._l10n_do_domestic_tax_id(), "133662574")
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.company_status, "Confirm the Dominican tax regime.")
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.company_status, "Company identity configured")
        self.assertEqual(self.setup.purchase_status, "Accounting defaults configured")
        self.assertEqual(self.setup.sales_status, "Accounting defaults configured")
        self.company.account_purchase_tax_id = False
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.purchase_status, "Choose the default purchase tax in Accounting settings.")
        self.assertEqual(self.setup.sales_status, "Accounting defaults configured")

    def test_readiness_does_not_confuse_b_series_registration_with_numbering(self):
        self.company.vat = "133662574"
        self.assertNotEqual(self.setup.b01_status, "Authorization available")
        self.assertNotEqual(self.setup.b02_status, "Authorization available")

    def test_readiness_checks_the_journal_native_invoicing_will_select(self):
        self.env["account.journal"].create(
            {
                "name": "First purchase journal",
                "code": "FIRST",
                "type": "purchase",
                "company_id": self.company.id,
                "sequence": -1,
                "l10n_latam_use_documents": False,
            }
        )
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.purchase_status, "Configure a fiscal purchase journal.")

    def test_readiness_detects_missing_native_product_expense_defaults(self):
        self.company.expense_account_id = False
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.purchase_status, "Configure the default product income and expense accounts.")

    def test_company_identity_requires_an_issuer_rnc_not_a_cedula(self):
        self.company.vat = "00113918205"
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.company_status, "Enter the company RNC.")

    def test_authorization_readiness_does_not_consume_a_number(self):
        self.company.vat = "133662574"
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.env.ref("l10n_do_fiscal.b02_ncf").id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
            }
        )
        authorization.action_activate()
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.b02_status, "Authorization available")
        self.assertEqual(authorization.next_number, 1)
        authorization.action_suspend()
        self.setup.invalidate_recordset()
        self.assertEqual(self.setup.b02_status, "Register a valid authorization.")

    def test_reopened_setup_reads_current_configuration(self):
        self.company.vat = "133662574"
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        reopened = self.env["l10n_do_fiscal.setup"].create({"company_id": self.company.id})
        self.assertEqual(reopened.company_status, "Company identity configured")
        journals = self.env["account.journal"].search([("company_id", "=", self.company.id), ("type", "=", "purchase")])
        journals.active = False
        reopened.invalidate_recordset()
        self.assertEqual(reopened.purchase_status, "Configure a fiscal purchase journal.")

    def test_setup_does_not_accept_a_non_dominican_company(self):
        foreign_company = self.env["res.company"].create({"name": "Foreign company"})
        with self.assertRaises(ValidationError):
            self.setup.company_id = foreign_company


@tagged("post_install", "-at_install")
class DominicanSetupTourTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Dominican setup tour",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        company.vat = "133662574"
        admin = cls.env.ref("base.user_admin")
        admin.company_ids |= company
        admin.company_id = company
        admin.lang = "en_US"
        cls.company = company

    def test_setup_registers_and_activates_a_b01_authorization(self):
        self.start_tour(
            "/odoo/action-l10n_do_fiscal.action_l10n_do_fiscal_setup",
            "l10n_do_fiscal_setup_register_b01_authorization",
            login="admin",
        )

        authorization = self.env["l10n_do_fiscal.ncf.authorization"].search(
            [
                ("company_id", "=", self.company.id),
                ("document_type_id", "=", self.env.ref("l10n_do_fiscal.b01_ncf").id),
            ]
        )
        self.assertEqual(len(authorization), 1)
        self.assertEqual(
            (authorization.state, authorization.starting_number, authorization.next_number), ("active", 121, 121)
        )
        self.assertFalse(authorization.authority_reference)
        self.assertFalse(authorization.evidence_file)
