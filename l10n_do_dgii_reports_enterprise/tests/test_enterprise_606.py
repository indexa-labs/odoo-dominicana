# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import record_ecf_only_date
from odoo.exceptions import UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

ANCHOR_RNC = "131793916"
SUPPLIER_RNC = "133662574"


@tagged("post_install", "-at_install")
class TestEnterprise606Bridge(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        cls.do_country = cls.env.ref("base.do")
        cls.us_country = cls.env.ref("base.us")
        cls.dop = cls.env.ref("base.DOP")

        cls.anchor = cls.env["res.company"].create(
            {
                "name": "Empresa Anchor SRL",
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
                "vat": ANCHOR_RNC,
            }
        )
        cls.branch_1 = cls.env["res.company"].create(
            {
                "name": "Sucursal Norte",
                "parent_id": cls.anchor.id,
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
            }
        )
        cls.branch_2 = cls.env["res.company"].create(
            {
                "name": "Sucursal Sur",
                "parent_id": cls.anchor.id,
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
            }
        )
        all_companies = cls.anchor | cls.branch_1 | cls.branch_2
        cls.env.user.company_ids |= all_companies
        cls.env["account.chart.template"].try_loading("do", cls.anchor, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=all_companies.ids))
        cls.anchor = cls.anchor.with_env(cls.env)
        cls.branch_1 = cls.branch_1.with_env(cls.env)
        cls.branch_2 = cls.branch_2.with_env(cls.env)
        record_ecf_only_date(cls.anchor)
        cls.chart = cls.env["account.chart.template"].with_company(cls.anchor)

        cls.bank = cls.env["account.journal"].search(
            [("company_id", "=", cls.anchor.id), ("type", "=", "bank")],
            limit=1,
        )
        cls.anchor_purchase_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.anchor.id), ("type", "=", "purchase")],
            limit=1,
        )
        cls.branch_purchase_journal = cls.env["account.journal"].create(
            {
                "name": "Compras Sucursal Norte",
                "type": "purchase",
                "code": "CNOR",
                "company_id": cls.branch_1.id,
                "l10n_latam_use_documents": True,
            }
        )
        cls.expense_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.anchor.id), ("account_type", "in", ("expense", "expense_direct_cost"))],
            limit=1,
        )

        cls.doc_b01 = cls._doc_type("B01")
        cls.doc_b04 = cls._doc_type("B04")
        cls.doc_b11 = cls._doc_type("B11")
        cls.doc_b13 = cls._doc_type("B13")
        cls.doc_b17 = cls._doc_type("B17")
        cls.doc_e31 = cls._doc_type("E31")
        cls.doc_e34 = cls._doc_type("E34")
        cls.doc_e47 = cls._doc_type("E47")

        cls.supplier = cls.env["res.partner"].create(
            {
                "name": "Suplidor Local SRL",
                "vat": SUPPLIER_RNC,
                "country_id": cls.do_country.id,
                "is_company": True,
            }
        )
        cls.foreign_supplier = cls.env["res.partner"].create(
            {
                "name": "Cloud Vendor LLC",
                "vat": "US-55-1234567",
                "country_id": cls.us_country.id,
                "is_company": True,
            }
        )
        cls.partial_access_user = new_test_user(
            cls.env,
            login="ent_606_partial_mgr",
            groups="account.group_account_manager",
            company_id=cls.anchor.id,
            company_ids=[Command.set((cls.anchor | cls.branch_1).ids)],
        )
        cls.branch_only_user = new_test_user(
            cls.env,
            login="ent_606_branch_only_mgr",
            groups="account.group_account_manager",
            company_id=cls.branch_1.id,
            company_ids=[Command.set(cls.branch_1.ids)],
        )

    @classmethod
    def _doc_type(cls, prefix):
        return cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", prefix)],
            limit=1,
        )

    def _export_606(self, company, year, month):
        dfrom = date(year, month, 1)
        dto = date(year, month, 31 if month in (1, 3, 5, 7, 8, 10, 12) else 30)
        options = {"date": {"date_from": dfrom.isoformat(), "date_to": dto.isoformat()}}
        res = self.env["account.journal.report.handler"].with_company(company).l10n_do_export_606_to_txt(options)
        rows = {
            parts[3]: parts
            for line in res["file_content"].decode("utf-8").split("\r\n")[1:]
            if line and len(parts := line.split("|")) > 3
        }
        return res, rows

    def _bill(
        self,
        company,
        partner,
        doc_type,
        ncf,
        invoice_date,
        taxes=None,
        price_unit=1000.0,
        purchase_type="2",
        journal=None,
        account=None,
        move_type="in_invoice",
        reversed_entry=None,
        ref=False,
    ):
        vals = {
            "move_type": move_type,
            "company_id": company.id,
            "partner_id": partner.id,
            "invoice_date": invoice_date,
            "date": invoice_date,
            "l10n_latam_document_type_id": doc_type.id,
            "l10n_do_purchase_type": purchase_type,
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": "Servicio",
                        "account_id": (account or self.expense_account).id,
                        "price_unit": price_unit,
                        "l10n_do_item_kind": "service",
                        "tax_ids": [Command.set(taxes.ids)] if taxes else [Command.clear()],
                    }
                )
            ],
        }
        if ncf:
            vals["l10n_latam_document_number"] = ncf
        if journal:
            vals["journal_id"] = journal.id
        if reversed_entry:
            vals["reversed_entry_id"] = reversed_entry.id
        if ref:
            vals["ref"] = ref
        bill = self.env["account.move"].with_company(company).create(vals)
        bill.action_post()
        return bill

    def test_enterprise_606_consolidates_multi_branch_and_guards_branch_access(self):
        tax_18 = self.chart.ref("tax_18_purch_serv")
        self._bill(self.anchor, self.supplier, self.doc_b01, "B0100000101", date(2026, 8, 5), taxes=tax_18)
        self._bill(
            self.branch_1,
            self.supplier,
            self.doc_b01,
            "B0100000102",
            date(2026, 8, 6),
            taxes=tax_18,
            journal=self.branch_purchase_journal,
        )

        res, rows = self._export_606(self.anchor, 2026, 8)
        self.assertEqual(res["file_name"], f"dgii_606_{ANCHOR_RNC}_202608.txt")
        self.assertEqual(set(rows), {"B0100000101", "B0100000102"})

        # Branch-only user exporting from branch_1 raises UserError naming the Anchor.
        branch_env = self.env(
            user=self.branch_only_user,
            context={"allowed_company_ids": self.branch_1.ids},
        )
        options = {"date": {"date_from": "2026-08-01", "date_to": "2026-08-31"}}
        with self.assertRaisesRegex(UserError, "Empresa Anchor SRL"):
            branch_env["account.journal.report.handler"].with_company(self.branch_1).l10n_do_export_606_to_txt(options)

        # Exporting without access to an active Tax-Unit branch raises UserError naming the missing branch.
        partial_env = self.env(
            user=self.partial_access_user,
            context={"allowed_company_ids": (self.anchor | self.branch_1).ids},
        )
        with self.assertRaisesRegex(UserError, "Sucursal Sur"):
            partial_env["account.journal.report.handler"].with_company(self.anchor).l10n_do_export_606_to_txt(options)

    def test_enterprise_606_excludes_voided_b11_b13_b17_while_608_keeps_them(self):
        fiscal_purchase = self.env["account.journal"].create(
            {
                "name": "Compras Fiscales",
                "type": "purchase",
                "code": "CFIS",
                "company_id": self.anchor.id,
                "l10n_latam_use_documents": True,
            }
        )
        for doc_type in (self.doc_b11, self.doc_b13, self.doc_b17):
            auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": self.anchor.id,
                    "document_type_id": doc_type.id,
                    "sequence_start": 1,
                    "sequence_end": 20,
                    "authorized_on": "2026-01-01",
                    "valid_through": "2027-12-31",
                    "authority_reference": f"DGII-{doc_type.doc_code_prefix}",
                    "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
                }
            )
            auth.action_activate()

        tax_18 = self.chart.ref("tax_18_purch_serv")
        remittance_isr = self.chart.ref("ret_27_income_remittance")
        voided_ncfs = []
        for doc_type, partner, taxes in (
            (self.doc_b11, self.supplier, tax_18),
            (self.doc_b13, self.supplier, tax_18),
            (self.doc_b17, self.foreign_supplier, remittance_isr),
        ):
            bill = self._bill(
                self.anchor,
                partner,
                doc_type,
                False,
                date(2026, 9, 10),
                taxes=taxes,
                journal=fiscal_purchase,
                ref="FOR-VOID" if doc_type == self.doc_b17 else False,
            )
            voided_ncfs.append(bill._l10n_do_get_ncf())
            (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_context(active_model="account.move", active_id=bill.id)
                .create({"annulled_on": date(2026, 9, 15), "annulment_reason": "02"})
                .action_annul()
            )

        _res, rows_606 = self._export_606(self.anchor, 2026, 9)
        for ncf in voided_ncfs:
            self.assertNotIn(ncf, rows_606)

        res_608 = self.env["l10n_do_dgii_reports.serializer"].build_608(
            self.anchor, date(2026, 9, 1), date(2026, 9, 30)
        )
        content_608 = res_608["txt_bytes"].decode("utf-8")
        for ncf in voided_ncfs:
            self.assertIn(f"{ncf}|20260915|02", content_608)

    def test_enterprise_606_blocks_blank_col3_and_unblocks_on_fix(self):
        unmapped_account = self.env["account.account"].create(
            {
                "name": "Gasto Sin Categoria",
                "code": "69999901",
                "account_type": "expense",
            }
        )
        bill = self._bill(
            self.anchor,
            self.supplier,
            self.doc_b01,
            "B0100000201",
            date(2026, 7, 10),
            taxes=self.chart.ref("tax_18_purch_serv"),
            purchase_type="2",
            account=unmapped_account,
        )
        self.env.cr.execute("UPDATE account_move SET l10n_do_purchase_type = NULL WHERE id = %s", [bill.id])
        bill.invalidate_recordset(["l10n_do_purchase_type"])
        with self.assertRaisesRegex(UserError, "purchase category"):
            self._export_606(self.anchor, 2026, 7)

        bill.l10n_do_purchase_type = "2"
        _res, rows = self._export_606(self.anchor, 2026, 7)
        self.assertEqual(rows["B0100000201"][2], "02")

    def test_enterprise_606_b17_e47_partial_credit_kept_and_full_reversal_dropped(self):
        auth_b17 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.anchor.id,
                "document_type_id": self.doc_b17.id,
                "sequence_start": 10,
                "sequence_end": 30,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-B17-TEST",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth_b17.action_activate()
        fiscal_purchase = self.env["account.journal"].create(
            {
                "name": "Compras B17 Test",
                "type": "purchase",
                "code": "CB17",
                "company_id": self.anchor.id,
                "l10n_latam_use_documents": True,
            }
        )
        remittance = self.chart.ref("ret_27_income_remittance")
        b17 = self._bill(
            self.anchor,
            self.foreign_supplier,
            self.doc_b17,
            False,
            date(2026, 6, 10),
            taxes=remittance,
            price_unit=1000.0,
            journal=fiscal_purchase,
            ref="EXT-10",
        )
        b17_ncf = b17._l10n_do_get_ncf()
        self._bill(
            self.anchor,
            self.foreign_supplier,
            self.doc_b04,
            "B0400000010",
            date(2026, 6, 12),
            taxes=remittance,
            price_unit=400.0,
            move_type="in_refund",
            reversed_entry=b17,
        )
        e47 = self._bill(
            self.anchor,
            self.foreign_supplier,
            self.doc_e47,
            "E470000000010",
            date(2026, 6, 14),
            taxes=remittance,
            price_unit=1000.0,
            ref="EXT-20",
        )
        self._bill(
            self.anchor,
            self.foreign_supplier,
            self.doc_e34,
            "E340000000011",
            date(2026, 6, 15),
            taxes=remittance,
            price_unit=1000.0,
            move_type="in_refund",
            reversed_entry=e47,
        )

        _res, rows = self._export_606(self.anchor, 2026, 6)
        self.assertIn(b17_ncf, rows)
        self.assertEqual(rows[b17_ncf][0], ANCHOR_RNC)
        self.assertEqual((rows[b17_ncf][16], rows[b17_ncf][17]), ("", ""))
        self.assertNotIn("E470000000010", rows)

    def test_enterprise_606_mixed_b01_and_exempt_e31_payment_withholding_isolation(self):
        wh_taxes = (
            self.chart.ref("tax_18_purch_serv")
            | self.chart.ref("ret_30_tax_moral")
            | self.chart.ref("ret_3_income_person")
        )
        exempt_tax = self.chart.ref("tax_18_purch")

        b01_bill = self._bill(
            self.anchor,
            self.supplier,
            self.doc_b01,
            "B0100000301",
            date(2026, 5, 10),
            taxes=wh_taxes,
            price_unit=1000.0,
        )
        e31_bill = self._bill(
            self.anchor,
            self.supplier,
            self.doc_e31,
            "E310000000301",
            date(2026, 5, 12),
            taxes=exempt_tax,
            price_unit=1000.0,
        )

        register = (
            self.env["account.payment.register"]
            .with_company(self.anchor)
            .with_context(active_model="account.move", active_ids=(b01_bill | e31_bill).ids)
            .create({"payment_date": date(2026, 6, 5), "journal_id": self.bank.id, "group_payment": True})
        )
        with Form(register) as form:
            if register.withholding_line_ids:
                form.withhold = "withhold_pay"
        register.action_create_payments()

        _res, june_rows = self._export_606(self.anchor, 2026, 6)
        self.assertIn("B0100000301", june_rows)
        self.assertEqual(june_rows["B0100000301"][6], "20260605")
        self.assertEqual(june_rows["B0100000301"][11], "54.00")
        self.assertEqual(june_rows["B0100000301"][16], "02")
        self.assertEqual(june_rows["B0100000301"][17], "30.00")
        # Exempt E31 bill received zero withholding and must NOT be resent in June.
        self.assertNotIn("E310000000301", june_rows)
