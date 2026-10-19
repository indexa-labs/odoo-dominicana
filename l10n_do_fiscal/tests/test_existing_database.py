from odoo import Command
from odoo.modules.module import load_script
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import file_path

MIGRATION = "l10n_do_fiscal/migrations/20.0.3.6.0/post-migrate.py"
PROFESSIONAL_SERVICES_MIGRATION = "l10n_do_fiscal/migrations/20.0.3.7.0/post-migrate.py"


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

        # A company set up before this version has the discount accounts, except where the accountant chose another.
        self.company.write(
            {
                "default_cash_difference_income_account_id": discount_gain.id,
                "default_cash_difference_expense_account_id": discount_loss.id,
            }
        )
        journals.write({"profit_account_id": discount_gain.id, "loss_account_id": discount_loss.id})
        journals[0].profit_account_id = exchange_gain

        # The upgrade to 20.0.3.6.0 moves them.
        load_script(file_path(MIGRATION), "post_migrate").migrate(self.env.cr, "20.0.3.5.0")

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
        exempt.l10n_do_tax_classification = "non_billable"
        consumer = self.env["res.partner"].create({"name": "Cliente de mostrador", "company_id": self.company.id})
        self.company.l10n_do_final_consumer_partner_id = consumer

        self._install_add_on()

        self.assertFalse(sales.l10n_latam_use_documents)
        self.assertEqual(exempt.l10n_do_tax_classification, "non_billable")
        self.assertEqual(self.company.l10n_do_final_consumer_partner_id, consumer)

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

    def _chart_before_20_0_3_7_0(self):
        """Give the company Odoo's professional-services taxes as they were, and this add-on's own position and taxes."""
        ref = self.chart.ref
        goods, services, itbis, isr = (
            ref(xmlid) for xmlid in ("tax_18_purch", "tax_18_purch_serv", "ret_100_tax_person", "ret_15_income_person")
        )
        ref("tax_group_person_services_15").children_tax_ids = goods | itbis | isr
        for tax, classification in ((itbis, "itbis_withholding"), (isr, "isr_withholding")):
            tax.write({"l10n_do_tax_classification": classification, "price_include_override": False})
        flags = {"price_include_override": "tax_excluded", "is_base_affected": False}
        own_isr = isr.copy({"name": "ISR 15% en servicios profesionales al pagar", **flags})
        own_isr.l10n_do_tax_classification = "isr_withholding_professional"
        own_itbis = itbis.copy({"name": "ITBIS 100% en servicios profesionales al pagar", **flags})
        own_itbis.write(
            {
                "l10n_do_tax_classification": "itbis_withholding_professional",
                "l10n_do_fiscal_withholding_itbis_tax_id": services.id,
            }
        )
        position = self.env["account.fiscal.position"].create(
            {"name": "Servicios profesionales de persona física residente", "company_id": self.company.id}
        )
        group = self.env["account.tax"].create(
            {
                "name": "Servicios profesionales: retención al pagar",
                "amount_type": "group",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "children_tax_ids": [Command.set((services | own_itbis | own_isr).ids)],
                "fiscal_position_ids": [Command.set(position.ids)],
                "original_tax_ids": [Command.set((goods | services).ids)],
            }
        )
        self.env["ir.model.data"]._update_xmlids(
            [
                {"xml_id": self.chart.company_xmlid(xmlid, self.company), "record": record, "noupdate": True}
                for xmlid, record in (
                    ("l10n_do_fiscal_professional_position", position),
                    ("l10n_do_fiscal_professional_tax_group", group),
                    ("l10n_do_fiscal_wh_professional_itbis", own_itbis),
                    ("l10n_do_fiscal_wh_professional_isr", own_isr),
                )
            ]
        )
        return position, group, own_itbis | own_isr

    def test_the_upgrade_moves_professional_services_to_odoos_position_and_taxes(self):
        position, group, own_withholdings = self._chart_before_20_0_3_7_0()
        core_position, core_group, services, itbis, isr = (
            self.chart.ref(xmlid)
            for xmlid in (
                "position_person_services_15",
                "tax_group_person_services_15",
                "tax_18_purch_serv",
                "ret_100_tax_person",
                "ret_15_income_person",
            )
        )
        self.company.partner_id.write({"is_company": True, "l10n_do_fiscal_tax_regime": "ordinary"})
        supplier = self.env["res.partner"].create(
            {
                "name": "Ana Pérez",
                "vat": "00110000007",
                "country_id": self.env.ref("base.do").id,
                "l10n_do_fiscal_tax_regime": "ordinary",
                "property_account_position_id": position.id,
            }
        )
        product = self.env["product.product"].create(
            {"name": "Honorarios", "type": "service", "supplier_taxes_id": [Command.set(group.ids)]}
        )
        self.chart.ref("purchase").l10n_latam_use_documents = False
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": supplier.id,
                "invoice_date": "2026-10-02",
                "date": "2026-10-02",
                "invoice_line_ids": [Command.create({"product_id": product.id, "price_unit": 10000})],
            }
        )
        bill.action_post()
        self.assertEqual(bill.invoice_line_ids.tax_ids, group)
        self.assertEqual(bill.l10n_do_fiscal_withholding_target_amount_currency, 3300)

        load_script(file_path(PROFESSIONAL_SERVICES_MIGRATION), "post_migrate").migrate(self.env.cr, "20.0.3.6.0")

        self.assertEqual(core_group.children_tax_ids, services | itbis | isr)
        self.assertEqual(core_group.children_tax_ids._l10n_do_fiscal_professional_withholdings(), itbis | isr)
        self.assertEqual(itbis.l10n_do_fiscal_withholding_itbis_tax_id, services)
        self.assertEqual(supplier.property_account_position_id, core_position)
        self.assertEqual(product.supplier_taxes_id.filtered(lambda tax: tax.company_id == self.company), core_group)
        self.assertFalse(position.active or group.active)
        # The bill still to be paid keeps its taxes, and its payment withholds what it would have.
        self.assertEqual(own_withholdings.mapped("active"), [True, True])
        self.assertEqual(bill.invoice_line_ids.tax_ids, group)
        self.assertEqual(bill.l10n_do_fiscal_withholding_target_amount_currency, 3300)
        self.assertTrue(bill.l10n_do_fiscal_withholding_supported)

        bill.button_draft()
        bill.button_cancel()
        load_script(file_path(PROFESSIONAL_SERVICES_MIGRATION), "post_migrate").migrate(self.env.cr, "20.0.3.6.0")
        self.assertEqual(own_withholdings.mapped("active"), [False, False])
