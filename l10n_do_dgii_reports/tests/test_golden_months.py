# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes

from .common import patch_external_ecf_posting_guards

ANCHOR_RNC = "131793916"
SUPPLIER_RNC = "133662574"


def _valid_cedula(stem_10="0011234567"):
    weights = (1, 2, 1, 2, 1, 2, 1, 2, 1, 2)
    total = sum((int(d) * w) // 10 + (int(d) * w) % 10 for d, w in zip(stem_10, weights, strict=True))
    return f"{stem_10}{(10 - (total % 10)) % 10}"


@tagged("post_install", "-at_install")
class TestGoldenMonths(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        patch_external_ecf_posting_guards(cls)
        cls.env.ref("base.DOP").active = True
        cls.do_country = cls.env.ref("base.do")
        cls.us_country = cls.env.ref("base.us")
        cls.dop = cls.env.ref("base.DOP")

        cls.company = cls.env["res.company"].create(
            {
                "name": "Golden Months SRL",
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
                "vat": ANCHOR_RNC,
                "l10n_do_fiscal_ecf_only_from": "2026-01-01",
            }
        )
        cls.env.user.company_ids |= cls.company
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.company.id]))
        cls.company = cls.company.with_env(cls.env)
        cls.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.Declaration = cls.env["l10n_do_dgii_reports.declaration"].with_company(cls.company)
        cls.serializer = cls.env["l10n_do_dgii_reports.serializer"]

        cls.doc_b01 = cls._doc_type("B01")
        cls.doc_b02 = cls._doc_type("B02")
        cls.doc_b04 = cls._doc_type("B04")
        cls.doc_e31 = cls._doc_type("E31")
        cls.doc_e32 = cls._doc_type("E32")
        cls.doc_e34 = cls._doc_type("E34")
        cls.doc_e41 = cls._doc_type("E41")
        cls.doc_e43 = cls._doc_type("E43")
        cls.doc_e47 = cls._doc_type("E47")

        cls.income_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.company.id), ("account_type", "=", "income")],
            limit=1,
        )
        cls.expense_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.company.id), ("account_type", "in", ("expense", "expense_direct_cost"))],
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
        cls.card_journal = cls.env["account.journal"].create(
            {
                "name": "Card Settlement Test",
                "code": "CARDT",
                "type": "bank",
                "company_id": cls.company.id,
                "l10n_do_payment_form": "card",
            }
        )
        for direction, acct_ref in (("inbound", "debit"), ("outbound", "credit")):
            acct = cls.chart.ref(f"account_journal_payment_{acct_ref}_account_id", raise_if_not_found=False)
            if acct:
                cls.card_journal[f"{direction}_payment_method_line_ids"].filtered(
                    lambda line: line.code == "manual"
                ).payment_account_id = acct

        cls.supplier_corp = cls.env["res.partner"].create(
            {
                "name": "Suplidor Golden SRL",
                "vat": SUPPLIER_RNC,
                "country_id": cls.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.supplier_person = cls.env["res.partner"].create(
            {
                "name": "Ganadero Individual",
                "vat": _valid_cedula("0011234567"),
                "country_id": cls.do_country.id,
                "is_company": False,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.supplier_foreign = cls.env["res.partner"].create(
            {
                "name": "Cloud Foreign LLC",
                "vat": "US778899001",
                "country_id": cls.us_country.id,
                "is_company": True,
            }
        )
        cls.customer_rnc = cls.env["res.partner"].create(
            {
                "name": "Cliente Golden SRL",
                "vat": SUPPLIER_RNC,
                "country_id": cls.do_country.id,
                "is_company": True,
            }
        )
        cls.customer_consumer = cls.company.l10n_do_final_consumer_partner_id or cls.env["res.partner"].create(
            {"name": "Consumidor Final Golden", "is_company": False}
        )

    @classmethod
    def _doc_type(cls, prefix):
        return cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", prefix)],
            limit=1,
        )

    def _create_sale(
        self,
        partner,
        doc_type,
        ncf,
        invoice_date,
        price_unit,
        tax=None,
        move_type="out_invoice",
        reversed_entry=None,
        extra_lines=None,
    ):
        lines = [
            Command.create(
                {
                    "name": "Golden sale",
                    "account_id": self.income_account.id,
                    "price_unit": price_unit,
                    "tax_ids": [Command.set(tax.ids)] if tax else [Command.clear()],
                }
            )
        ]
        if extra_lines:
            lines.extend(extra_lines)
        vals = {
            "move_type": move_type,
            "partner_id": partner.id,
            "company_id": self.company.id,
            "invoice_date": invoice_date,
            "date": invoice_date,
            "l10n_latam_document_type_id": doc_type.id,
            "l10n_latam_document_number": ncf,
            "l10n_do_fiscal_income_type": "01",
            "invoice_line_ids": lines,
        }
        if reversed_entry:
            vals["reversed_entry_id"] = reversed_entry.id
        move = self.env["account.move"].with_company(self.company).create(vals)
        move.action_post()
        return move

    def _create_bill(
        self,
        partner,
        doc_type,
        ncf,
        invoice_date,
        price_unit,
        tax=None,
        item_kind="goods",
        purchase_type="2",
        move_type="in_invoice",
        reversed_entry=None,
        ref="REF-001",
    ):
        vals = {
            "move_type": move_type,
            "partner_id": partner.id,
            "company_id": self.company.id,
            "invoice_date": invoice_date,
            "date": invoice_date,
            "l10n_latam_document_type_id": doc_type.id,
            "l10n_latam_document_number": ncf,
            "l10n_do_purchase_type": purchase_type,
            "ref": ref,
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": "Golden purchase",
                        "account_id": self.expense_account.id,
                        "price_unit": price_unit,
                        "l10n_do_item_kind": item_kind,
                        "tax_ids": [Command.set(tax.ids)] if tax else [Command.clear()],
                    }
                )
            ],
        }
        if reversed_entry:
            vals["reversed_entry_id"] = reversed_entry.id
        move = self.env["account.move"].with_company(self.company).create(vals)
        move.action_post()
        return move

    def _pay(self, move, payment_date, journal, amount=None, withhold="payment"):
        vals = {"payment_date": payment_date, "journal_id": journal.id, "withhold": withhold}
        if amount is not None:
            vals["amount"] = amount
        reg = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=move.ids)
            .create(vals)
        )
        return reg._create_payments()

    def _make_decl(self, year, month, dtype):
        decl = self.Declaration.create(
            {"company_id": self.company.id, "period_year": year, "period_month": str(month), "declaration_type": dtype}
        )
        decl.action_generate()
        return decl

    def test_month_a_ordinary_traps_contingency_and_box27(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        tax_exempt_sale = self.chart.ref("tax_0_sale")
        tax_18_purch = self.chart.ref("tax_18_purch")

        self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "authority_reference": "OFV-CONT-202612",
                "date_start": "2026-12-01",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="cont.pdf"),
            }
        )
        auth_b01 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b01.id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B01-CONT",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="b01.pdf"),
            }
        )
        auth_b01.action_activate()

        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: self.doc_e31 | self.doc_e32 | self.doc_e34,
        ):
            s1 = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000000001", "2026-12-02", 10000.0, tax=tax_18_sale
            )
            self._pay(s1, "2026-12-02", self.card_journal)
            s2 = self._create_sale(
                self.customer_consumer, self.doc_e32, "E320000000001", "2026-12-03", 5000.0, tax=tax_18_sale
            )
            self._pay(s2, "2026-12-03", self.cash_journal)
            s3 = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000000002", "2026-12-04", 20000.0, tax=tax_18_sale
            )
            self._create_sale(
                self.customer_rnc,
                self.doc_e34,
                "E340000000001",
                "2026-12-05",
                2000.0,
                tax=tax_18_sale,
                move_type="out_refund",
                reversed_entry=s3,
            )
            self._create_sale(
                self.customer_consumer, self.doc_e32, "E320000000002", "2026-12-06", 1000.0, tax=tax_exempt_sale
            )

            with patch.object(type(self.company), "_l10n_do_fiscal_today", lambda comp: date(2026, 12, 7)):
                s6_b01 = self._create_sale(
                    self.customer_rnc, self.doc_b01, False, "2026-12-07", 3000.0, tax=tax_18_sale
                )
            s6_repl_e31 = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000000003", "2026-12-08", 3000.0, tax=tax_18_sale
            )
            s6_b01._l10n_do_fiscal_link_contingency_replacement(s6_repl_e31, accepted_on="2026-12-08")

            s7_rejected = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000000004", "2026-12-09", 7000.0, tax=tax_18_sale
            )
            s8_test = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000000005", "2026-12-10", 9000.0, tax=tax_18_sale
            )

        self._create_bill(self.supplier_corp, self.doc_e31, "E310000000101", "2026-12-11", 8000.0, tax=tax_18_purch)
        p2 = self._create_bill(self.supplier_corp, self.doc_b01, "B0100000102", "2026-12-12", 2000.0, tax=tax_18_purch)
        self._create_bill(
            self.supplier_corp,
            self.doc_b04,
            "B0400000103",
            "2026-12-13",
            500.0,
            tax=tax_18_purch,
            move_type="in_refund",
            reversed_entry=p2,
        )

        excluded_map = {
            s7_rejected.id: ("exclude", "authority_rejected"),
            s8_test.id: ("exclude", "test_mode"),
        }

        def fake_eligibility(move):
            return excluded_map.get(move.id, ("include", None))

        with patch.object(self.env.registry["account.move"], "_l10n_do_dgii_report_eligibility", fake_eligibility):
            d606 = self._make_decl(2026, 12, "606")
            d607 = self._make_decl(2026, 12, "607")
            d608 = self._make_decl(2026, 12, "608")
            it1 = self._make_decl(2026, 12, "it1")

            self.assertEqual(d606.row_count, 3)
            self.assertEqual(d606.state, "ready")
            self.assertTrue(d606.attachment_id)

            self.assertEqual(d607.row_count, 0)
            self.assertEqual(d607.csmr_count, 0)
            self.assertEqual(d607.filing_obligation, "not_due")
            self.assertFalse(d607.attachment_id)

            self.assertEqual(d608.row_count, 0)
            self.assertEqual(d608.filing_obligation, "not_due")
            self.assertFalse(d608.attachment_id)

            # Card retention unanswered blocks ready and never auto-applies 2% estimate to Box 27.
            self.assertEqual(it1.state, "draft")
            self.assertEqual(it1.card_retention_status, "unanswered")
            self.assertAlmostEqual(it1.card_retention_estimate_amount, 200.0, places=2)
            self.assertIn("card_retention_unanswered", it1.actionable_errors)
            before_boxes = {line.code: line.amount for line in it1.return_line_ids}
            self.assertAlmostEqual(before_boxes["ANEXO_A_27"], 0.0, places=2)

            it1.action_confirm_card_retention(200.0, "ofv", note="Verified in OFV")
            self.assertEqual(it1.state, "ready")
            self.assertEqual(it1.card_retention_status, "confirmed")
            self.assertAlmostEqual(it1.card_retention_confirmed_amount, 200.0, places=2)
            self.assertEqual(it1.card_retention_confirmed_by, self.env.user)

            boxes = {line.code: line.amount for line in it1.return_line_ids}
            qtys = {line.code: line.quantity for line in it1.return_line_ids}
            self.assertAlmostEqual(boxes["IT1_11"], 36000.0, places=2)
            self.assertAlmostEqual(boxes["IT1_04"], 1000.0, places=2)
            self.assertAlmostEqual(boxes["IT1_16"], 6480.0, places=2)
            self.assertAlmostEqual(boxes["IT1_25"], 1710.0, places=2)
            self.assertAlmostEqual(boxes["ANEXO_A_27"], 200.0, places=2)
            self.assertAlmostEqual(boxes["IT1_30"], 200.0, places=2)
            self.assertAlmostEqual(boxes["IT1_33"], 4570.0, places=2)
            self.assertEqual(qtys["ANEXO_A_01"], 3)
            self.assertEqual(qtys["ANEXO_A_02"], 2)
            self.assertEqual(qtys["ANEXO_A_04"], 1)

            # Excluded rejected e-CF emits warning; test_mode stays silent.
            self.assertIn(f"excluded_ecf_{s7_rejected.id}", it1.actionable_errors)
            self.assertEqual(it1.actionable_errors[f"excluded_ecf_{s7_rejected.id}"]["level"], "warning")
            self.assertNotIn(f"excluded_ecf_{s8_test.id}", it1.actionable_errors)

            # Unresolved e-CF blocks IT-1 and 607 with plain amount message (no raw status code).
            excluded_map[s7_rejected.id] = ("unresolved", "outcome_unknown")
            it1.action_generate()
            self.assertEqual(it1.state, "draft")
            self.assertIn(f"unresolved_ecf_{s7_rejected.id}", it1.actionable_errors)
            self.assertNotIn("outcome_unknown", it1.actionable_errors[f"unresolved_ecf_{s7_rejected.id}"]["message"])

    def test_month_b_withholdings_e47_split_bovine_card_refund_and_d9_guards(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        tax_tip = self.chart.ref("tax_tip_sale")
        tax_18_purch = self.chart.ref("tax_18_purch")
        bovine_tax = self.chart.ref("l10n_do_fiscal_ret_1_income_bovine")
        royalties_tax = self.chart.ref("ret_15_income_foreign_royalties_technology")

        # Bovine goods E41 (type 09, 1% ISR).
        b_bovine = self._create_bill(
            self.supplier_person,
            self.doc_e41,
            "E410000000001",
            "2027-01-05",
            10000.0,
            tax=bovine_tax,
            item_kind="goods",
        )
        self._pay(b_bovine, "2027-01-10", self.bank_journal, withhold="withhold_pay")

        # E47 split across two payment months (Jan and Feb 2027).
        b_e47 = self._create_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000001",
            "2027-01-06",
            4000.0,
            tax=royalties_tax,
            item_kind="service",
            ref="INVFOR202701",
        )
        b_e47.write({"l10n_do_609_service_type": "2", "l10n_do_609_service_detail": "21"})
        self._pay(b_e47, "2027-01-15", self.bank_journal, amount=2000.0, withhold="withhold_pay")
        self._pay(b_e47, "2027-02-15", self.bank_journal, amount=2000.0, withhold="withhold_pay")

        # Minor expense E43 (zero ITBIS) + card sale with tip and partial card refund.
        self._create_bill(
            self.supplier_corp, self.doc_e43, "E430000000001", "2027-01-08", 500.0, tax=None, item_kind="service"
        )
        sale_taxes = tax_18_sale | tax_tip if tax_tip else tax_18_sale
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: self.doc_e31 | self.doc_e34,
        ):
            s_card = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000000201", "2027-01-09", 5000.0, tax=sale_taxes
            )
            self._pay(s_card, "2027-01-09", self.card_journal)
            s_card_cn = self._create_sale(
                self.customer_rnc,
                self.doc_e34,
                "E340000000201",
                "2027-01-12",
                1000.0,
                tax=tax_18_sale,
                move_type="out_refund",
                reversed_entry=s_card,
            )
            self._pay(s_card_cn, "2027-01-12", self.card_journal)

        # Domestic supplier bill dated Dec 2026, paid with withholding in Jan 2027 -> 606 resend.
        corp_wh_tax = self.chart.ref("tax_group_moral_services")
        b_prior_dom = self._create_bill(
            self.supplier_corp, self.doc_b01, "B0100000205", "2026-12-20", 1000.0, tax=corp_wh_tax, item_kind="service"
        )
        self._pay(b_prior_dom, "2027-01-18", self.bank_journal, withhold="withhold_pay")

        # Spoiled B01 number dated in Jan 2027 -> 608 row.
        auth_b01_b = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b01.id,
                "sequence_start": 500,
                "sequence_end": 505,
                "authorized_on": "2027-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B01-SPOIL",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="spoil.pdf"),
            }
        )
        auth_b01_b.action_activate()
        with patch.object(type(self.company), "_l10n_do_fiscal_today", lambda comp: date(2027, 1, 22)):
            spoiled_num = self.env["l10n_do_fiscal.ncf.number"]._l10n_do_fiscal_annul_unused_range(
                auth_b01_b, 500, 500, date(2027, 1, 22), "01"
            )
        self.assertEqual(spoiled_num.state, "annulled")

        # Opening carryforward from filed prior IT-1 (Dec 2026).
        prior_dec = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "12", "declaration_type": "it1"}
        )
        prior_dec.action_generate()
        prior_dec.return_line_ids.filtered(lambda ln: ln.code == "IT1_29").write({"amount": 50.0})
        prior_dec.action_confirm_card_retention(0.0, "no_card_sales")
        prior_dec._finalize_filing("REC-DEC-CF", date(2027, 1, 20))

        # Big purchase creates net-credit IT-1 in Jan 2027.
        self._create_bill(self.supplier_corp, self.doc_b01, "B0100000202", "2027-01-20", 20000.0, tax=tax_18_purch)

        # Verify E47 split across Jan & Feb 609 and IR-17.
        d609_jan = self._make_decl(2027, 1, "609")
        d609_feb = self._make_decl(2027, 2, "609")
        ir17_jan = self._make_decl(2027, 1, "ir17")
        ir17_feb = self._make_decl(2027, 2, "ir17")
        # Partial payment auto-defers withholding to final settlement per l10n_do_fiscal withholding netting.
        self.assertEqual(d609_jan.row_count, 1)
        self.assertEqual(d609_feb.row_count, 1)
        self.assertAlmostEqual(d609_jan.line_609_ids.presumed_income, 2000.0, places=2)
        self.assertAlmostEqual(d609_jan.line_609_ids.isr_withheld, 0.0, places=2)
        self.assertAlmostEqual(d609_feb.line_609_ids.presumed_income, 2000.0, places=2)
        self.assertAlmostEqual(d609_feb.line_609_ids.isr_withheld, 600.0, places=2)
        self.assertAlmostEqual({ln.code: ln.amount for ln in ir17_jan.return_line_ids}["IR17_21"], 100.0, places=2)
        self.assertAlmostEqual({ln.code: ln.amount for ln in ir17_jan.return_line_ids}["IR17_22"], 0.0, places=2)
        self.assertAlmostEqual({ln.code: ln.amount for ln in ir17_feb.return_line_ids}["IR17_22"], 600.0, places=2)

        # Verify 606 bovine type 09 passes with zero type-09 errors, and prior-month domestic resend is emitted.
        d606_jan = self._make_decl(2027, 1, "606")
        self.assertFalse(any("type09" in k or "bovine" in k for k in (d606_jan.actionable_errors or {})))
        self.assertIn("B0100000205", set(d606_jan.line_606_ids.mapped("ncf")))
        d608_jan = self._make_decl(2027, 1, "608")
        self.assertEqual(d608_jan.row_count, 1)
        self.assertEqual(d608_jan.line_608_ids.ncf, "B0100000500")

        # Verify card retention hint excludes tip and lowers on refund (4,000 * 2% = 80.00).
        it1_jan = self._make_decl(2027, 1, "it1")
        self.assertAlmostEqual(it1_jan.card_retention_estimate_amount, 80.0, places=2)
        with self.assertRaises(ValidationError):
            it1_jan.action_confirm_card_retention(-5.0, "ofv")
        with self.assertRaises(ValidationError):
            it1_jan.action_confirm_card_retention(10.0, "no_card_sales")
        it1_jan.action_confirm_card_retention(150.0, "acquirer_statement", note="Straddling week")
        self.assertEqual(it1_jan.state, "ready")
        self.assertIn("card_retention_variance", it1_jan.actionable_errors)
        self.assertEqual(it1_jan.actionable_errors["card_retention_variance"]["level"], "warning")
        jan_boxes = {ln.code: ln.amount for ln in it1_jan.return_line_ids}
        # Dec 2026 carryforward is 50.0 opening + 180.0 deductible ITBIS from b_prior_dom.
        self.assertAlmostEqual(jan_boxes["IT1_29"], 230.0, places=2)
        self.assertGreater(jan_boxes["IT1_27"], 0.0)
        self.assertGreater(jan_boxes["IT1_34"], 0.0)

        # Verify zero_confirmed works on card retention and updates fingerprint.
        fp_before = it1_jan.source_fingerprint
        it1_jan.action_confirm_card_retention(0.0, "exempt_certificate")
        self.assertEqual(it1_jan.card_retention_status, "zero_confirmed")
        self.assertNotEqual(it1_jan.source_fingerprint, fp_before)

        # Non-anchor / wrong type guard.
        with self.assertRaises(UserError):
            d606_jan.action_confirm_card_retention(0.0, "no_card_sales")

        # Verify D9 guards in 606 (B02, missing modified_ncf, non-doc journal, exempt paid individual service).
        self._create_bill(self.supplier_corp, self.doc_b02, "B0200000301", "2027-04-01", 100.0, tax=tax_18_purch)
        self._create_bill(
            self.supplier_corp,
            self.doc_b04,
            "B0400000302",
            "2027-04-02",
            100.0,
            tax=tax_18_purch,
            move_type="in_refund",
        )
        b_exempt_ind = self._create_bill(
            self.supplier_person, self.doc_b01, "B0100000303", "2027-04-03", 500.0, tax=None, item_kind="service"
        )
        self._pay(b_exempt_ind, "2027-04-05", self.bank_journal)
        non_doc_journal = self.env["account.journal"].create(
            {
                "name": "Non-Doc Purchase",
                "code": "NDPUR",
                "type": "purchase",
                "company_id": self.company.id,
                "l10n_latam_use_documents": False,
            }
        )
        non_doc_bill = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.supplier_corp.id,
                    "journal_id": non_doc_journal.id,
                    "company_id": self.company.id,
                    "invoice_date": "2027-04-04",
                    "date": "2027-04-04",
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Unreported", "account_id": self.expense_account.id, "price_unit": 250.0}
                        )
                    ],
                }
            )
        )
        non_doc_bill.action_post()

        res_apr = self.serializer.build_606(self.company, date(2027, 4, 1), date(2027, 4, 30))
        self.assertTrue(any(k.startswith("606_consumer_purchase_itbis_") for k in res_apr["issues"]))
        self.assertNotIn("B0200000301", {r[3] for r in res_apr["rows"]})
        self.assertTrue(any(k.startswith("606_missing_origin_") for k in res_apr["issues"]))
        self.assertIn(f"missing_606_isr_type_individual_service_{b_exempt_ind.id}", res_apr["issues"])
        self.assertIn(f"606_non_doc_journal_{non_doc_bill.id}", res_apr["issues"])
        self.assertEqual(res_apr["issues"][f"606_non_doc_journal_{non_doc_bill.id}"]["level"], "warning")

    def test_month_c_zero_activity_electronic_issuer(self):
        d606 = self._make_decl(2027, 3, "606")
        d607 = self._make_decl(2027, 3, "607")
        d608 = self._make_decl(2027, 3, "608")
        d609 = self._make_decl(2027, 3, "609")
        it1 = self._make_decl(2027, 3, "it1")

        self.assertEqual(d606.filing_obligation, "zero")
        self.assertFalse(d606.attachment_id)
        self.assertEqual(d607.filing_obligation, "not_due")
        self.assertFalse(d607.attachment_id)
        self.assertEqual(d608.filing_obligation, "not_due")
        self.assertFalse(d608.attachment_id)
        self.assertEqual(d609.filing_obligation, "not_due")
        self.assertFalse(d609.attachment_id)
        self.assertEqual(it1.state, "ready")
        self.assertEqual(it1.filing_obligation, "zero")

    def test_review_fixes_full_ncf_box27_guard_and_amendment_provenance(self):
        from ..models.serializers import _full_ncf

        class _StubDocType:
            def __init__(self, prefix):
                self.doc_code_prefix = prefix

        class _StubMove:
            def __init__(self, ncf, prefix):
                self._ncf = ncf
                self.l10n_latam_document_type_id = _StubDocType(prefix)

            def _l10n_do_get_ncf(self):
                return self._ncf

        self.assertEqual(_full_ncf(_StubMove("A010010010100000001", "B01")), "A010010010100000001")
        self.assertEqual(_full_ncf(_StubMove("100000001", "B01")), "100000001")
        self.assertEqual(_full_ncf(_StubMove("00000001", "B01")), "B0100000001")
        self.assertEqual(_full_ncf(_StubMove("0000000001", "E31")), "E310000000001")

        # Confirming Box 27 on an ungenerated draft IT-1 populates return_line_ids and blocks inline edit.
        draft_it1 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2027, "period_month": "5", "declaration_type": "it1"}
        )
        self.assertFalse(draft_it1.return_line_ids)
        draft_it1.action_confirm_card_retention(250.0, "ofv", note="Confirmed before generate")
        self.assertTrue(draft_it1.return_line_ids)
        self.assertEqual(draft_it1.state, "ready")
        box27_line = draft_it1.return_line_ids.filtered(lambda ln: ln.code == "ANEXO_A_27")
        self.assertEqual(len(box27_line), 1)
        self.assertFalse(box27_line.is_editable)
        self.assertAlmostEqual(box27_line.amount, 250.0, places=2)
        with self.assertRaises(UserError):
            box27_line.write({"amount": 999.0})

        # Amending a filed IT-1 preserves card retention provenance on Revision 2.
        draft_it1._finalize_filing("REC-IT1-202705", date(2027, 6, 20))
        amend_action = draft_it1.action_create_amendment()
        rev2 = self.Declaration.browse(amend_action["res_id"])
        self.assertEqual(rev2.card_retention_status, "confirmed")
        self.assertEqual(rev2.card_retention_source, "ofv")
        self.assertAlmostEqual(rev2.card_retention_confirmed_amount, 250.0, places=2)
        self.assertEqual(rev2.card_retention_confirmed_by, self.env.user)
        self.assertEqual(rev2.card_retention_confirmed_on, draft_it1.card_retention_confirmed_on)
        self.assertEqual(rev2.card_retention_note, "Confirmed before generate")

    def test_withholding_isolation_and_609_unresolved(self):
        tax_group = self.chart.ref("tax_group_moral_services")
        ret_30 = self.chart.ref("ret_30_tax_moral")
        royalties_tax = self.chart.ref("ret_15_income_foreign_royalties_technology")

        # Paid test_mode bill with withholding must not leak into IT-1 Section A or IR-17.
        b_test = self._create_bill(
            self.supplier_corp, self.doc_e31, "E310000080001", "2027-06-05", 1000.0, tax=tax_group, item_kind="service"
        )
        self._pay(b_test, "2027-06-10", self.bank_journal, withhold="withhold_pay")

        # Mixed payment reconciling eligible B01 + test_mode E31: accumulate only B01's share.
        b_elig = self._create_bill(
            self.supplier_corp, self.doc_b01, "B0100008002", "2027-07-05", 1000.0, tax=tax_group, item_kind="service"
        )
        # Use B01 for b_drop so ret_30_tax_moral (NG 02-2026 exempt on E31) has equal weight on both bills.
        b_drop = self._create_bill(
            self.supplier_corp, self.doc_b01, "B0100008003", "2027-07-05", 1000.0, tax=tax_group, item_kind="service"
        )
        mixed_pay = (
            self.env["account.payment"]
            .with_company(self.company)
            .create(
                {
                    "payment_type": "outbound",
                    "partner_type": "supplier",
                    "partner_id": self.supplier_corp.id,
                    "journal_id": self.bank_journal.id,
                    "date": "2027-07-15",
                    "amount": 2360.0,
                    "withhold": "withhold_pay",
                    "withholding_line_ids": [
                        Command.create(
                            {
                                "tax_id": ret_30.id,
                                "base_amount": 2000.0,
                                "amount": 108.0,
                                "account_id": self.company.withholding_tax_base_account_id.id,
                            }
                        )
                    ],
                }
            )
        )
        mixed_pay.action_post()
        (
            mixed_pay.move_id.line_ids.filtered(lambda aml: aml.account_id.account_type == "liability_payable")
            | (b_elig | b_drop).line_ids.filtered(lambda aml: aml.account_id.account_type == "liability_payable")
        ).reconcile()

        # Prior-month unresolved E47 paid in Aug 2027 blocks 609 from becoming not_due/ready.
        b_e47_unres = self._create_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000080004",
            "2027-07-08",
            1000.0,
            tax=royalties_tax,
            item_kind="service",
            ref="UNRESE47",
        )
        self._pay(b_e47_unres, "2027-08-12", self.bank_journal, withhold="withhold_pay")

        status_map = {
            b_test.id: ("exclude", "test_mode"),
            b_drop.id: ("exclude", "test_mode"),
            b_e47_unres.id: ("unresolved", "pending"),
        }
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_dgii_report_eligibility",
            lambda move: status_map.get(move.id, ("include", None)),
        ):
            streams = self.env["l10n_do_dgii_reports.event.streams"]
            wh_jun = streams.withholding_stream(self.company, date(2027, 6, 1), date(2027, 6, 30))
            self.assertFalse(wh_jun["bill_withholdings"])
            self.assertFalse(wh_jun["it1_section_a_bases"])
            self.assertFalse(wh_jun["ir17_boxes"])

            wh_jul = streams.withholding_stream(self.company, date(2027, 7, 1), date(2027, 7, 31))
            self.assertAlmostEqual(wh_jul["bill_withholdings"][b_elig.id]["itbis_withheld"], 54.0, places=2)
            self.assertNotIn(b_drop.id, wh_jul["bill_withholdings"])
            self.assertAlmostEqual(wh_jul["it1_section_a_bases"].get("IT1_43", 0.0), 1000.0, places=2)

            d609_aug = self._make_decl(2027, 8, "609")
            self.assertEqual(d609_aug.state, "draft")
            self.assertEqual(d609_aug.filing_obligation, "required")
            self.assertIn(f"unresolved_ecf_{b_e47_unres.id}", d609_aug.actionable_errors)

    def test_box27_wizard_stale_external_value_and_zero_tx_count(self):
        # Seed a stale external value for ANEXO_A_27 and confirm it is always ignored.
        expr_27 = self.env.ref("l10n_do_dgii_reports.anexo_a_27").expression_ids.filtered(
            lambda e: e.label == "balance"
        )[:1]
        self.env["account.report.external.value"].create(
            {
                "name": "STALE_27",
                "value": 999.0,
                "date": date(2027, 9, 30),
                "company_id": self.company.id,
                "target_report_expression_id": expr_27.id,
            }
        )
        it1 = self._make_decl(2027, 9, "it1")
        self.assertAlmostEqual(it1.return_line_ids.filtered(lambda ln: ln.code == "ANEXO_A_27").amount, 0.0, places=2)
        self.assertIn("legacy_box27_external_value", it1.actionable_errors or {})
        self.assertEqual(it1.actionable_errors["legacy_box27_external_value"]["level"], "warning")
        wiz_action = it1.action_open_card_retention_wizard()
        wiz = (
            self.env["l10n_do_dgii_reports.card.retention.wizard"]
            .with_company(self.company)
            .with_context(**wiz_action["context"])
            .create({"declaration_id": it1.id, "amount": 200.0, "source": "acquirer_statement", "note": "Statement"})
        )
        wiz.action_confirm()
        self.assertEqual(it1.card_retention_status, "confirmed")
        self.assertAlmostEqual(it1.return_line_ids.filtered(lambda ln: ln.code == "ANEXO_A_27").amount, 200.0, places=2)
        self.assertNotIn("card_retention_variance", it1.actionable_errors or {})
        self.assertNotIn("legacy_box27_external_value", it1.actionable_errors or {})
        reopened_vals = (
            self.env["l10n_do_dgii_reports.card.retention.wizard"]
            .with_company(self.company)
            .with_context(**it1.action_open_card_retention_wizard()["context"])
            .default_get(["declaration_id", "amount", "source", "note"])
        )
        self.assertEqual(reopened_vals.get("source"), "acquirer_statement")
        self.assertAlmostEqual(reopened_vals.get("amount"), 200.0, places=2)
        self.assertEqual(reopened_vals.get("note"), "Statement")

    def test_card_sales_by_settlement_date_and_unpaid_cn(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: self.doc_e31 | self.doc_e34,
        ):
            inv = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000081001", "2027-10-29", 10000.0, tax=tax_18_sale
            )
            self._pay(inv, "2027-11-05", self.card_journal)
            # Unpaid credit note must not reduce the card retention estimate.
            self._create_sale(
                self.customer_rnc,
                self.doc_e34,
                "E340000081001",
                "2027-11-06",
                2000.0,
                tax=tax_18_sale,
                move_type="out_refund",
                reversed_entry=inv,
            )
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        oct_sum = streams.card_sales_summary(self.company, date(2027, 10, 1), date(2027, 10, 31))
        nov_sum = streams.card_sales_summary(self.company, date(2027, 11, 1), date(2027, 11, 30))
        self.assertAlmostEqual(oct_sum["estimate_amount"], 0.0, places=2)
        self.assertAlmostEqual(nov_sum["estimate_amount"], 200.0, places=2)
        self.assertEqual(nov_sum["tx_count"], 1)

    def test_regime_date_precedence_pre_transition_post(self):
        comp = self.env["res.company"].create(
            {
                "name": "Cutover Precedence SRL",
                "country_id": self.do_country.id,
                "currency_id": self.dop.id,
                "vat": "133662574",
                "l10n_do_fiscal_ecf_only_from": "2026-06-15",
            }
        )
        comp.partner_id.l10n_do_dgii_electronic_issuer = True
        self.env.user.company_ids |= comp
        env_c = self.env(context=dict(self.env.context, allowed_company_ids=[comp.id]))
        comp = comp.with_env(env_c)
        self.env["account.chart.template"].try_loading("do", comp, install_demo=False)
        for year, month, expected in ((2026, 5, "zero"), (2026, 6, "zero"), (2026, 7, "not_due")):
            decl = (
                env_c["l10n_do_dgii_reports.declaration"]
                .with_company(comp)
                .create(
                    {"company_id": comp.id, "period_year": year, "period_month": str(month), "declaration_type": "607"}
                )
            )
            decl.action_generate()
            self.assertEqual(decl.filing_obligation, expected)

    def test_consumer_purchases_b02_e32_and_606_invalid_dup_ncf(self):
        tax_18_purch = self.chart.ref("tax_18_purch")
        b02_no_tax = self._create_bill(self.supplier_corp, self.doc_b02, "B0200009001", "2028-01-02", 100.0, tax=None)
        e32_no_tax = self._create_bill(self.supplier_corp, self.doc_e32, "E320000009002", "2028-01-03", 100.0, tax=None)
        b02_tax = self._create_bill(
            self.supplier_corp, self.doc_b02, "B0200009003", "2028-01-04", 100.0, tax=tax_18_purch
        )
        e32_tax = self._create_bill(
            self.supplier_corp, self.doc_e32, "E320000009004", "2028-01-05", 100.0, tax=tax_18_purch
        )

        # Seed malformed historical NCF and duplicate RNC+NCF bypassing _post constraints.
        b_bad = self._create_bill(self.supplier_corp, self.doc_b01, "B0100009005", "2028-01-06", 100.0, tax=None)
        self.env.cr.execute(
            "UPDATE account_move SET name = '100000001' WHERE id = %s",
            [b_bad.id],
        )
        b_bad.invalidate_recordset(["name", "l10n_latam_document_number"])

        self._create_bill(self.supplier_corp, self.doc_b01, "B0100009010", "2028-01-07", 100.0, tax=None)
        b_dup2 = self._create_bill(self.supplier_corp, self.doc_b01, "B0100009011", "2028-01-08", 100.0, tax=None)
        # Omit the document-type prefix on b_dup2.name to bypass unique_name_latam while colliding in 606.
        self.env.cr.execute("UPDATE account_move SET name = 'B0100009010' WHERE id = %s", [b_dup2.id])
        b_dup2.invalidate_recordset(["name", "l10n_latam_document_number"])

        res_606 = self.serializer.build_606(self.company, date(2028, 1, 1), date(2028, 1, 31))
        self.assertEqual(res_606["issues"][f"606_consumer_purchase_{b02_no_tax.id}"]["level"], "warning")
        self.assertEqual(res_606["issues"][f"606_consumer_purchase_{e32_no_tax.id}"]["level"], "warning")
        self.assertEqual(res_606["issues"][f"606_consumer_purchase_itbis_{b02_tax.id}"]["level"], "danger")
        self.assertEqual(res_606["issues"][f"606_consumer_purchase_itbis_{e32_tax.id}"]["level"], "danger")
        self.assertIn(f"606_invalid_ncf_{b_bad.id}", res_606["issues"])
        self.assertIn(f"606_duplicate_ncf_{b_dup2.id}", res_606["issues"])

        it1 = self._make_decl(2028, 1, "it1")
        self.assertIn(f"it1_consumer_purchase_itbis_{b02_tax.id}", it1.actionable_errors)
        self.assertIn(f"it1_consumer_purchase_itbis_{e32_tax.id}", it1.actionable_errors)

    def test_legacy_unlinked_cross_month_and_annulled_contingency_originals(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        cont = self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "authority_reference": "OFV-CONT-202802",
                "date_start": "2028-02-01",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="cont2.pdf"),
            }
        )
        auth_b01 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b01.id,
                "sequence_start": 900,
                "sequence_end": 910,
                "authorized_on": "2028-01-01",
                "valid_through": "2028-12-31",
                "authority_reference": "DGII-B01-2028",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="b01_2028.pdf"),
            }
        )
        auth_b01.action_activate()
        with (
            patch.object(type(self.company), "_l10n_do_fiscal_today", lambda comp: date(2028, 2, 5)),
            patch.object(
                self.env.registry["account.move"],
                "_l10n_do_fiscal_e_document_types",
                lambda move: self.doc_e31,
            ),
        ):
            orig_b01 = self._create_sale(self.customer_rnc, self.doc_b01, False, "2028-02-05", 4000.0, tax=tax_18_sale)
            orig_b01_annulled = self._create_sale(
                self.customer_rnc, self.doc_b01, False, "2028-02-05", 2500.0, tax=tax_18_sale
            )
            repl_e31 = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000090001", "2028-03-01", 4000.0, tax=tax_18_sale
            )
        # Annul the second contingency B01 original so it is excluded from Anexo A / IT-1.
        with patch.object(type(self.company), "_l10n_do_fiscal_today", lambda comp: date(2028, 2, 10)):
            self.env["l10n_do_fiscal.ncf.annulment"].with_company(self.company).create(
                {
                    "mode": "invoice",
                    "move_id": orig_b01_annulled.id,
                    "annulled_on": "2028-02-10",
                    "annulment_reason": "01",
                }
            ).action_annul()
        # Detach l10n_do_contingency_id to simulate a legacy unlinked original with validated replacement.
        self.env.cr.execute("UPDATE account_move SET l10n_do_contingency_id = NULL WHERE id = %s", [orig_b01.id])
        orig_b01.invalidate_recordset(["l10n_do_contingency_id"])
        orig_b01._l10n_do_fiscal_link_contingency_replacement(repl_e31, accepted_on="2028-03-01")
        self.assertTrue(cont.id)

        d607_feb = self._make_decl(2028, 2, "607")
        d608_feb = self._make_decl(2028, 2, "608")
        it1_feb = self._make_decl(2028, 2, "it1")
        it1_mar = self._make_decl(2028, 3, "it1")
        self.assertEqual(d607_feb.filing_obligation, "not_due")
        self.assertEqual(d608_feb.row_count, 1)
        self.assertEqual(d608_feb.line_608_ids.ncf, orig_b01_annulled._l10n_do_get_ncf())
        self.assertAlmostEqual(
            it1_feb.return_line_ids.filtered(lambda ln: ln.code == "IT1_11").amount, 4000.0, places=2
        )
        self.assertAlmostEqual(it1_mar.return_line_ids.filtered(lambda ln: ln.code == "IT1_11").amount, 0.0, places=2)

    def test_inbound_mixed_payment_rejected_609_and_unresolved_e47_cn(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        royalties_tax = self.chart.ref("ret_15_income_foreign_royalties_technology")
        sale_wh_tag = self.env["account.account.tag"].search([("name", "=", "tax.wh.itbis.sale")], limit=1)
        if not sale_wh_tag:
            sale_wh_tag = self.env["account.account.tag"].create(
                {"name": "tax.wh.itbis.sale", "applicability": "taxes"}
            )
        sale_wh_tax = self.env["account.tax"].create(
            {
                "name": "Test Sale ITBIS Withholding",
                "amount": -18.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "is_withholding_tax": True,
                "repartition_line_ids": [
                    Command.create({"repartition_type": "base", "document_type": "invoice"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "invoice",
                            "account_id": self.company.withholding_tax_base_account_id.id,
                            "tag_ids": [Command.set([sale_wh_tag.id])],
                        }
                    ),
                    Command.create({"repartition_type": "base", "document_type": "refund"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "refund",
                            "account_id": self.company.withholding_tax_base_account_id.id,
                            "tag_ids": [Command.set([sale_wh_tag.id])],
                        }
                    ),
                ],
            }
        )

        # Two equal E31 invoices settled by one inbound payment with RD$ 1,080.00 withheld.
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: self.doc_e31 | self.doc_e34,
        ):
            inv_ok = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000091001", "2028-04-05", 6000.0, tax=tax_18_sale
            )
            inv_rej = self._create_sale(
                self.customer_rnc, self.doc_e31, "E310000091002", "2028-04-05", 6000.0, tax=tax_18_sale
            )
        mixed_in_pay = (
            self.env["account.payment"]
            .with_company(self.company)
            .create(
                {
                    "payment_type": "inbound",
                    "partner_type": "customer",
                    "partner_id": self.customer_rnc.id,
                    "journal_id": self.bank_journal.id,
                    "date": "2028-04-10",
                    # Odoo account.payment.amount is the gross invoice total before withholding.
                    "amount": 14160.0,
                    "withhold": "withhold_pay",
                    "withholding_line_ids": [
                        Command.create(
                            {
                                "tax_id": sale_wh_tax.id,
                                "base_amount": 12000.0,
                                "amount": 1080.0,
                                "account_id": self.company.withholding_tax_base_account_id.id,
                            }
                        )
                    ],
                }
            )
        )
        mixed_in_pay.action_post()
        (
            mixed_in_pay.move_id.line_ids.filtered(lambda aml: aml.account_id.account_type == "asset_receivable")
            | (inv_ok | inv_rej).line_ids.filtered(lambda aml: aml.account_id.account_type == "asset_receivable")
        ).reconcile()

        # Cross-month rejected March E47 paid in April (without withholding on payment).
        e47_rej = self._create_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000091001",
            "2028-03-10",
            1000.0,
            tax=royalties_tax,
            item_kind="service",
            ref="REJE47",
        )
        self._pay(e47_rej, "2028-04-15", self.bank_journal)

        # Paid May E47 with an unresolved E34 credit note.
        e47_paid = self._create_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000091002",
            "2028-05-05",
            2000.0,
            tax=royalties_tax,
            item_kind="service",
            ref="PAIDE47CN",
        )
        self._pay(e47_paid, "2028-05-12", self.bank_journal, withhold="withhold_pay")
        e47_cn = self._create_bill(
            self.supplier_foreign,
            self.doc_e34,
            "E340000091002",
            "2028-05-08",
            500.0,
            tax=royalties_tax,
            move_type="in_refund",
            reversed_entry=e47_paid,
            ref="CNE47",
        )

        status_map = {
            inv_rej.id: ("exclude", "rejected"),
            e47_rej.id: ("exclude", "rejected"),
            e47_cn.id: ("unresolved", "pending"),
        }
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_dgii_report_eligibility",
            lambda move: status_map.get(move.id, ("include", None)),
        ):
            streams = self.env["l10n_do_dgii_reports.event.streams"]
            wh_apr = streams.withholding_stream(self.company, date(2028, 4, 1), date(2028, 4, 30))
            self.assertAlmostEqual(wh_apr["invoice_withholdings"][inv_ok.id]["itbis_withheld"], 540.0, places=2)
            self.assertNotIn(inv_rej.id, wh_apr["invoice_withholdings"])

            it1_apr = self._make_decl(2028, 4, "it1")
            self.assertAlmostEqual(
                it1_apr.return_line_ids.filtered(lambda ln: ln.code == "ANEXO_A_29").amount, 540.0, places=2
            )
            ir17_apr = self._make_decl(2028, 4, "ir17")
            d609_apr = self._make_decl(2028, 4, "609")
            self.assertTrue(any(f"excluded_ecf_{e47_rej.id}" in k for k in (ir17_apr.actionable_errors or {})))
            self.assertIn(f"excluded_ecf_{e47_rej.id}", d609_apr.actionable_errors or {})
            self.assertEqual(d609_apr.actionable_errors[f"excluded_ecf_{e47_rej.id}"]["level"], "warning")
            self.assertEqual(d609_apr.filing_obligation, "not_due")

            d609_may = self._make_decl(2028, 5, "609")
            self.assertEqual(d609_may.state, "draft")
            self.assertEqual(d609_may.filing_obligation, "required")
            self.assertIn(f"unresolved_ecf_{e47_cn.id}", d609_may.actionable_errors or {})
            self.assertEqual(d609_may.actionable_errors[f"unresolved_ecf_{e47_cn.id}"]["level"], "danger")

    def test_pending_and_accepted_cross_month_contingency_single_sale_dedup(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        cont = self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "authority_reference": "OFV-CONT-202806",
                "date_start": "2028-06-01",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="cont3.pdf"),
            }
        )
        auth_b01 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b01.id,
                "sequence_start": 950,
                "sequence_end": 960,
                "authorized_on": "2028-01-01",
                "valid_through": "2028-12-31",
                "authority_reference": "DGII-B01-2028B",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="b01_2028b.pdf"),
            }
        )
        auth_b01.action_activate()
        with (
            patch.object(type(self.company), "_l10n_do_fiscal_today", lambda comp: date(2028, 6, 5)),
            patch.object(
                self.env.registry["account.move"],
                "_l10n_do_fiscal_e_document_types",
                lambda move: self.doc_e31,
            ),
        ):
            orig_b01 = self._create_sale(self.customer_rnc, self.doc_b01, False, "2028-06-05", 5000.0, tax=tax_18_sale)
            repl_e31 = (
                self.env["account.move"]
                .with_company(self.company)
                .create(
                    {
                        "move_type": "out_invoice",
                        "partner_id": self.customer_rnc.id,
                        "company_id": self.company.id,
                        "invoice_date": "2028-07-02",
                        "date": "2028-07-02",
                        "l10n_latam_document_type_id": self.doc_e31.id,
                        "l10n_latam_document_number": "E310000095001",
                        "l10n_do_fiscal_income_type": "01",
                        "invoice_line_ids": [
                            Command.create(
                                {
                                    "name": "Golden sale",
                                    "account_id": self.income_account.id,
                                    "price_unit": 5000.0,
                                    "tax_ids": [Command.set(tax_18_sale.ids)],
                                }
                            )
                        ],
                    }
                )
            )
            self.assertEqual(orig_b01.l10n_do_contingency_id, cont)
            orig_b01._l10n_do_fiscal_register_pending_contingency_replacement(repl_e31)
            repl_e31.action_post()
        self.assertEqual(orig_b01.l10n_do_contingency_replacement_state, "pending")
        offset = repl_e31.l10n_do_contingency_offset_move_id
        self.assertTrue(offset)
        self.assertEqual(offset.state, "posted")

        # Verify GL Receivable, Revenue, and ITBIS account balances stay at exact 1x across orig + repl + offset.
        gl_lines = (orig_b01 | repl_e31 | offset).line_ids.filtered(
            lambda line: line.display_type not in ("line_section", "line_note")
        )
        tax_account_ids = set(orig_b01.line_ids.filtered("tax_line_id").account_id.ids)
        self.assertAlmostEqual(
            sum(line.balance for line in gl_lines if line.account_id.account_type == "asset_receivable"),
            5900.0,
            places=2,
        )
        self.assertAlmostEqual(
            sum(line.balance for line in gl_lines if line.account_id.account_type == "income"), -5000.0, places=2
        )
        self.assertAlmostEqual(
            sum(line.balance for line in gl_lines if line.account_id.id in tax_account_ids), -900.0, places=2
        )

        streams = self.env["l10n_do_dgii_reports.event.streams"]
        # Real standalone eligibility (no mock): June = 1 sale, July = 0 sales while replacement is pending.
        jun_standalone = streams.document_stream(self.company, date(2028, 6, 1), date(2028, 6, 30))
        jul_standalone = streams.document_stream(self.company, date(2028, 7, 1), date(2028, 7, 31))
        self.assertEqual(jun_standalone["sales_moves"], orig_b01)
        self.assertFalse(jul_standalone["sales_moves"])
        self.assertEqual(cont.pending_replacement_count, 1)

        # Pending/unresolved cross-month replacement still surfaces E31 in unresolved_sales.
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_dgii_report_eligibility",
            lambda move: ("unresolved", "queued") if move == repl_e31 else ("include", None),
        ):
            jun = streams.document_stream(self.company, date(2028, 6, 1), date(2028, 6, 30))
            jul = streams.document_stream(self.company, date(2028, 7, 1), date(2028, 7, 31))
            self.assertEqual(jun["sales_moves"], orig_b01)
            self.assertFalse(jul["sales_moves"])
            self.assertEqual([m for m, _r in jul["unresolved_sales"]], [repl_e31])

        # Rejected replacement keeps B01 counted once and leaves pending count at 1.
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_dgii_report_eligibility",
            lambda move: ("exclude", "authority_rejected") if move == repl_e31 else ("include", None),
        ):
            jun_rej = streams.document_stream(self.company, date(2028, 6, 1), date(2028, 6, 30))
            jul_rej = streams.document_stream(self.company, date(2028, 7, 1), date(2028, 7, 31))
            self.assertEqual(jun_rej["sales_moves"], orig_b01)
            self.assertFalse(jul_rej["sales_moves"])
            self.assertEqual(cont.pending_replacement_count, 1)

        # Accepted cross-month replacement still counts B01 once in June and zero in July, and drops pending to 0.
        orig_b01._l10n_do_fiscal_link_contingency_replacement(repl_e31, accepted_on="2028-07-02")
        jun_ok = streams.document_stream(self.company, date(2028, 6, 1), date(2028, 6, 30))
        jul_ok = streams.document_stream(self.company, date(2028, 7, 1), date(2028, 7, 31))
        self.assertEqual(jun_ok["sales_moves"], orig_b01)
        self.assertFalse(jul_ok["sales_moves"])
        self.assertFalse(jul_ok["unresolved_sales"])
        self.assertEqual(cont.pending_replacement_count, 0)
