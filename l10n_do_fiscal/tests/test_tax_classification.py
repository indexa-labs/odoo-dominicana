from odoo import Command
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import SQL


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
        self.assertEqual(draft.fiscal_position_id, legal_services)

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
        self.assertEqual(bills["E31"].fiscal_position_id, legal_services)
        self.assertEqual(bills["E31"].withholding_total_amount_currency, 0.0)
        self.assertEqual(bills["B01"].fiscal_position_id, legal_services)
        self.assertEqual(bills["B01"].invoice_line_ids.tax_ids, self.chart.ref("tax_group_moral_services"))
        self.assertEqual(bills["B01"].withholding_total_amount_currency, 54.0)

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
                            "tax_ids": [Command.set(self._comprobante_de_compras_group().ids)],
                        }
                    )
                ],
            }
        )
        self.assertEqual((bill.amount_total, bill.withholding_total_amount_currency), (1180, 180))
        self.assertFalse(self.chart.ref("ret_75_tax_nonformal_sale").active)
        withholding = self._comprobante_de_compras_group().children_tax_ids.filtered("is_withholding_tax")
        self.assertRecordValues(
            withholding,
            [{"amount": -18.0, "type_tax_use": "purchase", "l10n_do_tax_classification": "itbis_withholding"}],
        )

    def _comprobante_de_compras_group(self):
        # Odoo 20.0 withholds 100% under new XML IDs from odoo/odoo@89ffcfcac; this add-on does it on older revisions.
        return self.chart.ref("tax_group_nonformal_100", raise_if_not_found=False) or self.chart.ref(
            "tax_group_nonformal"
        )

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
            form.amount = 500
            self.assertEqual(len(form.withholding_line_ids), 0)
            self.assertEqual(form.withholding_net_amount, 500)
            form.amount = 1180
        self.assertEqual(
            register.payment_method_line_id.payment_account_id,
            self.chart.ref("account_journal_payment_credit_account_id"),
        )
        self.assertEqual(sum(register.withholding_line_ids.mapped("amount")), 54)
        self.assertEqual(register.withholding_net_amount, 1126)


@tagged("post_install", "-at_install")
class DominicanSpanishTests(TransactionCase):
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

        # A company whose chart predates the install has them only in English until the install hook runs.
        self.env.flush_all()
        self.env.cr.execute(
            SQL(
                "UPDATE account_tax SET invoice_label = jsonb_build_object('en_US', invoice_label->>'en_US') "
                "WHERE id IN %s",
                tuple(taxes.ids),
            )
        )
        self.assertEqual(labels(), ["18% ITBIS Sales", "18% ITBIS Purchases"])
        self.env["account.chart.template"]._l10n_do_fiscal_update_existing_companies()
        self.assertEqual(labels(), ["18% ITBIS Ventas", "18% ITBIS Compras"])
