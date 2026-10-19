from odoo import Command
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged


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

    def _bill(self, date, ncf, taxes):
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": self.supplier.id,
                "invoice_date": date,
                "ref": ncf,
                "invoice_line_ids": [
                    Command.create(
                        {"name": "Consultoría", "quantity": 1, "price_unit": 1000, "tax_ids": [Command.set(taxes.ids)]}
                    )
                ],
            }
        )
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
                form.withholding_outstanding_account_id = self.chart.ref("l10n_do_21030201")
        register.action_create_payments()

    def _606(self, month):
        options = {"date": {"date_from": f"2026-{month}-01", "date_to": f"2026-{month}-30"}}
        content = self.env["account.journal.report.handler"].l10n_do_export_606_to_txt(options)["file_content"]
        return {row[3]: row for row in (line.split("|") for line in content.decode().split("\r\n")[1:])}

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
        self.assertEqual([sent[i] for i in (11, 16, 17, 22)], ["", "", "", "04"])
        rows = self._606("10")
        self.assertEqual(set(rows), {"B0100000001", "B0100000002", "B0100000003"})
        self.assertEqual(withholding(rows["B0100000001"]), ["20261005", "54.00", "02", "30.00", "02"])
        self.assertEqual(withholding(rows["B0100000002"]), ["20261005", "54.00", "02", "30.00", "02"])
        self.assertEqual(withholding(rows["B0100000003"]), ["20261006", "", "", "", "01"])
        self.assertEqual(rows["B0100000001"][:11], sent[:6] + ["20261005"] + sent[7:11])
