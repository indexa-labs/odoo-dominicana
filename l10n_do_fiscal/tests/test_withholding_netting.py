import importlib.util
from pathlib import Path

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class DominicanWithholdingNettingTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Constructora Retenciones SRL",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        company.partner_id.write(
            {
                "is_company": True,
                "vat": "101850043",
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.purchase_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "purchase")], limit=1
        )
        cls.bank_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("l10n_do_payment_form", "=", "bank")], limit=1
        )
        cls.doc_b01 = cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B01")], limit=1
        )
        cls.doc_b04 = cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B04")], limit=1
        )
        cls.doc_e31 = cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E31")], limit=1
        )
        cls.corporate_supplier = cls.env["res.partner"].create(
            {
                "name": "Bufete Legal SRL",
                "is_company": True,
                "vat": "131000002",
                "country_id": cls.env.ref("base.do").id,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.individual_supplier = cls.env["res.partner"].create(
            {
                "name": "Ana Pérez",
                "is_company": False,
                "vat": "00112345673",
                "country_id": cls.env.ref("base.do").id,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.ncf_seq = 1

    def _next_ncf(self, prefix):
        number = f"{prefix}{self.ncf_seq:010d}" if prefix.startswith("E") else f"{prefix}{self.ncf_seq:08d}"
        self.__class__.ncf_seq += 1
        return number

    def _post_bill(self, partner, taxes, price_unit=1000.0, invoice_date="2026-08-10", doc_type=None):
        doc_type = doc_type or self.doc_b01
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.purchase_journal.id,
                "partner_id": partner.id,
                "invoice_date": invoice_date,
                "l10n_latam_document_type_id": doc_type.id,
                "l10n_latam_document_number": self._next_ncf(doc_type.doc_code_prefix),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Servicio",
                            "quantity": 1.0,
                            "price_unit": price_unit,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                ],
            }
        )
        bill.action_post()
        return bill

    def _post_credit_note(self, bill, taxes, price_unit=500.0, invoice_date="2026-08-12"):
        credit = self.env["account.move"].create(
            {
                "move_type": "in_refund",
                "journal_id": self.purchase_journal.id,
                "partner_id": bill.partner_id.id,
                "reversed_entry_id": bill.id,
                "invoice_date": invoice_date,
                "l10n_latam_document_type_id": self.doc_b04.id,
                "l10n_latam_document_number": self._next_ncf("B04"),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Descuento",
                            "quantity": 1.0,
                            "price_unit": price_unit,
                            "account_id": bill.invoice_line_ids[:1].account_id.id,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                ],
            }
        )
        credit.action_post()
        payables = (bill | credit).line_ids.filtered(lambda line: line.account_id.account_type == "liability_payable")
        payables.reconcile()
        return credit

    def _register_payment(self, moves, amount=None, payment_date="2026-08-20", withhold=None, group_payment=False):
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=moves.ids)
            .create({"journal_id": self.bank_journal.id, "payment_date": payment_date})
        )
        vals = {}
        if group_payment and wizard.can_group_payments:
            vals["group_payment"] = True
        if withhold is not None:
            vals["withhold"] = withhold
        if amount is not None:
            vals["amount"] = amount
        if vals:
            wizard.write(vals)
        return wizard._create_payments()

    def test_credit_note_nets_non_professional_30_and_100_percent_withholding(self):
        taxes_30 = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(self.corporate_supplier, taxes_30, price_unit=1000.0)
        self.assertEqual(bill.withholding_total_amount_currency, 54.0)

        credit = self._post_credit_note(bill, taxes_30, price_unit=500.0)
        self.assertEqual(bill.withholding_total_amount_currency, 27.0)
        self.assertEqual(bill.amount_residual, 590.0)
        self.assertEqual(credit.amount_residual, 0.0)
        self.assertEqual(credit.withholding_total_amount_currency, 27.0)
        self.assertEqual(credit.withholding_deducted_amount_currency, 27.0)
        self.assertEqual(credit.withholding_residual_amount_currency, 0.0)
        self.assertEqual(credit.withholding_net_residual_amount_currency, 0.0)

        payment = self._register_payment(bill, payment_date="2026-08-20")
        self.assertEqual(payment.withholding_amount, 27.0)
        self.assertEqual(payment.withholding_net_amount, 563.0)
        self.assertEqual(bill.amount_residual, 0.0)
        self.assertEqual(bill.withholding_residual_amount_currency, 0.0)
        self.assertEqual(credit.withholding_residual_amount_currency, 0.0)
        self.assertEqual(credit.withholding_net_residual_amount_currency, 0.0)

        taxes_100 = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_100_tax_security")
        sec_bill = self._post_bill(self.corporate_supplier, taxes_100, price_unit=1000.0)
        self._post_credit_note(sec_bill, taxes_100, price_unit=500.0)
        self.assertEqual(sec_bill.withholding_total_amount_currency, 90.0)

        sec_payment = self._register_payment(sec_bill, payment_date="2026-08-20")
        self.assertEqual(sec_payment.withholding_amount, 90.0)
        self.assertEqual(sec_bill.withholding_residual_amount_currency, 0.0)

    def test_unwithheld_partial_payment_then_full_settlement_withholds_full_target(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)

        # Partial payment with withhold_pay auto-defers withholding to final settlement.
        p1 = self._register_payment(bill, amount=590.0, payment_date="2026-08-15", withhold="withhold_pay")
        self.assertEqual(p1.withhold, "payment")
        self.assertEqual(p1.withholding_amount, 0.0)
        self.assertEqual(bill.amount_residual, 590.0)
        self.assertEqual(bill.withholding_residual_amount_currency, 54.0)

        p2 = self._register_payment(bill, amount=590.0, payment_date="2026-09-05", withhold="withhold_pay")
        self.assertEqual(p2.withholding_amount, 54.0)
        self.assertEqual(p2.withholding_net_amount, 536.0)
        self.assertEqual(bill.amount_residual, 0.0)
        self.assertEqual(bill.withholding_residual_amount_currency, 0.0)

    def test_credit_note_plus_partial_payment_plus_final_settlement_and_residual_guard(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)
        self._post_credit_note(bill, taxes, price_unit=500.0)

        # Partial payment leaving less than remaining withholding (27.0) is refused.
        with self.assertRaises(UserError):
            self._register_payment(bill, amount=570.0, payment_date="2026-08-15", withhold="payment")
        with self.assertRaises(UserError):
            self._register_payment(bill, amount=570.0, payment_date="2026-08-15", withhold="withhold_pay")

        p1 = self._register_payment(bill, amount=295.0, payment_date="2026-08-15", withhold="payment")
        self.assertEqual(p1.withholding_amount, 0.0)

        p2 = self._register_payment(bill, amount=295.0, payment_date="2026-08-20", withhold="withhold_pay")
        self.assertEqual(p2.withholding_amount, 27.0)
        self.assertEqual(bill.amount_residual, 0.0)
        self.assertEqual(bill.withholding_residual_amount_currency, 0.0)

    def test_multi_bill_ungrouped_payment_refuses_silent_zero_withholding(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill_1 = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)
        bill_2 = self._post_bill(self.corporate_supplier, taxes, price_unit=2000.0)

        with self.assertRaises(UserError):
            self._register_payment(bill_1 | bill_2, payment_date="2026-08-20", group_payment=False)

        grouped = self._register_payment(bill_1 | bill_2, payment_date="2026-08-20", group_payment=True)
        self.assertEqual(grouped.withholding_amount, 162.0)
        self.assertEqual((bill_1.amount_residual, bill_2.amount_residual), (0.0, 0.0))

    def test_ley_30_26_professional_15_percent_keys_on_payment_date(self):
        prof_group = self.chart.ref("tax_group_person_services_15")
        bill = self._post_bill(
            self.individual_supplier,
            prof_group,
            price_unit=1000.0,
            invoice_date="2026-06-20",
        )
        self.assertTrue(bill.l10n_do_fiscal_withholding_supported)
        self.assertEqual(bill.l10n_do_fiscal_withholding_target_amount_currency, 330.0)

        with self.assertRaises(UserError):
            self._register_payment(bill, payment_date="2026-06-25", withhold="withhold_pay")

        payment = self._register_payment(bill, payment_date="2026-07-10", withhold="withhold_pay")
        self.assertEqual(payment.withholding_amount, 330.0)
        self.assertEqual(bill.amount_residual, 0.0)

    def test_ng0226_flag_presets_and_payment_date_evaluation(self):
        self.assertTrue(self.chart.ref("ret_30_tax_moral").l10n_do_exempt_ng0226)
        self.assertTrue(self.chart.ref("ret_100_tax_security").l10n_do_exempt_ng0226)
        for xmlid in ("ret_100_tax_nonprofit", "ret_100_tax_person", "ret_15_income_person"):
            self.assertFalse(self.chart.ref(xmlid).l10n_do_exempt_ng0226)
        for xmlid in ("ret_75_tax_nonformal", "ret_100_tax_nonformal", "ret_2_income_person", "ret_3_income_person"):
            tax = self.chart.ref(xmlid, raise_if_not_found=False)
            if tax:
                self.assertFalse(tax.l10n_do_exempt_ng0226)

        taxes_30 = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        # E31 bill dated before Sep 16, paid before Sep 16 -> still withheld.
        bill_before = self._post_bill(
            self.corporate_supplier, taxes_30, invoice_date="2026-09-10", doc_type=self.doc_e31
        )
        p_before = self._register_payment(bill_before, payment_date="2026-09-15")
        self.assertEqual(p_before.withholding_amount, 54.0)

        # E31 bill dated before Sep 16, paid on Sep 16 -> exempt even without supplier directory flag.
        self.assertFalse(self.corporate_supplier.l10n_do_dgii_electronic_issuer)
        bill_after = self._post_bill(
            self.corporate_supplier, taxes_30, invoice_date="2026-09-10", doc_type=self.doc_e31
        )
        p_after = self._register_payment(bill_after, payment_date="2026-09-16")
        self.assertEqual(p_after.withholding_amount, 0.0)
        self.assertEqual(bill_after.amount_residual, 0.0)

        # NG 07-09 security services E31 paid after Sep 16 -> exempt.
        taxes_sec = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_100_tax_security")
        bill_sec = self._post_bill(self.corporate_supplier, taxes_sec, invoice_date="2026-09-10", doc_type=self.doc_e31)
        p_sec = self._register_payment(bill_sec, payment_date="2026-09-20")
        self.assertEqual(p_sec.withholding_amount, 0.0)

        # Spared: B01 corporate, RST corporate, and NG 01-11 nonprofit still withhold after Sep 16.
        bill_b01 = self._post_bill(self.corporate_supplier, taxes_30, invoice_date="2026-09-18", doc_type=self.doc_b01)
        self.assertEqual(self._register_payment(bill_b01, payment_date="2026-09-20").withholding_amount, 54.0)

        rst_supplier = self.env["res.partner"].create(
            {
                "name": "Servicios RST SRL",
                "is_company": True,
                "vat": "131000012",
                "country_id": self.env.ref("base.do").id,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        taxes_rst = self.chart.ref("tax_18_purch_serv") | ret_nonformal
        bill_rst = self._post_bill(rst_supplier, taxes_rst, invoice_date="2026-09-18", doc_type=self.doc_e31)
        self.assertEqual(self._register_payment(bill_rst, payment_date="2026-09-20").withholding_amount, 180.0)

        taxes_np = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_100_tax_nonprofit")
        bill_np = self._post_bill(self.corporate_supplier, taxes_np, invoice_date="2026-09-18", doc_type=self.doc_e31)
        self.assertEqual(self._register_payment(bill_np, payment_date="2026-09-20").withholding_amount, 180.0)

    def test_foreign_isr_taxes_have_no_domestic_606_isr_type(self):
        remittance = self.chart.ref("ret_27_income_remittance")
        self.assertFalse(remittance.l10n_do_isr_type)
        royalties = self.chart.ref("ret_15_income_foreign_royalties_technology", raise_if_not_found=False)
        if royalties:
            self.assertFalse(royalties.l10n_do_isr_type)

        # Simulate an existing DO company predating the update.
        remittance.l10n_do_isr_type = "3"
        moral = self.chart.ref("ret_30_tax_moral")
        moral.l10n_do_exempt_ng0226 = False
        self.env["account.chart.template"]._l10n_do_fiscal_update_existing_companies()
        self.assertFalse(remittance.l10n_do_isr_type)
        self.assertTrue(moral.l10n_do_exempt_ng0226)

    def test_payment_register_form_preview_clears_and_restores_withholding_on_partial_toggle(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)

        with Form(
            self.env["account.payment.register"].with_context(active_model="account.move", active_ids=bill.ids)
        ) as form:
            form.journal_id = self.bank_journal
            form.payment_date = "2026-08-20"
            self.assertEqual(form.withhold, "withhold_pay")
            self.assertEqual(len(form.withholding_line_ids), 1)
            self.assertEqual(form.withholding_net_amount, 1126.0)

            form.amount = 590.0
            self.assertEqual(len(form.withholding_line_ids), 0)
            self.assertEqual(form.withholding_net_amount, 590.0)

            form.amount = 1180.0
            self.assertEqual(len(form.withholding_line_ids), 1)
            self.assertEqual(form.withholding_net_amount, 1126.0)

    def test_professional_withholding_pre_bill_payment_date_raises_dedicated_date_error(self):
        prof_group = self.chart.ref("tax_group_person_services_15")
        bill = self._post_bill(
            self.individual_supplier,
            prof_group,
            price_unit=1000.0,
            invoice_date="2026-08-10",
        )
        with self.assertRaisesRegex(
            UserError,
            "cannot be earlier than the bill or credit-note accounting date",
        ):
            self._register_payment(bill, payment_date="2026-08-05", withhold="withhold_pay")

    def test_grouped_partial_payment_refused_when_withholding_due(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill_1 = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)
        bill_2 = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)

        with self.assertRaisesRegex(UserError, "Pay the bills separately"):
            self._register_payment(
                bill_1 | bill_2,
                amount=1180.0,
                payment_date="2026-08-20",
                withhold="withhold_pay",
                group_payment=True,
            )

    def test_bill_plus_unlinked_vendor_credit_withholds_properly(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)
        unlinked_credit = self.env["account.move"].create(
            {
                "move_type": "in_refund",
                "journal_id": self.purchase_journal.id,
                "partner_id": self.corporate_supplier.id,
                "invoice_date": "2026-08-12",
                "l10n_latam_document_type_id": self.doc_b04.id,
                "l10n_latam_document_number": self._next_ncf("B04"),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Nota de crédito independiente",
                            "quantity": 1.0,
                            "price_unit": 500.0,
                            "tax_ids": [Command.set(self.chart.ref("tax_18_purch_serv").ids)],
                        }
                    )
                ],
            }
        )
        unlinked_credit.action_post()

        payment = self._register_payment(
            bill | unlinked_credit,
            payment_date="2026-08-20",
            group_payment=True,
        )
        self.assertEqual(payment.withholding_amount, 54.0)
        self.assertEqual(payment.withholding_net_amount, 536.0)
        self.assertEqual((bill.amount_residual, unlinked_credit.amount_residual), (0.0, 0.0))

    def test_usd_bill_paid_in_eur_succeeds_at_default_amount(self):
        usd = self.env.ref("base.USD")
        eur = self.env.ref("base.EUR")
        (usd | eur).active = True
        self.env["res.currency.rate"].create(
            [
                {"currency_id": usd.id, "company_id": self.company.id, "name": "2026-08-01", "company_rate": 1 / 60.0},
                {"currency_id": eur.id, "company_id": self.company.id, "name": "2026-08-01", "company_rate": 1 / 65.0},
            ]
        )
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.purchase_journal.id,
                "partner_id": self.corporate_supplier.id,
                "currency_id": usd.id,
                "invoice_date": "2026-08-10",
                "l10n_latam_document_type_id": self.doc_b01.id,
                "l10n_latam_document_number": self._next_ncf("B01"),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Consultoría USD",
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                ],
            }
        )
        bill.action_post()

        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=bill.ids)
            .create({"journal_id": self.bank_journal.id, "payment_date": "2026-08-20", "currency_id": eur.id})
        )
        payment = wizard._create_payments()
        self.assertGreater(payment.withholding_amount, 0.0)
        self.assertEqual(bill.amount_residual, 0.0)

    def test_ng0226_exempt_bill_shows_zero_withhold_due_and_full_net_due_before_and_after_payment(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(
            self.corporate_supplier, taxes, price_unit=1000.0, invoice_date="2026-09-20", doc_type=self.doc_e31
        )
        self.assertEqual(bill.withholding_total_amount_currency, 0.0)
        self.assertEqual(bill.withholding_residual_amount_currency, 0.0)
        self.assertEqual(bill.withholding_net_residual_amount_currency, 1180.0)

        payment = self._register_payment(bill, payment_date="2026-09-25")
        self.assertEqual(payment.withholding_amount, 0.0)
        self.assertEqual(bill.amount_residual, 0.0)
        self.assertEqual(bill.withholding_residual_amount_currency, 0.0)
        self.assertEqual(bill.withholding_net_residual_amount_currency, 0.0)

    def test_payment_only_at_full_amount_directs_user_to_withhold_and_pay(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)
        with self.assertRaisesRegex(UserError, "Choose Withhold and Pay"):
            self._register_payment(bill, amount=1180.0, payment_date="2026-08-20", withhold="payment")

    def test_grouped_payment_of_b01_and_exempt_e31_withholds_only_b01(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill_b01 = self._post_bill(
            self.corporate_supplier, taxes, price_unit=1000.0, invoice_date="2026-09-20", doc_type=self.doc_b01
        )
        bill_e31 = self._post_bill(
            self.corporate_supplier, taxes, price_unit=1000.0, invoice_date="2026-09-20", doc_type=self.doc_e31
        )

        payment = self._register_payment(
            bill_b01 | bill_e31,
            payment_date="2026-09-25",
            group_payment=True,
        )
        self.assertEqual(payment.withholding_amount, 54.0)
        self.assertEqual(payment.withholding_net_amount, 2306.0)
        self.assertEqual((bill_b01.amount_residual, bill_e31.amount_residual), (0.0, 0.0))

    def test_payment_only_write_off_and_grouped_withhold_only_are_refused(self):
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill_1 = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)
        bill_2 = self._post_bill(self.corporate_supplier, taxes, price_unit=1000.0)

        # Payment Only write-off settling a bill with withholding due to 0.00 is refused.
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=bill_1.ids)
            .create(
                {
                    "journal_id": self.bank_journal.id,
                    "payment_date": "2026-08-20",
                    "withhold": "payment",
                    "amount": 1126.0,
                    "payment_difference_handling": "reconcile",
                    "writeoff_account_id": self.company.withholding_tax_base_account_id.id,
                }
            )
        )
        with self.assertRaisesRegex(UserError, "write-off"):
            wizard._create_payments()

        # Grouped Withhold Only on multiple bills with withholding due is refused.
        grouped_wh = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=(bill_1 | bill_2).ids)
            .create(
                {
                    "journal_id": self.bank_journal.id,
                    "payment_date": "2026-08-20",
                    "group_payment": True,
                    "withhold": "withhold",
                }
            )
        )
        with self.assertRaisesRegex(UserError, "Grouped Withhold Only"):
            grouped_wh._create_payments()

    def test_credit_note_partial_and_customer_reconciliation_clear_withholding_residuals(self):
        taxes_30 = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill_1 = self._post_bill(self.corporate_supplier, taxes_30, price_unit=500.0)
        bill_2 = self._post_bill(self.corporate_supplier, taxes_30, price_unit=500.0)
        credit = self._post_credit_note(bill_1, taxes_30, price_unit=1000.0)

        # Applying 590.0 of a 1,180.0 credit leaves half the credit's withholding residual.
        self.assertEqual(credit.amount_residual, 590.0)
        self.assertEqual(credit.withholding_total_amount_currency, 54.0)
        self.assertEqual(credit.withholding_deducted_amount_currency, 27.0)
        self.assertEqual(credit.withholding_residual_amount_currency, 27.0)
        self.assertEqual(credit.withholding_net_residual_amount_currency, 563.0)

        (
            (bill_2 | credit).line_ids.filtered(lambda line: line.account_id.account_type == "liability_payable")
        ).reconcile()
        self.assertEqual(credit.amount_residual, 0.0)
        self.assertEqual(credit.withholding_deducted_amount_currency, 54.0)
        self.assertEqual(credit.withholding_residual_amount_currency, 0.0)
        self.assertEqual(credit.withholding_net_residual_amount_currency, 0.0)

        # Customer credit note (out_refund) reconciled against an out_invoice clears its residual too.
        sale_journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "sale")], limit=1
        )
        sale_journal.l10n_latam_use_documents = False
        b15 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B15")], limit=1
        )
        gov_taxes = self.chart.ref("tax_18_sale") | self.chart.ref("ret_5_income_gov")
        customer = self.env["res.partner"].create(
            {
                "name": "Ministerio Prueba",
                "is_company": True,
                "vat": "401000016",
                "country_id": self.env.ref("base.do").id,
            }
        )
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": sale_journal.id,
                "partner_id": customer.id,
                "invoice_date": "2026-08-10",
                "l10n_latam_document_type_id": b15.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Servicio gubernamental",
                            "quantity": 1.0,
                            "price_unit": 1000.0,
                            "tax_ids": [Command.set(gov_taxes.ids)],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        cust_credit = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "journal_id": sale_journal.id,
                "partner_id": customer.id,
                "reversed_entry_id": invoice.id,
                "invoice_date": "2026-08-12",
                "l10n_latam_document_type_id": self.doc_b04.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Descuento gubernamental",
                            "quantity": 1.0,
                            "price_unit": 400.0,
                            "account_id": invoice.invoice_line_ids[:1].account_id.id,
                            "tax_ids": [Command.set(gov_taxes.ids)],
                        }
                    )
                ],
            }
        )
        cust_credit.action_post()
        (
            (invoice | cust_credit).line_ids.filtered(lambda line: line.account_id.account_type == "asset_receivable")
        ).reconcile()
        self.assertEqual(cust_credit.amount_residual, 0.0)
        self.assertEqual(cust_credit.withholding_total_amount_currency, 20.0)
        self.assertEqual(cust_credit.withholding_deducted_amount_currency, 20.0)
        self.assertEqual(cust_credit.withholding_residual_amount_currency, 0.0)
        self.assertEqual(cust_credit.withholding_net_residual_amount_currency, 0.0)

    def test_post_migrate_20_0_5_0_1_backfills_credit_note_withholding_deducted(self):
        taxes_30 = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill = self._post_bill(self.corporate_supplier, taxes_30, price_unit=1000.0)
        credit = self._post_credit_note(bill, taxes_30, price_unit=500.0)
        self.env.flush_all()

        self.env.cr.execute(
            "UPDATE account_move SET withholding_deducted_amount_currency = 0.0 WHERE id = %s",
            (credit.id,),
        )
        credit.invalidate_recordset(
            [
                "withholding_deducted_amount_currency",
                "withholding_residual_amount_currency",
                "withholding_net_residual_amount_currency",
            ]
        )
        self.assertEqual(credit.withholding_residual_amount_currency, 27.0)
        self.assertEqual(credit.withholding_net_residual_amount_currency, -27.0)

        migration_path = Path(__file__).resolve().parents[1] / "migrations" / "20.0.5.0.1" / "post-migrate.py"
        spec = importlib.util.spec_from_file_location("l10n_do_fiscal_post_migrate_20_0_5_0_1", migration_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, "20.0.5.0.0")

        self.env.invalidate_all()
        self.env.cr.execute(
            "SELECT withholding_deducted_amount_currency FROM account_move WHERE id = %s",
            (credit.id,),
        )
        self.assertEqual(float(self.env.cr.fetchone()[0]), 27.0)
        self.assertEqual(credit.withholding_deducted_amount_currency, 27.0)
        self.assertEqual(credit.withholding_residual_amount_currency, 0.0)
        self.assertEqual(credit.withholding_net_residual_amount_currency, 0.0)
