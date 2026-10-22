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
