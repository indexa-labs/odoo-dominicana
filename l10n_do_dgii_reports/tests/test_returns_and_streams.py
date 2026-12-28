# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import record_ecf_only_date
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

VALID_RNC_ANCHOR = "131793916"
VALID_RNC_SUPPLIER = "133662574"
VALID_RNC_CUSTOMER = "131793916"


def _valid_cedula(stem_10="0011234567"):
    weights = (1, 2, 1, 2, 1, 2, 1, 2, 1, 2)
    total = 0
    for digit, weight in zip(stem_10, weights, strict=True):
        prod = int(digit) * weight
        total += prod // 10 + prod % 10
    check = (10 - (total % 10)) % 10
    return f"{stem_10}{check}"


@tagged("post_install", "-at_install")
class TestReturnsAndStreams(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        cls.do_country = cls.env.ref("base.do")
        cls.us_country = cls.env.ref("base.us")
        cls.es_country = cls.env.ref("base.es")
        cls.dop = cls.env.ref("base.DOP")

        cls.company = cls.env["res.company"].create(
            {
                "name": "Streams Anchor SRL",
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
                "vat": VALID_RNC_ANCHOR,
            }
        )
        cls.branch = cls.env["res.company"].create(
            {
                "name": "Streams Branch Norte",
                "parent_id": cls.company.id,
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
            }
        )
        cls.env.user.company_ids |= cls.company | cls.branch
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)
        cls.env["account.chart.template"].try_loading("do", cls.branch, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=(cls.company | cls.branch).ids))
        cls.company = cls.company.with_env(cls.env)
        cls.branch = cls.branch.with_env(cls.env)
        cls.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        record_ecf_only_date(cls.company)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)

        cls.streams = cls.env["l10n_do_dgii_reports.event.streams"]
        cls.evaluator = cls.env["l10n_do_dgii_reports.report.evaluator"]
        cls.Declaration = cls.env["l10n_do_dgii_reports.declaration"].with_company(cls.company)

        cls.doc_b01 = cls._doc_type("B01")
        cls.doc_b02 = cls._doc_type("B02")
        cls.doc_b04 = cls._doc_type("B04")
        cls.doc_b11 = cls._doc_type("B11")
        cls.doc_b17 = cls._doc_type("B17")
        cls.doc_e31 = cls._doc_type("E31")
        cls.doc_e32 = cls._doc_type("E32")
        cls.doc_e34 = cls._doc_type("E34")
        cls.doc_e47 = cls._doc_type("E47")

        cls.expense_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.company.id), ("account_type", "in", ("expense", "expense_direct_cost"))],
            limit=1,
        )
        cls.income_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.company.id), ("account_type", "=", "income")],
            limit=1,
        )
        cls.bank_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "bank")],
            limit=1,
        )
        cls.cash_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "cash")],
            limit=1,
        )
        cls.supplier_corp = cls.env["res.partner"].create(
            {
                "name": "Servicios Corporativos SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": cls.do_country.id,
                "is_company": True,
            }
        )
        cls.supplier_person = cls.env["res.partner"].create(
            {
                "name": "Profesional Independiente",
                "vat": _valid_cedula("0011234567"),
                "country_id": cls.do_country.id,
                "is_company": False,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.supplier_foreign = cls.env["res.partner"].create(
            {
                "name": "Madrid Cloud SL",
                "vat": "ESA12345674",
                "country_id": cls.es_country.id,
                "is_company": True,
            }
        )
        cls.customer_rnc = cls.env["res.partner"].create(
            {
                "name": "Cliente Empresarial SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": cls.do_country.id,
                "is_company": True,
            }
        )
        cls.customer_consumer = cls.company.l10n_do_final_consumer_partner_id or cls.env["res.partner"].create(
            {"name": "Consumidor Final Test", "is_company": False}
        )

    @classmethod
    def _doc_type(cls, prefix):
        return cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", prefix)],
            limit=1,
        )

    def _authorize_b_series(self, doc_type, start=1, end=100, authorized_on="2026-01-01", valid_through="2027-12-31"):
        auth = (
            self.env["l10n_do_fiscal.ncf.authorization"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "document_type_id": doc_type.id,
                    "sequence_start": start,
                    "sequence_end": end,
                    "authorized_on": authorized_on,
                    "valid_through": valid_through,
                }
            )
        )
        auth.action_activate()
        return auth

    def _create_posted_bill(
        self,
        partner,
        doc_type,
        ncf,
        invoice_date,
        price_unit=1000.0,
        tax=None,
        purchase_type="2",
        item_kind="service",
        ref="EXT-001",
        company=None,
    ):
        comp = company or self.company
        exp = self.env["account.account"].search(
            [("company_ids", "parent_of", comp.id), ("account_type", "in", ("expense", "expense_direct_cost"))],
            limit=1,
        )
        bill = (
            self.env["account.move"]
            .with_company(comp)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": partner.id,
                    "company_id": comp.id,
                    "invoice_date": invoice_date,
                    "date": invoice_date,
                    "l10n_latam_document_type_id": doc_type.id,
                    "l10n_latam_document_number": ncf,
                    "l10n_do_purchase_type": purchase_type,
                    "ref": ref,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Line",
                                "account_id": exp.id,
                                "price_unit": price_unit,
                                "l10n_do_item_kind": item_kind,
                                "tax_ids": [Command.set(tax.ids)] if tax else [Command.clear()],
                            }
                        )
                    ],
                }
            )
        )
        bill.action_post()
        return bill

    def _create_posted_sale(
        self,
        partner,
        doc_type,
        invoice_date,
        price_unit=1000.0,
        tax=None,
        ncf=False,
        company=None,
        income_type="01",
    ):
        comp = company or self.company
        inc = self.env["account.account"].search(
            [("company_ids", "parent_of", comp.id), ("account_type", "=", "income")],
            limit=1,
        )
        vals = {
            "move_type": "out_invoice",
            "partner_id": partner.id,
            "company_id": comp.id,
            "invoice_date": invoice_date,
            "date": invoice_date,
            "l10n_latam_document_type_id": doc_type.id,
            "l10n_do_fiscal_income_type": income_type,
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": "Sale",
                        "account_id": inc.id,
                        "price_unit": price_unit,
                        "tax_ids": [Command.set(tax.ids)] if tax else [Command.clear()],
                    }
                )
            ],
        }
        if ncf:
            vals["l10n_latam_document_number"] = ncf
        inv = self.env["account.move"].with_company(comp).create(vals)
        inv.action_post()
        return inv

    def _pay_move(self, moves, payment_date, journal=None, withhold="withhold_pay", amount=None):
        jnl = journal or self.bank_journal
        vals = {"payment_date": payment_date, "journal_id": jnl.id, "withhold": withhold}
        if amount is not None:
            vals["amount"] = amount
        reg = (
            self.env["account.payment.register"]
            .with_company(moves[:1].company_id)
            .with_context(active_model="account.move", active_ids=moves.ids)
            .create(vals)
        )
        return reg._create_payments()

    def test_01_tax_unit_access_guard_and_archived_branch_consolidation(self):
        # Missing active branch raises UserError naming the missing branch.
        restricted_env = self.env(context=dict(self.env.context, allowed_company_ids=[self.company.id]))
        streams_restricted = self.streams.with_env(restricted_env)
        with self.assertRaises(UserError) as ctx:
            streams_restricted.resolve_tax_unit_scope(self.company, require_full_access=True)
        self.assertIn(self.branch.name, str(ctx.exception))

        # Archived branch is consolidated via sudo() when archived.
        sale_tax = self.chart.ref("tax_18_sale")
        branch_sale_tax = self.env["account.chart.template"].with_company(self.branch).ref("tax_18_sale")
        self._authorize_b_series(self.doc_b01, 1, 20, authorized_on="2026-01-01")
        self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-08-10", price_unit=500.0, tax=sale_tax, company=self.company
        )
        self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-08-12", price_unit=300.0, tax=branch_sale_tax, company=self.branch
        )
        self.branch.active = False
        anchor, unit_companies, _rnc, has_archived = self.streams.resolve_tax_unit_scope(
            self.company, require_full_access=True
        )
        self.assertEqual(anchor, self.company)
        self.assertTrue(has_archived)
        self.assertIn(self.branch.id, unit_companies.ids)
        docs = self.streams.document_stream(unit_companies, date(2026, 8, 1), date(2026, 8, 31), use_sudo=has_archived)
        self.assertEqual(len(docs["sales_moves"]), 2)
        self.assertAlmostEqual(sum(abs(m.amount_untaxed_signed) for m in docs["sales_moves"]), 800.0, places=2)

    def test_02_mixed_b01_and_ng0226_exempt_e31_weighted_attribution(self):
        tax_group = self.chart.ref("tax_group_moral_services")
        bill_b01 = self._create_posted_bill(
            self.supplier_corp, self.doc_b01, "B0100000001", "2026-09-20", price_unit=1000.0, tax=tax_group
        )
        bill_e31 = self._create_posted_bill(
            self.supplier_corp, self.doc_e31, "E310000000001", "2026-09-20", price_unit=2000.0, tax=tax_group
        )
        # Pay each or pay together via manual payment reconciling both bills with 54.00 WH (from B01 only).
        ret_30 = self.chart.ref("ret_30_tax_moral")
        payment = (
            self.env["account.payment"]
            .with_company(self.company)
            .create(
                {
                    "payment_type": "outbound",
                    "partner_type": "supplier",
                    "partner_id": self.supplier_corp.id,
                    "journal_id": self.bank_journal.id,
                    "date": "2026-09-25",
                    "amount": 3486.0,
                    "withhold": "withhold_pay",
                    "withholding_line_ids": [
                        Command.create(
                            {
                                "tax_id": ret_30.id,
                                "base_amount": 1000.0,
                                "amount": 54.0,
                                "account_id": self.company.withholding_tax_base_account_id.id,
                            }
                        )
                    ],
                }
            )
        )
        payment.action_post()
        pay_line = payment.move_id.line_ids.filtered(lambda aml: aml.account_id.account_type == "liability_payable")
        bill_lines = (bill_b01 | bill_e31).line_ids.filtered(
            lambda aml: aml.account_id.account_type == "liability_payable"
        )
        (pay_line | bill_lines).reconcile()

        wh = self.streams.withholding_stream(self.company, date(2026, 9, 1), date(2026, 9, 30), use_sudo=False)
        self.assertAlmostEqual(wh["bill_withholdings"][bill_b01.id]["itbis_withheld"], 54.0, places=2)
        self.assertEqual(wh["bill_withholdings"].get(bill_e31.id, {}).get("itbis_withheld", 0.0), 0.0)

    def test_03_foreign_609_isr_zero_event_included(self):
        bill_zero = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000001",
            "2026-08-10",
            price_unit=5000.0,
            tax=None,
            ref="INV-ES-2026-01",
        )
        self._pay_move(bill_zero, "2026-08-20", withhold="payment")
        wh = self.streams.withholding_stream(self.company, date(2026, 8, 1), date(2026, 8, 31))
        events = [e for e in wh["foreign_609_events"] if e["move_id"] == bill_zero.id]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["isr_withheld"], 0.0)
        self.assertEqual(events[0]["document_number"], "INV-ES-2026-01")

    def test_04_b02_consumer_summary_all_inclusive_and_e32_anexo_a_box2(self):
        sale_tax = self.chart.ref("tax_18_sale")
        self._authorize_b_series(self.doc_b02, 1, 20, authorized_on="2026-01-01")
        # Low-value B02 (< 250k) and High-value B02 (>= 250k untaxed) + E32
        self._create_posted_sale(self.customer_consumer, self.doc_b02, "2026-08-05", price_unit=1000.0, tax=sale_tax)
        self._create_posted_sale(self.customer_rnc, self.doc_b02, "2026-08-06", price_unit=300000.0, tax=sale_tax)
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: self.doc_e32 | self.doc_e34,
        ):
            self._create_posted_sale(
                self.customer_consumer,
                self.doc_e32,
                "2026-08-07",
                price_unit=2000.0,
                tax=sale_tax,
                ncf="E320000000001",
            )
        csmr = self.streams.consumer_summary_607(self.company, date(2026, 8, 1), date(2026, 8, 31))
        self.assertEqual(csmr["count"], 2)
        self.assertAlmostEqual(csmr["untaxed"], 301000.0, places=2)

        res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_anexo_a", self.company, date(2026, 8, 1), date(2026, 8, 31)
        )
        by_code = {line["code"]: line["amount"] for line in res["lines"]}
        # Anexo A Box 2 = OFV_Consumer_Summary.untaxed (301,000) + accepted_E32.untaxed (2,000) = 303,000.
        self.assertAlmostEqual(by_code["ANEXO_A_02"], 303000.0, places=2)

    def test_05_art338_over_30_days_credit_note_check(self):
        sale_tax = self.chart.ref("tax_18_sale")
        self._authorize_b_series(self.doc_b01, 1, 20, authorized_on="2026-01-01")
        inv = self._create_posted_sale(self.customer_rnc, self.doc_b01, "2026-06-01", price_unit=1000.0, tax=sale_tax)
        cn = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_refund",
                    "partner_id": self.customer_rnc.id,
                    "company_id": self.company.id,
                    "invoice_date": "2026-07-15",
                    "date": "2026-07-15",
                    "reversed_entry_id": inv.id,
                    "l10n_latam_document_type_id": self.doc_e34.id,
                    "l10n_latam_document_number": "E340000000001",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Credit > 30 days",
                                "account_id": self.income_account.id,
                                "price_unit": 1000.0,
                                "tax_ids": [Command.set(sale_tax.ids)],
                            }
                        )
                    ],
                }
            )
        )
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: self.doc_e32 | self.doc_e34,
        ):
            cn.action_post()
        self.assertTrue(cn._l10n_do_fiscal_is_credit_note_over_30_days())

        res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 7, 1), date(2026, 7, 31)
        )
        by_code = {line["code"]: line["amount"] for line in res["lines"]}
        self.assertAlmostEqual(by_code["ANEXO_A_04"], 1000.0, places=2)
        self.assertAlmostEqual(by_code["ANEXO_A_43"], 1000.0, places=2)
        self.assertAlmostEqual(by_code["ANEXO_A_09"], 1000.0, places=2)
        self.assertAlmostEqual(by_code["ANEXO_A_11"], 0.0, places=2)
        self.assertAlmostEqual(by_code["IT1_16"], 0.0, places=2)

    def test_06_it1_box32_failsafe_and_box29_carryforward(self):
        # Prior month declaration with Nuevo Saldo a Favor (IT1_34 = 450.00)
        prior = self.Declaration.create(
            {
                "company_id": self.company.id,
                "period_year": 2026,
                "period_month": "7",
                "declaration_type": "it1",
            }
        )
        prior.action_generate()
        # Inject IT1_29 external value = 450 on July so July ends with IT1_34 = 450
        ext_line_29 = prior.return_line_ids.filtered(lambda rline: rline.code == "IT1_29")
        ext_line_29.write({"amount": 450.0})
        prior_34 = prior.return_line_ids.filtered(lambda rline: rline.code == "IT1_34").amount
        self.assertAlmostEqual(prior_34, 450.0, places=2)

        # August IT-1 automatically carries forward IT1_29 = 450.00 and triggers Box 32 fail-safe warning.
        aug_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1",
            self.company,
            date(2026, 8, 1),
            date(2026, 8, 31),
            prior_declaration=prior,
        )
        aug_by_code = {line["code"]: line["amount"] for line in aug_res["lines"]}
        self.assertAlmostEqual(aug_by_code["IT1_29"], 450.0, places=2)
        self.assertEqual(aug_res["warnings"], [])

        expr_32 = self.env.ref("l10n_do_dgii_reports.it1_32").expression_ids.filtered(lambda e: e.label == "balance")[
            :1
        ]
        self.env["account.report.external.value"].create(
            {
                "name": "Box 32 Authorized Offset",
                "value": 100.0,
                "date": date(2026, 8, 31),
                "company_id": self.company.id,
                "target_report_expression_id": expr_32.id,
            }
        )
        aug_warn_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1",
            self.company,
            date(2026, 8, 1),
            date(2026, 8, 31),
            prior_declaration=prior,
        )
        self.assertTrue(aug_warn_res["warnings"])
        warn = aug_warn_res["warnings"][0]
        self.assertEqual(warn["code"], "IT1_32")
        self.assertIn("-Box 32", warn["message"])
        self.assertIn("+Box 32", warn["message"])

    def test_07_ir17_2025_vs_2026_r9c_cross_report_and_ir9_manual(self):
        # Verify 2025 (34 boxes) vs 2026 (37 boxes)
        res_2025 = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_ir17_2025", self.company, date(2026, 6, 1), date(2026, 6, 30)
        )
        codes_2025 = {line["code"] for line in res_2025["lines"] if line["code"].startswith("IR17_25_")}
        self.assertEqual(len(codes_2025 - {"IR17_25_IR9_BASE"}), 34)

        # Create 2026-07 events: Bovine 1% (21), Art. 305-1 (22), Art. 305-2 (23), >1B 30% (24), Treaty ES (R9C -> 26).
        bovine_tax = self.chart.ref("l10n_do_fiscal_ret_1_income_bovine")
        royalties_tax = self.chart.ref("ret_15_income_foreign_royalties_technology")
        tech_tax = self.chart.ref("l10n_do_fiscal_ret_15_income_foreign_tech")
        big_tax = self.chart.ref("l10n_do_fiscal_ret_30_income_foreign_1b")
        big_tax.active = True

        self._authorize_b_series(self.doc_b11, 1, 20, authorized_on="2026-01-01")
        b_bov = self._create_posted_bill(
            self.supplier_person,
            self.doc_b11,
            False,
            "2026-07-05",
            price_unit=1000.0,
            tax=bovine_tax,
            item_kind="goods",
        )
        b_roy = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000002",
            "2026-07-06",
            price_unit=1000.0,
            tax=royalties_tax,
            ref="ROY-1",
        )
        b_tech = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000003",
            "2026-07-07",
            price_unit=2000.0,
            tax=tech_tax,
            ref="TECH-1",
        )
        b_big = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000004",
            "2026-07-08",
            price_unit=100.0,
            tax=big_tax,
            ref="BIG-1",
        )
        self._pay_move(b_bov, "2026-07-10")
        self._pay_move(b_roy, "2026-07-10")
        self._pay_move(b_tech, "2026-07-10")
        self._pay_move(b_big, "2026-07-10")

        # Treaty Spain payment mapped via R9C Box 06 (Regalias) -> R9C_06 -> R9C_17 -> R9C_35 -> IR17_26
        treaty_tax = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Spain Treaty 10%",
                    "amount": -10.0,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "is_withholding_tax": True,
                    "tax_group_id": self.chart.ref("tax_group_isr").id,
                    "repartition_line_ids": [
                        Command.create(
                            {
                                "repartition_type": "base",
                                "document_type": "invoice",
                                "tag_ids": [Command.set([self.env.ref("l10n_do_fiscal.tag_base_wh_isr_treaty_es").id])],
                            }
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                                "tag_ids": [Command.set([self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_treaty_es").id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                            }
                        ),
                    ],
                }
            )
        )
        b_treaty = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000005",
            "2026-07-09",
            price_unit=1000.0,
            tax=treaty_tax,
            ref="ES-1",
        )
        b_treaty.write({"l10n_do_r9c_treaty": "es", "l10n_do_r9c_box": "6"})
        self._pay_move(b_treaty, "2026-07-12")

        # Set IR-9 manual base = 1000 -> IR17_28 = 270.00
        ir9_expr = self.env.ref("l10n_do_dgii_reports.ir17_ir9_base").expression_ids.filtered(
            lambda e: e.label == "balance"
        )[:1]
        self.env["account.report.external.value"].create(
            {
                "name": "IR-9 Manual Base",
                "value": 1000.0,
                "date": date(2026, 7, 31),
                "company_id": self.company.id,
                "target_report_expression_id": ir9_expr.id,
            }
        )

        res_2026 = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_ir17_2026", self.company, date(2026, 7, 1), date(2026, 7, 31)
        )
        by_code = {line["code"]: line["amount"] for line in res_2026["lines"]}
        codes_2026 = {
            line["code"]
            for line in res_2026["lines"]
            if line["code"].startswith("IR17_") and line["code"] != "IR17_IR9_BASE"
        }
        self.assertEqual(len(codes_2026), 37)
        self.assertAlmostEqual(by_code["IR17_21"], 10.0, places=2)
        self.assertAlmostEqual(by_code["IR17_22"], 150.0, places=2)
        self.assertAlmostEqual(by_code["IR17_23"], 300.0, places=2)
        self.assertAlmostEqual(by_code["IR17_24"], 30.0, places=2)
        self.assertAlmostEqual(by_code["R9C_06"], 100.0, places=2)
        self.assertAlmostEqual(by_code["R9C_17"], 100.0, places=2)
        self.assertAlmostEqual(by_code["R9C_35"], 100.0, places=2)
        self.assertAlmostEqual(by_code["IR17_26"], 100.0, places=2)
        self.assertAlmostEqual(by_code["IR17_28"], 270.0, places=2)
        self.assertAlmostEqual(by_code["IR17_37"], 10.0 + 150.0 + 300.0 + 30.0 + 100.0 + 270.0, places=2)

    def test_08_payment_date_immunity_under_tax_lock_date(self):
        prof_group = self.chart.ref("tax_group_person_services_15")
        bill = self._create_posted_bill(
            self.supplier_person, self.doc_b01, "B0100000099", "2026-08-10", price_unit=1000.0, tax=prof_group
        )
        payment = self._pay_move(bill, "2026-08-20")
        self.assertEqual(payment.date, date(2026, 8, 20))
        # Simulate tax_lock_date having silently shifted payment.move_id.date into September 2026.
        self.env.cr.execute(
            "UPDATE account_move SET date = %s WHERE id = %s",
            ("2026-09-01", payment.move_id.id),
        )
        payment.move_id.invalidate_recordset(["date"])
        self.assertEqual(payment.move_id.date, date(2026, 9, 1))

        # Stream MUST attribute to August (payment.date), NOT September (payment.move_id.date).
        aug_wh = self.streams.withholding_stream(self.company, date(2026, 8, 1), date(2026, 8, 31))
        sep_wh = self.streams.withholding_stream(self.company, date(2026, 9, 1), date(2026, 9, 30))
        self.assertIn(bill.id, aug_wh["bill_withholdings"])
        self.assertAlmostEqual(aug_wh["bill_withholdings"][bill.id]["itbis_withheld"], 180.0, places=2)
        self.assertAlmostEqual(aug_wh["bill_withholdings"][bill.id]["isr_withheld"], 150.0, places=2)
        self.assertNotIn(bill.id, sep_wh["bill_withholdings"])

        it1_aug = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 8, 1), date(2026, 8, 31)
        )
        aug_codes = {line["code"]: line["amount"] for line in it1_aug["lines"]}
        self.assertAlmostEqual(aug_codes["IT1_39"], 1000.0, places=2)
        self.assertAlmostEqual(aug_codes["IT1_50"], 180.0, places=2)

    def test_09_paid_archived_branch_bills_no_access_error(self):
        # Paid domestic and foreign bills inside an archived branch must consolidate under Anchor via use_sudo.
        branch_tax_group = self.env["account.chart.template"].with_company(self.branch).ref("tax_group_moral_services")
        branch_royalties = (
            self.env["account.chart.template"]
            .with_company(self.branch)
            .ref("ret_15_income_foreign_royalties_technology")
        )
        branch_bank = self.env["account.journal"].search(
            [("company_id", "parent_of", self.branch.id), ("type", "=", "bank")],
            limit=1,
        )
        bill_dom = self._create_posted_bill(
            self.supplier_corp,
            self.doc_b01,
            "B0100000301",
            "2026-08-10",
            price_unit=1000.0,
            tax=branch_tax_group,
            company=self.branch,
        )
        bill_for = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000301",
            "2026-08-11",
            price_unit=2000.0,
            tax=branch_royalties,
            ref="ARCH-FOR-1",
            company=self.branch,
        )
        self._pay_move(bill_dom, "2026-08-15", journal=branch_bank)
        self._pay_move(bill_for, "2026-08-16", journal=branch_bank)

        self.branch.active = False
        anchor, unit_companies, _rnc, has_archived = self.streams.resolve_tax_unit_scope(
            self.company, require_full_access=True
        )
        self.assertEqual(anchor, self.company)
        self.assertTrue(has_archived)

        # Simulate a non-admin user restricted to Anchor company only (cannot read archived branch without su=True).
        non_admin = self.env["res.users"].create(
            {
                "name": "Anchor Accountant",
                "login": "anchor_accountant_test09",
                "email": "anchor_acc@example.com",
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
                "group_ids": [Command.set([self.env.ref("account.group_account_manager").id])],
            }
        )
        user_streams = (
            self.streams.with_user(non_admin)
            .with_context(allowed_company_ids=[self.company.id])
            .with_company(self.company)
        )
        u_company = user_streams.env.company
        u_anchor, u_units, _u_rnc, u_has_archived = user_streams.resolve_tax_unit_scope(
            u_company, require_full_access=True
        )
        self.assertEqual(u_anchor, u_company)
        self.assertTrue(u_has_archived)

        wh = user_streams.withholding_stream(u_units, date(2026, 8, 1), date(2026, 8, 31), use_sudo=u_has_archived)
        self.assertIn(bill_dom.id, wh["bill_withholdings"])
        self.assertAlmostEqual(wh["bill_withholdings"][bill_dom.id]["itbis_withheld"], 54.0, places=2)
        self.assertIn(bill_for.id, wh["bill_withholdings"])
        self.assertAlmostEqual(wh["bill_withholdings"][bill_for.id]["isr_withheld"], 300.0, places=2)
        self.assertTrue(any(e["move_id"] == bill_for.id for e in wh["foreign_609_events"]))
        ir17_user = (
            self.evaluator.with_user(non_admin)
            .with_context(allowed_company_ids=[self.company.id])
            .with_company(self.company)
            .evaluate_report("l10n_do_dgii_reports.report_ir17_2026", u_company, date(2026, 8, 1), date(2026, 8, 31))
        )
        ir17_user_codes = {line["code"]: line["amount"] for line in ir17_user["lines"]}
        self.assertAlmostEqual(ir17_user_codes["IR17_22"], 300.0, places=2)

    def test_10_zero_presumption_preserved_and_non_doubled_art77_base(self):
        # 1. Explicit 0.0 presumption rate on foreign bill must yield presumed_income == 0.0 (not 100%).
        bill_zero_pres = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000401",
            "2026-08-05",
            price_unit=4000.0,
            tax=None,
            ref="ZERO-PRES-1",
        )
        bill_zero_pres.write({"l10n_do_609_presumption_rate": 0.0})
        self._pay_move(bill_zero_pres, "2026-08-12", withhold="payment")

        # 2. Single bill with both ITBIS (18%) and ISR (15%) WH reports shared base ONCE (2000.0), not 4000.0.
        prof_group = self.chart.ref("tax_group_person_services_15")
        bill_both = self._create_posted_bill(
            self.supplier_person, self.doc_b01, "B0100000401", "2026-08-10", price_unit=2000.0, tax=prof_group
        )
        payment = self._pay_move(bill_both, "2026-08-20")

        # Backlog #3: Inspect liability, bank outflow, and withholding lines separately.
        pay_payable = sum(
            aml.balance for aml in payment.move_id.line_ids if aml.account_id.account_type == "liability_payable"
        )
        pay_liquidity = sum(
            aml.balance for aml in payment.move_id.line_ids if aml.account_id == payment.outstanding_account_id
        )
        pay_wh_tax = sum(aml.balance for aml in payment.move_id.line_ids if aml.tax_line_id.is_withholding_tax)
        self.assertAlmostEqual(pay_payable, 2360.0, places=2)
        self.assertAlmostEqual(pay_liquidity, -1700.0, places=2)
        self.assertAlmostEqual(pay_wh_tax, -660.0, places=2)
        self.assertAlmostEqual(bill_both.amount_residual, 0.0, places=2)
        self.assertIn(bill_both.payment_state, ("in_payment", "paid"))

        wh = self.streams.withholding_stream(self.company, date(2026, 8, 1), date(2026, 8, 31))
        zero_ev = [e for e in wh["foreign_609_events"] if e["move_id"] == bill_zero_pres.id]
        self.assertEqual(len(zero_ev), 1)
        self.assertEqual(zero_ev[0]["presumption_rate"], 0.0)
        self.assertAlmostEqual(zero_ev[0]["presumed_income"], 0.0, places=2)

        person_sum = [s for s in wh["supplier_summaries"] if s["partner_id"] == self.supplier_person.id]
        self.assertEqual(len(person_sum), 1)
        self.assertAlmostEqual(person_sum[0]["base_amount"], 2000.0, places=2)
        self.assertAlmostEqual(person_sum[0]["itbis_base_amount"], 2000.0, places=2)
        self.assertAlmostEqual(person_sum[0]["isr_base_amount"], 2000.0, places=2)
        self.assertAlmostEqual(person_sum[0]["itbis_withheld"], 360.0, places=2)
        self.assertAlmostEqual(person_sum[0]["isr_withheld"], 300.0, places=2)
        self.assertAlmostEqual(person_sum[0]["total_withheld"], 660.0, places=2)

    def test_11_scoped_fingerprint_live_overrides_and_monotonic_sequences(self):
        # 1. Monotonically non-interleaved sequences across multi-section reports (IT-1 & IR-17).
        it1_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 8, 1), date(2026, 8, 31)
        )
        it1_seqs = [line["sequence"] for line in it1_res["lines"]]
        self.assertTrue(all(a < b for a, b in zip(it1_seqs, it1_seqs[1:], strict=False)))
        anexo_max = max(line["sequence"] for line in it1_res["lines"] if line["report_code"] == "report_anexo_a")
        it1_min = min(line["sequence"] for line in it1_res["lines"] if line["report_code"] == "report_it1_main")
        self.assertLess(anexo_max, it1_min)

        ir17_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_ir17_2026", self.company, date(2026, 8, 1), date(2026, 8, 31)
        )
        ir17_seqs = [line["sequence"] for line in ir17_res["lines"]]
        self.assertTrue(all(a < b for a, b in zip(ir17_seqs, ir17_seqs[1:], strict=False)))
        r9c_max = max(line["sequence"] for line in ir17_res["lines"] if line["report_code"] == "report_r9c")
        ir17_min = min(line["sequence"] for line in ir17_res["lines"] if line["report_code"] == "report_ir17_2026_main")
        self.assertLess(r9c_max, ir17_min)

        # 2. Scoped fingerprint: editing IT-1 external value does NOT drift IR-17 fingerprint.
        fp_it1_before = self.streams.source_fingerprint(self.company, "it1", date(2026, 8, 1), date(2026, 8, 31))
        fp_ir17_before = self.streams.source_fingerprint(self.company, "ir17", date(2026, 8, 1), date(2026, 8, 31))
        expr_29 = self.env.ref("l10n_do_dgii_reports.it1_29").expression_ids.filtered(lambda e: e.label == "balance")[
            :1
        ]
        self.env["account.report.external.value"].create(
            {
                "name": "IT-1 Saldo Favor Anterior",
                "value": 250.0,
                "date": date(2026, 8, 31),
                "company_id": self.company.id,
                "target_report_expression_id": expr_29.id,
            }
        )
        fp_it1_after = self.streams.source_fingerprint(self.company, "it1", date(2026, 8, 1), date(2026, 8, 31))
        fp_ir17_after = self.streams.source_fingerprint(self.company, "ir17", date(2026, 8, 1), date(2026, 8, 31))
        self.assertNotEqual(fp_it1_before, fp_it1_after)
        self.assertEqual(fp_ir17_before, fp_ir17_after)

        # 3. Live external_overrides updates computed boxes and triggers Box 32 warning before save.
        preview = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1",
            self.company,
            date(2026, 8, 1),
            date(2026, 8, 31),
            external_overrides={"IT1_32": 100.0},
        )
        preview_by_code = {line["code"]: line["amount"] for line in preview["lines"]}
        self.assertAlmostEqual(preview_by_code["IT1_32"], 100.0, places=2)
        self.assertAlmostEqual(preview_by_code["IT1_34"], 150.0, places=2)
        self.assertTrue(any(w["code"] == "IT1_32" for w in preview["warnings"]))

    def _find_tax_tag(self, name):
        return self.env["account.account.tag"].search(
            [("name", "=", name), ("applicability", "=", "taxes"), ("country_id", "=", self.do_country.id)],
            limit=1,
        )

    def test_12_mixed_upstream_and_concept_tags_it1_and_anexo_a(self):
        # B1: Pre-upgrade AMLs (base.18%/tax.18%/tax.paid.purchase) + concept-tagged AMLs in the same month.
        legacy_sale = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Legacy 18% Sale Upstream Tags",
                    "amount": 18.0,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "tax_group_id": self.chart.ref("tax_group_itbis_18").id,
                    "repartition_line_ids": [
                        Command.create(
                            {
                                "repartition_type": "base",
                                "document_type": "invoice",
                                "tag_ids": [Command.set([self._find_tax_tag("base.18%").id])],
                            }
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": self.chart.ref("l10n_do_21030102").id,
                                "tag_ids": [Command.set([self._find_tax_tag("tax.18%").id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.chart.ref("l10n_do_21030102").id,
                            }
                        ),
                    ],
                }
            )
        )
        legacy_purch = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Legacy 18% Purchase Upstream Tag",
                    "amount": 18.0,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "tax_group_id": self.chart.ref("tax_group_itbis_18").id,
                    "repartition_line_ids": [
                        Command.create({"repartition_type": "base", "document_type": "invoice"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": self.chart.ref("l10n_do_11080101").id,
                                "tag_ids": [Command.set([self._find_tax_tag("tax.paid.purchase").id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.chart.ref("l10n_do_11080101").id,
                            }
                        ),
                    ],
                }
            )
        )
        self._authorize_b_series(self.doc_b01, 1, 20, authorized_on="2026-01-01")
        self._create_posted_sale(self.customer_rnc, self.doc_b01, "2026-08-05", price_unit=1000.0, tax=legacy_sale)
        self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-08-10", price_unit=1000.0, tax=self.chart.ref("tax_18_sale")
        )
        self._create_posted_bill(
            self.supplier_corp, self.doc_b01, "B0100000501", "2026-08-05", price_unit=1000.0, tax=legacy_purch
        )
        self._create_posted_bill(
            self.supplier_corp,
            self.doc_b01,
            "B0100000502",
            "2026-08-10",
            price_unit=1000.0,
            tax=self.chart.ref("tax_18_purch"),
        )

        it1_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 8, 1), date(2026, 8, 31)
        )
        by_code = {line["code"]: line["amount"] for line in it1_res["lines"]}
        self.assertAlmostEqual(by_code["IT1_11"], 2000.0, places=2)
        self.assertAlmostEqual(by_code["IT1_16"], 360.0, places=2)
        self.assertAlmostEqual(by_code["ANEXO_A_50"], 360.0, places=2)
        self.assertAlmostEqual(by_code["IT1_22"], 360.0, places=2)

    def test_13_untagged_itbis_18_18of10_unmapped_tax_and_mixed_prop(self):
        # B2 + S10 + S11: Untagged 18% ITBIS, tax_18_of_10 (1.8%), unmapped 7% tax, untaxed line, mixed prop.
        untagged_18 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "User Created 18% ITBIS",
                    "amount": 18.0,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "tax_group_id": self.chart.ref("tax_group_itbis_18").id,
                }
            )
        )
        unmapped_7 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Unknown Custom 7% Tax",
                    "amount": 7.0,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "tax_group_id": self.chart.ref("tax_group_itbis_18").id,
                }
            )
        )
        prop_18 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Prop ITBIS 18% Test",
                    "amount": 18.0,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "tax_group_id": self.chart.ref("tax_group_itbis_18").id,
                    "repartition_line_ids": [
                        Command.create({"repartition_type": "base", "document_type": "invoice"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": self.chart.ref("l10n_do_11080101").id,
                                "tag_ids": [
                                    Command.set([self.env.ref("l10n_do_fiscal.tag_tax_itbis_prop_purchase").id])
                                ],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.chart.ref("l10n_do_11080101").id,
                            }
                        ),
                    ],
                }
            )
        )
        self._authorize_b_series(self.doc_b01, 1, 20, authorized_on="2026-01-01")
        inv_untagged = self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-08-05", price_unit=1000.0, tax=untagged_18
        )
        inv_18of10 = self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-08-06", price_unit=1000.0, tax=self.chart.ref("tax_18_of_10")
        )
        inv_unmapped = self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-08-07", price_unit=500.0, tax=unmapped_7
        )
        inv_notax = self._create_posted_sale(self.customer_rnc, self.doc_b01, "2026-08-08", price_unit=400.0, tax=None)
        self.assertAlmostEqual(self.streams._sales_tax_amounts(inv_untagged)["itbis"], 180.0, places=2)
        self.assertAlmostEqual(self.streams._sales_tax_amounts(inv_18of10)["itbis"], 18.0, places=2)
        unmapped_res = self.streams._sales_tax_amounts(inv_unmapped)
        self.assertEqual([t.id for _m, t in unmapped_res["unmapped_taxes"]], [unmapped_7.id])

        # S10: Mixed deductible + proportional ITBIS (180 + 180 -> 360 invoiced, 360 advance).
        mixed_bill = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.supplier_corp.id,
                    "company_id": self.company.id,
                    "invoice_date": "2026-08-09",
                    "date": "2026-08-09",
                    "l10n_latam_document_type_id": self.doc_b01.id,
                    "l10n_latam_document_number": "B0100000511",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Deductible line",
                                "account_id": self.expense_account.id,
                                "price_unit": 1000.0,
                                "tax_ids": [Command.set([self.chart.ref("tax_18_purch").id])],
                            }
                        ),
                        Command.create(
                            {
                                "name": "Prop line",
                                "account_id": self.expense_account.id,
                                "price_unit": 1000.0,
                                "tax_ids": [Command.set([prop_18.id])],
                            }
                        ),
                    ],
                }
            )
        )
        mixed_bill.action_post()
        purch_amounts = self.streams._purchase_tax_amounts(mixed_bill)
        self.assertAlmostEqual(purch_amounts["itbis_invoiced"], 360.0, places=2)
        self.assertAlmostEqual(purch_amounts["itbis_advance"], 360.0, places=2)
        self.assertAlmostEqual(purch_amounts["itbis_prop"], 180.0, places=2)

        it1_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 8, 1), date(2026, 8, 31)
        )
        by_code = {line["code"]: line["amount"] for line in it1_res["lines"]}
        self.assertAlmostEqual(by_code["IT1_11"], 1100.0, places=2)
        self.assertAlmostEqual(by_code["IT1_16"], 198.0, places=2)
        issues = self.streams.it1_preflight_issues(self.company, date(2026, 8, 1), date(2026, 8, 31), by_code)
        issue_codes = {iss["code"] for iss in issues}
        self.assertIn(f"it1_untaxed_sale_line_{inv_notax.id}", issue_codes)
        self.assertIn(f"it1_unmapped_sale_tax_{inv_unmapped.id}_{unmapped_7.id}", issue_codes)
        self.assertIn("it1_box10_mismatch", issue_codes)

    def test_14_single_destination_treaty_ir17_r9c_and_treaty_advance_issue(self):
        # B4: Shipped royalties tax + R9C treaty+box goes ONLY to R9C/Box 26 (NOT Box 22).
        royalties_tax = self.chart.ref("ret_15_income_foreign_royalties_technology")
        b_treaty = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000601",
            "2026-07-10",
            price_unit=2000.0,
            tax=royalties_tax,
            ref="R9C SHIPPED 1",
        )
        b_treaty.write({"l10n_do_r9c_treaty": "es", "l10n_do_r9c_box": "1"})
        self._pay_move(b_treaty, "2026-07-15")

        res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_ir17_2026", self.company, date(2026, 7, 1), date(2026, 7, 31)
        )
        by_code = {line["code"]: line["amount"] for line in res["lines"]}
        self.assertAlmostEqual(by_code["R9C_01"], 300.0, places=2)
        self.assertAlmostEqual(by_code["R9C_17"], 300.0, places=2)
        self.assertAlmostEqual(by_code["R9C_35"], 300.0, places=2)
        self.assertAlmostEqual(by_code["IR17_26"], 300.0, places=2)
        self.assertAlmostEqual(by_code["IR17_22"], 0.0, places=2)
        self.assertAlmostEqual(by_code["IR17_37"], 300.0, places=2)

        # S9: Unreconciled advance payment with treaty tag raises a blocking danger issue.
        treaty_tax = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Spain Treaty 10% Advance Test",
                    "amount": -10.0,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "is_withholding_tax": True,
                    "tax_group_id": self.chart.ref("tax_group_isr").id,
                    "repartition_line_ids": [
                        Command.create(
                            {
                                "repartition_type": "base",
                                "document_type": "invoice",
                                "tag_ids": [Command.set([self.env.ref("l10n_do_fiscal.tag_base_wh_isr_treaty_es").id])],
                            }
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                                "tag_ids": [Command.set([self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_treaty_es").id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                            }
                        ),
                    ],
                }
            )
        )
        adv_pay = (
            self.env["account.payment"]
            .with_company(self.company)
            .create(
                {
                    "payment_type": "outbound",
                    "partner_type": "supplier",
                    "partner_id": self.supplier_foreign.id,
                    "journal_id": self.bank_journal.id,
                    "date": "2026-07-20",
                    "amount": 900.0,
                    "withhold": "withhold_pay",
                    "withholding_line_ids": [
                        Command.create(
                            {
                                "tax_id": treaty_tax.id,
                                "base_amount": 1000.0,
                                "amount": 100.0,
                                "account_id": self.company.withholding_tax_base_account_id.id,
                            }
                        )
                    ],
                }
            )
        )
        adv_pay.action_post()
        wh = self.streams.withholding_stream(self.company, date(2026, 7, 1), date(2026, 7, 31))
        self.assertTrue(any(i.get("level") == "danger" and i.get("res_id") == adv_pay.id for i in wh["issues"]))

    def test_15_609_statement_proration_cn_june_fingerprint_and_608_danger(self):
        # B5: Direct bank-statement-style settlement (no account.payment) appears in 609.
        b_stmt = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000701",
            "2026-05-05",
            price_unit=2000.0,
            tax=None,
            ref="STMT 609 1",
        )
        payable_acct = b_stmt.line_ids.filtered(lambda line: line.account_id.account_type == "liability_payable")[
            :1
        ].account_id
        cash_acct = (
            self.bank_journal.default_account_id
            or self.bank_journal.outbound_payment_method_line_ids[:1].payment_account_id
        )
        stmt_move = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": self.bank_journal.id,
                    "date": "2026-05-18",
                    "company_id": self.company.id,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Direct bank match",
                                "account_id": payable_acct.id,
                                "partner_id": self.supplier_foreign.id,
                                "debit": 2000.0,
                                "credit": 0.0,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Bank outflow",
                                "account_id": cash_acct.id,
                                "debit": 0.0,
                                "credit": 2000.0,
                            }
                        ),
                    ],
                }
            )
        )
        stmt_move.action_post()
        (
            b_stmt.line_ids.filtered(lambda line: line.account_id == payable_acct)
            | stmt_move.line_ids.filtered(lambda line: line.account_id == payable_acct)
        ).reconcile()

        # S2: 1000 bill paid 400 in May + 600 in June; plus 1000 bill with 300 CN paid 700 in May.
        b_split = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000702",
            "2026-05-08",
            price_unit=1000.0,
            tax=None,
            ref="SPLIT 609 1",
        )
        self._pay_move(b_split, "2026-05-20", withhold="payment", amount=400.0)
        self._pay_move(b_split, "2026-06-10", withhold="payment", amount=600.0)

        b_cn_base = self._create_posted_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000703",
            "2026-05-09",
            price_unit=1000.0,
            tax=None,
            ref="CN NET 609 1",
        )
        cn_for = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_refund",
                    "partner_id": self.supplier_foreign.id,
                    "company_id": self.company.id,
                    "invoice_date": "2026-05-12",
                    "date": "2026-05-12",
                    "reversed_entry_id": b_cn_base.id,
                    "l10n_latam_document_type_id": self.doc_e34.id,
                    "l10n_latam_document_number": "E340000000704",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Partial foreign credit",
                                "account_id": self.expense_account.id,
                                "price_unit": 300.0,
                                "tax_ids": [Command.clear()],
                            }
                        )
                    ],
                }
            )
        )
        cn_for.action_post()
        (
            b_cn_base.line_ids.filtered(lambda line: line.account_id.account_type == "liability_payable")
            | cn_for.line_ids.filtered(lambda line: line.account_id.account_type == "liability_payable")
        ).reconcile()
        self._pay_move(b_cn_base, "2026-05-25", withhold="payment", amount=700.0)

        may_wh = self.streams.withholding_stream(self.company, date(2026, 5, 1), date(2026, 5, 31))
        jun_wh = self.streams.withholding_stream(self.company, date(2026, 6, 1), date(2026, 6, 30))
        may_by_id = {e["move_id"]: e for e in may_wh["foreign_609_events"]}
        jun_by_id = {e["move_id"]: e for e in jun_wh["foreign_609_events"]}
        self.assertIn(b_stmt.id, may_by_id)
        self.assertAlmostEqual(may_by_id[b_stmt.id]["presumed_income"], 2000.0, places=2)
        self.assertAlmostEqual(may_by_id[b_split.id]["presumed_income"], 400.0, places=2)
        self.assertAlmostEqual(jun_by_id[b_split.id]["presumed_income"], 600.0, places=2)
        self.assertAlmostEqual(may_by_id[b_cn_base.id]["untaxed_amount"], 700.0, places=2)
        self.assertAlmostEqual(may_by_id[b_cn_base.id]["presumed_income"], 700.0, places=2)

        # S5: A June payment on a May sale does NOT drift May 607, IT-1, or IR-17 fingerprints.
        self._authorize_b_series(self.doc_b01, 1, 20, authorized_on="2026-01-01")
        may_sale = self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-05-15", price_unit=1000.0, tax=self.chart.ref("tax_18_sale")
        )
        fp_607_before = self.streams.source_fingerprint(self.company, "607", date(2026, 5, 1), date(2026, 5, 31))
        fp_it1_before = self.streams.source_fingerprint(self.company, "it1", date(2026, 5, 1), date(2026, 5, 31))
        fp_ir17_before = self.streams.source_fingerprint(self.company, "ir17", date(2026, 5, 1), date(2026, 5, 31))
        self._pay_move(may_sale, "2026-06-25", withhold="payment")
        self.assertEqual(
            self.streams.source_fingerprint(self.company, "607", date(2026, 5, 1), date(2026, 5, 31)),
            fp_607_before,
        )
        self.assertEqual(
            self.streams.source_fingerprint(self.company, "it1", date(2026, 5, 1), date(2026, 5, 31)),
            fp_it1_before,
        )
        self.assertEqual(
            self.streams.source_fingerprint(self.company, "ir17", date(2026, 5, 1), date(2026, 5, 31)),
            fp_ir17_before,
        )

        # S1: Incomplete 608 legacy cancellation emits danger issue.
        legacy_cancel = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.customer_rnc.id,
                    "company_id": self.company.id,
                    "invoice_date": "2026-05-10",
                    "date": "2026-05-10",
                    "l10n_latam_document_type_id": self.doc_b01.id,
                    "l10n_latam_document_number": "B0100000077",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Voided",
                                "account_id": self.income_account.id,
                                "price_unit": 100.0,
                            }
                        )
                    ],
                }
            )
        )
        legacy_cancel.button_cancel()
        ann = self.streams.annulment_stream(self.company, date(2026, 5, 1), date(2026, 5, 31))
        self.assertTrue(any(i.get("level") == "danger" and i.get("ncf") == "B0100000077" for i in ann["issues"]))

    def test_16_n3_cash_rounding_credit_note_excess_and_18of10_anexo_a38(self):
        # 1. 100.33 sale at 18% with cash rounding to the peso must pass IT-1 Box 10 preflight.
        sale_tax = self.chart.ref("tax_18_sale")
        cash_rounding = self.env["account.cash.rounding"].create(
            {
                "name": "Peso Rounding Half-Up",
                "rounding": 1.0,
                "strategy": "add_invoice_line",
                "rounding_method": "HALF-UP",
                "profit_account_id": self.income_account.id,
                "loss_account_id": self.expense_account.id,
            }
        )
        self._authorize_b_series(self.doc_b01, 1, 20, authorized_on="2026-01-01")
        inv_round = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.customer_rnc.id,
                    "company_id": self.company.id,
                    "invoice_date": "2026-05-05",
                    "date": "2026-05-05",
                    "l10n_latam_document_type_id": self.doc_b01.id,
                    "l10n_do_fiscal_income_type": "01",
                    "invoice_cash_rounding_id": cash_rounding.id,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Rounded sale",
                                "account_id": self.income_account.id,
                                "price_unit": 100.33,
                                "tax_ids": [Command.set(sale_tax.ids)],
                            }
                        )
                    ],
                }
            )
        )
        inv_round.action_post()
        may_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 5, 1), date(2026, 5, 31)
        )
        may_codes = {line["code"]: line["amount"] for line in may_res["lines"]}
        may_issues = self.streams.it1_preflight_issues(self.company, date(2026, 5, 1), date(2026, 5, 31), may_codes)
        self.assertFalse(any(i.get("code") == "it1_box10_mismatch" for i in may_issues))

        # 2. Credit notes exceeding sales (Box 10 floored at 0.00, Boxes 11-15 == -800.00) must pass preflight.
        inv_may_late = self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-05-25", price_unit=1000.0, tax=sale_tax
        )
        self._create_posted_sale(self.customer_rnc, self.doc_b01, "2026-06-05", price_unit=200.0, tax=sale_tax)
        self._authorize_b_series(self.doc_b04, 1, 20, authorized_on="2026-01-01")
        cn_jun = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_refund",
                    "partner_id": self.customer_rnc.id,
                    "company_id": self.company.id,
                    "invoice_date": "2026-06-20",
                    "date": "2026-06-20",
                    "reversed_entry_id": inv_may_late.id,
                    "l10n_latam_document_type_id": self.doc_b04.id,
                    "l10n_do_fiscal_income_type": "01",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Large recent return",
                                "account_id": self.income_account.id,
                                "price_unit": 1000.0,
                                "tax_ids": [Command.set(sale_tax.ids)],
                            }
                        )
                    ],
                }
            )
        )
        cn_jun.action_post()
        jun_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 6, 1), date(2026, 6, 30)
        )
        jun_codes = {line["code"]: line["amount"] for line in jun_res["lines"]}
        self.assertAlmostEqual(jun_codes["IT1_10"], 0.0, places=2)
        self.assertAlmostEqual(jun_codes["IT1_11"], -800.0, places=2)
        jun_issues = self.streams.it1_preflight_issues(self.company, date(2026, 6, 1), date(2026, 6, 30), jun_codes)
        self.assertFalse(any(i.get("code") == "it1_box10_mismatch" for i in jun_issues))

        # 3. 1,000.00 sale with tax_18_of_10 points to Anexo A boxes 34-38 and clears once Box 38 == 900.00.
        self._create_posted_sale(
            self.customer_rnc, self.doc_b01, "2026-09-05", price_unit=1000.0, tax=self.chart.ref("tax_18_of_10")
        )
        sep_res = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 9, 1), date(2026, 9, 30)
        )
        sep_codes = {line["code"]: line["amount"] for line in sep_res["lines"]}
        sep_issues = self.streams.it1_preflight_issues(self.company, date(2026, 9, 1), date(2026, 9, 30), sep_codes)
        mismatch = [i for i in sep_issues if i.get("code") == "it1_box10_mismatch"]
        self.assertEqual(len(mismatch), 1)
        self.assertIn("34 to 38", mismatch[0]["message"])

        expr_a38 = self.env.ref("l10n_do_dgii_reports.anexo_a_38").expression_ids.filtered(
            lambda e: e.label == "balance"
        )[:1]
        self.env["account.report.external.value"].create(
            {
                "name": "Anexo A Box 38 Construction",
                "value": 900.0,
                "date": date(2026, 9, 30),
                "company_id": self.company.id,
                "target_report_expression_id": expr_a38.id,
            }
        )
        sep_res2 = self.evaluator.evaluate_report(
            "l10n_do_dgii_reports.report_it1", self.company, date(2026, 9, 1), date(2026, 9, 30)
        )
        sep_codes2 = {line["code"]: line["amount"] for line in sep_res2["lines"]}
        sep_issues2 = self.streams.it1_preflight_issues(self.company, date(2026, 9, 1), date(2026, 9, 30), sep_codes2)
        self.assertFalse(any(i.get("code") == "it1_box10_mismatch" for i in sep_issues2))

    def test_17_f3_itbis_only_supplier_rnc_edit_drifts_ir17_fingerprint(self):
        # F3: Correcting a supplier's RNC marks IR-17 (and IT-1) drifted even when only ITBIS was withheld.
        tax_group = self.chart.ref("tax_group_moral_services")
        bill = self._create_posted_bill(
            self.supplier_corp, self.doc_b01, "B0100000901", "2026-08-10", price_unit=1000.0, tax=tax_group
        )
        self._pay_move(bill, "2026-08-15")

        decl_ir17 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "8", "declaration_type": "ir17"}
        )
        decl_ir17.action_generate()
        self.assertFalse(decl_ir17.source_drifted)
        fp_it1_before = self.streams.source_fingerprint(self.company, "it1", date(2026, 8, 1), date(2026, 8, 31))

        self.supplier_corp.vat = "101010632"
        decl_ir17.invalidate_recordset(["source_drifted"])
        self.assertTrue(decl_ir17.source_drifted)
        fp_it1_after = self.streams.source_fingerprint(self.company, "it1", date(2026, 8, 1), date(2026, 8, 31))
        self.assertNotEqual(fp_it1_before, fp_it1_after)
