# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes

from ..tools.acquirer_csv import (
    MAX_CSV_BYTES,
    MAX_CSV_ROWS,
    AcquirerCsvError,
    parse_acquirer_retention_csv,
)
from .common import patch_external_ecf_posting_guards


def _valid_cedula(stem_10="0011234567"):
    weights = (1, 2, 1, 2, 1, 2, 1, 2, 1, 2)
    total = sum((int(d) * w) // 10 + (int(d) * w) % 10 for d, w in zip(stem_10, weights, strict=True))
    return f"{stem_10}{(10 - (total % 10)) % 10}"


@tagged("post_install", "-at_install")
class TestAcquirerCsvParser(TransactionCase):
    def test_azul_csv_with_utf8_bom_refunds_and_straddling_week(self):
        csv_text = (
            "Fecha Lote,Numero Lote,Monto Bruto,Retencion ITBIS,Comision Azul\n"
            "2026-06-05,L-001,10000.00,200.00,350.00\n"
            "2026-06-12,L-002,-1000.00,-20.00,-35.00\n"
            "2026-05-30,L-000,2000.00,40.00,70.00\n"
        )
        raw = b"\xef\xbb\xbf" + csv_text.encode("utf-8")
        result = parse_acquirer_retention_csv(raw, "2026-06")
        self.assertEqual(
            result,
            {
                "acquirer_detected": "azul",
                "row_count": 3,
                "in_period_row_count": 2,
                "outside_period_row_count": 1,
                "refund_row_count": 1,
                "in_period_gross_total": "9000.00",
                "in_period_retained_total": "180.00",
                "in_period_commission_total": "315.00",
                "outside_period_retained_total": "40.00",
                "warnings": result["warnings"],
                "warning_items": [
                    {
                        "code": "outside_period_rows",
                        "params": {
                            "count": 1,
                            "period": "2026-06",
                            "min_date": "2026-05-30",
                            "max_date": "2026-05-30",
                            "outside_retained_total": "40.00",
                        },
                    },
                    {"code": "refund_rows_included", "params": {"count": 1}},
                ],
            },
        )
        self.assertTrue(any("outside 2026-06" in w for w in result["warnings"]))
        self.assertTrue(any("Fri-Thu" in w for w in result["warnings"]))
        self.assertTrue(any("refund" in w.lower() for w in result["warnings"]))

    def test_cardnet_semicolon_latin1_and_european_decimals(self):
        csv_text = (
            "Fecha Trx;No. Autorización;Importe Bruto;Ret. ITBIS;Comisión CardNet\n"
            "15/06/2026;AUT-01;1.250,50;25,01;43,77\n"
            "01/07/2026;AUT-02;500,00;10,00;17,50\n"
        )
        raw = csv_text.encode("latin-1")
        result = parse_acquirer_retention_csv(raw, "2026-06")
        self.assertEqual(result["acquirer_detected"], "cardnet")
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["in_period_row_count"], 1)
        self.assertEqual(result["outside_period_row_count"], 1)
        self.assertEqual(result["in_period_gross_total"], "1250.50")
        self.assertEqual(result["in_period_retained_total"], "25.01")
        self.assertEqual(result["in_period_commission_total"], "43.77")
        self.assertEqual(result["outside_period_retained_total"], "10.00")

    def test_generic_and_explicit_column_map(self):
        generic_csv = "date,gross,retained,commission,reference\n2026-06-10,5000.00,100.00,150.00,REF-1\n"
        res_generic = parse_acquirer_retention_csv(generic_csv, "2026-06")
        self.assertEqual(res_generic["acquirer_detected"], "generic")
        self.assertEqual(res_generic["in_period_retained_total"], "100.00")

        custom_csv = "settlement_day,gross_col,itbis_col,fee_col,txn_id\n2026-06-20,3000.00,60.00,90.00,TXN-9\n"
        res_mapped = parse_acquirer_retention_csv(
            custom_csv,
            "2026-06",
            column_map={
                "date": "settlement_day",
                "gross": "gross_col",
                "retained": "itbis_col",
                "commission": "fee_col",
                "reference": "txn_id",
            },
        )
        self.assertEqual(res_mapped["acquirer_detected"], "generic")
        self.assertEqual(res_mapped["in_period_gross_total"], "3000.00")
        self.assertEqual(res_mapped["in_period_retained_total"], "60.00")
        self.assertEqual(res_mapped["in_period_commission_total"], "90.00")

    def test_formula_injection_sanitization_and_rejections(self):
        evil_csv = (
            "date,gross,retained,commission,reference\n"
            "2026-06-10,1000.00,20.00,30.00,\"=CMD|' /C calc'!A0\r\n\"\n"
            "2026-06-11,500.00,10.00,15.00,\t+SUM(A1)\n"
            "2026-06-12,500.00,10.00,15.00,@HYPERLINK(1)\n"
            "2026-06-13,500.00,10.00,15.00,-1+2\n"
        )
        result = parse_acquirer_retention_csv(evil_csv, "2026-06")
        self.assertTrue(result["warnings"])
        for warning in result["warnings"]:
            self.assertFalse(warning.startswith(("=", "+", "-", "@", "\t", "\r")))
            self.assertNotIn("\t", warning)
            self.assertNotIn("\r", warning)
            self.assertNotIn("\n", warning)
            self.assertNotIn("=CMD", warning)

        # Missing retention column.
        with self.assertRaisesRegex(ValueError, "retention"):
            parse_acquirer_retention_csv("date,gross,commission\n2026-06-01,100.00,3.00\n", "2026-06")
        # Bad number.
        with self.assertRaisesRegex(ValueError, "invalid number"):
            parse_acquirer_retention_csv("date,gross,retained\n2026-06-01,abc,2.00\n", "2026-06")
        # Invalid date.
        with self.assertRaisesRegex(ValueError, "invalid date"):
            parse_acquirer_retention_csv("date,gross,retained\n2026-13-45,100.00,2.00\n", "2026-06")
        # Invalid period.
        with self.assertRaisesRegex(ValueError, "YYYY-MM"):
            parse_acquirer_retention_csv("date,gross,retained\n2026-06-01,100.00,2.00\n", "2026-13")
        # Oversized file.
        oversized = b"date,gross,retained\n" + (b"2026-06-01,100.00,2.00\n" * ((MAX_CSV_BYTES // 22) + 5))
        with self.assertRaisesRegex(ValueError, "maximum allowed size"):
            parse_acquirer_retention_csv(oversized, "2026-06")
        # Too many rows.
        too_many_rows = "date,gross,retained\n" + ("2026-06-01,1,0.02\n" * (MAX_CSV_ROWS + 1))
        with self.assertRaisesRegex(ValueError, "row count"):
            parse_acquirer_retention_csv(too_many_rows, "2026-06")
        # Unknown column_map key.
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            parse_acquirer_retention_csv("date,gross,retained\n2026-06-01,100,2\n", "2026-06", column_map={"foo": "x"})
        # Missing mapped header.
        with self.assertRaises(AcquirerCsvError) as ctx:
            parse_acquirer_retention_csv(
                "date,gross,retained\n2026-06-01,100,2\n", "2026-06", column_map={"retained": "nope"}
            )
        self.assertEqual(ctx.exception.code, "mapped_column_not_found")

    def test_round1_parser_hardening_and_translation(self):
        # UTF-8 BOM prepended to Latin-1 Spanish headers.
        bom_latin1 = b"\xef\xbb\xbf" + (
            "Fecha Trx;No. Autorización;Importe Bruto;Ret. ITBIS;Comisión CardNet\n"
            "15/06/2026;AUT-01;1.250,50;25,01;43,77\n"
        ).encode("latin-1")
        parsed_bom = parse_acquirer_retention_csv(bom_latin1, "2026-06")
        self.assertEqual(parsed_bom["acquirer_detected"], "cardnet")
        self.assertEqual(parsed_bom["in_period_retained_total"], "25.01")

        # Duplicate normalized headers rejected.
        with self.assertRaises(AcquirerCsvError) as ctx:
            parse_acquirer_retention_csv("date,gross,retained,retained\n2026-06-01,100,2,3\n", "2026-06")
        self.assertEqual(ctx.exception.code, "duplicate_header")

        with self.assertRaises(AcquirerCsvError) as ctx:
            parse_acquirer_retention_csv("Date,date,gross,retained\n2026-06-01,2026-06-01,100,2\n", "2026-06")
        self.assertEqual(ctx.exception.code, "duplicate_header")

        # Overlapping column_map roles rejected.
        with self.assertRaises(AcquirerCsvError) as ctx:
            parse_acquirer_retention_csv(
                "date,gross,retained\n2026-06-01,100,2\n",
                "2026-06",
                column_map={"gross": "gross", "retained": "gross"},
            )
        self.assertEqual(ctx.exception.code, "duplicate_column_mapping")

        # Inconsistent row widths (e.g. unquoted comma-thousands) rejected.
        with self.assertRaises(AcquirerCsvError) as ctx:
            parse_acquirer_retention_csv("date,gross,retained\n2026-06-01,1,000.00,20.00\n", "2026-06")
        self.assertEqual(ctx.exception.code, "inconsistent_row_width")

        # Scientific notation and >15 integer digits rejected.
        for bad_val, expected_code in (
            ("1e30", "invalid_number"),
            ("1.5E2", "invalid_number"),
            ("1" + ("0" * 39), "number_too_large"),
            ("50.000", "ambiguous_number"),
            ("1.000", "ambiguous_number"),
        ):
            with self.assertRaises(AcquirerCsvError) as ctx:
                parse_acquirer_retention_csv(f"date,gross,retained\n2026-06-01,{bad_val},2.00\n", "2026-06")
            self.assertEqual(ctx.exception.code, expected_code, f"Failed for {bad_val}")

        # Trailing junk on dates rejected.
        with self.assertRaises(AcquirerCsvError) as ctx:
            parse_acquirer_retention_csv("date,gross,retained\n2026-03-01Test,100.00,2.00\n", "2026-03")
        self.assertEqual(ctx.exception.code, "invalid_date")

        # Custom translate callback translates warnings and structured errors.
        def fake_translate(template, **params):
            if "refund" in template:
                return f"ES_REEMBOLSOS={params['count']}"
            if "ambiguous number" in template:
                return f"ES_AMBIGUO={params['value']}"
            return template % params if params else template

        res_tr = parse_acquirer_retention_csv(
            "date,gross,retained\n2026-06-01,-100.00,-2.00\n",
            "2026-06",
            translate=fake_translate,
        )
        self.assertEqual(res_tr["warnings"], ["ES_REEMBOLSOS=1"])
        self.assertEqual(res_tr["warning_items"], [{"code": "refund_rows_included", "params": {"count": 1}}])
        with self.assertRaises(AcquirerCsvError) as ctx:
            parse_acquirer_retention_csv(
                "date,gross,retained\n2026-06-01,50.000,2.00\n",
                "2026-06",
                translate=fake_translate,
            )
        self.assertEqual(str(ctx.exception), "ES_AMBIGUO=50.000")


@tagged("post_install", "-at_install")
class TestCardDepositAndRstCoverage(TransactionCase):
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
                "name": "Slice 7 SRL",
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
                "vat": "131793916",
                "l10n_do_fiscal_ecf_only_from": "2026-01-01",
            }
        )
        cls.other_company = cls.env["res.company"].create(
            {
                "name": "Other Tenant SRL",
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
                "vat": "133662574",
            }
        )
        cls.env.user.company_ids |= cls.company | cls.other_company
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)
        cls.env["account.chart.template"].try_loading("do", cls.other_company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.company.id]))
        cls.company = cls.company.with_env(cls.env)
        cls.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.Declaration = cls.env["l10n_do_dgii_reports.declaration"].with_company(cls.company)
        cls.streams = cls.env["l10n_do_dgii_reports.event.streams"].with_company(cls.company)

        cls.bank_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "bank")],
            limit=1,
        )
        cls.card_journal = cls.env["account.journal"].create(
            {
                "name": "Card POS",
                "code": "CRD7",
                "type": "bank",
                "company_id": cls.company.id,
                "l10n_do_payment_form": "card",
            }
        )
        cls.other_bank_journal = (
            cls.env["account.journal"]
            .with_company(cls.other_company)
            .search(
                [("company_id", "=", cls.other_company.id), ("type", "=", "bank")],
                limit=1,
            )
        )
        cls.clearing_account = cls.env["account.account"].create(
            {
                "name": "Card Clearing Test",
                "code": "11050999",
                "account_type": "asset_current",
                "company_ids": [Command.set([cls.company.id])],
            }
        )
        cls.retention_account = (
            cls.env["account.account"]
            .with_company(cls.company)
            .search(
                [("company_ids", "in", cls.company.id), ("code", "=", "11080301")],
                limit=1,
            )
        )
        cls.income_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.company.id), ("account_type", "=", "income")],
            limit=1,
        )
        cls.expense_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.company.id), ("account_type", "in", ("expense", "expense_direct_cost"))],
            limit=1,
        )
        for direction, acct_ref in (("inbound", "debit"), ("outbound", "credit")):
            acct = cls.chart.ref(f"account_journal_payment_{acct_ref}_account_id", raise_if_not_found=False)
            if acct:
                cls.card_journal[f"{direction}_payment_method_line_ids"].filtered(
                    lambda ln: ln.code == "manual"
                ).payment_account_id = acct

        cls.doc_e31 = cls._doc_type("E31")
        cls.doc_e34 = cls._doc_type("E34")
        cls.doc_e41 = cls._doc_type("E41")
        cls.doc_e47 = cls._doc_type("E47")
        e_patch = patch.object(
            cls.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: cls.doc_e31 | cls.doc_e34,
        )
        e_patch.start()
        cls.addClassCleanup(e_patch.stop)
        cls.customer = cls.env["res.partner"].create(
            {
                "name": "Cliente S7 SRL",
                "vat": "101850043",
                "country_id": cls.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.supplier_person = cls.env["res.partner"].create(
            {
                "name": "Profesional S7",
                "vat": _valid_cedula("0011234567"),
                "country_id": cls.do_country.id,
                "is_company": False,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.supplier_foreign = cls.env["res.partner"].create(
            {
                "name": "Global Cloud LLC",
                "vat": "US445566778",
                "country_id": cls.us_country.id,
                "is_company": True,
            }
        )
        cls.card_tag = cls.env.ref("l10n_do_fiscal.tag_tax_wh_itbis_card_n0623")

    @classmethod
    def _doc_type(cls, prefix):
        return cls.env["l10n_latam.document.type"].search(
            [("country_id", "=", cls.do_country.id), ("doc_code_prefix", "=", prefix)],
            limit=1,
        )

    def _create_sale(self, ncf, inv_date, amount, tax=None):
        move_vals = {
            "move_type": "out_invoice",
            "partner_id": self.customer.id,
            "company_id": self.company.id,
            "invoice_date": inv_date,
            "date": inv_date,
            "l10n_latam_document_type_id": self.doc_e31.id,
            "l10n_latam_document_number": ncf,
            "l10n_do_fiscal_income_type": "01",
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": "Sale",
                        "account_id": self.income_account.id,
                        "price_unit": amount,
                        "tax_ids": [Command.set(tax.ids)] if tax else [],
                    }
                )
            ],
        }
        move = self.env["account.move"].with_company(self.company).create(move_vals)
        move.action_post()
        return move

    def _create_sale_cn(self, ncf, inv_date, amount, tax=None):
        doc_e34 = self._doc_type("E34")
        move = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_refund",
                    "partner_id": self.customer.id,
                    "company_id": self.company.id,
                    "invoice_date": inv_date,
                    "date": inv_date,
                    "l10n_latam_document_type_id": doc_e34.id,
                    "l10n_latam_document_number": ncf,
                    "l10n_do_fiscal_income_type": "01",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Refund",
                                "account_id": self.income_account.id,
                                "price_unit": amount,
                                "tax_ids": [Command.set(tax.ids)] if tax else [],
                            }
                        )
                    ],
                }
            )
        )
        move.action_post()
        return move

    def _create_bill(self, partner, doc_type, ncf, inv_date, amount, tax=None, item_kind="service"):
        move = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": partner.id,
                    "company_id": self.company.id,
                    "invoice_date": inv_date,
                    "date": inv_date,
                    "l10n_latam_document_type_id": doc_type.id,
                    "l10n_latam_document_number": ncf,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Purchase",
                                "account_id": self.expense_account.id,
                                "price_unit": amount,
                                "l10n_do_item_kind": item_kind,
                                "tax_ids": [Command.set(tax.ids)] if tax else [],
                            }
                        )
                    ],
                }
            )
        )
        move.action_post()
        return move

    def _pay(self, move, pay_date, journal, withhold=None, amount=None):
        ctx = {"active_model": "account.move", "active_ids": move.ids}
        vals = {"payment_date": pay_date, "journal_id": journal.id}
        if withhold is not None:
            vals["withhold"] = withhold
        if amount is not None:
            vals["amount"] = amount
        wiz = self.env["account.payment.register"].with_context(**ctx).with_company(self.company).create(vals)
        action = wiz.action_create_payments()
        return self.env["account.payment"].browse(action["res_id"])

    def _make_decl(self, year, month, dtype):
        decl = self.Declaration.create(
            {
                "company_id": self.company.id,
                "period_year": year,
                "period_month": str(month),
                "declaration_type": dtype,
            }
        )
        decl.action_generate()
        return decl

    def test_box27_tag_deposit_wizard_commission_lock_date_and_isolation(self):
        self.assertEqual(self.card_tag.name, "tax.wh.itbis.card.n0623")
        self.assertEqual(self.card_tag.applicability, "taxes")
        self.assertEqual(self.card_tag.country_id, self.do_country)
        self.assertTrue(self.retention_account)

        # Deposit without commission (default book_commission=False).
        wiz = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 6, 15),
                    "journal_id": self.bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": self.retention_account.id,
                    "gross_amount": 10000.0,
                    "retained_amount": 200.0,
                    "commission_amount": 350.0,
                    "reference": "AZUL-0615",
                }
            )
        )
        self.assertAlmostEqual(wiz.net_amount, 9800.0, places=2)
        res = wiz.action_post_deposit()
        move = self.env["account.move"].browse(res["res_id"])
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.move_type, "entry")
        self.assertAlmostEqual(sum(move.line_ids.mapped("debit")), 10000.0, places=2)
        self.assertAlmostEqual(sum(move.line_ids.mapped("credit")), 10000.0, places=2)
        ret_line = move.line_ids.filtered(lambda ln: ln.account_id == self.retention_account)
        self.assertEqual(len(ret_line), 1)
        self.assertAlmostEqual(ret_line.debit, 200.0, places=2)
        self.assertEqual(ret_line.tax_tag_ids, self.card_tag)
        self.assertEqual(len(move.line_ids), 3)

        # Deposit WITH book_commission=True.
        wiz_comm = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 6, 20),
                    "journal_id": self.bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": self.retention_account.id,
                    "gross_amount": 5000.0,
                    "retained_amount": 100.0,
                    "book_commission": True,
                    "commission_amount": 175.0,
                    "commission_account_id": self.expense_account.id,
                    "reference": "AZUL-0620",
                }
            )
        )
        self.assertIn("vendor bill", wiz_comm._fields["book_commission"].help.lower())
        self.assertAlmostEqual(wiz_comm.net_amount, 4725.0, places=2)
        res_comm = wiz_comm.action_post_deposit()
        move_comm = self.env["account.move"].browse(res_comm["res_id"])
        self.assertEqual(len(move_comm.line_ids), 4)
        exp_line = move_comm.line_ids.filtered(lambda ln: ln.account_id == self.expense_account)
        self.assertAlmostEqual(exp_line.debit, 175.0, places=2)

        # Verify ledger helper totals both deposits (200 + 100 = 300) before any other tagged entry.
        ledger_total = self.streams.card_retention_ledger_total(self.company, date(2026, 6, 1), date(2026, 6, 30))
        self.assertAlmostEqual(ledger_total, 300.0, places=2)

        # Box 29 isolation: create a normal Norma 02-05 customer withholding (tax.wh.itbis.sale = 540).
        tax_18_sale = self.chart.ref("tax_18_sale")
        sale_wh_tag = self.env["account.account.tag"].search([("name", "=", "tax.wh.itbis.sale")], limit=1)
        tax_wh_n0205 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Ret. ITBIS 30% Clientes N02-05",
                    "amount": -5.4,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "company_id": self.company.id,
                    "repartition_line_ids": [
                        Command.create(
                            {"repartition_type": "base", "document_type": "invoice", "factor_percent": 100.0}
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "factor_percent": 100.0,
                                "account_id": self.retention_account.id,
                                "tag_ids": [Command.set([sale_wh_tag.id])] if sale_wh_tag else [],
                            }
                        ),
                        Command.create(
                            {"repartition_type": "base", "document_type": "refund", "factor_percent": 100.0}
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "factor_percent": 100.0,
                                "account_id": self.retention_account.id,
                                "tag_ids": [Command.set([sale_wh_tag.id])] if sale_wh_tag else [],
                            }
                        ),
                    ],
                }
            )
        )
        inv = self._create_sale("E310000000101", "2026-06-10", 10000.0, tax=tax_18_sale | tax_wh_n0205)
        self._pay(inv, "2026-06-12", self.bank_journal)
        # Also create an invoice carrying a bogus tax tagged tax.wh.itbis.card.n0623 and ensure Box 29 excludes it.
        tax_bogus_card = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Card Tag Leak Test",
                    "amount": -2.0,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "company_id": self.company.id,
                    "repartition_line_ids": [
                        Command.create(
                            {"repartition_type": "base", "document_type": "invoice", "factor_percent": 100.0}
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "factor_percent": 100.0,
                                "account_id": self.retention_account.id,
                                "tag_ids": [Command.set([self.card_tag.id])],
                            }
                        ),
                        Command.create(
                            {"repartition_type": "base", "document_type": "refund", "factor_percent": 100.0}
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "factor_percent": 100.0,
                                "account_id": self.retention_account.id,
                                "tag_ids": [Command.set([self.card_tag.id])],
                            }
                        ),
                    ],
                }
            )
        )
        inv_bogus = self._create_sale("E310000000102", "2026-06-11", 5000.0, tax=tax_18_sale | tax_bogus_card)
        self._pay(inv_bogus, "2026-06-13", self.bank_journal)
        # Mixed invoice carrying BOTH ordinary Norma 02-05 withholding and a card-tagged line keeps Box 29 = 540.
        inv_mixed = self._create_sale(
            "E310000000103", "2026-06-12", 10000.0, tax=tax_18_sale | tax_wh_n0205 | tax_bogus_card
        )
        self._pay(inv_mixed, "2026-06-14", self.bank_journal)

        box29 = self.streams._custom_anexo_a_itbis_withheld_others(self.company, date(2026, 6, 1), date(2026, 6, 30))
        self.assertAlmostEqual(box29, 1080.0, places=2)

        # IT-1 reflects ledger_amount=600 (deposits 200+100 plus card-tagged lines 100+200)
        # and warns when Box 27 differs.
        it1 = self._make_decl(2026, 6, "it1")
        self.assertAlmostEqual(it1.card_retention_ledger_amount, 600.0, places=2)
        it1.action_confirm_card_retention(250.0, "ofv", note="OFV differs from ledger")
        self.assertIn("card_retention_ledger_mismatch", it1.actionable_errors)
        self.assertEqual(it1.actionable_errors["card_retention_ledger_mismatch"]["level"], "warning")
        it1.action_confirm_card_retention(600.0, "ofv", note="Matches ledger")
        self.assertNotIn("card_retention_ledger_mismatch", it1.actionable_errors or {})

        # Non-11080301 retention account rejected server-side when retained > 0.
        wrong_ret_acct = (
            self.env["account.account"]
            .with_company(self.company)
            .search(
                [("company_ids", "in", self.company.id), ("code", "=", "11020200")],
                limit=1,
            )
        )
        if not wrong_ret_acct:
            wrong_ret_acct = self.env["account.account"].create(
                {
                    "name": "Wrong Retention Account",
                    "code": "11020200",
                    "account_type": "asset_current",
                    "company_ids": [Command.set([self.company.id])],
                }
            )
        wrong_ret_wiz = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 6, 22),
                    "journal_id": self.bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": wrong_ret_acct.id,
                    "gross_amount": 1000.0,
                    "retained_amount": 20.0,
                }
            )
        )
        with self.assertRaisesRegex(ValidationError, "11080301"):
            wrong_ret_wiz.action_post_deposit()

        # Duplicate accounts rejected across bank, retention, clearing, and commission.
        dup_comm_wiz = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 6, 23),
                    "journal_id": self.bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": self.retention_account.id,
                    "gross_amount": 1000.0,
                    "retained_amount": 20.0,
                    "book_commission": True,
                    "commission_amount": 30.0,
                    "commission_account_id": self.clearing_account.id,
                }
            )
        )
        with self.assertRaisesRegex(ValidationError, "distinct"):
            dup_comm_wiz.action_post_deposit()

        # Company isolation refusal.
        bad_wiz = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 6, 25),
                    "journal_id": self.other_bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": self.retention_account.id,
                    "gross_amount": 1000.0,
                    "retained_amount": 20.0,
                }
            )
        )
        with self.assertRaises(ValidationError):
            bad_wiz.action_post_deposit()

        # Non-manager refusal.
        basic_user = self.env["res.users"].create(
            {
                "name": "Basic User S7",
                "login": "basic_s7_user",
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
                "group_ids": [Command.set([self.env.ref("base.group_user").id])],
            }
        )
        with self.assertRaises(AccessError):
            wiz.with_user(basic_user).action_post_deposit()

        # Lock date refusal.
        self.company.sudo().tax_lock_date = date(2026, 6, 30)
        locked_wiz = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 6, 25),
                    "journal_id": self.bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": self.retention_account.id,
                    "gross_amount": 1000.0,
                    "retained_amount": 20.0,
                }
            )
        )
        with self.assertRaisesRegex(UserError, "locked"):
            locked_wiz.action_post_deposit()

    def test_csv_preview_on_both_wizards_never_auto_confirms(self):
        csv_bin = BinaryBytes(
            (
                b"Fecha Lote,Numero Lote,Monto Bruto,Retencion ITBIS,Comision Azul\n"
                b"2026-07-10,B1,10000.00,200.00,350.00\n"
                b"2026-06-30,B0,1500.00,30.00,50.00\n"
            ),
            filename="azul_jul.csv",
        )
        dep_wiz = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 7, 15),
                    "journal_id": self.bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": self.retention_account.id,
                    "csv_file": csv_bin,
                    "csv_filename": "azul_jul.csv",
                }
            )
        )
        dep_wiz.action_preview_csv()
        self.assertEqual(dep_wiz.csv_acquirer_detected, "azul")
        self.assertAlmostEqual(dep_wiz.gross_amount, 10000.0, places=2)
        self.assertAlmostEqual(dep_wiz.retained_amount, 200.0, places=2)
        self.assertAlmostEqual(dep_wiz.commission_amount, 350.0, places=2)
        self.assertFalse(dep_wiz.book_commission)
        self.assertAlmostEqual(dep_wiz.csv_outside_period_retained, 30.0, places=2)

        it1 = self._make_decl(2026, 7, "it1")
        ret_wiz = (
            self.env["l10n_do_dgii_reports.card.retention.wizard"]
            .with_company(self.company)
            .create(
                {
                    "declaration_id": it1.id,
                    "company_id": self.company.id,
                    "amount": 0.0,
                    "csv_file": csv_bin,
                    "csv_filename": "azul_jul.csv",
                }
            )
        )
        ret_wiz.action_preview_csv()
        self.assertAlmostEqual(ret_wiz.amount, 200.0, places=2)
        self.assertEqual(ret_wiz.source, "acquirer_statement")
        self.assertIn("azul", ret_wiz.note)
        # Must NOT confirm declaration automatically!
        self.assertEqual(it1.card_retention_status, "unanswered")
        self.assertAlmostEqual(it1.card_retention_confirmed_amount, 0.0, places=2)
        ret_wiz.action_confirm()
        self.assertEqual(it1.card_retention_status, "confirmed")
        self.assertAlmostEqual(it1.card_retention_confirmed_amount, 200.0, places=2)

        # Malformed CSV raises ValidationError on preview.
        ret_wiz.csv_file = BinaryBytes(b"date,gross\n2026-07-01,100\n", filename="bad.csv")
        with self.assertRaises(ValidationError):
            ret_wiz.action_preview_csv()

    def test_nonzero_ledger_drift_and_ordinary_zero_drift_fingerprint(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        self._create_sale("E310000000201", "2026-08-05", 10000.0, tax=tax_18_sale)
        it1 = self._make_decl(2026, 8, "it1")
        self.assertEqual(it1.state, "ready")
        self.assertAlmostEqual(it1.card_retention_ledger_amount, 0.0, places=2)
        it1._finalize_filing("REC-ORD-08", date(2026, 9, 20))
        self.assertFalse(it1.source_drifted)

        # Ordinary vs unset regime produces zero false drift.
        orig_fp = it1.source_fingerprint
        self.company.partner_id.l10n_do_fiscal_tax_regime = False
        self.assertEqual(
            self.streams.source_fingerprint(
                self.company,
                "it1",
                date(2026, 8, 1),
                date(2026, 8, 31),
                card_retention_state=it1._card_retention_fingerprint_state(),
                external_overrides=it1._external_overrides(),
            ),
            orig_fp,
        )
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"

        # Posting a non-zero card retention deposit in 2026-08 drifts the filed IT-1 fingerprint.
        wiz = (
            self.env["l10n_do_dgii_reports.card.deposit.wizard"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "date": date(2026, 8, 15),
                    "journal_id": self.bank_journal.id,
                    "clearing_account_id": self.clearing_account.id,
                    "retention_account_id": self.retention_account.id,
                    "gross_amount": 10000.0,
                    "retained_amount": 200.0,
                }
            )
        )
        wiz.action_post_deposit()
        it1.invalidate_recordset(["source_drifted"])
        self.assertTrue(it1.source_drifted)

    def test_rst_ley_30_26_obligations_and_annual_thresholds(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        bovine_tax = self.chart.ref("l10n_do_fiscal_ret_1_income_bovine")
        royalties_tax = self.chart.ref("ret_15_income_foreign_royalties_technology")
        self.company.partner_id.l10n_do_fiscal_tax_regime = "rst"

        # Post a card sale, a domestic withholding bill/payment, and a foreign E47 bill/payment in 2027-03.
        inv_card = self._create_sale("E310000000301", "2027-03-05", 5000000.0, tax=tax_18_sale)
        self._pay(inv_card, "2027-03-06", self.card_journal)

        b_wh = self._create_bill(
            self.supplier_person,
            self.doc_e41,
            "E410000000301",
            "2027-03-07",
            20000.0,
            tax=bovine_tax,
            item_kind="goods",
        )
        self._pay(b_wh, "2027-03-10", self.bank_journal, withhold="withhold_pay")

        b_foreign = self._create_bill(
            self.supplier_foreign, self.doc_e47, "E470000000301", "2027-03-08", 5000.0, tax=royalties_tax
        )
        b_foreign.write({"ref": "INVFOR202703", "l10n_do_609_service_type": "2", "l10n_do_609_service_detail": "21"})
        self._pay(b_foreign, "2027-03-11", self.bank_journal, withhold="withhold_pay")

        d606 = self._make_decl(2027, 3, "606")
        d607 = self._make_decl(2027, 3, "607")
        d608 = self._make_decl(2027, 3, "608")
        d609 = self._make_decl(2027, 3, "609")
        ir17 = self._make_decl(2027, 3, "ir17")
        it1 = self._make_decl(2027, 3, "it1")

        for decl in (d606, d607, d608, it1):
            self.assertEqual(decl.filing_obligation, "not_due")
            self.assertFalse(decl.attachment_id)
        self.assertNotIn("card_retention_unanswered", it1.actionable_errors)
        self.assertIn("rst_monthly_not_due", it1.actionable_errors)
        self.assertIn("Consulta 16-2024", it1.actionable_errors["rst_monthly_not_due"]["message"])
        self.assertIn("30-26", it1.actionable_errors["rst_monthly_not_due"]["message"])

        # IR-17 and 609 remain active!
        self.assertEqual(ir17.filing_obligation, "required")
        self.assertEqual(ir17.state, "ready")
        self.assertEqual(d609.filing_obligation, "required")
        self.assertEqual(d609.state, "ready")

        # Filing a not_due RST declaration is refused.
        with self.assertRaises(UserError):
            it1.action_open_file_wizard()

        # Monthly close cockpit mirrors RST obligations.
        cockpit = (
            self.env["l10n_do_dgii_reports.monthly.close"]
            .with_company(self.company)
            .create({"company_id": self.company.id, "period_year": 2027, "period_month": "3"})
        )
        self.assertEqual(cockpit.tax_regime, "rst")
        self.assertEqual(cockpit.d606_filing_obligation, "not_due")
        self.assertEqual(cockpit.d607_filing_obligation, "not_due")
        self.assertEqual(cockpit.d608_filing_obligation, "not_due")
        self.assertEqual(cockpit.it1_filing_obligation, "not_due")
        self.assertEqual(cockpit.ir17_filing_obligation, "required")
        self.assertEqual(cockpit.d609_filing_obligation, "required")

        # Switching regime invalidates fingerprint.
        fp_rst = self.streams.source_fingerprint(self.company, "606", date(2027, 3, 1), date(2027, 3, 31))
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        fp_ord = self.streams.source_fingerprint(self.company, "606", date(2027, 3, 1), date(2027, 3, 31))
        self.assertNotEqual(fp_rst, fp_ord)
        self.company.partner_id.l10n_do_fiscal_tax_regime = "rst"

        # Annual summary thresholds under Ley 30-26.
        s_low = self.streams.rst_annual_summary(self.company, 2027)
        self.assertEqual(
            s_low["thresholds_ley_30_26"],
            {
                "income_general": "30000000.00",
                "income_professional": "15000000.00",
                "purchases": "60000000.00",
            },
        )
        self.assertEqual(s_low["ytd_sales_untaxed"], "5000000.00")
        self.assertFalse(s_low["exceeds_income_professional"])
        self.assertFalse(s_low["exceeds_income_general"])
        self.assertFalse(s_low["exceeds_purchases"])
        self.assertIn("Consulta 16-2024", s_low["card_retention_note"])
        self.assertIn("30-26", s_low["card_retention_note"])

        self._create_sale("E310000000302", "2027-04-05", 12000000.0, tax=tax_18_sale)
        s_mid = self.streams.rst_annual_summary(self.company, 2027)
        self.assertEqual(s_mid["ytd_sales_untaxed"], "17000000.00")
        self.assertTrue(s_mid["exceeds_income_professional"])
        self.assertFalse(s_mid["exceeds_income_general"])

        self._create_sale("E310000000303", "2027-05-05", 15000000.0, tax=tax_18_sale)
        s_high = self.streams.rst_annual_summary(self.company, 2027)
        self.assertEqual(s_high["ytd_sales_untaxed"], "32000000.00")
        self.assertTrue(s_high["exceeds_income_professional"])
        self.assertTrue(s_high["exceeds_income_general"])

        # Credit note lowers YTD net back below 30M.
        self._create_sale_cn("E340000000301", "2027-06-05", 5000000.0, tax=tax_18_sale)
        s_net = self.streams.rst_annual_summary(self.company, 2027)
        self.assertEqual(s_net["ytd_sales_untaxed"], "27000000.00")
        self.assertTrue(s_net["exceeds_income_professional"])
        self.assertFalse(s_net["exceeds_income_general"])

        # Push purchases above 60M.
        self._create_bill(self.supplier_person, self.doc_e41, "E410000000302", "2027-07-05", 60000000.0)
        s_purch = self.streams.rst_annual_summary(self.company, 2027)
        self.assertEqual(s_purch["ytd_purchases_untaxed"], "60025000.00")
        self.assertTrue(s_purch["exceeds_purchases"])

    def test_rst_effective_from_leaves_prior_periods_ordinary(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        self.company.write({"l10n_do_fiscal_tax_regime": "ordinary", "l10n_do_fiscal_tax_regime_from": False})
        self._create_sale("E310000000401", "2026-10-05", 10000.0, tax=tax_18_sale)
        self._create_sale("E310000000402", "2026-11-05", 10000.0, tax=tax_18_sale)
        self._create_sale("E310000000403", "2026-12-05", 10000.0, tax=tax_18_sale)

        oct_it1 = self._make_decl(2026, 10, "it1")
        oct_it1._finalize_filing("REC-OCT-2026", date(2026, 11, 20))
        self.assertFalse(oct_it1.source_drifted)

        # Switch to RST effective 2026-12-01.
        self.company.write(
            {
                "l10n_do_fiscal_tax_regime": "rst",
                "l10n_do_fiscal_tax_regime_from": date(2026, 12, 1),
            }
        )
        oct_it1.invalidate_recordset(["source_drifted"])
        self.assertFalse(oct_it1.source_drifted)

        nov_it1 = self._make_decl(2026, 11, "it1")
        self.assertEqual(nov_it1.filing_obligation, "required")

        dec_it1 = self._make_decl(2026, 12, "it1")
        self.assertEqual(dec_it1.filing_obligation, "not_due")
        self.assertIn("rst_monthly_not_due", dec_it1.actionable_errors)

        cockpit_nov = (
            self.env["l10n_do_dgii_reports.monthly.close"]
            .with_company(self.company)
            .create({"company_id": self.company.id, "period_year": 2026, "period_month": "11"})
        )
        self.assertEqual(cockpit_nov.tax_regime, "ordinary")
        self.assertEqual(cockpit_nov.it1_filing_obligation, "required")

        cockpit_dec = (
            self.env["l10n_do_dgii_reports.monthly.close"]
            .with_company(self.company)
            .create({"company_id": self.company.id, "period_year": 2026, "period_month": "12"})
        )
        self.assertEqual(cockpit_dec.tax_regime, "rst")
        self.assertEqual(cockpit_dec.it1_filing_obligation, "not_due")

    def test_tax_regime_history_roundtrip_and_unconditional_rst_transition(self):
        tax_18_sale = self.chart.ref("tax_18_sale")
        # 1. ordinary -> rst (2026-03-01) -> ordinary (2026-07-01)
        self.company.write({"l10n_do_fiscal_tax_regime": "ordinary", "l10n_do_fiscal_tax_regime_from": False})
        self._create_sale("E310000000501", "2026-06-05", 10000.0, tax=tax_18_sale)
        self._create_sale("E310000000502", "2026-07-05", 10000.0, tax=tax_18_sale)

        self.company.write({"l10n_do_fiscal_tax_regime": "rst", "l10n_do_fiscal_tax_regime_from": date(2026, 3, 1)})
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 2, 28)), "ordinary")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 3, 1)), "rst")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 6, 30)), "rst")

        jun_ir17 = self._make_decl(2026, 6, "ir17")
        jun_ir17._finalize_filing("REC-JUN-IR17", date(2026, 7, 10))
        jun_it1 = self._make_decl(2026, 6, "it1")
        self.assertEqual(jun_it1.filing_obligation, "not_due")

        self.company.write(
            {"l10n_do_fiscal_tax_regime": "ordinary", "l10n_do_fiscal_tax_regime_from": date(2026, 7, 1)}
        )
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 2, 28)), "ordinary")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 3, 31)), "rst")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 6, 30)), "rst")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 7, 1)), "ordinary")

        jun_ir17.invalidate_recordset(["source_drifted"])
        self.assertFalse(jun_ir17.source_drifted)
        jun_it1.action_generate()
        self.assertEqual(jun_it1.filing_obligation, "not_due")
        jul_it1 = self._make_decl(2026, 7, "it1")
        self.assertEqual(jul_it1.filing_obligation, "required")

        # 2. Unconditional rst (no from) -> ordinary (2026-12-01)
        self.company.write({"l10n_do_fiscal_tax_regime": "rst", "l10n_do_fiscal_tax_regime_from": False})
        self.assertFalse(self.company.l10n_do_fiscal_tax_regime_history)
        self._create_sale("E310000000503", "2026-10-05", 10000.0, tax=tax_18_sale)
        self._create_sale("E310000000504", "2026-11-05", 10000.0, tax=tax_18_sale)
        self._create_sale("E310000000505", "2026-12-05", 10000.0, tax=tax_18_sale)

        oct_ir17 = self._make_decl(2026, 10, "ir17")
        oct_ir17._finalize_filing("REC-OCT-IR17", date(2026, 11, 10))
        oct_it1 = self._make_decl(2026, 10, "it1")
        nov_it1 = self._make_decl(2026, 11, "it1")
        self.assertEqual(oct_it1.filing_obligation, "not_due")
        self.assertEqual(nov_it1.filing_obligation, "not_due")

        self.company.write(
            {"l10n_do_fiscal_tax_regime": "ordinary", "l10n_do_fiscal_tax_regime_from": date(2026, 12, 1)}
        )
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 10, 31)), "rst")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 11, 30)), "rst")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 12, 31)), "ordinary")
        oct_ir17.invalidate_recordset(["source_drifted"])
        self.assertFalse(oct_ir17.source_drifted)
        oct_it1.action_generate()
        nov_it1.action_generate()
        self.assertEqual(oct_it1.filing_obligation, "not_due")
        self.assertEqual(nov_it1.filing_obligation, "not_due")
        dec_it1 = self._make_decl(2026, 12, "it1")
        self.assertEqual(dec_it1.filing_obligation, "required")

        # 3. Reversing a transition on an unconditional rst baseline preserves rst for Oct/Nov/Dec.
        self.company.write({"l10n_do_fiscal_tax_regime": "rst", "l10n_do_fiscal_tax_regime_from": False})
        self.assertFalse(self.company.l10n_do_fiscal_tax_regime_history)
        self.company.write(
            {"l10n_do_fiscal_tax_regime": "ordinary", "l10n_do_fiscal_tax_regime_from": date(2026, 12, 1)}
        )
        self.company.write({"l10n_do_fiscal_tax_regime": "rst", "l10n_do_fiscal_tax_regime_from": date(2026, 12, 1)})
        self.assertEqual(self.company.l10n_do_fiscal_tax_regime_history, [{"from": None, "regime": "rst"}])
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 10, 31)), "rst")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 11, 30)), "rst")
        self.assertEqual(self.company._l10n_do_tax_unit_tax_regime_for_date(date(2026, 12, 31)), "rst")
        oct_ir17.invalidate_recordset(["source_drifted"])
        self.assertFalse(oct_ir17.source_drifted)
        oct_it1.action_generate()
        nov_it1.action_generate()
        dec_it1.action_generate()
        self.assertEqual(oct_it1.filing_obligation, "not_due")
        self.assertEqual(nov_it1.filing_obligation, "not_due")
        self.assertEqual(dec_it1.filing_obligation, "not_due")
