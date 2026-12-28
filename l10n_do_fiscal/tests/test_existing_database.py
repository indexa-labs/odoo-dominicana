from odoo import Command
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class ExistingDatabaseTests(TransactionCase):
    """What the install does to a company that already had entries, taxes, and contacts."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Colmado Con Historia",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.journals = cls.env["account.journal"]

    def test_cash_differences_post_to_the_cash_surplus_and_shortage_accounts(self):
        surplus, shortage, discount_gain, discount_loss, exchange_gain = (
            self.chart.ref(xmlid)
            for xmlid in (
                "l10n_do_42040300",
                "l10n_do_61080100",
                "l10n_do_42040400",
                "l10n_do_61081000",
                "l10n_do_42040100",
            )
        )
        cash = self.journals.search([("company_id", "=", self.company.id), ("type", "=", "cash")])
        journals = cash | self.journals.create({"name": "Banco", "code": "BNC", "type": "bank"})
        new_company_accounts = {
            "default_cash_difference_income_account_id": surplus.id,
            "default_cash_difference_expense_account_id": shortage.id,
        }
        self.assertRecordValues(self.company, [new_company_accounts])
        self.assertRecordValues(
            journals, [{"profit_account_id": surplus.id, "loss_account_id": shortage.id}] * len(journals)
        )

        # A company whose chart predates the install has the discount accounts, except where the accountant chose
        # another.
        self.company.write(
            {
                "default_cash_difference_income_account_id": discount_gain.id,
                "default_cash_difference_expense_account_id": discount_loss.id,
            }
        )
        journals.write({"profit_account_id": discount_gain.id, "loss_account_id": discount_loss.id})
        journals[0].profit_account_id = exchange_gain

        # The install hook moves them.
        self.chart._l10n_do_fiscal_update_existing_companies()

        self.assertRecordValues(self.company, [new_company_accounts])
        self.assertRecordValues(
            journals,
            [
                {"profit_account_id": exchange_gain.id, "loss_account_id": shortage.id},
                *[{"profit_account_id": surplus.id, "loss_account_id": shortage.id}] * (len(journals) - 1),
            ],
        )

    def _install_add_on(self):
        """Load the add-on's template data on the company, as Odoo does when it installs the add-on."""
        data = self.chart._get_chart_template_data("do", False, "l10n_do_fiscal")
        data.pop("template_data", None)
        self.chart._pre_reload_data(self.company, {}, data, force_update=True)
        self.chart._pre_load_data("do", self.company, {}, data)
        self.chart._load_data(data)

    def test_the_install_keeps_used_journals_and_configured_taxes(self):
        sales = self.chart.ref("sale")
        sales.l10n_latam_use_documents = False
        entry = self.env["account.move"].create(
            {
                "journal_id": sales.id,
                "line_ids": [
                    Command.create({"account_id": self.chart.ref("l10n_do_11030201").id, "debit": 100}),
                    Command.create({"account_id": self.chart.ref("l10n_do_41010100").id, "credit": 100}),
                ],
            }
        )
        entry.action_post()
        exempt = self.chart.ref("tax_0_sale")
        exempt.l10n_do_invoicing_indicator = "0"
        consumer = self.env["res.partner"].create({"name": "Cliente de mostrador", "company_id": self.company.id})
        self.company.l10n_do_final_consumer_partner_id = consumer

        self._install_add_on()

        self.assertFalse(sales.l10n_latam_use_documents)
        self.assertEqual(exempt.l10n_do_invoicing_indicator, "0")
        self.assertEqual(self.company.l10n_do_final_consumer_partner_id, consumer)

    def test_the_install_classifies_unclassified_chart_taxes_only(self):
        unclassified, reclassified, turned_into_sale = (
            self.chart.ref(xmlid) for xmlid in ("tax_18_sale", "tax_16_sale", "ret_100_tax_security")
        )
        unclassified.l10n_do_invoicing_indicator = False
        reclassified.l10n_do_invoicing_indicator = "4"
        turned_into_sale.write({"l10n_do_invoicing_indicator": False, "type_tax_use": "sale"})

        self._install_add_on()

        self.assertRecordValues(
            unclassified | reclassified | turned_into_sale,
            [
                {"l10n_do_invoicing_indicator": "1"},
                {"l10n_do_invoicing_indicator": "4"},
                {"l10n_do_invoicing_indicator": False},
            ],
        )

    def test_the_install_reuses_the_account_with_the_withholding_base_code(self):
        account = self.company.withholding_tax_base_account_id
        self.company.withholding_tax_base_account_id = False
        self.env["ir.model.data"].search([("model", "=", "account.account"), ("res_id", "=", account.id)]).unlink()

        self._install_add_on()

        self.assertEqual(self.company.withholding_tax_base_account_id, account)
        self.assertEqual(account.code, "11080399")

    def _forget_final_consumer(self):
        consumer = self.company.l10n_do_final_consumer_partner_id
        self.company.l10n_do_final_consumer_partner_id = False
        consumer.unlink()

    def test_the_install_gives_a_company_without_one_the_final_consumer(self):
        self._forget_final_consumer()

        self._install_add_on()

        self.assertRecordValues(
            self.company.l10n_do_final_consumer_partner_id,
            [{"name": "Consumidor final", "company_id": self.company.id, "vat": False}],
        )

    def test_the_install_reuses_the_final_consumer_contact_the_business_already_has(self):
        self._forget_final_consumer()
        Partner = self.env["res.partner"]
        Partner.create({"name": "Consumidor final", "vat": "101850043"})
        Partner.create({"name": "Consumidor final", "company_id": self.env.ref("base.main_company").id})
        own = Partner.create({"name": "CONSUMIDOR FINAL"})
        contacts = Partner.search_count([])

        self._install_add_on()

        self.assertEqual(self.company.l10n_do_final_consumer_partner_id, own)
        self.assertEqual(Partner.search_count([]), contacts)

    def test_the_install_gives_odoos_professional_services_group_the_payment_stage_withholding(self):
        ref = self.chart.ref
        goods, services, itbis, isr = (
            ref(xmlid) for xmlid in ("tax_18_purch", "tax_18_purch_serv", "ret_100_tax_person", "ret_15_income_person")
        )
        group = ref("tax_group_person_services_15")
        # As Odoo's l10n_do sets them up, before this add-on.
        group.children_tax_ids = goods | itbis | isr
        (itbis | isr).write(
            {
                "is_withholding_tax": False,
                "l10n_do_fiscal_withholding_itbis_tax_id": False,
                "l10n_do_invoicing_indicator": False,
                "price_include_override": False,
                "is_base_affected": True,
            }
        )

        self.chart._l10n_do_fiscal_adopt_professional_services(self.company)

        self.assertEqual(group.children_tax_ids, services | itbis | isr)
        self.assertEqual(group.children_tax_ids._l10n_do_fiscal_professional_withholdings(), itbis | isr)
        self.assertEqual(itbis.l10n_do_fiscal_withholding_itbis_tax_id, services)
