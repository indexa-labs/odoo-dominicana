# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_do_fiscal.models.ncf_number import MAX_608_ROWS
from odoo.addons.l10n_do_fiscal.tests.common import record_ecf_only_date
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes
from psycopg2 import IntegrityError

from .common import patch_external_ecf_posting_guards

VALID_RNC_ANCHOR = "131793916"
VALID_RNC_SUPPLIER = "133662574"


def _valid_cedula(stem_10="0011234567"):
    """Compute a check-digit-valid 11-digit Dominican cedula."""
    weights = (1, 2, 1, 2, 1, 2, 1, 2, 1, 2)
    total = 0
    for digit, weight in zip(stem_10, weights, strict=True):
        prod = int(digit) * weight
        total += prod // 10 + prod % 10
    check = (10 - (total % 10)) % 10
    return f"{stem_10}{check}"


@tagged("post_install", "-at_install")
class TestDgiiDeclarationsAndTxt(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        patch_external_ecf_posting_guards(cls)
        cls.env.ref("base.DOP").active = True
        cls.do_country = cls.env.ref("base.do")
        cls.us_country = cls.env.ref("base.us")
        cls.cw_country = cls.env["res.country"].search([("code", "=", "CW")], limit=1)
        cls.dop = cls.env.ref("base.DOP")

        cls.company = cls.env["res.company"].create(
            {
                "name": "Anchor Test SRL",
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
                "vat": VALID_RNC_ANCHOR,
            }
        )
        cls.branch = cls.env["res.company"].create(
            {
                "name": "Branch East",
                "parent_id": cls.company.id,
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
            }
        )
        cls.env.user.company_ids |= cls.company | cls.branch
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=(cls.company | cls.branch).ids))
        cls.company = cls.company.with_env(cls.env)
        cls.branch = cls.branch.with_env(cls.env)
        record_ecf_only_date(cls.company)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)

        cls.serializer = cls.env["l10n_do_dgii_reports.serializer"]
        cls.Declaration = cls.env["l10n_do_dgii_reports.declaration"].with_company(cls.company)

        cls.doc_b01 = cls._doc_type("B01")
        cls.doc_b02 = cls._doc_type("B02")
        cls.doc_b04 = cls._doc_type("B04")
        cls.doc_b11 = cls._doc_type("B11")
        cls.doc_b17 = cls._doc_type("B17")
        cls.doc_e31 = cls._doc_type("E31")
        cls.doc_e32 = cls._doc_type("E32")
        cls.doc_e33 = cls._doc_type("E33")
        cls.doc_e34 = cls._doc_type("E34")
        cls.doc_e47 = cls._doc_type("E47")

        auth_b17 = cls.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": cls.company.id,
                "document_type_id": cls.doc_b17.id,
                "sequence_start": 1,
                "sequence_end": 100,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B17-TEST",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b17.action_activate()

        cls.expense_account = cls.env["account.account"].search(
            [
                ("company_ids", "in", cls.company.id),
                ("account_type", "in", ("expense", "expense_direct_cost")),
            ],
            limit=1,
        )
        cls.income_account = cls.env["account.account"].search(
            [
                ("company_ids", "in", cls.company.id),
                ("account_type", "=", "income"),
            ],
            limit=1,
        )

        cls.supplier_rnc = cls.env["res.partner"].create(
            {
                "name": "Proveedor Fiscal SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": cls.do_country.id,
                "is_company": True,
            }
        )
        cls.supplier_person = cls.env["res.partner"].create(
            {
                "name": "Consultor Individual",
                "vat": _valid_cedula("0011234567"),
                "country_id": cls.do_country.id,
                "is_company": False,
            }
        )
        cls.supplier_foreign = cls.env["res.partner"].create(
            {
                "name": "Acme|Global\r\nServices Inc With A Very Long Legal Name Exceeding Fifty Chars",
                "vat": "US-99-1234567",
                "country_id": cls.us_country.id,
                "is_company": True,
            }
        )
        cls.supplier_foreign_person = cls.env["res.partner"].create(
            {
                "name": "Maria Overseas",
                "vat": False,
                "country_id": (cls.cw_country or cls.us_country).id,
            }
        )
        cls.customer_foreign = cls.env["res.partner"].create(
            {
                "name": "Tourist Buyer",
                "vat": "P99887766",
                "country_id": cls.us_country.id,
                "is_company": False,
            }
        )

    @classmethod
    def _doc_type(cls, prefix):
        return cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", prefix)],
            limit=1,
        )

    def _create_bill(
        self,
        partner,
        doc_type,
        ncf,
        invoice_date,
        price_unit=1000.0,
        purchase_type="2",
        item_kind="service",
        tax=None,
        ref=False,
        move_type="in_invoice",
        reversed_entry=None,
        debit_origin=None,
        post=True,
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
                        "name": "Test line",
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
        if debit_origin:
            vals["debit_origin_id"] = debit_origin.id
        move = self.env["account.move"].with_company(self.company).create(vals)
        if post:
            move.action_post()
        return move

    def _create_sale(
        self,
        partner,
        doc_type,
        ncf,
        invoice_date,
        price_unit=1000.0,
        income_type="01",
        tax=None,
        move_type="out_invoice",
        reversed_entry=None,
        post=False,
    ):
        vals = {
            "move_type": move_type,
            "partner_id": partner.id,
            "company_id": self.company.id,
            "invoice_date": invoice_date,
            "date": invoice_date,
            "l10n_latam_document_type_id": doc_type.id,
            "l10n_latam_document_number": ncf,
            "l10n_do_fiscal_income_type": income_type,
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": "Sale line",
                        "account_id": self.income_account.id,
                        "price_unit": price_unit,
                        "tax_ids": [Command.set(tax.ids)] if tax else [Command.clear()],
                    }
                )
            ],
        }
        if reversed_entry:
            vals["reversed_entry_id"] = reversed_entry.id
        move = self.env["account.move"].with_company(self.company).create(vals)
        if post:
            move.action_post()
        return move

    def _assert_crlf_no_trailing_newline(self, blob):
        self.assertIsInstance(blob, bytes)
        self.assertFalse(blob.endswith(b"\n"))
        self.assertFalse(blob.endswith(b"\r"))
        text = blob.decode("utf-8")
        # Every LF must be preceded by CR (strict CRLF).
        self.assertEqual(text.count("\n"), text.count("\r\n"))

    def test_606_zero_filing_header_and_filename(self):
        result = self.serializer.build_606(self.company, date(2026, 1, 1), date(2026, 1, 31))
        self.assertEqual(result["file_name"], f"dgii_606_{VALID_RNC_ANCHOR}_202601.txt")
        self._assert_crlf_no_trailing_newline(result["txt_bytes"])
        self.assertEqual(result["txt_bytes"], f"606|{VALID_RNC_ANCHOR}|202601|0".encode())
        self.assertEqual(result["summary"]["filing_obligation"], "zero")
        self.assertTrue(result["summary"]["is_zero_filing"])

    def test_606_columns_e31_ncf_modificado_cdt_and_b17_partial_credit(self):
        tax_18 = self.chart.ref("tax_18_purch")
        tax_cdt = self.chart.ref("l10n_do_fiscal_tax_cdt_purchase")
        tax_prop = self.env["account.tax"].create(
            {
                "name": "ITBIS 18% Prop Test",
                "amount": 18.0,
                "type_tax_use": "purchase",
                "company_id": self.company.id,
            }
        )
        prop_tag = self.env.ref("l10n_do_fiscal.tag_tax_itbis_prop_purchase", raise_if_not_found=False)
        if not prop_tag:
            prop_tag = self.env.ref("l10n_do_fiscal.tag_tax_prop_purchase")
        tax_prop.invoice_repartition_line_ids.filtered(lambda r: r.repartition_type == "tax").write(
            {"tag_ids": [Command.set(prop_tag.ids)]}
        )

        # Domestic E31 bill with CDT (must NOT double-count CDT across tax.other.purchase & tax.cdt.purchase).
        e31_bill = self._create_bill(
            self.supplier_rnc,
            self.doc_e31,
            "E310000000001",
            date(2026, 8, 5),
            price_unit=1000.0,
            purchase_type="2",
            tax=tax_18 | tax_cdt,
        )
        # Person bill (11-digit cedula -> Tipo Id 2) with proportionality tax.
        person_bill = self._create_bill(
            self.supplier_person,
            self.doc_b01,
            "B0100000010",
            date(2026, 8, 6),
            price_unit=500.0,
            purchase_type="2",
            tax=tax_prop,
        )
        # Credit note and debit note referencing original NCFs.
        cn_bill = self._create_bill(
            self.supplier_rnc,
            self.doc_e34,
            "E340000000001",
            date(2026, 8, 10),
            price_unit=100.0,
            purchase_type="2",
            move_type="in_refund",
            reversed_entry=e31_bill,
        )
        dn_bill = self._create_bill(
            self.supplier_rnc,
            self.doc_e33,
            "E330000000001",
            date(2026, 8, 12),
            price_unit=50.0,
            purchase_type="2",
            debit_origin=e31_bill,
        )
        # Foreign B17 with a partial credit note (must remain emitted under Anchor RNC with blank Cols 17 & 18).
        b17_bill = self._create_bill(
            self.supplier_foreign,
            self.doc_b17,
            False,
            date(2026, 8, 15),
            price_unit=2000.0,
            purchase_type="2",
            ref="FOR-INV-001",
        )
        b17_ncf = b17_bill.l10n_do_fiscal_ncf_number_id.fiscal_number
        self._create_bill(
            self.supplier_foreign,
            self.doc_b04,
            "B0400000099",
            date(2026, 8, 18),
            price_unit=500.0,
            purchase_type="2",
            move_type="in_refund",
            reversed_entry=b17_bill,
        )
        # Fully reversed E47 must be excluded.
        e47_full = self._create_bill(
            self.supplier_foreign,
            self.doc_e47,
            "E470000000001",
            date(2026, 8, 16),
            price_unit=1000.0,
            purchase_type="2",
            ref="FOR-INV-002",
        )
        self._create_bill(
            self.supplier_foreign,
            self.doc_e34,
            "E340000000100",
            date(2026, 8, 19),
            price_unit=1000.0,
            purchase_type="2",
            move_type="in_refund",
            reversed_entry=e47_full,
        )
        # Bill with missing purchase_type (e.g. legacy imported posted bill) triggers actionable_errors.
        no_ptype = self._create_bill(
            self.supplier_rnc,
            self.doc_b01,
            "B0100000099",
            date(2026, 8, 20),
            price_unit=200.0,
            purchase_type="2",
        )
        self.env.cr.execute("UPDATE account_move SET l10n_do_purchase_type = NULL WHERE id = %s", [no_ptype.id])
        no_ptype.invalidate_recordset(["l10n_do_purchase_type"])

        # Prior-month domestic bill resent with withholding + B17 that must NEVER be resent.
        prior_domestic = self._create_bill(
            self.supplier_rnc,
            self.doc_b01,
            "B0100000005",
            date(2026, 7, 10),
            price_unit=800.0,
            purchase_type="2",
            tax=tax_18,
        )
        prior_b17 = self._create_bill(
            self.supplier_foreign,
            self.doc_b17,
            False,
            date(2026, 7, 12),
            price_unit=1000.0,
            purchase_type="2",
            ref="PRIOR-FOR",
        )
        prior_b17_ncf = prior_b17.l10n_do_fiscal_ncf_number_id.fiscal_number

        fake_wh = {
            "bill_withholdings": {
                prior_domestic.id: {
                    "itbis_withheld": 43.20,
                    "isr_withheld": 0.0,
                    "isr_type": "",
                    "payment_date": date(2026, 8, 25),
                },
                b17_bill.id: {
                    "itbis_withheld": 0.0,
                    "isr_withheld": 540.0,
                    "isr_type": "27",
                    "payment_date": date(2026, 8, 25),
                },
                prior_b17.id: {
                    "itbis_withheld": 0.0,
                    "isr_withheld": 270.0,
                    "isr_type": "27",
                    "payment_date": date(2026, 8, 25),
                },
            },
            "invoice_withholdings": {},
            "foreign_609_events": [],
            "supplier_summaries": [],
            "ir6_rows": [],
            "prior_month_606_bill_ids": {prior_domestic.id, prior_b17.id},
            "prior_month_607_inv_ids": set(),
        }
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with patch.object(streams_model, "withholding_stream", return_value=fake_wh):
            result = self.serializer.build_606(self.company, date(2026, 8, 1), date(2026, 8, 31))

        self._assert_crlf_no_trailing_newline(result["txt_bytes"])
        lines = result["txt_bytes"].decode("utf-8").split("\r\n")
        self.assertEqual(lines[0], f"606|{VALID_RNC_ANCHOR}|202608|{len(result['rows'])}")
        by_ncf = {row[3]: row for row in result["rows"]}

        for row in result["rows"]:
            self.assertEqual(len(row), 23)

        # Received E31 included with CDT = 20.00 (not doubled to 40.00) and zero withholding leakage.
        self.assertIn("E310000000001", by_ncf)
        self.assertEqual(by_ncf["E310000000001"][1], "1")
        self.assertEqual(by_ncf["E310000000001"][6], "")
        self.assertEqual(by_ncf["E310000000001"][11], "0.00")
        self.assertEqual(by_ncf["E310000000001"][17], "0.00")
        self.assertEqual(by_ncf["E310000000001"][20], "20.00")

        # 11-digit cedula -> Tipo Id 2 and proportionality Col 13 populated.
        self.assertEqual(by_ncf[person_bill.l10n_latam_document_number][1], "2")
        self.assertEqual(by_ncf[person_bill.l10n_latam_document_number][12], "90.00")

        # Credit note and debit note carry NCFModificado in Col 5.
        self.assertEqual(by_ncf[cn_bill.l10n_latam_document_number][4], "E310000000001")
        self.assertEqual(by_ncf[dn_bill.l10n_latam_document_number][4], "E310000000001")

        # Partial-credit B17 emitted once under Anchor RNC with Cols 17 & 18 strictly blank.
        self.assertIn(b17_ncf, by_ncf)
        self.assertEqual(by_ncf[b17_ncf][0], VALID_RNC_ANCHOR)
        self.assertEqual(by_ncf[b17_ncf][16], "")
        self.assertEqual(by_ncf[b17_ncf][17], "")

        # Fully reversed E47 excluded; prior-month B17 never resent.
        self.assertNotIn("E470000000001", by_ncf)
        self.assertNotIn(prior_b17_ncf, by_ncf)

        # Foreign partial credit notes (B04/E34 against B17/E47) must NOT appear in 606 or trigger domestic RNC errors.
        self.assertNotIn("B0400000099", by_ncf)
        self.assertNotIn("E340000000100", by_ncf)
        bad_id_keys = [k for k in result["issues"] if k.startswith("606_bad_id_")]
        self.assertEqual(bad_id_keys, [])

        # Domestic prior-month bill repeated in full with original invoice_date and current payment_date.
        self.assertIn("B0100000005", by_ncf)
        self.assertEqual(by_ncf["B0100000005"][5], "20260710")
        self.assertEqual(by_ncf["B0100000005"][6], "20260825")
        self.assertEqual(by_ncf["B0100000005"][9], "800.00")
        self.assertEqual(by_ncf["B0100000005"][11], "43.20")

        # Missing purchase_type produces Odoo 20 actionable_errors payload opening the bill.
        issue = result["issues"].get(f"606_missing_purchase_type_{no_ptype.id}")
        self.assertTrue(issue)
        self.assertEqual(issue["level"], "danger")
        self.assertEqual(issue["action"]["res_model"], "account.move")
        self.assertEqual(issue["action"]["res_id"], no_ptype.id)
        self.assertEqual(issue["action"]["view_mode"], "form")
        self.assertTrue(issue["action_text"])

    def test_606_type_09_norma_0425_validation(self):
        # Invalid: wrong prefix (B01), wrong purchase_type (01), services instead of goods, period < 202506.
        bad_bill = self._create_bill(
            self.supplier_person,
            self.doc_b01,
            "B0100000200",
            date(2025, 5, 10),
            price_unit=1000.0,
            purchase_type="1",
            item_kind="service",
        )
        fake_wh = {
            "bill_withholdings": {
                bad_bill.id: {
                    "itbis_withheld": 0.0,
                    "isr_withheld": 10.0,
                    "isr_type": "09",
                    "payment_date": date(2025, 5, 15),
                }
            },
            "invoice_withholdings": {},
            "foreign_609_events": [],
            "supplier_summaries": [],
            "ir6_rows": [],
            "prior_month_606_bill_ids": set(),
            "prior_month_607_inv_ids": set(),
        }
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with patch.object(streams_model, "withholding_stream", return_value=fake_wh):
            result = self.serializer.build_606(self.company, date(2025, 5, 1), date(2025, 5, 31))
        for suffix in ("period", "prefix", "ptype", "goods"):
            self.assertIn(f"606_type09_{suffix}_{bad_bill.id}", result["issues"])

    def test_607_b02_untaxed_threshold_e_exclusion_and_ofv_summary(self):
        # B02 with untaxed 220,000 + 18% ITBIS = 259,600 total -> MUST stay OUT of detail rows.
        b02_under = self._create_sale(
            self.customer_foreign, self.doc_b02, "B0200000001", date(2026, 8, 2), price_unit=220000.0
        )
        # B02 with untaxed 250,000 -> MUST be IN detail rows with foreign Type-3 ID allowed.
        b02_over = self._create_sale(
            self.customer_foreign, self.doc_b02, "B0200000002", date(2026, 8, 3), price_unit=250000.0, income_type="02"
        )
        # E31 sale MUST be excluded from 607 TXT.
        e31_sale = self._create_sale(
            self.supplier_rnc, self.doc_e31, "E310000000010", date(2026, 8, 4), price_unit=5000.0
        )
        # Prior-month B01 resent with withholding -> cutoff frozen to prior month end.
        prior_b01 = self._create_sale(
            self.supplier_rnc, self.doc_b01, "B0100000050", date(2026, 7, 15), price_unit=10000.0
        )

        fake_docs = {
            "sales_moves": b02_under | b02_over | e31_sale,
            "purchase_moves": self.env["account.move"],
            "b02_consumer_moves": b02_under | b02_over,
            "accepted_e32_moves": self.env["account.move"],
            "art_338_cn_moves": self.env["account.move"],
            "all_e_sales_only": False,
        }
        fake_wh = {
            "bill_withholdings": {},
            "invoice_withholdings": {
                prior_b01.id: {"itbis_withheld": 540.0, "isr_withheld": 0.0, "payment_date": date(2026, 8, 20)}
            },
            "foreign_609_events": [],
            "supplier_summaries": [],
            "ir6_rows": [],
            "prior_month_606_bill_ids": set(),
            "prior_month_607_inv_ids": {prior_b01.id},
        }
        fake_csmr = {
            "count": 2,
            "untaxed": 470000.0,
            "itbis": 39600.0,
            "isc": 0.0,
            "other_tax": 0.0,
            "tip": 0.0,
            "cash": 509600.0,
            "bank": 0.0,
            "card": 0.0,
            "credit": 0.0,
            "gift": 0.0,
            "barter": 0.0,
            "other": 0.0,
        }
        cutoffs = {}

        def fake_forms(self_s, move, cutoff):
            cutoffs[move.id] = cutoff
            return {"credit": abs(move.amount_untaxed_signed)}

        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with (
            patch.object(streams_model, "document_stream", return_value=fake_docs),
            patch.object(streams_model, "withholding_stream", return_value=fake_wh),
            patch.object(streams_model, "consumer_summary_607", return_value=fake_csmr),
            patch.object(streams_model, "resolve_607_payment_forms", fake_forms),
        ):
            result = self.serializer.build_607(self.company, date(2026, 8, 1), date(2026, 8, 31))

        self.assertEqual(result["file_name"], f"dgii_607_{VALID_RNC_ANCHOR}_202608.txt")
        self._assert_crlf_no_trailing_newline(result["txt_bytes"])
        by_ncf = {row[2]: row for row in result["rows"]}
        self.assertNotIn("B0200000001", by_ncf)
        self.assertNotIn("E310000000010", by_ncf)
        self.assertIn("B0200000002", by_ncf)
        self.assertEqual(len(by_ncf["B0200000002"]), 23)
        self.assertEqual(by_ncf["B0200000002"][1], "3")
        self.assertEqual(by_ncf["B0200000002"][4], "2")
        self.assertEqual(result["summary"]["consumer_summary"]["untaxed"], 470000.0)
        self.assertEqual(cutoffs[prior_b01.id], date(2026, 7, 31))

    def test_607_and_608_all_e_sales_only_not_due(self):
        fake_docs = {
            "sales_moves": self.env["account.move"],
            "purchase_moves": self.env["account.move"],
            "b02_consumer_moves": self.env["account.move"],
            "accepted_e32_moves": self.env["account.move"],
            "art_338_cn_moves": self.env["account.move"],
            "all_e_sales_only": True,
        }
        empty_csmr = {"count": 0}
        empty_annul = {"entries": [], "issues": []}
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with (
            patch.object(streams_model, "document_stream", return_value=fake_docs),
            patch.object(streams_model, "consumer_summary_607", return_value=empty_csmr),
            patch.object(streams_model, "annulment_stream", return_value=empty_annul),
        ):
            res_607 = self.serializer.build_607(self.company, date(2026, 9, 1), date(2026, 9, 30))
            res_608 = self.serializer.build_608(self.company, date(2026, 9, 1), date(2026, 9, 30))
        self.assertEqual(res_607["summary"]["filing_obligation"], "not_due")
        self.assertEqual(res_608["summary"]["filing_obligation"], "not_due")

    def test_608_cap_dedup_and_ecf_exclusion(self):
        entries = [
            {"ncf": "B0100000001", "annulled_on": date(2026, 8, 5), "annulment_reason": "01"},
            {"ncf": "B0100000001", "annulled_on": date(2026, 8, 5), "annulment_reason": "01"},
            {"ncf": "E310000000001", "annulled_on": date(2026, 8, 5), "annulment_reason": "01"},
            {"ncf": "B0100000002", "annulled_on": date(2026, 7, 30), "annulment_reason": "02"},
        ]
        issues = [{"key": "prefixless_draft", "level": "warning", "message": "Prefixless legacy cancelled draft"}]
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with patch.object(streams_model, "annulment_stream", return_value={"entries": entries, "issues": issues}):
            res = self.serializer.build_608(self.company, date(2026, 8, 1), date(2026, 8, 31))
        self.assertEqual(res["file_name"], f"dgii_608_{VALID_RNC_ANCHOR}_202608.txt")
        self._assert_crlf_no_trailing_newline(res["txt_bytes"])
        self.assertEqual(res["rows"], [["B0100000001", "20260805", "01"]])
        self.assertIn("prefixless_draft", res["issues"])

        # Cap check: MAX_608_ROWS + 1 raises blocking error without auto-splitting.
        overflow = [
            {"ncf": f"B01{i:08d}", "annulled_on": date(2026, 8, 10), "annulment_reason": "02"}
            for i in range(1, MAX_608_ROWS + 2)
        ]
        with patch.object(streams_model, "annulment_stream", return_value={"entries": overflow, "issues": []}):
            res_over = self.serializer.build_608(self.company, date(2026, 8, 1), date(2026, 8, 31))
        self.assertIn("608_row_limit", res_over["issues"])
        self.assertEqual(res_over["issues"]["608_row_limit"]["level"], "danger")

    def test_609_isr_zero_530_ref_presumption_and_width_warning(self):
        bill_zero = self._create_bill(
            self.supplier_foreign_person,
            self.doc_b17,
            False,
            date(2026, 8, 1),
            price_unit=5000.0,
            purchase_type="2",
            ref="EXTDOC 20260001",
        )
        bill_zero.l10n_do_609_service_type = "2"
        bill_zero.l10n_do_609_service_detail = "21"
        bill_zero.l10n_do_609_presumption_rate = 0.0

        bill_bad_ref = self._create_bill(
            self.supplier_foreign_person,
            self.doc_b17,
            False,
            date(2026, 8, 3),
            price_unit=1000.0,
            purchase_type="2",
            ref="EXT-DOC-2026-0001",
        )
        bill_bad_ref.l10n_do_609_service_type = "2"
        bill_bad_ref.l10n_do_609_service_detail = "21"
        bill_bad_ref.l10n_do_609_presumption_rate = 0.2

        bill_no_ref = self._create_bill(
            self.supplier_foreign,
            self.doc_b17,
            False,
            date(2026, 8, 2),
            price_unit=1_200_000_000.0,
            purchase_type="2",
            ref=False,
        )
        bill_no_ref.l10n_do_609_service_type = "2"
        bill_no_ref.l10n_do_609_service_detail = "21"
        bill_no_ref.l10n_do_609_presumption_rate = 1.0

        fake_wh = {
            "bill_withholdings": {},
            "invoice_withholdings": {},
            "foreign_609_events": [
                {
                    "move_id": bill_zero.id,
                    "partner_id": self.supplier_foreign_person.id,
                    "tax_id": "PASS-778899",
                    "payment_date": date(2026, 8, 15),
                    "untaxed_amount": 5000.0,
                    "presumption_rate": 0.0,
                    "isr_withheld": 0.0,
                },
                {
                    "move_id": bill_no_ref.id,
                    "partner_id": self.supplier_foreign.id,
                    "payment_date": date(2026, 8, 20),
                    "untaxed_amount": 1_200_000_000.0,
                    "isr_withheld": 324_000_000.0,
                },
                {
                    "move_id": bill_bad_ref.id,
                    "partner_id": self.supplier_foreign_person.id,
                    "tax_id": "PASS-778899",
                    "payment_date": date(2026, 8, 21),
                    "untaxed_amount": 1000.0,
                    "presumption_rate": 0.2,
                    "isr_withheld": 54.0,
                },
            ],
            "supplier_summaries": [],
            "ir6_rows": [],
            "prior_month_606_bill_ids": set(),
            "prior_month_607_inv_ids": set(),
        }
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with patch.object(streams_model, "withholding_stream", return_value=fake_wh):
            res = self.serializer.build_609(self.company, date(2026, 8, 1), date(2026, 8, 31))

        self.assertEqual(res["file_name"], f"dgii_609_{VALID_RNC_ANCHOR}_202608.txt")
        self._assert_crlf_no_trailing_newline(res["txt_bytes"])
        self.assertEqual(len(res["rows"]), 3)
        row0, row1, row2 = res["rows"]
        self.assertEqual(len(row0), 13)
        self.assertEqual(row0[1], "1")  # person -> 1
        if self.cw_country:
            self.assertEqual(row0[3], "530")
        self.assertEqual(row0[7], "EXTDOC 20260001")
        self.assertEqual(row0[11], "0.00")  # explicit 0.0 presumption rate preserved
        self.assertEqual(row0[12], "0.00")  # ISR == 0 still emitted
        self.assertEqual(row2[11], "200.00")  # 1000 * 0.2

        # Delimiter-safe partner name max 50 chars.
        self.assertNotIn("|", row1[0])
        self.assertLessEqual(len(row1[0]), 50)
        self.assertEqual(row1[1], "2")  # company -> 2
        self.assertIn("609_missing_ref_2", res["issues"])
        self.assertEqual(res["issues"]["609_missing_ref_2"]["level"], "danger")
        self.assertIn("609_invalid_ref_3", res["issues"])
        self.assertEqual(res["issues"]["609_invalid_ref_3"]["level"], "danger")
        self.assertIn("30 letters, numbers, or spaces", res["issues"]["609_invalid_ref_3"]["message"])
        self.assertIn("609_width_1b_2", res["issues"])
        self.assertEqual(res["issues"]["609_width_1b_2"]["level"], "warning")
        self.assertIn("12 characters", res["issues"]["609_width_1b_2"]["message"])
        # Normalized length > 50 stays blocking "danger"; punctuation-only normalization emits non-blocking "warning".
        self.assertIn("609_invalid_name_2", res["issues"])
        self.assertEqual(res["issues"]["609_invalid_name_2"]["level"], "danger")
        self.assertIn("609_normalized_tax_id_1", res["issues"])
        self.assertEqual(res["issues"]["609_normalized_tax_id_1"]["level"], "warning")
        self.assertEqual(row0[2], "PASS778899")
        self.assertIn("609_normalized_tax_id_2", res["issues"])
        self.assertEqual(res["issues"]["609_normalized_tax_id_2"]["level"], "warning")
        self.assertEqual(row1[2], "US991234567")

        # Zero foreign payments -> not_due.
        with patch.object(streams_model, "withholding_stream", return_value={"foreign_609_events": []}):
            res_zero = self.serializer.build_609(self.company, date(2026, 9, 1), date(2026, 9, 30))
        self.assertEqual(res_zero["summary"]["filing_obligation"], "not_due")

    def test_ir6_csv_output(self):
        decl = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "8", "declaration_type": "ir17"}
        )
        fake_wh = {
            "bill_withholdings": {},
            "invoice_withholdings": {},
            "foreign_609_events": [],
            "supplier_summaries": [],
            "ir6_rows": [
                {
                    "partner_tax_id": VALID_RNC_SUPPLIER,
                    "partner_name": "Proveedor Fiscal SRL",
                    "partner_address": "Av. Winston Churchill 101, Santo Domingo",
                    "ncf": "B0100000010",
                    "payment_date": date(2026, 8, 22),
                    "payment_ref": "TRF-001",
                    "paid_amount": 1180.0,
                    "concept": "Honorarios por servicios independientes",
                    "box_code": "02",
                    "base_amount": 1000.0,
                    "rate": 15.0,
                    "isr_withheld": 150.0,
                }
            ],
            "prior_month_606_bill_ids": set(),
            "prior_month_607_inv_ids": set(),
        }
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with patch.object(streams_model, "withholding_stream", return_value=fake_wh):
            res = self.serializer.build_ir6_csv(decl)
        self.assertEqual(res["file_name"], f"dgii_ir6_{VALID_RNC_ANCHOR}_202608.csv")
        text = res["csv_bytes"].decode("utf-8")
        self.assertIn(
            "RNC o Cédula,Nombre o Razón Social,Dirección,NCF,Fecha de Pago,Referencia de Pago,Monto Pagado",
            text,
        )
        self.assertIn(
            f'{VALID_RNC_SUPPLIER},Proveedor Fiscal SRL,"Av. Winston Churchill 101, Santo Domingo",'
            "B0100000010,20260822,TRF-001,1180.00,Honorarios por servicios independientes,02,1000.00,15.0000,150.00",
            text,
        )

    def test_declaration_lifecycle_immutability_amendment_and_day20_lock(self):
        decl_606 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "6", "declaration_type": "606"}
        )
        self.assertEqual(decl_606.due_date, date(2026, 7, 15))
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.Declaration.create(
                {"company_id": self.company.id, "period_year": 2026, "period_month": "6", "declaration_type": "606"}
            )

        decl_606.action_generate()
        self.assertEqual(decl_606.state, "ready")
        # Zero-row 606 omits downloadable TXT (PreValidado rejects header-only 606/607).
        self.assertEqual(decl_606.row_count, 0)
        self.assertFalse(decl_606.attachment_id)
        self.assertFalse(decl_606.file_name)
        self.assertFalse(decl_606.file_sha256)
        self.assertFalse(decl_606.source_drifted)
        # Zero-row 608 also omits downloadable header-only TXT (uniform 0-row suppression).
        decl_608 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "6", "declaration_type": "608"}
        )
        decl_608.action_generate()
        self.assertEqual(decl_608.row_count, 0)
        self.assertFalse(decl_608.attachment_id)
        self.assertFalse(decl_608.file_name)
        self.assertFalse(decl_608.file_sha256)

        # Filing 606 NEVER sets tax_lock_date even if lock_tax_period=True.
        decl_606._finalize_filing("REC-606-1", date(2026, 7, 14), lock_tax_period=True)
        self.assertEqual(decl_606.state, "filed")
        self.assertFalse(self.company.tax_lock_date)
        self.assertFalse(self.branch.tax_lock_date)

        # Immutability on filed declaration: edit, regenerate, and unlink are blocked.
        with self.assertRaises(UserError):
            decl_606.write({"dgii_receipt_number": "TAMPERED"})
        with self.assertRaises(UserError):
            decl_606.action_generate()
        with self.assertRaises(UserError):
            decl_606.unlink()

        # Recording remittance IS allowed on filed declarations.
        decl_606.action_record_remittance(remitted_on=date(2026, 7, 15))
        self.assertEqual(decl_606.remitted_on, date(2026, 7, 15))

        # Amendment marks original amended and creates revision 2 in draft.
        action = decl_606.action_create_amendment()
        rev2 = self.Declaration.browse(action["res_id"])
        self.assertEqual(decl_606.state, "amended")
        self.assertEqual(decl_606.superseded_by_id, rev2)
        self.assertEqual(rev2.revision, 2)
        self.assertEqual(rev2.prior_declaration_id, decl_606)
        self.assertEqual(rev2.state, "draft")

        # Day-20 IT-1 locks tax_lock_date on active and archived Tax-Unit companies without loosening stricter dates.
        archived_branch = self.env["res.company"].create(
            {
                "name": "Archived West",
                "parent_id": self.company.id,
                "country_id": self.do_country.id,
                "currency_id": self.dop.id,
                "active": False,
            }
        )
        decl_it1 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "6", "declaration_type": "it1"}
        )
        self.assertEqual(decl_it1.due_date, date(2026, 7, 20))
        decl_it1.sudo().with_context(l10n_do_dgii_internal_write=True).write({"state": "ready"})
        self.branch.sudo().write({"tax_lock_date": date(2026, 8, 31)})
        decl_it1._finalize_filing("REC-IT1-1", date(2026, 7, 20), lock_tax_period=True)
        self.assertEqual(self.company.tax_lock_date, date(2026, 6, 30))
        self.assertEqual(self.branch.tax_lock_date, date(2026, 8, 31))
        self.assertEqual(archived_branch.sudo().tax_lock_date, date(2026, 6, 30))

        # action_open_lines returns scoped read-only list view action.
        open_action = decl_606.action_open_lines()
        self.assertEqual(open_action["res_model"], "l10n_do_dgii_reports.line_606")
        self.assertEqual(open_action["domain"], [("declaration_id", "=", decl_606.id)])
        self.assertEqual(open_action["context"], {"create": False, "delete": False})

        # Filing a not_due declaration is refused.
        decl_not_due = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "5", "declaration_type": "609"}
        )
        decl_not_due.sudo().with_context(l10n_do_dgii_internal_write=True).write(
            {"state": "ready", "filing_obligation": "not_due"}
        )
        with self.assertRaises(UserError):
            decl_not_due.action_open_file_wizard()
        with self.assertRaises(UserError):
            decl_not_due._finalize_filing("REC-609-NO", date(2026, 6, 15))

        # source_drifted flips True when fingerprint changes.
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with patch.object(streams_model, "source_fingerprint", return_value="different-fp"):
            self.assertTrue(decl_606.source_drifted)

    def test_inline_external_return_line_refresh_and_monthly_close_selection(self):
        cockpit_model = self.env["l10n_do_dgii_reports.monthly.close"]
        for field_name in ("ir17_state", "d606_state", "d607_state", "d608_state", "d609_state", "it1_state"):
            self.assertEqual(cockpit_model._fields[field_name].type, "selection")

        decl_it1 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "8", "declaration_type": "it1"}
        )
        expr = self.env["account.report.expression"].search([("engine", "=", "external")], limit=1)
        self.assertTrue(expr, "Expected at least one external expression on DGII return reports.")
        line = (
            self.env["l10n_do_dgii_reports.return_line"]
            .sudo()
            .with_context(l10n_do_dgii_internal_write=True)
            .create(
                {
                    "declaration_id": decl_it1.id,
                    "code": "IT1_32",
                    "name": "External Adjustment",
                    "expression_id": expr.id,
                    "engine": "external",
                    "is_editable": True,
                    "amount": 0.0,
                }
            )
        )
        decl_model = type(self.Declaration)
        with patch.object(decl_model, "_refresh_return_evaluation") as mock_refresh:
            line.with_context(l10n_do_dgii_internal_write=False).write({"amount": 125.0})
            mock_refresh.assert_called_once()

        # Return line schedule_label and box_number display helpers.
        self.assertEqual((line.schedule_label, line.box_number), ("IT-1", "32"))
        r_ir9 = (
            self.env["l10n_do_dgii_reports.return_line"]
            .sudo()
            .with_context(l10n_do_dgii_internal_write=True)
            .create({"declaration_id": decl_it1.id, "code": "IR17_IR9_BASE", "name": "IR-9 Base"})
        )
        self.assertEqual((r_ir9.schedule_label, r_ir9.box_number), ("IR-17", "IR-9"))

        # Onchange previews external overrides live without mutating DB.
        evaluator_model = type(self.env["l10n_do_dgii_reports.report.evaluator"])
        preview_payload = {
            "lines": [{"code": "IT1_32", "amount": 125.0}, {"code": "IR17_IR9_BASE", "amount": 999.0}],
            "warnings": [{"code": "it1_box32_sign", "message": "Box 32 sign check"}],
        }
        with patch.object(evaluator_model, "evaluate_report", return_value=preview_payload) as mock_eval:
            decl_it1._onchange_return_line_ids()
            self.assertEqual(
                mock_eval.call_args.kwargs.get("external_overrides"),
                {"IT1_32": 125.0, "ANEXO_A_27": 0.0},
            )
            self.assertTrue(decl_it1.has_box32_warning)
            self.assertEqual(r_ir9.amount, 999.0)

        # Refresh updates source_fingerprint so inline edit leaves source_drifted False.
        decl_it1._refresh_return_evaluation()
        self.assertFalse(decl_it1.source_drifted)

        # Withholding summary certificate_state & country-only missing domicile check.
        country_only_partner = self.env["res.partner"].create(
            {"name": "Country Only", "country_id": self.do_country.id}
        )
        summary = (
            self.env["l10n_do_dgii_reports.withholding_summary"]
            .sudo()
            .with_context(l10n_do_dgii_internal_write=True)
            .create(
                {
                    "declaration_id": decl_it1.id,
                    "partner_id": country_only_partner.id,
                    "base_amount": 1000.0,
                    "itbis_base_amount": 1000.0,
                    "isr_base_amount": 1000.0,
                }
            )
        )
        self.assertFalse(summary.has_partner_address)
        self.assertEqual(summary.certificate_state, "provisional")
        decl_it1.sudo().with_context(l10n_do_dgii_internal_write=True).write({"remitted_on": date(2026, 9, 10)})
        self.assertEqual(summary.certificate_state, "provisional")
        country_only_partner.street = "Calle Central 1"
        summary.invalidate_recordset()
        self.assertEqual(summary.certificate_state, "official")

        # Monthly Close display_name and singular/plural count labels.
        cockpit = cockpit_model.create({"company_id": self.company.id, "period_year": 2026, "period_month": "9"})
        self.assertNotIn("NewId", cockpit.display_name)
        self.assertIn("2026", cockpit.display_name)
        self.assertEqual(cockpit.d606_count_label, "0 lines")
        self.assertEqual(cockpit.it1_count_label, "0 boxes")

    def test_opus_phase2_serializer_regressions(self):
        # S3: non-DO buyer with 9-digit passport MUST emit Type 3 (never Type 1) using real posted move.
        auth_b02 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b02.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B02-S3",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b02.action_activate()
        us_9digit = self.env["res.partner"].create(
            {"name": "US Nine Digit", "vat": "512345678", "country_id": self.us_country.id}
        )
        b02_us9 = self._create_sale(
            us_9digit,
            self.doc_b02,
            False,
            date(2026, 8, 5),
            price_unit=250000.0,
            income_type="01",
            tax=self.chart.ref("tax_18_sale"),
            post=True,
        )
        res_607 = self.serializer.build_607(self.company, date(2026, 8, 1), date(2026, 8, 31))
        by_ncf_607 = {row[2]: row for row in res_607["rows"]}
        b02_ncf = b02_us9._l10n_do_get_ncf()
        self.assertIn(b02_ncf, by_ncf_607)
        self.assertEqual(by_ncf_607[b02_ncf][0], "512345678")
        self.assertEqual(by_ncf_607[b02_ncf][1], "3")

        # S1: cancelled legacy B01 without cancellation reason emits blocking "danger" issue in build_608.
        legacy_void = self._create_sale(
            self.supplier_rnc,
            self.doc_b01,
            "B0100000888",
            date(2026, 8, 6),
            price_unit=100.0,
            post=False,
        )
        legacy_void.button_cancel()
        res_608 = self.serializer.build_608(self.company, date(2026, 8, 1), date(2026, 8, 31))
        issue_608 = res_608["issues"].get(f"legacy_missing_reason_{legacy_void.id}")
        self.assertTrue(issue_608)
        self.assertEqual(issue_608["level"], "danger")

        # S4 + B2 + S10: real posted moves (no mocked streams).
        doc_b13 = self._doc_type("B13")
        auth_b13 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": doc_b13.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B13-TEST",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b13.action_activate()
        tax_18_purch = self.chart.ref("tax_18_purch")
        tax_cost_18 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "ITBIS 18% Cost Test",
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
                                "account_id": self.expense_account.id,
                                "tag_ids": [
                                    Command.set([self.env.ref("l10n_do_fiscal.tag_tax_itbis_cost_purchase").id])
                                ],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.expense_account.id,
                            }
                        ),
                    ],
                }
            )
        )
        tax_prop_18 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "ITBIS 18% Prop Test Real",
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
        unmapped_tax = self.env["account.tax"].create(
            {
                "name": "Mystery 7%",
                "amount": 7.0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "tax_group_id": self.chart.ref("tax_group_itbis_18").id,
            }
        )

        foreign_b01 = self._create_bill(
            self.supplier_foreign, self.doc_b01, "B0100000777", date(2026, 8, 8), price_unit=100.0
        )
        b13_bill = self._create_bill(
            self.supplier_rnc, doc_b13, False, date(2026, 8, 9), price_unit=100.0, tax=tax_18_purch
        )
        b13_ncf = b13_bill.l10n_do_fiscal_ncf_number_id.fiscal_number
        b17_itbis = self._create_bill(
            self.supplier_foreign,
            self.doc_b17,
            False,
            date(2026, 8, 10),
            price_unit=1000.0,
            tax=tax_cost_18,
            ref="REF17ITBIS",
        )
        b17_itbis_ncf = b17_itbis.l10n_do_fiscal_ncf_number_id.fiscal_number
        mixed_tax_bill = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.supplier_rnc.id,
                    "company_id": self.company.id,
                    "invoice_date": date(2026, 8, 11),
                    "date": date(2026, 8, 11),
                    "l10n_latam_document_type_id": self.doc_b01.id,
                    "l10n_latam_document_number": "B0100000778",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Deductible",
                                "account_id": self.expense_account.id,
                                "price_unit": 1000.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set([tax_18_purch.id])],
                            }
                        ),
                        Command.create(
                            {
                                "name": "Proportional",
                                "account_id": self.expense_account.id,
                                "price_unit": 1000.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set([tax_prop_18.id])],
                            }
                        ),
                        Command.create(
                            {
                                "name": "Unmapped",
                                "account_id": self.expense_account.id,
                                "price_unit": 100.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set([unmapped_tax.id])],
                            }
                        ),
                    ],
                }
            )
        )
        mixed_tax_bill.action_post()

        res_606 = self.serializer.build_606(self.company, date(2026, 8, 1), date(2026, 8, 31))
        by_ncf = {row[3]: row for row in res_606["rows"]}
        self.assertIn("B0100000777", by_ncf)
        self.assertIn(f"606_bad_id_{foreign_b01.id}", res_606["issues"])
        self.assertEqual(by_ncf[b13_ncf][0], VALID_RNC_ANCHOR)
        self.assertIn(f"606_minor_itbis_{b13_bill.id}", res_606["issues"])
        self.assertEqual(by_ncf[b17_itbis_ncf][10], "180.00")
        self.assertEqual(by_ncf[b17_itbis_ncf][13], "180.00")
        self.assertEqual(by_ncf[b17_itbis_ncf][14], "0.00")
        self.assertEqual(by_ncf["B0100000778"][10], "360.00")
        self.assertEqual(by_ncf["B0100000778"][12], "180.00")
        self.assertEqual(by_ncf["B0100000778"][14], "360.00")
        self.assertIn(f"606_unmapped_tax_{mixed_tax_bill.id}_{unmapped_tax.id}", res_606["issues"])

    def test_opus_phase2_declaration_guards_and_prior_period(self):
        # S13: warning-only actionable_errors keeps has_blocking_errors False.
        decl = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "4", "declaration_type": "609"}
        )
        decl.sudo().with_context(l10n_do_dgii_internal_write=True).write(
            {
                "state": "ready",
                "actionable_errors": {"w1": {"level": "warning", "message": "Advisory width warning"}},
            }
        )
        self.assertTrue(decl.has_actionable_errors)
        self.assertFalse(decl.has_blocking_errors)

        # S8: non-sudo internal context flag cannot bypass protected lifecycle field guards.
        manager = new_test_user(
            self.env,
            login="opus_mgr_s8",
            groups="account.group_account_manager",
            company_id=self.company.id,
            company_ids=[Command.set((self.company | self.branch).ids)],
        )
        with self.assertRaises(UserError):
            decl.with_user(manager).with_context(l10n_do_dgii_internal_write=True).write({"state": "filed"})

        # S7: _prior_period_declaration picks filed/amended only, ignoring unfiled draft/ready amendments.
        prior_filed = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "3", "declaration_type": "it1"}
        )
        prior_filed.sudo().with_context(l10n_do_dgii_internal_write=True).write({"state": "filed"})
        prior_draft_r2 = (
            self.Declaration.sudo()
            .with_context(l10n_do_dgii_internal_write=True)
            .create(
                {
                    "company_id": self.company.id,
                    "period_year": 2026,
                    "period_month": "3",
                    "declaration_type": "it1",
                    "revision": 2,
                    "prior_declaration_id": prior_filed.id,
                }
            )
        )
        curr_it1 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "4", "declaration_type": "it1"}
        )
        self.assertEqual(curr_it1._prior_period_declaration(), prior_filed)
        self.assertIn("prior_unfiled_202603", curr_it1._prior_period_warnings(self.company | self.branch, prior_filed))
        self.assertEqual(prior_draft_r2.state, "draft")

        # S5 + S6: missing branch hides source_drifted; _finalize_filing rejects stale source_fingerprint.
        decl.sudo().with_context(l10n_do_dgii_internal_write=True).write({"source_fingerprint": "stale-fp"})
        anchor_only_mgr = new_test_user(
            self.env,
            login="opus_mgr_b3",
            groups="account.group_account_manager",
            company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)],
        )
        decl_restricted = decl.with_user(anchor_only_mgr).with_context(allowed_company_ids=self.company.ids)
        self.assertFalse(decl_restricted.source_drifted)
        with self.assertRaises(UserError):
            decl._finalize_filing("REC-STALE", date(2026, 5, 15))

        # B3: _onchange_return_line_ids returns warning dict without overwriting lines when branch access missing.
        line = (
            self.env["l10n_do_dgii_reports.return_line"]
            .sudo()
            .with_context(l10n_do_dgii_internal_write=True)
            .create(
                {
                    "declaration_id": curr_it1.id,
                    "code": "IT1_32",
                    "name": "Box 32",
                    "is_editable": True,
                    "amount": 10.0,
                }
            )
        )
        curr_restricted = curr_it1.with_user(anchor_only_mgr).with_context(allowed_company_ids=self.company.ids)
        res_onchange = curr_restricted._onchange_return_line_ids()
        self.assertIn("warning", res_onchange)
        self.assertEqual(line.amount, 10.0)

        # S11: wh_stream issues keep ir17 in draft when blocking.
        decl_ir17 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "4", "declaration_type": "ir17"}
        )
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        wh_with_issue = {
            "bill_withholdings": {},
            "invoice_withholdings": {},
            "foreign_609_events": [],
            "supplier_summaries": [],
            "ir6_rows": [],
            "prior_month_606_bill_ids": set(),
            "prior_month_607_inv_ids": set(),
            "issues": [{"code": "treaty_missing_box", "level": "danger", "message": "Missing R9C box"}],
        }
        with patch.object(streams_model, "withholding_stream", return_value=wh_with_issue):
            decl_ir17.action_generate()
        self.assertEqual(decl_ir17.state, "draft")
        self.assertTrue(decl_ir17.has_blocking_errors)
        self.assertIn("treaty_missing_box", decl_ir17.actionable_errors)

    def test_opus_v2_n1_output_fingerprint_drift(self):
        # Real posted documents (no mocked streams) testing all 5 N1 drift rows.
        tax_18_purch = self.chart.ref("tax_18_purch")
        cost_tag = self.env.ref("l10n_do_fiscal.tag_tax_itbis_cost_purchase")
        ded_tag = self.env.ref("l10n_do_fiscal.tag_tax_itbis_purchase_goods")
        tax_18_sale = self.chart.ref("tax_18_sale")

        auth_b01 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b01.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B01-N1",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b01.action_activate()

        bill = self._create_bill(
            self.supplier_rnc,
            self.doc_b01,
            "B0100009001",
            date(2026, 10, 5),
            price_unit=1000.0,
            purchase_type="2",
            item_kind="service",
            tax=tax_18_purch,
        )
        customer = self.env["res.partner"].create(
            {
                "name": "Cliente N1 SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": self.do_country.id,
            }
        )
        self._create_sale(
            customer,
            self.doc_b01,
            False,
            date(2026, 10, 6),
            price_unit=2000.0,
            income_type="01",
            tax=tax_18_sale,
            post=True,
        )

        # (a) Bill ITBIS deductible -> cost drifts BOTH 606 and IT-1.
        d606 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "10", "declaration_type": "606"}
        )
        dit1 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "10", "declaration_type": "it1"}
        )
        d607 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "10", "declaration_type": "607"}
        )
        d606.action_generate()
        dit1.action_generate()
        d607.action_generate()
        self.assertFalse(d606.source_drifted)
        self.assertFalse(dit1.source_drifted)
        self.assertFalse(d607.source_drifted)

        tax_line = bill.line_ids.filtered("tax_line_id")[:1]
        self.assertTrue(tax_line)
        orig_tags = tax_line.tax_tag_ids
        tax_line.sudo().write({"tax_tag_ids": [Command.set(cost_tag.ids)]})
        (d606 | dit1).invalidate_recordset(["source_drifted"])
        self.assertTrue(d606.source_drifted)
        self.assertTrue(dit1.source_drifted)
        with self.assertRaises(UserError):
            d606._finalize_filing("REC-N1-A1", date(2026, 11, 10))
        with self.assertRaises(UserError):
            dit1._finalize_filing("REC-N1-A2", date(2026, 11, 10))
        # Restore tags -> no longer drifted.
        tax_line.sudo().write({"tax_tag_ids": [Command.set(orig_tags.ids or ded_tag.ids)]})

        # (b) Moving bill to another supplier drifts 606.
        d606.action_generate()
        d606.invalidate_recordset(["source_drifted"])
        self.assertFalse(d606.source_drifted)
        self.env.cr.execute("UPDATE account_move SET partner_id = %s WHERE id = %s", [self.supplier_person.id, bill.id])
        bill.invalidate_recordset(["partner_id", "commercial_partner_id"])
        d606.invalidate_recordset(["source_drifted"])
        self.assertTrue(d606.source_drifted)
        with self.assertRaises(UserError):
            d606._finalize_filing("REC-N1-B", date(2026, 11, 10))

        # (c) Editing customer RNC drifts 607.
        d607.action_generate()
        d607.invalidate_recordset(["source_drifted"])
        self.assertFalse(d607.source_drifted)
        customer.vat = VALID_RNC_ANCHOR
        d607.invalidate_recordset(["source_drifted"])
        self.assertTrue(d607.source_drifted)
        with self.assertRaises(UserError):
            d607._finalize_filing("REC-N1-C", date(2026, 11, 10))

        # (d) Flipping line item kind service -> goods drifts 606.
        d606.action_generate()
        d606.invalidate_recordset(["source_drifted"])
        self.assertFalse(d606.source_drifted)
        prod_line = bill.invoice_line_ids.filtered(lambda line: line.display_type == "product")[:1]
        self.env.cr.execute("UPDATE account_move_line SET l10n_do_item_kind = 'goods' WHERE id = %s", [prod_line.id])
        prod_line.invalidate_recordset(["l10n_do_item_kind"])
        d606.invalidate_recordset(["source_drifted"])
        self.assertTrue(d606.source_drifted)
        with self.assertRaises(UserError):
            d606._finalize_filing("REC-N1-D", date(2026, 11, 10))

    def test_opus_v2_n2_609_prorated_presumed_income(self):
        # Real posted foreign B17 bill paid 400 in May and 600 in June (plus USD 40% check).
        bank_journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "bank")], limit=1
        )
        bill_dop = self._create_bill(
            self.supplier_foreign,
            self.doc_b17,
            False,
            date(2026, 5, 5),
            price_unit=1000.0,
            purchase_type="2",
            ref="INV609DOP",
        )
        bill_dop.l10n_do_609_service_type = "2"
        bill_dop.l10n_do_609_service_detail = "21"
        bill_dop.l10n_do_609_presumption_rate = 1.0

        def pay(move, pdate, amount):
            return (
                self.env["account.payment.register"]
                .with_company(self.company)
                .with_context(active_model="account.move", active_ids=move.ids)
                .create({"payment_date": pdate, "journal_id": bank_journal.id, "amount": amount})
                ._create_payments()
            )

        pay(bill_dop, date(2026, 5, 15), 400.0)
        pay(bill_dop, date(2026, 6, 15), 600.0)

        d609_may = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "5", "declaration_type": "609"}
        )
        d609_may.action_generate()
        self.assertEqual(len(d609_may.line_609_ids), 1)
        self.assertAlmostEqual(d609_may.line_609_ids.presumed_income, 400.0, places=2)
        may_rows = [r.split("|") for r in d609_may.attachment_id.raw.decode("utf-8").split("\r\n")[1:]]
        self.assertEqual(may_rows[0][11], "400.00")

        d609_jun = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "6", "declaration_type": "609"}
        )
        d609_jun.action_generate()
        self.assertEqual(len(d609_jun.line_609_ids), 1)
        self.assertAlmostEqual(d609_jun.line_609_ids.presumed_income, 600.0, places=2)
        jun_rows = [r.split("|") for r in d609_jun.attachment_id.raw.decode("utf-8").split("\r\n")[1:]]
        self.assertEqual(jun_rows[0][11], "600.00")

        # USD foreign bill paid 40% -> Col 12 equals 40% of DOP untaxed base.
        usd = self.env.ref("base.USD")
        usd.active = True
        self.env["res.currency.rate"].create(
            {
                "currency_id": usd.id,
                "company_id": self.company.id,
                "name": date(2026, 7, 1),
                "inverse_company_rate": 60.0,
            }
        )
        bill_usd = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.supplier_foreign.id,
                    "company_id": self.company.id,
                    "currency_id": usd.id,
                    "invoice_date": date(2026, 7, 5),
                    "date": date(2026, 7, 5),
                    "l10n_latam_document_type_id": self.doc_b17.id,
                    "l10n_do_purchase_type": "2",
                    "ref": "INV609USD",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "USD service",
                                "account_id": self.expense_account.id,
                                "price_unit": 100.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.clear()],
                            }
                        )
                    ],
                }
            )
        )
        bill_usd.action_post()
        bill_usd.l10n_do_609_service_type = "2"
        bill_usd.l10n_do_609_service_detail = "21"
        bill_usd.l10n_do_609_presumption_rate = 1.0
        (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=bill_usd.ids)
            .create(
                {
                    "payment_date": date(2026, 7, 15),
                    "journal_id": bank_journal.id,
                    "currency_id": usd.id,
                    "amount": 40.0,
                }
            )
            ._create_payments()
        )
        res_jul = self.serializer.build_609(self.company, date(2026, 7, 1), date(2026, 7, 31))
        self.assertEqual(len(res_jul["rows"]), 1)
        expected_dop_base = self.company.currency_id.round(abs(bill_usd.amount_untaxed_signed) * 0.4)
        self.assertAlmostEqual(float(res_jul["rows"][0][11]), expected_dop_base, places=2)

    def test_opus_v2_n4_create_lifecycle_and_line_guards(self):
        manager = new_test_user(
            self.env,
            login="opus_v2_mgr_n4",
            groups="account.group_account_manager",
            company_id=self.company.id,
            company_ids=[Command.set((self.company | self.branch).ids)],
        )
        DeclMgr = self.env["l10n_do_dgii_reports.declaration"].with_user(manager).with_company(self.company)
        with self.assertRaises(UserError):
            DeclMgr.create(
                {
                    "company_id": self.company.id,
                    "period_year": 2026,
                    "period_month": "2",
                    "declaration_type": "606",
                    "state": "filed",
                }
            )
        with self.assertRaises(UserError):
            DeclMgr.create(
                {
                    "company_id": self.company.id,
                    "period_year": 2026,
                    "period_month": "2",
                    "declaration_type": "606",
                    "dgii_receipt_number": "FAKE-123",
                }
            )

        filed_decl = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "2", "declaration_type": "607"}
        )
        filed_decl.action_generate()
        filed_decl._finalize_filing("REC-N4-1", date(2026, 3, 15))
        with self.assertRaises(UserError):
            self.env["l10n_do_dgii_reports.line_607"].with_user(manager).create(
                {"declaration_id": filed_decl.id, "ncf": "B0100000001"}
            )
        with self.assertRaises(UserError):
            self.env["l10n_do_dgii_reports.return_line"].with_user(manager).create(
                {"declaration_id": filed_decl.id, "code": "IT1_01", "name": "Injected"}
            )

    def test_opus_v2_n5_foreign_b04_reversing_b01_stays_in_606(self):
        origin_b01 = self._create_bill(
            self.supplier_foreign,
            self.doc_b01,
            "B0100009555",
            date(2026, 11, 2),
            price_unit=500.0,
            purchase_type="2",
        )
        foreign_b04 = self._create_bill(
            self.supplier_foreign,
            self.doc_b04,
            "B0400009555",
            date(2026, 11, 5),
            price_unit=100.0,
            purchase_type="2",
            move_type="in_refund",
            reversed_entry=origin_b01,
        )
        res = self.serializer.build_606(self.company, date(2026, 11, 1), date(2026, 11, 30))
        by_ncf = {row[3]: row for row in res["rows"]}
        self.assertIn("B0400009555", by_ncf)
        self.assertIn(f"606_bad_id_{foreign_b04.id}", res["issues"])
        self.assertEqual(res["issues"][f"606_bad_id_{foreign_b04.id}"]["level"], "danger")

    def test_opus_v3_f1_refresh_return_evaluation_full_sync(self):
        # Set up company regime & B01 auth for real posted invoices/payments.
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.supplier_person.l10n_do_fiscal_tax_regime = "ordinary"
        auth_b01 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b01.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B01-F1",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b01.action_activate()
        customer = self.env["res.partner"].create(
            {"name": "Cliente F1 SRL", "vat": VALID_RNC_SUPPLIER, "country_id": self.do_country.id}
        )

        # (a) IT-1 ready -> post untaxed 500.00 sale -> save any manual box -> draft with blocking issues.
        it1_a = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "1", "declaration_type": "it1"}
        )
        it1_a.action_generate()
        self.assertEqual(it1_a.state, "ready")
        self._create_sale(customer, self.doc_b01, False, date(2026, 1, 10), price_unit=500.0, tax=False, post=True)
        it1_32 = it1_a.return_line_ids.filtered(lambda line: line.code == "IT1_32")[:1]
        self.assertTrue(it1_32 and it1_32.is_editable)
        it1_32.write({"amount": 10.0})
        self.assertEqual(it1_a.state, "draft")
        self.assertTrue(it1_a.has_blocking_errors)
        with self.assertRaises(UserError):
            it1_a._finalize_filing("REC-F1-A", date(2026, 2, 20))

        # (b) IT-1 with tax_18_of_10 -> Box 38 = 900.00 moves draft -> ready on Save; Box 38 = 0.00 moves back to draft.
        tax_18_10 = self.chart.ref("tax_18_of_10")
        self._create_sale(customer, self.doc_b01, False, date(2026, 3, 10), price_unit=1000.0, tax=tax_18_10, post=True)
        it1_b = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "3", "declaration_type": "it1"}
        )
        it1_b.action_generate()
        self.assertEqual(it1_b.state, "draft")
        self.assertTrue(it1_b.has_blocking_errors)
        box38 = it1_b.return_line_ids.filtered(lambda line: line.code == "ANEXO_A_38")[:1]
        self.assertTrue(box38 and box38.is_editable)
        box38.write({"amount": 900.0})
        self.assertEqual(it1_b.state, "ready")
        self.assertFalse(it1_b.has_blocking_errors)
        box38.write({"amount": 0.0})
        self.assertEqual(it1_b.state, "draft")
        self.assertTrue(it1_b.has_blocking_errors)
        with self.assertRaises(UserError):
            it1_b._finalize_filing("REC-F1-B", date(2026, 4, 20))

        # (c) IR-17 ready -> pay second withholding -> save any manual box -> rebuilds summaries (2) & IR-6 CSV.
        bank_journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "bank")], limit=1
        )
        tax_wh = self.chart.ref("ret_3_income_person")
        sup2 = self.env["res.partner"].create(
            {
                "name": "Segundo Profesional",
                "vat": _valid_cedula("0029876543"),
                "country_id": self.do_country.id,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        bill1 = self._create_bill(
            self.supplier_person, self.doc_b01, "B0100008101", date(2026, 9, 5), price_unit=1000.0, tax=tax_wh
        )
        bill2 = self._create_bill(sup2, self.doc_b01, "B0100008102", date(2026, 9, 6), price_unit=2000.0, tax=tax_wh)

        def pay(move, pdate):
            return (
                self.env["account.payment.register"]
                .with_company(self.company)
                .with_context(active_model="account.move", active_ids=move.ids)
                .create({"payment_date": pdate, "journal_id": bank_journal.id, "withhold": "withhold_pay"})
                ._create_payments()
            )

        pay(bill1, date(2026, 9, 10))
        ir17 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "9", "declaration_type": "ir17"}
        )
        ir17.action_generate()
        self.assertEqual(ir17.state, "ready")
        self.assertEqual(len(ir17.withholding_summary_ids), 1)
        pay(bill2, date(2026, 9, 15))
        editable_ir17 = ir17.return_line_ids.filtered("is_editable")[:1]
        self.assertTrue(editable_ir17)
        editable_ir17.write({"amount": 50.0})
        self.assertEqual(len(ir17.withholding_summary_ids), 2)
        ir6_text = ir17.ir6_attachment_id.raw.decode("utf-8")
        self.assertIn("B0100008101", ir6_text)
        self.assertIn("B0100008102", ir6_text)

    def test_opus_v3_f2_context_defaults_and_line_guards(self):
        manager = new_test_user(
            self.env,
            login="opus_v3_mgr_f2",
            groups="account.group_account_manager",
            company_id=self.company.id,
            company_ids=[Command.set((self.company | self.branch).ids)],
        )
        DeclMgr = self.env["l10n_do_dgii_reports.declaration"].with_user(manager).with_company(self.company)

        # default_state="filed" and default_dgii_receipt_number in context roll back with UserError.
        with self.assertRaises(UserError), self.cr.savepoint():
            DeclMgr.with_context(default_state="filed").create(
                {"company_id": self.company.id, "period_year": 2026, "period_month": "1", "declaration_type": "606"}
            )
        with self.assertRaises(UserError), self.cr.savepoint():
            DeclMgr.with_context(default_dgii_receipt_number="FAKE").create(
                {"company_id": self.company.id, "period_year": 2026, "period_month": "1", "declaration_type": "606"}
            )

        filed_decl = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "1", "declaration_type": "607"}
        )
        filed_decl.action_generate()
        line_607 = (
            self.env["l10n_do_dgii_reports.line_607"]
            .sudo()
            .with_context(l10n_do_dgii_internal_write=True)
            .create({"declaration_id": filed_decl.id, "ncf": "B0100000001"})
        )
        wh_sum = (
            self.env["l10n_do_dgii_reports.withholding_summary"]
            .sudo()
            .with_context(l10n_do_dgii_internal_write=True)
            .create({"declaration_id": filed_decl.id, "partner_name": "Sup"})
        )
        filed_decl._finalize_filing("REC-F2-1", date(2026, 2, 15))

        # default_declaration_id=<filed_id> in context raises UserError.
        with self.assertRaises(UserError), self.cr.savepoint():
            self.env["l10n_do_dgii_reports.line_607"].with_user(manager).with_context(
                default_declaration_id=filed_decl.id
            ).create({"ncf": "B0100000002"})
        with self.assertRaises(UserError), self.cr.savepoint():
            self.env["l10n_do_dgii_reports.return_line"].with_user(manager).with_context(
                default_declaration_id=filed_decl.id
            ).create({"code": "IT1_01", "name": "Injected"})

        # Non-internal write and unlink on filed line_607 and withholding_summary raise UserError.
        with self.assertRaises(UserError):
            line_607.with_user(manager).write({"ncf": "TAMPER"})
        with self.assertRaises(UserError):
            line_607.with_user(manager).unlink()
        with self.assertRaises(UserError):
            wh_sum.with_user(manager).write({"partner_name": "Tamper"})
        with self.assertRaises(UserError):
            wh_sum.with_user(manager).unlink()

    def test_declaration_file_wizard_rename_and_due_date_business_days(self):
        self.assertIn("l10n_do_dgii_reports.declaration.file.wizard", self.env.registry)
        self.assertNotIn("l10n_do_dgii_reports.it1.file.wizard", self.env.registry)
        d606_feb = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "2", "declaration_type": "606"}
        )
        ir17_apr = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "4", "declaration_type": "ir17"}
        )
        it1_may = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "5", "declaration_type": "it1"}
        )
        self.assertEqual(d606_feb.due_date, date(2026, 3, 16))
        self.assertEqual(ir17_apr.due_date, date(2026, 5, 11))
        self.assertEqual(it1_may.due_date, date(2026, 6, 22))
        d606_feb.action_generate()
        action = d606_feb.action_open_file_wizard()
        self.assertEqual(action["res_model"], "l10n_do_dgii_reports.declaration.file.wizard")

    def test_astra_e1_e5_606_607_609_checks(self):
        # E1 Blocker 1: legacy posted paper B04 referencing E31 raises blocking cross-series issue in 606 & 607.
        e31_bill = self._create_bill(
            self.supplier_rnc, self.doc_e31, "E310000090001", date(2026, 4, 2), price_unit=500.0
        )
        b04_legacy_bill = self._create_bill(
            self.supplier_rnc,
            self.doc_b04,
            "B0400009001",
            date(2026, 4, 5),
            price_unit=100.0,
            move_type="in_refund",
        )
        self.env.cr.execute(
            "UPDATE account_move SET reversed_entry_id = %s WHERE id = %s",
            [e31_bill.id, b04_legacy_bill.id],
        )
        b04_legacy_bill.invalidate_recordset(["reversed_entry_id"])

        auth_b01_e1 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b01.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B01-E1",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b01_e1.action_activate()
        auth_b04_e1 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b04.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B04-E1",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b04_e1.action_activate()
        b01_sale = self._create_sale(
            self.supplier_rnc, self.doc_b01, False, date(2026, 4, 2), price_unit=500.0, post=True
        )
        with patch.object(
            self.env.registry["account.move"],
            "_l10n_do_fiscal_e_document_types",
            lambda move: self.doc_e31,
        ):
            e31_sale = self._create_sale(
                self.supplier_rnc, self.doc_e31, "E310000090002", date(2026, 4, 2), price_unit=500.0, post=True
            )
        b04_legacy_sale = self._create_sale(
            self.supplier_rnc,
            self.doc_b04,
            False,
            date(2026, 4, 5),
            price_unit=100.0,
            move_type="out_refund",
            reversed_entry=b01_sale,
            post=True,
        )
        self.env.cr.execute(
            "UPDATE account_move SET reversed_entry_id = %s WHERE id = %s",
            [e31_sale.id, b04_legacy_sale.id],
        )
        b04_legacy_sale.invalidate_recordset(["reversed_entry_id"])

        # E1 Should Fix 2: bovine type 09 exceeding 1% ceiling on goods raises danger.
        auth_b11_e1 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b11.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B11-E1",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b11_e1.action_activate()
        b11_bovine = self._create_bill(
            self.supplier_person,
            self.doc_b11,
            False,
            date(2026, 4, 8),
            price_unit=1000.0,
            purchase_type="2",
            item_kind="goods",
        )
        # E1 Should Fix 3: individual (Type 2) paid service with ITBIS withheld & blank ISR type raises danger.
        b11_svc = self._create_bill(
            self.supplier_person,
            self.doc_b11,
            False,
            date(2026, 4, 9),
            price_unit=1000.0,
            purchase_type="2",
            item_kind="service",
        )
        fake_wh = {
            "bill_withholdings": {
                b11_bovine.id: {
                    "itbis_withheld": 0.0,
                    "isr_withheld": 15.0,
                    "isr_type": "09",
                    "payment_date": date(2026, 4, 15),
                },
                b11_svc.id: {
                    "itbis_withheld": 180.0,
                    "isr_withheld": 0.0,
                    "isr_type": "",
                    "payment_date": date(2026, 4, 16),
                },
            },
            "invoice_withholdings": {},
            "foreign_609_events": [],
            "supplier_summaries": [],
            "ir6_rows": [],
            "prior_month_606_bill_ids": set(),
            "prior_month_607_inv_ids": set(),
        }
        streams_model = type(self.env["l10n_do_dgii_reports.event.streams"])
        with patch.object(streams_model, "withholding_stream", return_value=fake_wh):
            res_606 = self.serializer.build_606(self.company, date(2026, 4, 1), date(2026, 4, 30))
        self.assertIn(f"606_cross_series_note_{b04_legacy_bill.id}", res_606["issues"])
        self.assertEqual(res_606["issues"][f"606_cross_series_note_{b04_legacy_bill.id}"]["level"], "danger")
        self.assertIn("Credit Note (B04)", res_606["issues"][f"606_cross_series_note_{b04_legacy_bill.id}"]["message"])
        self.assertIn("Credit Note (E34)", res_606["issues"][f"606_cross_series_note_{b04_legacy_bill.id}"]["message"])
        self.assertIn(f"bovine_isr_exceeds_1_pct_{b11_bovine.id}", res_606["issues"])
        self.assertEqual(res_606["issues"][f"bovine_isr_exceeds_1_pct_{b11_bovine.id}"]["level"], "danger")
        self.assertIn(f"missing_606_isr_type_individual_service_{b11_svc.id}", res_606["issues"])
        self.assertEqual(res_606["issues"][f"missing_606_isr_type_individual_service_{b11_svc.id}"]["level"], "danger")

        res_607 = self.serializer.build_607(self.company, date(2026, 4, 1), date(2026, 4, 30))
        self.assertIn(f"607_cross_series_note_{b04_legacy_sale.id}", res_607["issues"])
        self.assertEqual(res_607["issues"][f"607_cross_series_note_{b04_legacy_sale.id}"]["level"], "danger")

        # E1 Should Fix 1: 607 summary-only (only B02 < 250k) clears attachment_id & file_sha256.
        auth_b02_e1 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b02.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B02-E1",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b02_e1.action_activate()
        self._create_sale(
            self.customer_foreign,
            self.doc_b02,
            False,
            date(2026, 5, 10),
            price_unit=5000.0,
            tax=self.chart.ref("tax_18_sale"),
            post=True,
        )
        d607_may = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "5", "declaration_type": "607"}
        )
        d607_may.action_generate()
        self.assertEqual(d607_may.row_count, 0)
        self.assertEqual(d607_may.csmr_count, 1)
        self.assertFalse(d607_may.attachment_id)
        self.assertFalse(d607_may.file_name)
        self.assertFalse(d607_may.file_sha256)

        # E1 Should Fix 4: valid 609 alphanumeric name & tax ID produce zero name/tax_id issues.
        clean_partner = self.env["res.partner"].create(
            {"name": "Acme Global Services Inc", "vat": "US991234567", "country_id": self.us_country.id}
        )
        clean_bill = self._create_bill(
            clean_partner, self.doc_b17, False, date(2026, 4, 3), price_unit=1000.0, ref="INV20260403"
        )
        clean_bill.l10n_do_609_service_type = "2"
        clean_bill.l10n_do_609_service_detail = "21"
        clean_wh = {
            "foreign_609_events": [
                {
                    "move_id": clean_bill.id,
                    "partner_id": clean_partner.id,
                    "payment_date": date(2026, 4, 20),
                    "untaxed_amount": 1000.0,
                    "presumed_income": 1000.0,
                    "isr_withheld": 0.0,
                }
            ]
        }
        with patch.object(streams_model, "withholding_stream", return_value=clean_wh):
            res_609 = self.serializer.build_609(self.company, date(2026, 4, 1), date(2026, 4, 30))
        self.assertEqual(res_609["issues"], {})

        # Opus S5: NFKD accent stripping + punctuation removal emits non-blocking warning; empty normalized blocks.
        norm_wh = {
            "foreign_609_events": [
                {
                    "move_id": clean_bill.id,
                    "partner_id": clean_partner.id,
                    "partner_name": "Amazon Web Services, Inc.",
                    "tax_id": "77-0493581",
                    "payment_date": date(2026, 4, 20),
                    "untaxed_amount": 1000.0,
                    "presumed_income": 1000.0,
                    "isr_withheld": 0.0,
                },
                {
                    "move_id": clean_bill.id,
                    "partner_id": clean_partner.id,
                    "partner_name": "Compañía Española SL",
                    "tax_id": "---",
                    "payment_date": date(2026, 4, 21),
                    "untaxed_amount": 1000.0,
                    "presumed_income": 1000.0,
                    "isr_withheld": 0.0,
                },
            ]
        }
        with patch.object(streams_model, "withholding_stream", return_value=norm_wh):
            res_norm = self.serializer.build_609(self.company, date(2026, 4, 1), date(2026, 4, 30))
        self.assertEqual(res_norm["rows"][0][0], "Amazon Web Services Inc")
        self.assertEqual(res_norm["rows"][0][2], "770493581")
        self.assertEqual(res_norm["issues"]["609_normalized_name_1"]["level"], "warning")
        self.assertIn("Amazon Web Services Inc", res_norm["issues"]["609_normalized_name_1"]["message"])
        self.assertEqual(res_norm["issues"]["609_normalized_tax_id_1"]["level"], "warning")
        self.assertIn("770493581", res_norm["issues"]["609_normalized_tax_id_1"]["message"])
        self.assertEqual(res_norm["rows"][1][0], "Compania Espanola SL")
        self.assertEqual(res_norm["issues"]["609_normalized_name_2"]["level"], "warning")
        self.assertIn("Compania Espanola SL", res_norm["issues"]["609_normalized_name_2"]["message"])
        self.assertEqual(res_norm["issues"]["609_invalid_tax_id_2"]["level"], "danger")

    def test_opus_v2_r2_r3_609_and_ir6_signed(self):
        # R2a: paid E31 bill from a US contact under a Dominican parent runs through action_generate() cleanly.
        foreign_child = self.env["res.partner"].create(
            {
                "name": "US Branch Office R2",
                "parent_id": self.supplier_rnc.id,
                "country_id": self.us_country.id,
                "type": "contact",
            }
        )
        bill_child = self._create_bill(
            foreign_child, self.doc_e31, "E310000095001", date(2027, 2, 5), price_unit=500.0, ref="CHILDR2"
        )
        bill_child.l10n_do_609_service_type = "2"
        bill_child.l10n_do_609_service_detail = "21"
        bank_journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "bank")], limit=1
        )
        reg = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=bill_child.ids)
            .create({"payment_date": "2027-02-18", "journal_id": bank_journal.id, "withhold": "payment"})
        )
        reg._create_payments()
        # US contact under DO parent created via ORM inherits parent RNC; 609 must blank it & block filing.
        res_child = self.serializer.build_609(self.company, date(2027, 2, 1), date(2027, 2, 28))
        self.assertTrue(
            any(k.startswith("609_invalid_tax_id_") and v["level"] == "danger" for k, v in res_child["issues"].items())
        )
        self.assertFalse(any(k.startswith("609_country_") for k in res_child["issues"]))
        self.assertEqual(res_child["rows"][0][2], "")
        self.assertNotIn(self.supplier_rnc.vat, str(res_child["rows"]))
        decl_609 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2027, "period_month": "2", "declaration_type": "609"}
        )
        decl_609.action_generate()
        self.assertEqual(decl_609.state, "draft")
        self.assertNotIn(self.supplier_rnc.vat, decl_609.attachment_id.raw.decode("utf-8"))
        self.assertTrue(
            any(
                k.startswith("609_invalid_tax_id_") and "separate foreign supplier" in v["message"].lower()
                for k, v in decl_609.actionable_errors.items()
            )
        )

        # R2b: paid E47 bill to a DO partner raises blocking 609_country_* issue without crashing.
        bill_do_e47 = self._create_bill(
            self.supplier_rnc, self.doc_e47, "E470000095002", date(2027, 3, 5), price_unit=200.0, ref="DOE47R2"
        )
        bill_do_e47.l10n_do_609_service_type = "2"
        bill_do_e47.l10n_do_609_service_detail = "21"
        reg_do = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=bill_do_e47.ids)
            .create({"payment_date": "2027-03-18", "journal_id": bank_journal.id, "withhold": "payment"})
        )
        reg_do._create_payments()
        res_do = self.serializer.build_609(self.company, date(2027, 3, 1), date(2027, 3, 31))
        self.assertTrue(
            any(k.startswith("609_country_") and v["level"] == "danger" for k, v in res_do["issues"].items())
        )

        # R3: signed IR-6 CSV matches IR-17 box total on a later-month credit note (-400.00 / -108.00).
        wh_acct = self.chart.ref("l10n_do_21030307")
        direct_isr_27 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Direct Foreign ISR 27% R3",
                    "amount": -27.0,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "is_withholding_tax": False,
                    "tax_group_id": self.chart.ref("tax_group_isr").id,
                    "repartition_line_ids": [
                        Command.create({"repartition_type": "base", "document_type": "invoice"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": wh_acct.id,
                                "tag_ids": [Command.set([self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_foreign_27").id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": wh_acct.id,
                                "tag_ids": [Command.set([self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_foreign_27").id])],
                            }
                        ),
                    ],
                }
            )
        )
        foreign_vendor = self.env["res.partner"].create(
            {"name": "Cloud Vendor R3", "vat": "US887766554", "country_id": self.us_country.id}
        )
        bill_jul = self._create_bill(
            foreign_vendor,
            self.doc_e47,
            "E470000095003",
            date(2027, 7, 5),
            price_unit=1000.0,
            tax=direct_isr_27,
            ref="R3JUL",
        )
        cn_aug = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_refund",
                    "partner_id": foreign_vendor.id,
                    "company_id": self.company.id,
                    "invoice_date": "2027-08-10",
                    "date": "2027-08-10",
                    "reversed_entry_id": bill_jul.id,
                    "l10n_latam_document_type_id": self.doc_e34.id,
                    "l10n_latam_document_number": "E340000095003",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Partial CN R3",
                                "account_id": self.expense_account.id,
                                "price_unit": 400.0,
                                "tax_ids": [Command.set(direct_isr_27.ids)],
                            }
                        )
                    ],
                }
            )
        )
        cn_aug.action_post()
        ir17_aug = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2027, "period_month": "8", "declaration_type": "ir17"}
        )
        ir17_aug.action_generate()
        ir6_res = self.serializer.build_ir6_csv(ir17_aug)
        ir6_text = ir6_res["csv_bytes"].decode("utf-8")
        self.assertIn("-400.00", ir6_text)
        self.assertIn("-108.00", ir6_text)
        ir17_box10 = {ln.code: ln.amount for ln in ir17_aug.return_line_ids}.get("IR17_10", 0.0)
        self.assertAlmostEqual(ir17_box10, -108.0, places=2)
        self.assertAlmostEqual(sum(r["isr_withheld"] for r in ir6_res["rows"]), ir17_box10, places=2)

    def test_606_signed_negative_discount_line(self):
        tax_18 = self.chart.ref("tax_18_purch_serv")
        bill = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.supplier_rnc.id,
                    "company_id": self.company.id,
                    "invoice_date": "2027-04-10",
                    "date": "2027-04-10",
                    "l10n_latam_document_type_id": self.doc_e31.id,
                    "l10n_latam_document_number": "E310000096001",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Service Charge",
                                "account_id": self.expense_account.id,
                                "price_unit": 1000.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set(tax_18.ids)],
                            }
                        ),
                        Command.create(
                            {
                                "name": "Service Discount",
                                "account_id": self.expense_account.id,
                                "price_unit": -100.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set(tax_18.ids)],
                            }
                        ),
                    ],
                }
            )
        )
        bill.action_post()
        cn = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_refund",
                    "partner_id": self.supplier_rnc.id,
                    "company_id": self.company.id,
                    "invoice_date": "2027-04-12",
                    "date": "2027-04-12",
                    "reversed_entry_id": bill.id,
                    "l10n_latam_document_type_id": self.doc_e34.id,
                    "l10n_latam_document_number": "E340000096001",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Credit Charge",
                                "account_id": self.expense_account.id,
                                "price_unit": 1000.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set(tax_18.ids)],
                            }
                        ),
                        Command.create(
                            {
                                "name": "Credit Discount",
                                "account_id": self.expense_account.id,
                                "price_unit": -100.0,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set(tax_18.ids)],
                            }
                        ),
                    ],
                }
            )
        )
        cn.action_post()
        res = self.serializer.build_606(self.company, date(2027, 4, 1), date(2027, 4, 30))
        by_ncf = {row[3]: row for row in res["rows"]}
        self.assertEqual(by_ncf["E310000096001"][7], "900.00")
        self.assertEqual(by_ncf["E310000096001"][8], "0.00")
        self.assertEqual(by_ncf["E310000096001"][9], "900.00")
        self.assertEqual(by_ncf["E340000096001"][7], "900.00")
        self.assertEqual(by_ncf["E340000096001"][8], "0.00")
        self.assertEqual(by_ncf["E340000096001"][9], "900.00")

    def test_external_modified_ncf_606_precedence_and_fingerprint(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        orig_bill = self._create_bill(
            self.supplier_rnc,
            self.doc_b01,
            "B0100000970",
            "2027-05-02",
            price_unit=1000.0,
            tax=self.chart.ref("tax_18_purch_serv"),
        )

        # Unlinked posted B04 with external original NCF drives 606 col 5 and fingerprint.
        ext_cn = self._create_bill(
            self.supplier_rnc,
            self.doc_b04,
            "B0400000971",
            "2027-05-10",
            price_unit=200.0,
            tax=self.chart.ref("tax_18_purch_serv"),
            move_type="in_refund",
        )
        res_missing = self.serializer.build_606(self.company, date(2027, 5, 1), date(2027, 5, 31))
        self.assertIn(f"606_missing_origin_{ext_cn.id}", res_missing["issues"])
        fp_missing = streams.source_fingerprint(self.company, "606", date(2027, 5, 1), date(2027, 5, 31))

        ext_cn.write({"l10n_do_external_origin_ncf": "b01-0000-0010"})
        res_ext = self.serializer.build_606(self.company, date(2027, 5, 1), date(2027, 5, 31))
        by_ncf = {row[3]: row for row in res_ext["rows"]}
        self.assertNotIn(f"606_missing_origin_{ext_cn.id}", res_ext["issues"])
        self.assertEqual(by_ncf["B0400000971"][4], "B0100000010")
        fp_ext = streams.source_fingerprint(self.company, "606", date(2027, 5, 1), date(2027, 5, 31))
        self.assertNotEqual(fp_missing, fp_ext)

        ext_cn.write({"l10n_do_external_origin_ncf": "B0100000011"})
        res_ext_2 = self.serializer.build_606(self.company, date(2027, 5, 1), date(2027, 5, 31))
        self.assertEqual({row[3]: row for row in res_ext_2["rows"]}["B0400000971"][4], "B0100000011")
        fp_ext_2 = streams.source_fingerprint(self.company, "606", date(2027, 5, 1), date(2027, 5, 31))
        self.assertNotEqual(fp_ext, fp_ext_2)

        # Linked reversed_entry_id ALWAYS takes precedence over l10n_do_external_origin_ncf.
        linked_cn = self._create_bill(
            self.supplier_rnc,
            self.doc_b04,
            "B0400000972",
            "2027-05-11",
            price_unit=100.0,
            tax=self.chart.ref("tax_18_purch_serv"),
            move_type="in_refund",
            reversed_entry=orig_bill,
            post=False,
        )
        linked_cn.write({"l10n_do_external_origin_ncf": "B0100000999"})
        linked_cn.action_post()

        # Linked debit_origin_id ALWAYS takes precedence over l10n_do_external_origin_ncf.
        linked_dn = self._create_bill(
            self.supplier_rnc,
            self.doc_e33,
            "E330000000973",
            "2027-05-12",
            price_unit=50.0,
            tax=self.chart.ref("tax_18_purch_serv"),
            debit_origin=orig_bill,
            post=False,
        )
        linked_dn.write({"l10n_do_external_origin_ncf": "B0100000888"})
        linked_dn.action_post()

        res_prec = self.serializer.build_606(self.company, date(2027, 5, 1), date(2027, 5, 31))
        by_ncf_prec = {row[3]: row for row in res_prec["rows"]}
        self.assertEqual(by_ncf_prec["B0400000972"][4], "B0100000970")
        self.assertEqual(by_ncf_prec["E330000000973"][4], "B0100000970")

    def test_opening_credit_carryforward_it1_ir17_guards_and_amendment(self):
        # Direct create and write of opening_credit_* fields are blocked.
        with self.assertRaisesRegex(UserError, "opening_credit_carryforward"):
            self.Declaration.create(
                {
                    "company_id": self.company.id,
                    "period_year": 2026,
                    "period_month": "3",
                    "declaration_type": "it1",
                    "opening_credit_carryforward": 100.0,
                }
            )
        with self.assertRaisesRegex(UserError, "opening_credit_note"):
            self.Declaration.create(
                {
                    "company_id": self.company.id,
                    "period_year": 2026,
                    "period_month": "3",
                    "declaration_type": "it1",
                    "opening_credit_note": "Bypass attempt",
                }
            )

        # Non-return declarations reject action_set_opening_carryforward.
        d606 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "3", "declaration_type": "606"}
        )
        with self.assertRaisesRegex(UserError, "IT-1 and IR-17"):
            d606.action_set_opening_carryforward(50.0)

        # IT-1 opening carry-forward sets IT1_29, updates source_fingerprint, and persists across amendment.
        it1_mar = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "3", "declaration_type": "it1"}
        )
        it1_mar.action_generate()
        fp_it1_0 = it1_mar.source_fingerprint
        for field_vals in (
            {"opening_credit_carryforward": 250.0},
            {"opening_credit_note": "Bypass"},
            {"opening_credit_set_by": self.env.user.id},
            {"opening_credit_set_on": date(2026, 3, 15)},
        ):
            with self.assertRaisesRegex(UserError, "cannot be edited directly"):
                it1_mar.write(field_vals)
        for bad_amount in (-1.0, True, float("nan"), float("inf")):
            with self.assertRaises(ValidationError):
                it1_mar.action_set_opening_carryforward(bad_amount)

        it1_mar.action_set_opening_carryforward(350.0, note="Pre-Odoo IT-1 balance")
        self.assertAlmostEqual(it1_mar.opening_credit_carryforward, 350.0, places=2)
        self.assertEqual(it1_mar.opening_credit_note, "Pre-Odoo IT-1 balance")
        self.assertEqual(it1_mar.opening_credit_set_by, self.env.user)
        self.assertTrue(it1_mar.opening_credit_set_on)
        it1_boxes = {ln.code: ln.amount for ln in it1_mar.return_line_ids}
        self.assertAlmostEqual(it1_boxes["IT1_29"], 350.0, places=2)
        self.assertAlmostEqual(it1_boxes["IT1_34"], 350.0, places=2)
        self.assertNotEqual(it1_mar.source_fingerprint, fp_it1_0)
        self.assertFalse(it1_mar.source_drifted)

        it1_mar._finalize_filing("OFV-IT1-202603", date(2026, 4, 20))
        with self.assertRaisesRegex(UserError, "Filed or amended"):
            it1_mar.action_set_opening_carryforward(400.0)
        amend_it1 = self.Declaration.browse(it1_mar.action_create_amendment()["res_id"])
        self.assertAlmostEqual(amend_it1.opening_credit_carryforward, 350.0, places=2)
        self.assertEqual(amend_it1.opening_credit_note, "Pre-Odoo IT-1 balance")
        self.assertEqual(amend_it1.opening_credit_set_by, self.env.user)
        self.assertEqual(amend_it1.opening_credit_set_on, it1_mar.opening_credit_set_on)

        # Prior filed IT-1 blocks opening carry-forward in the next period.
        it1_apr = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "4", "declaration_type": "it1"}
        )
        it1_apr.action_generate()
        with self.assertRaisesRegex(UserError, "filed prior-period IT1"):
            it1_apr.action_set_opening_carryforward(99.0)

        # IR-17 (2026: IR17_32) opening carry-forward updates box and source_fingerprint and survives amendment.
        ir17_aug = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "8", "declaration_type": "ir17"}
        )
        ir17_aug.action_generate()
        fp_ir17_0 = ir17_aug.source_fingerprint
        ir17_aug.action_set_opening_carryforward(500.0, note="Pre-Odoo IR-17 balance")
        ir17_boxes = {ln.code: ln.amount for ln in ir17_aug.return_line_ids}
        self.assertAlmostEqual(ir17_boxes["IR17_32"], 500.0, places=2)
        self.assertNotEqual(ir17_aug.source_fingerprint, fp_ir17_0)
        self.assertFalse(ir17_aug.source_drifted)

        ir17_aug._finalize_filing("OFV-IR17-202608", date(2026, 9, 10))
        amend_ir17 = self.Declaration.browse(ir17_aug.action_create_amendment()["res_id"])
        self.assertAlmostEqual(amend_ir17.opening_credit_carryforward, 500.0, places=2)
        self.assertEqual(amend_ir17.opening_credit_note, "Pre-Odoo IR-17 balance")
        self.assertEqual(amend_ir17.opening_credit_set_by, self.env.user)
        self.assertEqual(amend_ir17.opening_credit_set_on, ir17_aug.opening_credit_set_on)

        # Prior filed IR-17 blocks opening carry-forward in September 2026.
        ir17_sep = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "9", "declaration_type": "ir17"}
        )
        ir17_sep.action_generate()
        with self.assertRaisesRegex(UserError, "filed prior-period IR17"):
            ir17_sep.action_set_opening_carryforward(10.0)

        # IR-17 (2025: IR17_25_29) also receives opening carry-forward and updates source_fingerprint.
        ir17_2025 = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2025, "period_month": "11", "declaration_type": "ir17"}
        )
        ir17_2025.action_generate()
        fp_2025_0 = ir17_2025.source_fingerprint
        ir17_2025.action_set_opening_carryforward(220.0, note="Pre-Odoo 2025 IR-17")
        boxes_2025 = {ln.code: ln.amount for ln in ir17_2025.return_line_ids}
        self.assertAlmostEqual(boxes_2025["IR17_25_29"], 220.0, places=2)
        self.assertNotEqual(ir17_2025.source_fingerprint, fp_2025_0)

    def test_opening_credit_unset_fingerprint_compat_and_explicit_zero_override(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]

        # Unset opening credit omits "opening_credit" so pre-upgrade filed returns do not drift.
        for decl_type, year, month, overrides in (
            ("it1", 2026, "1", {"ANEXO_A_27": 0.0}),
            ("ir17", 2026, "7", None),
        ):
            decl = self.Declaration.create(
                {
                    "company_id": self.company.id,
                    "period_year": year,
                    "period_month": month,
                    "declaration_type": decl_type,
                }
            )
            decl.action_generate()
            self.assertIsNone(decl._opening_credit_fingerprint_state())
            legacy_fp = streams.source_fingerprint(
                self.company,
                decl_type,
                decl.date_from,
                decl.date_to,
                use_sudo=True,
                card_retention_state=decl._card_retention_fingerprint_state(),
                card_retention_overrides=overrides,
            )
            with_key_fp = streams.source_fingerprint(
                self.company,
                decl_type,
                decl.date_from,
                decl.date_to,
                use_sudo=True,
                card_retention_state=decl._card_retention_fingerprint_state(),
                external_overrides=overrides,
                opening_credit_state=("0.00", "", 0, ""),
            )
            self.assertEqual(decl.source_fingerprint, legacy_fp)
            self.assertNotEqual(decl.source_fingerprint, with_key_fp)
            decl._finalize_filing(f"OFV-COMPAT-{decl_type.upper()}-{year}{int(month):02d}", date(year, int(month), 25))
            decl.invalidate_recordset(["source_drifted"])
            self.assertFalse(decl.source_drifted)

        # Explicit 0.00 overrides legacy 450.00 account.report.external.value on IT-1, 2026 IR-17, and 2025 IR-17.
        for decl_type, year, month, box_code in (
            ("it1", 2025, "11", "IT1_29"),
            ("ir17", 2026, "10", "IR17_32"),
            ("ir17", 2025, "10", "IR17_25_29"),
        ):
            decl = self.Declaration.create(
                {
                    "company_id": self.company.id,
                    "period_year": year,
                    "period_month": month,
                    "declaration_type": decl_type,
                }
            )
            decl.action_generate()
            box_line = decl.return_line_ids.filtered(lambda ln, code=box_code: ln.code == code)
            self.assertTrue(box_line, f"Missing {box_code} on {decl_type} {year}-{month}")
            box_line.write({"amount": 450.0})
            self.assertAlmostEqual(
                decl.return_line_ids.filtered(lambda ln, code=box_code: ln.code == code).amount,
                450.0,
                places=2,
            )
            decl.action_set_opening_carryforward(0.0)
            self.assertAlmostEqual(
                decl.return_line_ids.filtered(lambda ln, code=box_code: ln.code == code).amount,
                0.0,
                places=2,
            )
            self.assertEqual(decl.opening_credit_set_by, self.env.user)
            self.assertTrue(decl.opening_credit_set_on)
            self.assertFalse(decl.source_drifted)

    def test_track1a_fiscal_and_validator_regressions(self):
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.supplier_person.l10n_do_fiscal_tax_regime = "ordinary"
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        tax_18_good = self.chart.ref("tax_18_purch")
        tax_18_serv = self.chart.ref("tax_18_purch_serv")
        tax_18_sale = self.chart.ref("tax_18_sale")
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        prof_group = self.chart.ref("tax_group_person_services_15")
        ret_bovine = self.chart.ref("l10n_do_fiscal_ret_1_income_bovine")
        tip_tax = self.chart.ref("tax_tip_purch")
        doc_e41 = self._doc_type("E41")
        doc_e43 = self._doc_type("E43")
        doc_b13 = self._doc_type("B13")
        doc_b16 = self._doc_type("B16")

        def _pay(bill, pay_date, amount=None, withhold=True):
            wiz = (
                self.env["account.payment.register"]
                .with_company(self.company)
                .with_context(active_model="account.move", active_ids=[bill.id])
                .create({"payment_date": pay_date})
            )
            if withhold and bill._l10n_do_fiscal_has_withholding():
                wiz.withhold = "withhold_pay"
            if amount is not None:
                wiz.amount = amount
            return wiz._create_payments()

        # F1: RST supplier ITBIS deductibility follows the 100% ITBIS withholding period.
        rst_supplier = self.env["res.partner"].create(
            {
                "name": "Suplidor RST SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": self.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )
        rst_bill = self._create_bill(
            rst_supplier,
            self.doc_b01,
            "B0100009001",
            date(2026, 3, 10),
            price_unit=1000.0,
            tax=tax_18_good | ret_nonformal,
        )
        self.assertAlmostEqual(
            sum(streams._direct_deductible_purchase_itbis(self.company, date(2026, 3, 1), date(2026, 3, 31)).values()),
            0.0,
            places=2,
        )
        _pay(rst_bill, date(2026, 4, 5))
        self.assertAlmostEqual(
            sum(streams._direct_deductible_purchase_itbis(self.company, date(2026, 4, 1), date(2026, 4, 30)).values()),
            180.0,
            places=2,
        )

        # F3: Tip truncation (125.25 -> 12.52, 125.35 -> 12.53), bovine half-even midpoints, and 100.10 * 15%.
        tip_bill = self._create_bill(
            self.supplier_rnc,
            self.doc_b01,
            "B0100009101",
            date(2026, 5, 10),
            price_unit=125.25,
            tax=tip_tax,
        )
        tip_bill_2 = self._create_bill(
            self.supplier_rnc,
            self.doc_b01,
            "B0100009102",
            date(2026, 5, 11),
            price_unit=125.35,
            tax=tip_tax,
        )
        res_may = self.serializer.build_606(self.company, date(2026, 5, 1), date(2026, 5, 31))
        self.assertEqual(res_may["issues"][f"606_tip_validator_cap_{tip_bill.id}"]["level"], "warning")
        self.assertEqual(res_may["issues"][f"606_tip_validator_cap_{tip_bill_2.id}"]["level"], "warning")
        row_by_ncf = {r[3]: r for r in res_may["rows"]}
        self.assertEqual(row_by_ncf["B0100009101"][21], "12.52")
        self.assertEqual(row_by_ncf["B0100009102"][21], "12.53")

        from ..models.serializers import _dotnet_round_2

        expected_bovine = {
            102.50: 1.02,
            104.50: 1.04,
            106.50: 1.06,
            1000.50: 10.01,
            1002.50: 10.02,
            1004.50: 10.04,
        }
        for idx, (amount, expected_cap) in enumerate(expected_bovine.items(), start=1):
            self.assertEqual(_dotnet_round_2(amount, 0.01), expected_cap)
            b_bill = self._create_bill(
                self.supplier_person,
                doc_e41,
                f"E4100000091{idx:02d}",
                date(2026, 6, 5),
                price_unit=amount,
                purchase_type="9",
                item_kind="goods",
                tax=ret_bovine,
            )
            _pay(b_bill, date(2026, 6, 10))
        fee_bill = self._create_bill(
            self.supplier_person,
            self.doc_b01,
            "B0100009150",
            date(2026, 7, 5),
            price_unit=100.10,
            purchase_type="2",
            item_kind="service",
            tax=prof_group,
        )
        _pay(fee_bill, date(2026, 7, 10))
        res_jun = self.serializer.build_606(self.company, date(2026, 6, 1), date(2026, 6, 30))
        bovine_flagged = [k for k in res_jun["issues"] if k.startswith("bovine_isr_exceeds_1_pct_")]
        self.assertEqual(len(bovine_flagged), 5)
        res_jul = self.serializer.build_606(self.company, date(2026, 7, 1), date(2026, 7, 31))
        self.assertEqual(
            res_jul["issues"][f"606_isr_exceeds_validator_ceiling_{fee_bill.id}"]["level"],
            "danger",
        )

        # F4: Same-period E34 -> E41 partial & E43 full netting, prior-period E34 omission, and withholding guard.
        e41_partial = self._create_bill(
            self.supplier_person, doc_e41, "E410000009201", date(2026, 2, 5), price_unit=1000.0, tax=False
        )
        self._create_bill(
            self.supplier_person,
            self.doc_e34,
            "E340000009201",
            date(2026, 2, 10),
            price_unit=400.0,
            tax=False,
            move_type="in_refund",
            reversed_entry=e41_partial,
        )
        e43_void = self._create_bill(
            self.supplier_person, doc_e43, "E430000009202", date(2026, 2, 6), price_unit=300.0, tax=False
        )
        self._create_bill(
            self.supplier_person,
            self.doc_e34,
            "E340000009202",
            date(2026, 2, 12),
            price_unit=300.0,
            tax=False,
            move_type="in_refund",
            reversed_entry=e43_void,
        )
        res_feb = self.serializer.build_606(self.company, date(2026, 2, 1), date(2026, 2, 28))
        feb_by_ncf = {r[3]: r for r in res_feb["rows"]}
        self.assertNotIn("E340000009201", feb_by_ncf)
        self.assertNotIn("E340000009202", feb_by_ncf)
        self.assertNotIn("E430000009202", feb_by_ncf)
        self.assertEqual(feb_by_ncf["E410000009201"][9], "600.00")

        # Prior-period E41 paid in March with an E34 issued in March must NOT net into the resend row.
        e41_prior = self._create_bill(
            self.supplier_person, doc_e41, "E410000009203", date(2026, 2, 15), price_unit=500.0, tax=ret_bovine
        )
        _pay(e41_prior, date(2026, 3, 12))
        e34_prior = self._create_bill(
            self.supplier_person,
            self.doc_e34,
            "E340000009203",
            date(2026, 3, 15),
            price_unit=100.0,
            tax=False,
            move_type="in_refund",
            reversed_entry=e41_prior,
        )
        res_mar = self.serializer.build_606(self.company, date(2026, 3, 1), date(2026, 3, 31))
        self.assertEqual(res_mar["issues"][f"606_self_issued_cn_prior_period_{e34_prior.id}"]["level"], "warning")
        mar_by_ncf = {r[3]: r for r in res_mar["rows"]}
        self.assertNotIn("E340000009203", mar_by_ncf)
        self.assertEqual(mar_by_ncf["E410000009203"][9], "500.00")

        # Same-period E41 netted to 0 with remaining withholding emits danger instead of silently vanishing.
        e41_wh_zero = self._create_bill(
            self.supplier_person, doc_e41, "E410000009204", date(2026, 1, 5), price_unit=500.0, tax=ret_bovine
        )
        _pay(e41_wh_zero, date(2026, 1, 10))
        self._create_bill(
            self.supplier_person,
            self.doc_e34,
            "E340000009204",
            date(2026, 1, 12),
            price_unit=500.0,
            tax=False,
            move_type="in_refund",
            reversed_entry=e41_wh_zero,
        )
        res_jan = self.serializer.build_606(self.company, date(2026, 1, 1), date(2026, 1, 31))
        self.assertEqual(res_jan["issues"][f"606_netted_e41_withholding_{e41_wh_zero.id}"]["level"], "danger")

        # F5: Partial individual service bill with ISR withholding stays warning even after later-month settlement.
        ind_bill = self._create_bill(
            self.supplier_person,
            self.doc_b01,
            "B0100009301",
            date(2026, 8, 5),
            price_unit=1000.0,
            tax=prof_group,
        )
        _pay(ind_bill, date(2026, 8, 10), amount=500.0, withhold=False)
        res_aug_before = self.serializer.build_606(self.company, date(2026, 8, 1), date(2026, 8, 31))
        self.assertEqual(
            res_aug_before["issues"][f"missing_606_isr_type_individual_service_{ind_bill.id}"]["level"],
            "warning",
        )
        _pay(ind_bill, date(2026, 9, 10), withhold=True)
        res_aug_after = self.serializer.build_606(self.company, date(2026, 8, 1), date(2026, 8, 31))
        self.assertEqual(
            res_aug_after["issues"][f"missing_606_isr_type_individual_service_{ind_bill.id}"]["level"],
            "warning",
        )

        # Individual service bill with ITBIS-only withholding (no ISR) still emits danger.
        ind_no_isr = self._create_bill(
            self.supplier_person,
            self.doc_b01,
            "B0100009302",
            date(2026, 8, 6),
            price_unit=500.0,
            tax=tax_18_serv | ret_nonformal,
        )
        _pay(ind_no_isr, date(2026, 8, 11), amount=200.0, withhold=False)
        res_aug_no_isr = self.serializer.build_606(self.company, date(2026, 8, 1), date(2026, 8, 31))
        self.assertEqual(
            res_aug_no_isr["issues"][f"missing_606_isr_type_individual_service_{ind_no_isr.id}"]["level"],
            "danger",
        )

        # F9: 609 cumulative rounding across 3 instalments of 333.33 / 333.33 / 333.34 at 50%.
        foreign_bill = self._create_bill(
            self.supplier_foreign,
            self.doc_b17,
            False,
            date(2026, 1, 5),
            price_unit=1000.0,
            tax=False,
        )
        foreign_bill.write(
            {
                "l10n_do_609_presumption_rate": 0.5,
                "l10n_do_609_service_type": "2",
                "l10n_do_609_service_detail": "21",
            }
        )
        _pay(foreign_bill, date(2026, 1, 10), amount=333.33, withhold=False)
        _pay(foreign_bill, date(2026, 2, 10), amount=333.33, withhold=False)
        _pay(foreign_bill, date(2026, 3, 10), amount=333.34, withhold=False)
        p_jan = streams.withholding_stream(self.company, date(2026, 1, 1), date(2026, 1, 31))["foreign_609_events"]
        p_feb = streams.withholding_stream(self.company, date(2026, 2, 1), date(2026, 2, 28))["foreign_609_events"]
        p_mar = streams.withholding_stream(self.company, date(2026, 3, 1), date(2026, 3, 31))["foreign_609_events"]
        tot_presumed = (
            [e["presumed_income"] for e in p_jan if e["move_id"] == foreign_bill.id][0]
            + [e["presumed_income"] for e in p_feb if e["move_id"] == foreign_bill.id][0]
            + [e["presumed_income"] for e in p_mar if e["move_id"] == foreign_bill.id][0]
        )
        self.assertAlmostEqual(tot_presumed, 500.00, places=2)

        # F10: Orphan R9C treaty box or treaty without box raises ValidationError.
        with self.assertRaises(ValidationError), self.cr.savepoint():
            foreign_bill.write({"l10n_do_r9c_treaty": False, "l10n_do_r9c_box": "6"})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            foreign_bill.write({"l10n_do_r9c_treaty": "es", "l10n_do_r9c_box": False})

        # F11: ANEXO_A_10 non-zero manual adjustment sets quantity to 1.
        it1_oct = self.Declaration.create(
            {"company_id": self.company.id, "period_year": 2026, "period_month": "10", "declaration_type": "it1"}
        )
        it1_oct.action_generate()
        anexo_10 = it1_oct.return_line_ids.filtered(lambda ln: ln.code == "ANEXO_A_10")
        self.assertTrue(anexo_10)
        anexo_10.write({"amount": 100.0})
        it1_oct.action_generate()
        self.assertEqual(
            it1_oct.return_line_ids.filtered(lambda ln: ln.code == "ANEXO_A_10").quantity,
            1,
        )

        # F6 + F12: Direct bill-level withholding populates non-zero paid_amount and IR-6 extra columns.
        tag_tax = self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_fees")
        direct_isr_tax = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Direct ISR 10% Test",
                    "amount_type": "percent",
                    "amount": -10.0,
                    "type_tax_use": "purchase",
                    "is_withholding_tax": False,
                    "tax_group_id": self.chart.ref("tax_group_isr").id,
                    "repartition_line_ids": [
                        Command.create({"repartition_type": "base", "document_type": "invoice"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                                "tag_ids": [Command.set([tag_tax.id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                                "tag_ids": [Command.set([tag_tax.id])],
                            }
                        ),
                    ],
                }
            )
        )
        self.supplier_person.street = "Av. Libertad 42"
        self._create_bill(
            self.supplier_person,
            self.doc_b01,
            "B0100009401",
            date(2026, 4, 8),
            price_unit=1000.0,
            tax=direct_isr_tax,
        )
        wh_apr = streams.withholding_stream(self.company, date(2026, 4, 1), date(2026, 4, 30))
        direct_rows = [r for r in wh_apr["ir6_rows"] if r["ncf"] == "B0100009401"]
        self.assertEqual(len(direct_rows), 1)
        self.assertAlmostEqual(direct_rows[0]["paid_amount"], 900.0, places=2)
        self.assertIn("Av. Libertad 42", direct_rows[0]["partner_address"])
        direct_bill_sum = [s for s in wh_apr["supplier_summaries"] if s["partner_id"] == self.supplier_person.id]
        self.assertTrue(direct_bill_sum)
        self.assertGreater(direct_bill_sum[0]["total_paid_amount"], 0.0)

        # F13: Legacy cancelled B13 in 608 and B16 with ITBIS emits 607 warning.
        cancelled_b13 = self._create_bill(
            self.supplier_rnc,
            doc_b13,
            "B1300000999",
            date(2026, 11, 10),
            price_unit=100.0,
            tax=False,
            post=False,
        )
        cancelled_b13.l10n_do_fiscal_cancellation_type = "02"
        cancelled_b13.button_cancel()
        ann_608 = streams.annulment_stream(self.company, date(2026, 11, 1), date(2026, 11, 30))
        self.assertIn("B1300000999", {e["ncf"] for e in ann_608["entries"]})

        auth_b16 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": doc_b16.id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B16-TR1A",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b16.action_activate()
        b16_sale = self._create_sale(
            self.customer_foreign,
            doc_b16,
            False,
            date(2026, 11, 15),
            price_unit=1000.0,
            tax=tax_18_sale,
            post=True,
        )
        res_607 = self.serializer.build_607(self.company, date(2026, 11, 1), date(2026, 11, 30))
        self.assertEqual(res_607["issues"][f"607_b16_with_itbis_{b16_sale.id}"]["level"], "warning")

        # F13: Retenciones Compañías Adquirencia label.
        self.assertIn(
            "Retenciones Compañías Adquirencia",
            self.env["l10n_do_dgii_reports.card.retention.wizard"]._description,
        )

    def test_rst_credit_notes_and_untagged_fallback(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        tax_18_good = self.chart.ref("tax_18_purch")
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        rst_supplier = self.env["res.partner"].create(
            {
                "name": "Suplidor RST CN SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": self.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )

        def _pay(bill, pay_date):
            wiz = (
                self.env["account.payment.register"]
                .with_company(self.company)
                .with_context(active_model="account.move", active_ids=[bill.id])
                .create({"payment_date": pay_date})
            )
            if bill._l10n_do_fiscal_has_withholding():
                wiz.withhold = "withhold_pay"
            return wiz._create_payments()

        def _ded(d1, d2):
            tagged = sum(streams._direct_deductible_purchase_itbis(self.company, d1, d2).values())
            untagged = sum(streams._untagged_purchase_itbis_totals(self.company, d1, d2).values())
            return tagged + untagged

        # Case 1: Same-month partial B04 (100 + 18) paid with 162 withheld -> +162 deductible, no 606 danger.
        b1 = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008101", date(2026, 1, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        self._create_bill(
            rst_supplier,
            self.doc_b04,
            "B0400008101",
            date(2026, 1, 10),
            100.0,
            tax=tax_18_good,
            move_type="in_refund",
            reversed_entry=b1,
        )
        _pay(b1, date(2026, 1, 15))
        self.assertAlmostEqual(_ded(date(2026, 1, 1), date(2026, 1, 31)), 162.0, places=2)
        jan_606 = self.serializer.build_606(self.company, date(2026, 1, 1), date(2026, 1, 31))
        self.assertNotIn(f"606_rst_supplier_missing_itbis_wh_{b1.id}", jan_606["issues"])

        # Case 2: Same-month full reversal -> 0 deductible.
        b2 = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008102", date(2026, 2, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        self._create_bill(
            rst_supplier,
            self.doc_b04,
            "B0400008102",
            date(2026, 2, 10),
            1000.0,
            tax=tax_18_good,
            move_type="in_refund",
            reversed_entry=b2,
        )
        self.assertAlmostEqual(_ded(date(2026, 2, 1), date(2026, 2, 28)), 0.0, places=2)

        # Case 3: March unpaid bill reversed in April -> 0 in March and 0 in April.
        b3 = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008103", date(2026, 3, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        self._create_bill(
            rst_supplier,
            self.doc_b04,
            "B0400008103",
            date(2026, 4, 5),
            1000.0,
            tax=tax_18_good,
            move_type="in_refund",
            reversed_entry=b3,
        )
        self.assertAlmostEqual(_ded(date(2026, 3, 1), date(2026, 3, 31)), 0.0, places=2)
        self.assertAlmostEqual(_ded(date(2026, 4, 1), date(2026, 4, 30)), 0.0, places=2)

        # Case 4: May paid bill (180 wh), June partial B04 (100 + 18) -> +180 in May, -18 in June.
        b4 = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008104", date(2026, 5, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        _pay(b4, date(2026, 5, 10))
        self._create_bill(
            rst_supplier,
            self.doc_b04,
            "B0400008104",
            date(2026, 6, 5),
            100.0,
            tax=tax_18_good,
            move_type="in_refund",
            reversed_entry=b4,
        )
        self.assertAlmostEqual(_ded(date(2026, 5, 1), date(2026, 5, 31)), 180.0, places=2)
        self.assertAlmostEqual(_ded(date(2026, 6, 1), date(2026, 6, 30)), -18.0, places=2)

        # Case 5: July bill + July B04 unpaid in July, settled in August -> 0 in July, +162 in August.
        b5 = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008105", date(2026, 7, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        self._create_bill(
            rst_supplier,
            self.doc_b04,
            "B0400008105",
            date(2026, 7, 10),
            100.0,
            tax=tax_18_good,
            move_type="in_refund",
            reversed_entry=b5,
        )
        self.assertAlmostEqual(_ded(date(2026, 7, 1), date(2026, 7, 31)), 0.0, places=2)
        _pay(b5, date(2026, 8, 5))
        self.assertAlmostEqual(_ded(date(2026, 8, 1), date(2026, 8, 31)), 162.0, places=2)

        # Case 6: Untagged ITBIS 18% on unpaid RST bill is also excluded from IT-1 fallback.
        untagged_18 = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Untagged 18% RST Test",
                    "amount": 18.0,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "tax_group_id": self.chart.ref("tax_group_itbis_18").id,
                    "repartition_line_ids": [
                        Command.create({"repartition_type": "base", "document_type": "invoice"}),
                        Command.create({"repartition_type": "tax", "document_type": "invoice"}),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create({"repartition_type": "tax", "document_type": "refund"}),
                    ],
                }
            )
        )
        self._create_bill(
            rst_supplier, self.doc_b01, "B0100008106", date(2026, 9, 5), 1000.0, tax=untagged_18 | ret_nonformal
        )
        self.assertAlmostEqual(
            sum(streams._untagged_purchase_itbis_totals(self.company, date(2026, 9, 1), date(2026, 9, 30)).values()),
            0.0,
            places=2,
        )

    def test_partial_settlement_deferral_and_later_credit(self):
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.supplier_person.l10n_do_fiscal_tax_regime = "ordinary"
        tax_18_good = self.chart.ref("tax_18_purch")
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        prof_group = self.chart.ref("tax_group_person_services_15")
        doc_e41 = self._doc_type("E41")
        rst_supplier = self.env["res.partner"].create(
            {
                "name": "Suplidor RST Partial SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": self.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )

        def _pay(bill, pay_date, amount, withhold=False):
            wiz = (
                self.env["account.payment.register"]
                .with_company(self.company)
                .with_context(active_model="account.move", active_ids=[bill.id])
                .create({"payment_date": pay_date, "amount": amount})
            )
            if withhold and bill._l10n_do_fiscal_has_withholding():
                wiz.withhold = "withhold_pay"
            return wiz._create_payments()

        rst_bill = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008201", date(2026, 3, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        _pay(rst_bill, date(2026, 3, 20), 500.0)
        e41_bill = self._create_bill(
            self.supplier_person, doc_e41, "E410000008202", date(2026, 3, 6), 1000.0, tax=tax_18_good | ret_nonformal
        )
        _pay(e41_bill, date(2026, 3, 20), 500.0)
        res_mar = self.serializer.build_606(self.company, date(2026, 3, 1), date(2026, 3, 31))
        self.assertEqual(res_mar["issues"][f"606_rst_supplier_missing_itbis_wh_{rst_bill.id}"]["level"], "warning")
        self.assertEqual(res_mar["issues"][f"606_informal_missing_itbis_wh_{e41_bill.id}"]["level"], "warning")

        # Partial individual service bill in August + later credit note in September keeps August as warning.
        ind_bill = self._create_bill(
            self.supplier_person, self.doc_b01, "B0100008203", date(2026, 8, 5), 1000.0, tax=prof_group
        )
        _pay(ind_bill, date(2026, 8, 10), 500.0)
        self._create_bill(
            self.supplier_person,
            self.doc_b04,
            "B0400008203",
            date(2026, 9, 5),
            600.0,
            tax=False,
            move_type="in_refund",
            reversed_entry=ind_bill,
        )
        res_aug = self.serializer.build_606(self.company, date(2026, 8, 1), date(2026, 8, 31))
        self.assertEqual(
            res_aug["issues"][f"missing_606_isr_type_individual_service_{ind_bill.id}"]["level"],
            "warning",
        )

    def test_art77_cash_disbursed_and_direct_credit_paid_amount(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        tax_18_good = self.chart.ref("tax_18_purch")
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        auth_b11 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.doc_b11.id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B11-ART77",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b11.action_activate()
        b11 = self._create_bill(
            self.supplier_person, self.doc_b11, False, date(2026, 5, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        wiz = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=[b11.id])
            .create({"payment_date": date(2026, 5, 10)})
        )
        wiz.withhold = "withhold_pay"
        wiz._create_payments()
        wh_may = streams.withholding_stream(self.company, date(2026, 5, 1), date(2026, 5, 31))
        may_sum = [s for s in wh_may["supplier_summaries"] if s["partner_id"] == self.supplier_person.id]
        self.assertEqual(len(may_sum), 1)
        self.assertAlmostEqual(may_sum[0]["total_paid_amount"], 1000.0, places=2)
        self.assertAlmostEqual(may_sum[0]["document_rows"][0]["paid_amount"], 1000.0, places=2)

        # Direct bill-level withholding with same-date credit note subtracts cleanly in summary and IR-6.
        tag_tax = self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_fees")
        direct_isr = (
            self.env["account.tax"]
            .with_company(self.company)
            .create(
                {
                    "name": "Direct ISR 10% CN Test",
                    "amount_type": "percent",
                    "amount": -10.0,
                    "type_tax_use": "purchase",
                    "is_withholding_tax": False,
                    "tax_group_id": self.chart.ref("tax_group_isr").id,
                    "repartition_line_ids": [
                        Command.create({"repartition_type": "base", "document_type": "invoice"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                                "tag_ids": [Command.set([tag_tax.id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "account_id": self.chart.ref("l10n_do_21030307").id,
                                "tag_ids": [Command.set([tag_tax.id])],
                            }
                        ),
                    ],
                }
            )
        )
        direct_b = self._create_bill(
            self.supplier_rnc, self.doc_b01, "B0100008301", date(2026, 6, 8), 1000.0, tax=direct_isr
        )
        self._create_bill(
            self.supplier_rnc,
            self.doc_b04,
            "B0400008301",
            date(2026, 6, 8),
            200.0,
            tax=direct_isr,
            move_type="in_refund",
            reversed_entry=direct_b,
        )
        wh_jun = streams.withholding_stream(self.company, date(2026, 6, 1), date(2026, 6, 30))
        jun_sum = [s for s in wh_jun["supplier_summaries"] if s["partner_id"] == self.supplier_rnc.id]
        self.assertEqual(len(jun_sum), 1)
        self.assertAlmostEqual(jun_sum[0]["total_paid_amount"], 720.0, places=2)
        self.assertAlmostEqual(jun_sum[0]["document_rows"][0]["paid_amount"], 720.0, places=2)
        jun_ir6 = [r for r in wh_jun["ir6_rows"] if r["ncf"] == "B0100008301"]
        self.assertEqual(len(jun_ir6), 1)
        self.assertAlmostEqual(jun_ir6[0]["paid_amount"], 720.0, places=2)

    def test_grouped_rst_payment_not_distorted_by_later_credit_note(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        serializer = self.env["l10n_do_dgii_reports.serializer"]
        tax_18_good = self.chart.ref("tax_18_purch")
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        rst_supplier = self.env["res.partner"].create(
            {
                "name": "Suplidor RST Agrupado SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": self.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )
        b1 = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008401", date(2026, 5, 5), 1000.0, tax=tax_18_good | ret_nonformal
        )
        b2 = self._create_bill(
            rst_supplier, self.doc_b01, "B0100008402", date(2026, 5, 6), 1000.0, tax=tax_18_good | ret_nonformal
        )
        wiz = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=[b1.id, b2.id])
            .create({"payment_date": date(2026, 5, 20), "group_payment": True})
        )
        wiz.withhold = "withhold_pay"
        wiz._create_payments()

        def _may_snapshot():
            res = serializer.build_606(self.company, date(2026, 5, 1), date(2026, 5, 31))
            wh = streams.withholding_stream(self.company, date(2026, 5, 1), date(2026, 5, 31))
            ded = streams._direct_deductible_purchase_itbis(self.company, date(2026, 5, 1), date(2026, 5, 31))
            b1_wh = wh["bill_withholdings"][b1.id]["itbis_withheld"]
            b2_wh = wh["bill_withholdings"][b2.id]["itbis_withheld"]
            missing = [k for k in res["issues"] if k.startswith("606_rst_supplier_missing_itbis_wh_")]
            return b1_wh, b2_wh, sum(ded.values()), missing

        before = _may_snapshot()
        self.assertAlmostEqual(before[0], 180.0, places=2)
        self.assertAlmostEqual(before[1], 180.0, places=2)
        self.assertAlmostEqual(before[2], 360.0, places=2)
        self.assertEqual(before[3], [])

        # Post a June credit note against the first bill; May's grouped withholding must NOT shift.
        self._create_bill(
            rst_supplier,
            self.doc_b04,
            "B0400008401",
            date(2026, 6, 10),
            100.0,
            tax=tax_18_good | ret_nonformal,
            move_type="in_refund",
            reversed_entry=b1,
        )
        after = _may_snapshot()
        self.assertAlmostEqual(after[0], 180.0, places=2)
        self.assertAlmostEqual(after[1], 180.0, places=2)
        self.assertAlmostEqual(after[2], 360.0, places=2)
        self.assertEqual(after[3], [])

    def test_usd_rst_bill_fx_strengthening_and_under_withholding(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        serializer = self.env["l10n_do_dgii_reports.serializer"]
        usd = self.env.ref("base.USD")
        usd.sudo().active = True
        Rate = self.env["res.currency.rate"].sudo()
        Rate.search([("currency_id", "=", usd.id), ("company_id", "=", self.company.id)]).unlink()
        Rate.create(
            [
                {"currency_id": usd.id, "company_id": self.company.id, "name": date(2026, 1, 1), "rate": 1.0 / 60.0},
                {"currency_id": usd.id, "company_id": self.company.id, "name": date(2026, 2, 1), "rate": 1.0 / 59.0},
                {"currency_id": usd.id, "company_id": self.company.id, "name": date(2026, 3, 1), "rate": 1.0 / 62.0},
            ]
        )
        usd_bank = (
            self.env["account.journal"]
            .with_company(self.company)
            .create(
                {
                    "name": "USD Bank RST Test",
                    "code": "UBRST",
                    "type": "bank",
                    "currency_id": usd.id,
                    "company_id": self.company.id,
                }
            )
        )
        tax_18_good = self.chart.ref("tax_18_purch")
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        rst_supplier = self.env["res.partner"].create(
            {
                "name": "Suplidor RST USD SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": self.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )
        # Bill invoiced in Jan at 60 DOP/USD (ITBIS = USD 180 = DOP 10,800).
        usd_bill = self._create_bill(
            rst_supplier,
            self.doc_b01,
            "B0100008411",
            date(2026, 1, 15),
            1000.0,
            tax=tax_18_good | ret_nonformal,
            post=False,
        )
        usd_bill.write({"currency_id": usd.id})
        usd_bill.action_post()

        jan_ded = streams._direct_deductible_purchase_itbis(self.company, date(2026, 1, 1), date(2026, 1, 31))
        self.assertAlmostEqual(sum(jan_ded.values()), 0.0, places=2)

        # Paid in full in Feb at 59 DOP/USD (withheld = USD 180 = DOP 10,620 < DOP 10,800).
        wiz = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=[usd_bill.id])
            .create({"payment_date": date(2026, 2, 15), "journal_id": usd_bank.id, "currency_id": usd.id})
        )
        wiz.withhold = "withhold_pay"
        wiz._create_payments()

        feb_res = serializer.build_606(self.company, date(2026, 2, 1), date(2026, 2, 28))
        self.assertNotIn(f"606_rst_supplier_missing_itbis_wh_{usd_bill.id}", feb_res["issues"])
        feb_ded = streams._direct_deductible_purchase_itbis(self.company, date(2026, 2, 1), date(2026, 2, 28))
        self.assertAlmostEqual(sum(feb_ded.values()), 10800.0, places=2)

        # Under-withheld in USD at weaker peso (62 DOP/USD: USD 175 = DOP 10,850 > DOP 10,800) must still block.
        usd_bill_under = self._create_bill(
            rst_supplier,
            self.doc_b01,
            "B0100008412",
            date(2026, 1, 20),
            1000.0,
            tax=tax_18_good | ret_nonformal,
            post=False,
        )
        usd_bill_under.write({"currency_id": usd.id})
        usd_bill_under.action_post()
        wiz_u = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=[usd_bill_under.id])
            .create({"payment_date": date(2026, 3, 15), "journal_id": usd_bank.id, "currency_id": usd.id})
        )
        wiz_u.withhold = "withhold_pay"
        itbis_wl = wiz_u.withholding_line_ids.filtered(
            lambda wl: wl.tax_id._l10n_do_fiscal_withholding_kind() == "itbis_withholding"
        )
        itbis_wl.write({"amount": 175.0})
        wiz_u._create_payments()

        mar_res = serializer.build_606(self.company, date(2026, 3, 1), date(2026, 3, 31))
        issue_key = f"606_rst_supplier_missing_itbis_wh_{usd_bill_under.id}"
        self.assertIn(issue_key, mar_res["issues"])
        self.assertEqual(mar_res["issues"][issue_key]["level"], "danger")
        mar_ded = streams._direct_deductible_purchase_itbis(self.company, date(2026, 3, 1), date(2026, 3, 31))
        self.assertAlmostEqual(sum(mar_ded.values()), 0.0, places=2)

    def test_grouped_usd_rst_bills_different_invoice_rates(self):
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        serializer = self.env["l10n_do_dgii_reports.serializer"]
        usd = self.env.ref("base.USD")
        usd.sudo().active = True
        Rate = self.env["res.currency.rate"].sudo()
        Rate.search([("currency_id", "=", usd.id), ("company_id", "=", self.company.id)]).unlink()
        Rate.create(
            [
                {"currency_id": usd.id, "company_id": self.company.id, "name": date(2026, 1, 1), "rate": 1.0 / 60.0},
                {"currency_id": usd.id, "company_id": self.company.id, "name": date(2026, 2, 1), "rate": 1.0 / 59.0},
                {"currency_id": usd.id, "company_id": self.company.id, "name": date(2026, 3, 1), "rate": 1.0 / 62.0},
            ]
        )
        usd_bank = (
            self.env["account.journal"]
            .with_company(self.company)
            .create(
                {
                    "name": "USD Bank Grouped RST Test",
                    "code": "UBGRP",
                    "type": "bank",
                    "currency_id": usd.id,
                    "company_id": self.company.id,
                }
            )
        )
        tax_18_good = self.chart.ref("tax_18_purch")
        ret_nonformal = self.chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or self.chart.ref(
            "ret_75_tax_nonformal"
        )
        rst_supplier = self.env["res.partner"].create(
            {
                "name": "Suplidor RST USD Agrupado SRL",
                "vat": VALID_RNC_SUPPLIER,
                "country_id": self.do_country.id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )
        b1 = self._create_bill(
            rst_supplier,
            self.doc_b01,
            "B0100008421",
            date(2026, 1, 15),
            1000.0,
            tax=tax_18_good | ret_nonformal,
            post=False,
        )
        b1.write({"currency_id": usd.id})
        b1.action_post()
        b2 = self._create_bill(
            rst_supplier,
            self.doc_b01,
            "B0100008422",
            date(2026, 2, 15),
            1000.0,
            tax=tax_18_good | ret_nonformal,
            post=False,
        )
        b2.write({"currency_id": usd.id})
        b2.action_post()

        wiz = (
            self.env["account.payment.register"]
            .with_company(self.company)
            .with_context(active_model="account.move", active_ids=[b1.id, b2.id])
            .create(
                {
                    "payment_date": date(2026, 3, 15),
                    "journal_id": usd_bank.id,
                    "currency_id": usd.id,
                    "group_payment": True,
                }
            )
        )
        wiz.withhold = "withhold_pay"
        wiz._create_payments()

        self.assertAlmostEqual(
            streams._bill_itbis_withheld_up_to(b1, date(2026, 3, 31), in_bill_currency=True), 180.0, places=2
        )
        self.assertAlmostEqual(
            streams._bill_itbis_withheld_up_to(b2, date(2026, 3, 31), in_bill_currency=True), 180.0, places=2
        )
        wh = streams.withholding_stream(self.company, date(2026, 3, 1), date(2026, 3, 31))
        self.assertAlmostEqual(wh["bill_withholdings"][b1.id]["itbis_withheld"], 11160.0, places=2)
        self.assertAlmostEqual(wh["bill_withholdings"][b2.id]["itbis_withheld"], 11160.0, places=2)
        mar_ded = streams._direct_deductible_purchase_itbis(self.company, date(2026, 3, 1), date(2026, 3, 31))
        self.assertAlmostEqual(sum(mar_ded.values()), 21420.0, places=2)
        mar_res = serializer.build_606(self.company, date(2026, 3, 1), date(2026, 3, 31))
        self.assertFalse(
            [k for k in mar_res["issues"] if k.startswith("606_rst_supplier_missing_itbis_wh_")],
            mar_res["issues"],
        )
