from odoo.tests.common import TransactionCase, tagged

from ..models.account_tax import DO_ADDITIONAL_TAX_PRESETS, DO_TAX_INDICATOR_PRESETS


@tagged("post_install", "-at_install")
class NewCompanyTests(TransactionCase):
    """What the Dominican chart gives a company created after the install, which the install hook never sees."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Colmado Recién Llegado",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)

    def test_the_chart_sets_up_fiscal_documents_and_the_final_consumer(self):
        self.assertRecordValues(
            self.chart.ref("sale") | self.chart.ref("purchase"), [{"l10n_latam_use_documents": True}] * 2
        )
        self.assertRecordValues(
            self.company.l10n_do_final_consumer_partner_id,
            [{"name": "Consumidor final", "company_id": self.company.id, "vat": False}],
        )
        self.assertRecordValues(
            self.company,
            [
                {
                    "default_cash_difference_income_account_id": self.chart.ref("l10n_do_42040300").id,
                    "default_cash_difference_expense_account_id": self.chart.ref("l10n_do_61080100").id,
                    "withholding_tax_base_account_id": self.chart.ref("l10n_do_fiscal_withholding_base_account").id,
                }
            ],
        )
        self.assertEqual(self.company.withholding_tax_base_account_id.code, "11080399")

    def test_the_chart_classifies_its_taxes(self):
        template = self.chart._parse_csv("do", "account.tax", module="l10n_do")
        for xmlid, indicator in DO_TAX_INDICATOR_PRESETS.items():
            with self.subTest(xmlid):
                tax = self.chart.ref(xmlid, raise_if_not_found=False)
                if xmlid in template:
                    self.assertTrue(tax)
                if tax:
                    self.assertEqual(tax.l10n_do_invoicing_indicator, indicator)
        for xmlid, code in DO_ADDITIONAL_TAX_PRESETS.items():
            with self.subTest(xmlid):
                tax = self.chart.ref(xmlid, raise_if_not_found=False)
                if xmlid in template:
                    self.assertTrue(tax)
                if tax:
                    self.assertEqual(tax.l10n_do_additional_tax_code, code)
        for xmlid in ("l10n_do_fiscal_tax_9_sale", "l10n_do_fiscal_tax_8_sale"):
            tax = self.chart.ref(xmlid, raise_if_not_found=False)
            self.assertTrue(tax)
            self.assertFalse(tax.l10n_do_invoicing_indicator)

    def test_odoos_professional_services_group_is_the_only_one_and_withholds_on_the_itbis_of_services(self):
        services_itbis, itbis, isr = (
            self.chart.ref(xmlid) for xmlid in ("tax_18_purch_serv", "ret_100_tax_person", "ret_15_income_person")
        )
        group = self.chart.ref("tax_group_person_services_15")
        self.assertEqual(group.children_tax_ids, services_itbis | itbis | isr)
        self.assertEqual(group.children_tax_ids._l10n_do_fiscal_professional_withholdings(), itbis | isr)
        self.assertEqual(itbis.l10n_do_fiscal_withholding_itbis_tax_id, services_itbis)
        self.assertEqual(
            self.env["account.tax"]
            .search([("company_id", "=", self.company.id), ("amount_type", "=", "group")])
            .filtered(lambda tax: tax.children_tax_ids._l10n_do_fiscal_professional_withholdings()),
            group,
        )
        # The 100% ITBIS withholding is also in the group for services with materials, which keeps the ordinary one.
        self.assertFalse(
            self.chart.ref(
                "tax_group_person_construction_3"
            ).children_tax_ids._l10n_do_fiscal_professional_withholdings()
        )

    def test_a_branch_takes_its_parent_companys_final_consumer(self):
        branch = self.env["res.company"].create(
            {"name": "Colmado Recién Llegado, Santiago", "parent_id": self.company.id}
        )
        self.env["account.chart.template"].try_loading("do", branch, install_demo=False)
        self.assertEqual(branch.l10n_do_final_consumer_partner_id, self.company.l10n_do_final_consumer_partner_id)

    def test_a_dominican_company_leaves_the_enterprise_606_bridge_alone(self):
        # Odoo installs a new company's country modules; this one depends on Enterprise's l10n_do_reports.
        self.assertNotIn("l10n_do_dgii_reports_enterprise", self.company.uninstalled_l10n_module_ids.mapped("name"))
