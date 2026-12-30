# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import record_ecf_only_date
from odoo.exceptions import AccessError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

from .common import patch_external_ecf_posting_guards

ANCHOR_RNC = "131793916"
SUPPLIER_RNC = "133662574"


def _valid_cedula(stem_10="0011234567"):
    weights = (1, 2, 1, 2, 1, 2, 1, 2, 1, 2)
    total = 0
    for digit, weight in zip(stem_10, weights, strict=True):
        prod = int(digit) * weight
        total += prod // 10 + prod % 10
    check = (10 - (total % 10)) % 10
    return f"{stem_10}{check}"


@tagged("post_install", "-at_install")
class TestCertificatesAndSecurity(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        patch_external_ecf_posting_guards(cls)
        cls.env.ref("base.DOP").active = True
        cls.do_country = cls.env.ref("base.do")
        cls.dop = cls.env.ref("base.DOP")

        cls.anchor = cls.env["res.company"].create(
            {
                "name": "Grupo Anchor SRL",
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
                "vat": ANCHOR_RNC,
                "street": "Av. Abraham Lincoln 502",
                "city": "Santo Domingo",
            }
        )
        cls.branch_1 = cls.env["res.company"].create(
            {
                "name": "Sucursal Este",
                "parent_id": cls.anchor.id,
                "country_id": cls.do_country.id,
                "currency_id": cls.dop.id,
            }
        )
        cls.env.user.company_ids |= cls.anchor | cls.branch_1
        cls.env["account.chart.template"].try_loading("do", cls.anchor, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=(cls.anchor | cls.branch_1).ids))
        cls.anchor = cls.anchor.with_env(cls.env)
        cls.branch_1 = cls.branch_1.with_env(cls.env)
        record_ecf_only_date(cls.anchor)
        cls.anchor.l10n_do_fiscal_tax_regime = "ordinary"
        cls.chart = cls.env["account.chart.template"].with_company(cls.anchor)

        cls.doc_b01 = cls.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B01")],
            limit=1,
        )
        cls.bank_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.anchor.id), ("type", "=", "bank")],
            limit=1,
        )
        cls.expense_account = cls.env["account.account"].search(
            [("company_ids", "in", cls.anchor.id), ("account_type", "in", ("expense", "expense_direct_cost"))],
            limit=1,
        )

        cls.supplier_with_address = cls.env["res.partner"].create(
            {
                "name": "Consultora Domicilio SRL",
                "vat": SUPPLIER_RNC,
                "country_id": cls.do_country.id,
                "street": "Av. Winston Churchill 101",
                "city": "Santo Domingo",
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.supplier_no_address = cls.env["res.partner"].create(
            {
                "name": "Profesional Sin Direccion",
                "vat": _valid_cedula("0011234567"),
                "country_id": cls.do_country.id,
                "is_company": False,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )

        cls.branch_only_manager = new_test_user(
            cls.env,
            login="dgii_branch_only_mgr",
            groups="account.group_account_manager",
            company_id=cls.branch_1.id,
            company_ids=[Command.set(cls.branch_1.ids)],
        )

    def _create_and_pay_bill(self, supplier, ncf, taxes, bill_date, payment_date, amount=1000.0):
        bill = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": supplier.id,
                    "company_id": self.anchor.id,
                    "invoice_date": bill_date,
                    "date": bill_date,
                    "l10n_latam_document_type_id": self.doc_b01.id,
                    "l10n_latam_document_number": ncf,
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Servicios Profesionales",
                                "account_id": self.expense_account.id,
                                "price_unit": amount,
                                "l10n_do_item_kind": "service",
                                "tax_ids": [Command.set(taxes.ids)],
                            }
                        )
                    ],
                }
            )
        )
        bill.action_post()
        register = (
            self.env["account.payment.register"]
            .with_company(self.anchor)
            .with_context(active_model="account.move", active_ids=bill.ids)
            .create({"payment_date": payment_date, "journal_id": self.bank_journal.id})
        )
        with Form(register) as form:
            if register.withholding_line_ids:
                form.withhold = "withhold_pay"
        register.action_create_payments()
        return bill

    def test_art77_provisional_to_official_pdf_and_blank_domicile_note(self):
        taxes_corp = (
            self.chart.ref("tax_18_purch_serv")
            | self.chart.ref("ret_30_tax_moral")
            | self.chart.ref("ret_3_income_person")
        )
        taxes_person = (
            self.chart.ref("tax_18_purch_serv")
            | self.chart.ref("ret_100_tax_person")
            | self.chart.ref("ret_3_income_person")
        )
        self._create_and_pay_bill(
            self.supplier_with_address,
            "B0100000011",
            taxes_corp,
            date(2026, 8, 5),
            date(2026, 8, 10),
            amount=2000.0,
        )
        self._create_and_pay_bill(
            self.supplier_no_address,
            "B0100000012",
            taxes_person,
            date(2026, 8, 6),
            date(2026, 8, 12),
            amount=1000.0,
        )

        decl = (
            self.env["l10n_do_dgii_reports.declaration"]
            .with_company(self.anchor)
            .create(
                {
                    "company_id": self.anchor.id,
                    "period_year": 2026,
                    "period_month": "8",
                    "declaration_type": "ir17",
                }
            )
        )
        decl.action_generate()
        self.assertEqual(decl.state, "ready")
        self.assertEqual(len(decl.withholding_summary_ids), 2)

        with_addr = decl.withholding_summary_ids.filtered(lambda s: s.partner_id == self.supplier_with_address)
        no_addr = decl.withholding_summary_ids.filtered(lambda s: s.partner_id == self.supplier_no_address)
        self.assertTrue(with_addr.is_provisional)
        self.assertTrue(no_addr.is_provisional)
        self.assertEqual(with_addr.certificate_state, "provisional")
        self.assertEqual(no_addr.certificate_state, "provisional")
        self.assertAlmostEqual(with_addr.base_amount, 2000.0, places=2)
        self.assertTrue(with_addr.has_partner_address)
        self.assertFalse(no_addr.has_partner_address)

        # Render provisional certificate HTML before remitted_on is recorded.
        provisional_html = (
            self.env["ir.actions.report"]
            ._render_qweb_html(
                "l10n_do_dgii_reports.action_report_carta_retencion",
                decl.withholding_summary_ids.ids,
            )[0]
            .decode("utf-8")
        )
        self.assertIn("Withholding Agent", provisional_html)
        self.assertNotIn("Withholding Agent (Tax Filing Unit)", provisional_html)
        self.assertIn("B0100000011", provisional_html)
        self.assertIn("2026-08-05", provisional_html)
        self.assertIn("2026-08-10", provisional_html)
        self.assertIn("Constancia Provisional de Retención", provisional_html)
        self.assertIn("PROVISIONAL:", provisional_html)
        self.assertIn("IR-17 payment date not recorded", provisional_html)
        self.assertIn("IT-1 payment date not recorded", provisional_html)
        self.assertIn("Missing supplier legal domicile", provisional_html)
        self.assertIn("Amount Paid", provisional_html)
        self.assertIn("Total Amount Paid", provisional_html)
        self.assertIn("Pooled IR-17 Remittance Total", provisional_html)
        self.assertIn("Pooled IT-1 Withholding Remittance Total", provisional_html)
        self.assertIn("Grupo Anchor SRL", provisional_html)
        self.assertIn(ANCHOR_RNC, provisional_html)
        self.assertIn("Av. Winston Churchill 101", provisional_html)
        self.assertIn("No legal domicile recorded on supplier contact", provisional_html)
        self.assertIn("202608", provisional_html)
        self.assertIn("2,000.00", provisional_html)
        self.assertNotIn("4,000.00", provisional_html)

        # Filing IR-17 via wizard: lock_tax_period defaults False and does NOT lock period.
        file_action = decl.action_open_file_wizard()
        wizard = (
            self.env["l10n_do_dgii_reports.declaration.file.wizard"]
            .with_company(self.anchor)
            .with_context(**file_action["context"])
            .create(
                {
                    "declaration_id": decl.id,
                    "dgii_receipt_number": "OFV-IR17-202608",
                    "filed_on": date(2026, 9, 10),
                    "evidence_file": BinaryBytes(b"%PDF-1.4", filename="ir17.pdf"),
                }
            )
        )
        self.assertFalse(wizard.lock_tax_period)
        wizard.action_confirm()
        self.assertEqual(decl.state, "filed")
        self.assertFalse(self.anchor.tax_lock_date)

        # Recording payment date via wizard upgrades Art. 77 certificates to official Carta de Retención.
        remit_action = decl.action_record_remittance()
        remit_wizard = (
            self.env["l10n_do_dgii_reports.declaration.file.wizard"]
            .with_company(self.anchor)
            .with_context(**remit_action["context"])
            .create(
                {
                    "declaration_id": decl.id,
                    "remitted_on": date(2026, 9, 10),
                }
            )
        )
        self.assertEqual(remit_wizard.mode, "remittance")
        remit_wizard.action_confirm()
        self.assertEqual(decl.remitted_on, date(2026, 9, 10))
        # Both rows also carry ITBIS withheld, so they remain provisional until IT-1 remittance is recorded.
        self.assertTrue(with_addr.is_provisional)
        self.assertIn("IT-1 payment date not recorded", with_addr.provisional_reasons)
        self.assertTrue(no_addr.is_provisional)
        self.assertIn("Missing supplier legal domicile", no_addr.provisional_reasons)

        # IT-1 wizard defaults lock_tax_period to True.
        it1_decl = (
            self.env["l10n_do_dgii_reports.declaration"]
            .with_company(self.anchor)
            .create(
                {
                    "company_id": self.anchor.id,
                    "period_year": 2026,
                    "period_month": "8",
                    "declaration_type": "it1",
                }
            )
        )
        it1_decl.action_generate()
        it1_wizard = (
            self.env["l10n_do_dgii_reports.declaration.file.wizard"]
            .with_company(self.anchor)
            .with_context(default_declaration_id=it1_decl.id, default_mode="file")
            .create({"declaration_id": it1_decl.id, "dgii_receipt_number": "OFV-IT1-202608"})
        )
        self.assertTrue(it1_wizard.lock_tax_period)
        it1_wizard.action_confirm()
        self.assertEqual(self.anchor.tax_lock_date, date(2026, 8, 31))
        self.assertEqual(self.branch_1.tax_lock_date, date(2026, 8, 31))

        # Recording IT-1 remittance promotes only the supplier with a legal domicile to official.
        it1_decl.action_record_remittance(remitted_on=date(2026, 9, 10))
        with_addr.invalidate_recordset()
        no_addr.invalidate_recordset()
        self.assertFalse(with_addr.is_provisional)
        self.assertEqual(with_addr.certificate_state, "official")
        self.assertTrue(no_addr.is_provisional)
        self.assertEqual(no_addr.certificate_state, "provisional")
        self.assertEqual(no_addr.provisional_reasons, "Missing supplier legal domicile")

        official_html = (
            self.env["ir.actions.report"]
            ._render_qweb_html("l10n_do_dgii_reports.action_report_carta_retencion", with_addr.ids)[0]
            .decode("utf-8")
        )
        self.assertIn("Carta de Retención", official_html)
        self.assertNotIn("Constancia Provisional de Retención", official_html)
        self.assertNotIn("PROVISIONAL:", official_html)
        self.assertIn("OFV-IR17-202608", official_html)
        self.assertIn("2,000.00", official_html)
        self.assertNotIn("4,000.00", official_html)

        # Filling the missing legal domicile promotes the second supplier certificate to official.
        self.supplier_no_address.street = "Calle Sol 10"
        no_addr.invalidate_recordset()
        self.assertFalse(no_addr.is_provisional)
        self.assertEqual(no_addr.certificate_state, "official")

    def test_branch_only_manager_can_read_anchor_declarations_but_cannot_mutate(self):
        taxes = (
            self.chart.ref("tax_18_purch_serv")
            | self.chart.ref("ret_30_tax_moral")
            | self.chart.ref("ret_3_income_person")
        )
        self._create_and_pay_bill(
            self.supplier_with_address,
            "B0100000021",
            taxes,
            date(2026, 7, 5),
            date(2026, 7, 10),
        )
        decl = (
            self.env["l10n_do_dgii_reports.declaration"]
            .with_company(self.anchor)
            .create(
                {
                    "company_id": self.anchor.id,
                    "period_year": 2026,
                    "period_month": "7",
                    "declaration_type": "ir17",
                }
            )
        )
        decl.action_generate()

        mgr_env = self.env(user=self.branch_only_manager, context={"allowed_company_ids": self.branch_1.ids})

        # Read access succeeds across declarations, return lines, withholding summaries, and monthly close.
        read_data = mgr_env["l10n_do_dgii_reports.declaration"].browse(decl.id).read(["name", "state", "period_code"])
        self.assertEqual(read_data[0]["period_code"], "202607")
        self.assertTrue(mgr_env["l10n_do_dgii_reports.return_line"].search([("declaration_id", "=", decl.id)]))
        self.assertTrue(mgr_env["l10n_do_dgii_reports.withholding_summary"].search([("declaration_id", "=", decl.id)]))
        cockpit = mgr_env["l10n_do_dgii_reports.monthly.close"].create(
            {"company_id": self.branch_1.id, "period_year": 2026, "period_month": "7"}
        )
        self.assertEqual(cockpit.anchor_company_id, self.anchor)
        self.assertEqual(cockpit.ir17_state, "ready")

        # Create, write, generate, file, remit, amend, delete, and return-line edits are all refused.
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_dgii_reports.declaration"].create(
                {"company_id": self.anchor.id, "period_year": 2026, "period_month": "6", "declaration_type": "606"}
            )
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_dgii_reports.declaration"].create(
                {"company_id": self.branch_1.id, "period_year": 2026, "period_month": "6", "declaration_type": "606"}
            )

        mgr_decl = mgr_env["l10n_do_dgii_reports.declaration"].browse(decl.id)
        with self.assertRaises(AccessError):
            mgr_decl.write({"dgii_receipt_number": "BLOCKED"})
        with self.assertRaises(AccessError):
            mgr_decl.action_generate()
        with self.assertRaises(AccessError):
            mgr_decl.action_open_file_wizard()
        with self.assertRaises(AccessError):
            mgr_decl._finalize_filing("BLOCKED", date(2026, 8, 10))
        with self.assertRaises(AccessError):
            mgr_decl.action_record_remittance(remitted_on=date(2026, 8, 10))
        with self.assertRaises(AccessError):
            mgr_decl.unlink()

        editable_line = mgr_env["l10n_do_dgii_reports.return_line"].search(
            [("declaration_id", "=", decl.id), ("is_editable", "=", True)],
            limit=1,
        )
        if editable_line:
            with self.assertRaises(AccessError):
                editable_line.write({"amount": 50.0})

        with self.assertRaises(AccessError):
            mgr_env["l10n_do_dgii_reports.declaration.file.wizard"].create(
                {"declaration_id": decl.id, "company_id": self.anchor.id, "dgii_receipt_number": "BLOCKED"}
            )
