from datetime import date

from odoo import Command
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import date_utils


@tagged("post_install", "-at_install")
class Report606Tests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Ferretería 606",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        company.vat = "131793916"
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.chart = cls.env["account.chart.template"].with_company(company)
        cls.env["account.journal"].search([("company_id", "=", company.id)]).l10n_latam_use_documents = False
        cls.bank = cls.env["account.journal"].search([("company_id", "=", company.id), ("type", "=", "bank")], limit=1)
        cls.supplier = cls.env["res.partner"].create(
            {"name": "Consultora", "vat": "101850043", "is_company": True, "country_id": cls.env.ref("base.do").id}
        )
        cls.foreign_supplier = cls.env["res.partner"].create(
            {"name": "Cloud Vendor LLC", "is_company": True, "country_id": cls.env.ref("base.us").id}
        )

    def _bill(self, date, ncf, taxes, partner=None, payment_type=False):
        vals = {
            "move_type": "in_invoice",
            "partner_id": (partner or self.supplier).id,
            "invoice_date": date,
            "ref": ncf,
            "invoice_line_ids": [
                Command.create(
                    {"name": "Consultoría", "quantity": 1, "price_unit": 1000, "tax_ids": [Command.set(taxes.ids)]}
                )
            ],
        }
        if payment_type:
            vals["l10n_do_payment_type"] = payment_type
        bill = self.env["account.move"].create(vals)
        bill.action_post()
        return bill

    def _pay(self, bills, date, journal):
        register = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=bills.ids)
            .create({"payment_date": date, "journal_id": journal.id, "group_payment": True})
        )
        with Form(register) as form:
            if register.withholding_line_ids:
                form.withhold = "withhold_pay"
        register.action_create_payments()

    def _606(self, month):
        date_from, date_to = date_utils.get_month(date(2026, int(month), 1))
        options = {"date": {"date_from": date_from.isoformat(), "date_to": date_to.isoformat()}}
        content = self.env["account.journal.report.handler"].l10n_do_export_606_to_txt(options)["file_content"]
        return {row[3]: row for row in (line.split("|") for line in content.decode().split("\r\n")[1:]) if len(row) > 3}

    def test_a_bill_withheld_at_payment_is_re_sent_in_the_month_of_the_payment(self):
        withheld = (
            self.chart.ref("tax_18_purch_serv")
            | self.chart.ref("ret_30_tax_moral")
            | self.chart.ref("ret_3_income_person")
        )
        september = self._bill("2026-09-20", "B0100000001", withheld)
        october = self._bill("2026-10-02", "B0100000002", withheld)
        unwithheld = self._bill("2026-10-03", "B0100000003", self.chart.ref("tax_18_purch_serv"))
        self._pay(september | october, "2026-10-05", self.bank)
        cash = self.env["account.journal"].create({"name": "Caja chica", "type": "cash", "code": "CCH"})
        self._pay(unwithheld, "2026-10-06", cash)

        # Fields 7, 12, 17, 18, and 23: payment date, ITBIS withheld, ISR type, ISR withheld, and payment type.
        def withholding(row):
            return [row[i] for i in (6, 11, 16, 17, 22)]

        sent = self._606("09")["B0100000001"]
        # Credit purchase paid in October must keep payment_date blank in September's 606.
        self.assertEqual([sent[i] for i in (6, 11, 16, 17, 22)], ["", "", "", "", "04"])
        rows = self._606("10")
        self.assertEqual(set(rows), {"B0100000001", "B0100000002", "B0100000003"})
        self.assertEqual(withholding(rows["B0100000001"]), ["20261005", "54.00", "02", "30.00", "02"])
        self.assertEqual(withholding(rows["B0100000002"]), ["20261005", "54.00", "02", "30.00", "02"])
        self.assertEqual(withholding(rows["B0100000003"]), ["20261006", "", "", "", "01"])
        self.assertEqual(rows["B0100000001"][:11], sent[:6] + ["20261005"] + sent[7:11])

    def test_foreign_b17_and_e47_bills_report_own_rnc_without_isr_and_exclude_other_foreign_bills(self):
        remittance_isr = self.chart.ref("ret_27_income_remittance")
        e47_bill = self._bill("2026-09-10", "E470000000001", remittance_isr, partner=self.foreign_supplier)
        b17_bill = self._bill("2026-09-12", "B1700000001", remittance_isr, partner=self.foreign_supplier)
        # Ordinary non-B17/E47 foreign bill must remain excluded from the 606.
        self._bill("2026-09-14", "INV-US-999", self.env["account.tax"], partner=self.foreign_supplier)

        # Pay E47 in September (same month) and B17 in October (later month) with 27% ISR withholding.
        self._pay(e47_bill, "2026-09-15", self.bank)
        self._pay(b17_bill, "2026-10-05", self.bank)

        sep_rows = self._606("09")
        self.assertEqual(set(sep_rows), {"E470000000001", "B1700000001"})

        e47_row = sep_rows["E470000000001"]
        self.assertEqual(e47_row[0], "131793916")
        self.assertEqual(e47_row[1], "1")
        self.assertEqual(e47_row[6], "20260915")
        self.assertEqual(e47_row[9], "1000.00")
        self.assertEqual((e47_row[16], e47_row[17]), ("", ""))
        self.assertEqual(e47_row[22], "02")

        b17_row = sep_rows["B1700000001"]
        self.assertEqual(b17_row[0], "131793916")
        self.assertEqual(b17_row[1], "1")
        # Paid in October -> September row keeps payment_date blank and payment type 04 (credit).
        self.assertEqual(b17_row[6], "")
        self.assertEqual((b17_row[16], b17_row[17]), ("", ""))
        self.assertEqual(b17_row[22], "04")

        # October 606 must NOT re-send B17 for later-month 27% ISR withholding (reported on 609 instead).
        oct_rows = self._606("10")
        self.assertEqual(set(oct_rows), set())
