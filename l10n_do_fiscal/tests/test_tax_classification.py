from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import SQL, convert_file


@tagged("post_install", "-at_install")
class DominicanTaxClassificationTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Ferretería Clasificada",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)

    def _payment_withholding(self, classification, **values):
        return self.env["account.tax"].create(
            {
                "name": f"Payment {classification}",
                "amount_type": "percent",
                "amount": -15,
                "type_tax_use": "purchase",
                "is_withholding_tax": True,
                "price_include_override": "tax_excluded",
                "is_base_affected": False,
                "l10n_do_isr_type": "2",
                "company_id": self.company.id,
                "l10n_do_tax_classification": classification,
                **values,
            }
        )

    def test_chart_taxes_receive_one_dgii_classification(self):
        expected = {
            "tax_18_sale": ("itbis_18", False),
            "tax_0_sale_itbis": ("zero_rated", False),
            "tax_tip_sale": ("legal_tip", False),
            "ret_100_tax_person": ("itbis_withholding", True),
            "ret_15_income_person": ("isr_withholding", True),
            "ret_3_income_article_70": ("isr_withholding", True),
            "ret_15_income_foreign_royalties_technology": ("isr_withholding", True),
            "l10n_do_fiscal_wh_professional_itbis": ("itbis_withholding_professional", True),
            "l10n_do_fiscal_wh_professional_isr": ("isr_withholding_professional", True),
        }
        for xmlid, (classification, at_payment) in expected.items():
            tax = self.chart.ref(xmlid)
            with self.subTest(tax=xmlid):
                self.assertEqual(tax.l10n_do_tax_classification, classification)
                self.assertEqual(tax.is_withholding_tax, at_payment)
        professional_itbis = self.chart.ref("l10n_do_fiscal_wh_professional_itbis")
        self.assertEqual(
            professional_itbis.l10n_do_fiscal_withholding_itbis_tax_id, self.chart.ref("tax_18_purch_serv")
        )
        # A copy keeps the billed ITBIS that its classification requires.
        self.assertEqual(
            professional_itbis.copy().l10n_do_fiscal_withholding_itbis_tax_id, self.chart.ref("tax_18_purch_serv")
        )

    def test_a_chart_withholding_can_be_withheld_at_payment(self):
        for xmlid in ("ret_30_tax_moral", "ret_15_income_rent", "ret_100_tax_person"):
            with self.subTest(tax=xmlid):
                tax = self.chart.ref(xmlid)
                tax.is_withholding_tax = True
                self.assertFalse(tax._l10n_do_fiscal_professional_withholdings())

    def test_the_presets_leave_a_differently_configured_tax_alone(self):
        rent = self.chart.ref("ret_15_income_rent")
        rent.write({"l10n_do_tax_classification": False, "is_withholding_tax": True})
        purchase_itbis = self.chart.ref("tax_18_purch")
        purchase_itbis.write({"l10n_do_tax_classification": False, "is_withholding_tax": True, "amount": -18})
        professional_isr = self.chart.ref("l10n_do_fiscal_wh_professional_isr")
        professional_isr.write({"l10n_do_tax_classification": False, "amount": -10})
        self.company._l10n_do_fiscal_preset_tax_metadata()
        self.chart._l10n_do_fiscal_preset_withholding_roles()
        self.assertEqual(rent.l10n_do_tax_classification, "isr_withholding")
        self.assertFalse(purchase_itbis.l10n_do_tax_classification)
        self.assertFalse(professional_isr.l10n_do_tax_classification)

    def test_a_tax_withheld_at_payment_is_only_a_withholding(self):
        with self.assertRaisesRegex(ValidationError, "needs a withholding DGII classification"):
            self._payment_withholding("exempt")

    def test_a_sale_tax_is_not_a_withholding(self):
        with self.assertRaisesRegex(ValidationError, "Withholding taxes on sales"):
            self.chart.ref("tax_18_sale").copy({"amount": -18, "l10n_do_tax_classification": "itbis_withholding"})

    def test_a_professional_withholding_keeps_the_professional_rules(self):
        with self.assertRaisesRegex(ValidationError, "professional-services withholding"):
            self._payment_withholding("isr_withholding_professional", l10n_do_isr_type="1")
        with self.assertRaisesRegex(ValidationError, "professional-services withholding"):
            self._payment_withholding("itbis_withholding_professional", amount=-18, l10n_do_isr_type=False)
        with self.assertRaisesRegex(ValidationError, "professional-services withholding"):
            self._payment_withholding("isr_withholding_professional", is_withholding_tax=False)
        itbis = self._payment_withholding(
            "itbis_withholding_professional",
            amount=-18,
            l10n_do_isr_type=False,
            l10n_do_fiscal_withholding_itbis_tax_id=self.chart.ref("tax_18_purch_serv").id,
        )
        # An ordinary ITBIS withholding settles no billed ITBIS.
        itbis.l10n_do_tax_classification = "itbis_withholding"
        self.assertFalse(itbis.l10n_do_fiscal_withholding_itbis_tax_id)

    def test_a_withholding_used_on_a_posted_bill_keeps_its_classification(self):
        withholding = self.chart.ref("l10n_do_fiscal_wh_professional_isr")
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        journal.l10n_latam_use_documents = False
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Abogada"}).id,
                "invoice_date": "2026-07-15",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Honorarios",
                            "quantity": 1,
                            "price_unit": 1000,
                            "tax_ids": [Command.set((self.chart.ref("tax_18_purch_serv") | withholding).ids)],
                        }
                    )
                ],
            }
        )
        bill.action_post()
        with self.assertRaisesRegex(ValidationError, "used on a posted bill"):
            withholding.l10n_do_tax_classification = "isr_withholding"

    def test_a_company_issuing_e_cf_is_not_withheld_under_norma_02_05_on_its_e_cf(self):
        legal_services = self.chart.ref("position_service_moral")
        supplier = self.env["res.partner"].create(
            {
                "name": "Consultora SRL",
                "vat": "101010101",
                "country_id": self.env.ref("base.do").id,
                "property_account_position_id": legal_services.id,
            }
        )
        e31, b01 = (
            self.env["l10n_latam.document.type"].search(
                [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", prefix)]
            )
            for prefix in ("E31", "B01")
        )
        bill = self.env["account.move"].create(
            {"move_type": "in_invoice", "partner_id": supplier.id, "l10n_latam_document_type_id": e31.id}
        )
        self.assertEqual(bill.fiscal_position_id, legal_services)

        supplier.l10n_do_dgii_electronic_issuer = True
        self.assertFalse(bill.fiscal_position_id)
        bill.l10n_latam_document_type_id = b01
        self.assertEqual(bill.fiscal_position_id, legal_services)

    def test_a_posted_bill_keeps_its_position_when_its_supplier_starts_issuing_e_cf(self):
        legal_services = self.chart.ref("position_service_moral")
        supplier = self.env["res.partner"].create(
            {
                "name": "Consultora SRL",
                "vat": "101010101",
                "country_id": self.env.ref("base.do").id,
                "property_account_position_id": legal_services.id,
            }
        )
        e31 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E31")]
        )
        posted, draft = (
            self.env["account.move"].create(
                {
                    "move_type": "in_invoice",
                    "partner_id": supplier.id,
                    "invoice_date": "2026-10-15",
                    "l10n_latam_document_type_id": e31.id,
                    "l10n_latam_document_number": number,
                    "invoice_line_ids": [Command.create({"name": "Asesoría legal", "price_unit": 1000})],
                }
            )
            for number in ("E310000000001", "E310000000002")
        )
        posted.action_post()

        supplier.l10n_do_dgii_electronic_issuer = True
        self.assertEqual(posted.fiscal_position_id, legal_services)
        self.assertFalse(draft.fiscal_position_id)

    def test_a_bill_is_created_with_its_norma_02_2026_position_and_taxes(self):
        self.assertTrue(self.env["account.move"]._fields["fiscal_position_id"].precompute)
        legal_services = self.chart.ref("position_service_moral")
        itbis = self.chart.ref("tax_18_purch")
        supplier = self.env["res.partner"].create(
            {
                "name": "Bufete Electrónico SRL",
                "vat": "101010101",
                "country_id": self.env.ref("base.do").id,
                "property_account_position_id": legal_services.id,
                "l10n_do_dgii_electronic_issuer": True,
            }
        )
        product = self.env["product.product"].create({"name": "Asesoría legal", "supplier_taxes_id": itbis.ids})
        bills = {
            prefix: self.env["account.move"].create(
                {
                    "move_type": "in_invoice",
                    "partner_id": supplier.id,
                    "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]
                    .search([("country_id.code", "=", "DO"), ("doc_code_prefix", "=", prefix)])
                    .id,
                    "invoice_line_ids": [Command.create({"product_id": product.id, "price_unit": 1000})],
                }
            )
            for prefix in ("E31", "B01")
        }
        self.assertFalse(bills["E31"].fiscal_position_id)
        self.assertEqual(bills["E31"].invoice_line_ids.tax_ids, itbis)
        self.assertEqual(bills["B01"].fiscal_position_id, legal_services)
        self.assertEqual(bills["B01"].invoice_line_ids.tax_ids, self.chart.ref("tax_group_moral_services"))

    def test_the_chart_keeps_current_liabilities_current_and_trade_accounts_for_trade(self):
        types = {
            code: self.chart.ref(f"l10n_do_{code}").account_type
            for code in ("21030101", "21030501", "21010100", "21010600", "21021000", "21010200", "11030204", "11030201")
        }
        self.assertEqual(
            types,
            {
                "21030101": "liability_current",  # ITBIS on sales
                "21030501": "liability_current",  # ISR payable
                "21010100": "liability_current",  # bank loans
                "21010600": "liability_current",  # payroll
                "21021000": "liability_current",  # INFOTEP
                "21010200": "liability_payable",  # local suppliers
                "11030204": "asset_current",  # shareholders
                "11030201": "asset_receivable",  # customers
            },
        )

    def test_a_comprobante_de_compras_withholds_all_the_itbis(self):
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        journal.l10n_latam_use_documents = False
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Vendedor de frutas"}).id,
                "invoice_date": "2026-10-15",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Frutas",
                            "quantity": 1,
                            "price_unit": 1000,
                            "tax_ids": [Command.set(self.chart.ref("tax_group_nonformal").ids)],
                        }
                    )
                ],
            }
        )
        self.assertEqual((bill.amount_total, bill.withholding_total_amount_currency), (1180, 180))
        self.assertFalse(self.chart.ref("ret_75_tax_nonformal_sale").active)

    def test_non_deductible_itbis_goes_to_the_account_of_what_was_bought(self):
        office = self.env["account.account"].search(
            [("company_ids", "in", self.company.id), ("account_type", "=", "expense")], limit=1
        )
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        journal.l10n_latam_use_documents = False
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Papelería"}).id,
                "invoice_date": "2026-10-15",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Papel",
                            "quantity": 1,
                            "price_unit": 1000,
                            "account_id": office.id,
                            "tax_ids": [Command.set(self.chart.ref("tax_18_serv_cost").ids)],
                        }
                    )
                ],
            }
        )
        [tax_line] = bill.line_ids.filtered("tax_line_id")
        self.assertEqual((tax_line.account_id, tax_line.balance), (office, 180))

    def test_a_supplier_withholding_is_taken_whole_at_payment_not_on_the_bill(self):
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        journal.l10n_latam_use_documents = False
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Consultora"}).id,
                "invoice_date": "2026-10-15",
                "invoice_line_ids": [
                    Command.create(
                        {"name": "Consultoría", "quantity": 1, "price_unit": 1000, "tax_ids": [Command.set(taxes.ids)]}
                    )
                ],
            }
        )
        bill.action_post()
        self.assertEqual((bill.amount_total, bill.withholding_total_amount_currency), (1180, 54))

        register = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=bill.ids)
            .create({})
        )
        with Form(register) as form:
            form.withhold = "withhold_pay"
            form.withholding_outstanding_account_id = self.chart.ref("l10n_do_21030201")
            form.amount = 500
        self.assertEqual(sum(register.withholding_line_ids.mapped("amount")), 54)


@tagged("post_install", "-at_install")
class DominicanSpanishTests(TransactionCase):
    def test_the_606_fields_of_l10n_do_read_in_spanish(self):
        self.env["res.lang"]._activate_lang("es_DO")
        self.env["ir.module.module"]._load_module_terms(["l10n_do_fiscal"], ["es_DO"], overwrite=True)
        bill = self.env["account.move"].with_context(lang="es_DO").fields_get(["l10n_do_payment_type"])
        self.assertEqual(bill["l10n_do_payment_type"]["string"], "Forma de pago")
        self.assertIn(("2", "2 - Cheques/Transferencias/Depósito"), bill["l10n_do_payment_type"]["selection"])

    def test_invoices_and_bills_print_the_itbis_in_spanish(self):
        self.env["res.lang"]._activate_lang("es_DO")
        self.env.ref("base.DOP").active = True
        company = self.env["res.company"].create(
            {"name": "Colmado", "country_id": self.env.ref("base.do").id, "currency_id": self.env.ref("base.DOP").id}
        )
        self.env.user.company_ids |= company
        self.env["account.chart.template"].try_loading("do", company, install_demo=False)
        chart = self.env["account.chart.template"].with_company(company)
        taxes = chart.ref("tax_18_sale") | chart.ref("tax_18_purch")

        def labels():
            taxes.invalidate_recordset(["invoice_label"])
            return taxes.with_context(lang="es_DO").mapped("invoice_label")

        self.assertEqual(labels(), ["18% ITBIS Ventas", "18% ITBIS Compras"])

        # A company set up before this version has them only in English until the add-on is upgraded.
        self.env.flush_all()
        self.env.cr.execute(
            SQL(
                "UPDATE account_tax SET invoice_label = jsonb_build_object('en_US', invoice_label->>'en_US') "
                "WHERE id IN %s",
                tuple(taxes.ids),
            )
        )
        self.assertEqual(labels(), ["18% ITBIS Sales", "18% ITBIS Purchases"])
        convert_file(self.env, "l10n_do_fiscal", "data/account_chart_template_data.xml", {}, mode="update")
        self.assertEqual(labels(), ["18% ITBIS Ventas", "18% ITBIS Compras"])
