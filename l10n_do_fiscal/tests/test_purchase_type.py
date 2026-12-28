# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class PurchaseTypeTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        cls.company = cls.env["res.company"].create(
            {
                "name": "Purchase Type Company",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
                "vat": "131793916",
            }
        )
        cls.env.user.company_ids |= cls.company
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)
        cls.company._l10n_do_fiscal_enable_journal_documents()
        cls.vendor = cls.env["res.partner"].create(
            {
                "name": "Suplidor Prueba",
                "vat": "101850043",
                "country_id": cls.env.ref("base.do").id,
            }
        )
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")

    def _account_by_code(self, code):
        account = (
            self.env["account.account"]
            .with_company(self.company)
            .search([("company_ids", "in", self.company.id), ("code", "=", code)], limit=1)
        )
        self.assertTrue(account, f"Expected Dominican chart account {code}")
        return account

    def _create_bill(self, account, ncf, bill_date=date(2026, 9, 10)):
        return (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.vendor.id,
                    "invoice_date": bill_date,
                    "date": bill_date,
                    "l10n_latam_document_type_id": self.b01.id,
                    "l10n_latam_document_number": ncf,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": f"Line {account.code}",
                                "account_id": account.id,
                                "price_unit": 1000.0,
                            }
                        )
                    ],
                }
            )
        )

    def test_inventory_unbilled_and_prepaid_rent_bills_auto_classify_and_post(self):
        cases = (
            ("11050100", "9", "B0100000101"),
            ("21021200", "9", "B0100000102"),
            ("11100200", "3", "B0100000103"),
        )
        for code, expected_type, ncf in cases:
            account = self._account_by_code(code)
            bill = self._create_bill(account, ncf)
            bill.action_post()
            self.assertEqual(bill.state, "posted", code)
            self.assertEqual(bill.l10n_do_purchase_type, expected_type, code)

    def test_posted_bill_purchase_type_editable_until_period_locked(self):
        account = self._account_by_code("11050100")
        bill = self._create_bill(account, "B0100000201", bill_date=date(2026, 9, 10))
        bill.action_post()
        self.assertEqual(bill.l10n_do_purchase_type, "9")

        # Open period: editable after posting.
        bill.l10n_do_purchase_type = "2"
        self.assertEqual(bill.l10n_do_purchase_type, "2")

        # Tax lock covering bill.date blocks edits.
        self.company.tax_lock_date = date(2026, 9, 30)
        with self.assertRaisesRegex(UserError, "Cannot change the DGII purchase category"):
            bill.l10n_do_purchase_type = "3"
        self.assertEqual(bill.l10n_do_purchase_type, "2")

        # Clear tax lock, set fiscalyear lock covering bill.date: still blocked.
        self.company.tax_lock_date = False
        self.company.fiscalyear_lock_date = date(2026, 9, 30)
        with self.assertRaisesRegex(UserError, "Cannot change the DGII purchase category"):
            bill.l10n_do_purchase_type = "3"
        self.assertEqual(bill.l10n_do_purchase_type, "2")
