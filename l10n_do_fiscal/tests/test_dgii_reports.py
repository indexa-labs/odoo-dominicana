from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form
from odoo.tests.common import HttpCase, new_test_user, tagged

RNC = "131793916"
BUYER_RNC = "101850043"
BUYER_CEDULA = "00113918205"

# The 23 fields of a 607 detail line, in file order.
COLUMNS = (
    "buyer id,id type,ncf,modified ncf,income type,date,withholding date,amount,itbis,itbis withheld,"
    "itbis perceived,isr withheld,isr perceived,isc,other taxes,tip,cash,bank,card,credit,gift,swap,other form"
).split(",")


def row(**values):
    """A 607 detail line from the named fields; the others stay empty."""
    names = {name.replace(" ", "_"): name for name in COLUMNS}
    unknown = set(values) - set(names)
    assert not unknown, unknown
    return "|".join(values.get(name.replace(" ", "_"), "") for name in COLUMNS)


@tagged("post_install", "-at_install")
class DgiiReportTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        dop, usd = cls.env.ref("base.DOP"), cls.env.ref("base.USD")
        dop.active = usd.active = True
        company = cls.env["res.company"].create(
            {"name": "Ferretería Reportada", "country_id": cls.env.ref("base.do").id, "currency_id": dop.id}
        )
        company.vat = RNC
        cls.manager = new_test_user(
            cls.env,
            login="dgii_manager",
            groups="account.group_account_manager",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        company._l10n_do_fiscal_enable_journal_documents()
        company._l10n_do_fiscal_ensure_final_consumer()
        cls.itbis = cls.env["account.chart.template"].with_company(cls.company).ref("tax_18_sale")
        cls.env["res.currency.rate"].create(
            {"currency_id": usd.id, "company_id": company.id, "name": "2026-01-01", "rate": 1 / 60}
        )
        for xmlid, valid_through in (("b01_ncf", "2099-12-31"), ("b02_ncf", False), ("b04_ncf", False)):
            authorization = cls.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": company.id,
                    "document_type_id": cls.env.ref(f"l10n_do_fiscal.{xmlid}").id,
                    "sequence_start": 1,
                    "sequence_end": 100,
                    "authorized_on": "2020-01-01",
                    "valid_through": valid_through,
                    "authority_reference": "DGII-TEST",
                }
            )
            authorization.evidence_attachment_id = cls.env["ir.attachment"].create(
                {"name": "dgii.pdf", "raw": b"%PDF", "res_model": authorization._name, "res_id": authorization.id}
            )
            authorization.action_activate()
        cls.company_buyer = cls.env["res.partner"].create({"name": "Cliente con RNC", "vat": BUYER_RNC})
        cls.person_buyer = cls.env["res.partner"].create({"name": "Cliente con cédula", "vat": BUYER_CEDULA})
        cls.cash = cls.env["account.journal"].create(
            {"name": "Caja", "type": "cash", "code": "CAJA", "company_id": company.id}
        )
        cls.bank = cls.env["account.journal"].create(
            {"name": "Banco", "type": "bank", "code": "BANC", "company_id": company.id}
        )

    def _invoice(self, partner=None, price=1000, date="2026-09-05", document="b01_ncf", currency=None, taxes=True):
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": (partner or self.company_buyer).id,
                "invoice_date": date,
                "l10n_latam_document_type_id": self.env.ref(f"l10n_do_fiscal.{document}").id,
                "currency_id": (currency or self.company.currency_id).id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Servicio",
                            "quantity": 1,
                            "price_unit": price,
                            "tax_ids": self.itbis.ids if taxes else [],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        return invoice

    def _credit_note(self, invoice, date="2026-09-20"):
        wizard = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"journal_id": invoice.journal_id.id, "reason": "Devolución", "date": date})
        )
        note = self.env["account.move"].browse(wizard.refund_moves()["res_id"])
        note.action_post()
        return note

    def _pay(self, invoice, amount, journal, date):
        self.env["account.payment.register"].with_context(active_model="account.move", active_ids=invoice.ids).create(
            {"amount": amount, "journal_id": journal.id, "payment_date": date}
        )._create_payments()

    def _report(self, report_type="607", month="9", **values):
        wizard = (
            self.env["l10n_do_fiscal.dgii.report"]
            .with_user(self.manager)
            .create({"report_type": report_type, "month": month, "year": 2026, **values})
        )
        action = wizard.action_download()
        self.assertEqual(action["type"], "ir.actions.act_url")
        self.assertIn(f"DGII_F_{report_type}_{RNC}_2026{int(month):02d}.TXT", wizard.file_name)
        return wizard.file_data.content.decode()

    def test_a_taxable_invoice_is_reported_as_a_credit_sale(self):
        self._invoice()

        content = self._report()

        credit_sale = row(
            buyer_id=BUYER_RNC,
            id_type="1",
            ncf="B0100000001",
            income_type="1",
            date="20260905",
            amount="1000.00",
            itbis="180.00",
            credit="1180.00",
        )
        self.assertEqual(content, f"607|{RNC}|202609|1\r\n{credit_sale}")

    def test_a_foreign_currency_invoice_is_reported_in_pesos(self):
        self._invoice(price=100, currency=self.env.ref("base.USD"))

        self.assertEqual(
            self._report().splitlines()[1],
            row(
                buyer_id=BUYER_RNC,
                id_type="1",
                ncf="B0100000001",
                income_type="1",
                date="20260905",
                amount="6000.00",
                itbis="1080.00",
                credit="7080.00",
            ),
        )

    def test_a_credit_note_names_the_invoice_it_modifies_and_settles_it(self):
        invoice = self._invoice(partner=self.person_buyer)
        self._credit_note(invoice)  # It settles the whole invoice, which no payment form describes.

        self.assertEqual(
            self._report().splitlines()[1:],
            [
                row(
                    buyer_id=BUYER_CEDULA,
                    id_type="2",
                    ncf="B0100000001",
                    income_type="1",
                    date="20260905",
                    amount="1000.00",
                    itbis="180.00",
                    other_form="1180.00",
                ),
                row(
                    buyer_id=BUYER_CEDULA,
                    id_type="2",
                    ncf="B0400000001",
                    modified_ncf="B0100000001",
                    income_type="1",
                    date="20260920",
                    amount="1000.00",
                    itbis="180.00",
                ),
            ],
        )

    def test_a_consumer_invoice_is_listed_only_from_250000_with_its_buyer(self):
        final_consumer = self.company.l10n_do_final_consumer_partner_id
        small = self._invoice(partner=final_consumer, price=1000, document="b02_ncf")
        self._invoice(partner=self.person_buyer, price=250000, taxes=False, document="b02_ncf")
        self._credit_note(small)

        wizard = (
            self.env["l10n_do_fiscal.dgii.report"]
            .with_user(self.manager)
            .create({"report_type": "607", "month": "9", "year": 2026})
        )
        self.assertEqual((wizard.consumer_count, wizard.consumer_amount), (2, 251000.0))
        # The small sale is only in the Oficina Virtual summary; its credit note is listed without a buyer.
        self.assertEqual(
            self._report().splitlines()[1:],
            [
                row(
                    buyer_id=BUYER_CEDULA,
                    id_type="2",
                    ncf="B0200000002",
                    income_type="1",
                    date="20260905",
                    amount="250000.00",
                    itbis="0.00",
                    credit="250000.00",
                ),
                row(
                    ncf="B0400000001",
                    modified_ncf="B0200000001",
                    income_type="1",
                    date="20260920",
                    amount="1000.00",
                    itbis="180.00",
                ),
            ],
        )

    def test_payments_up_to_the_end_of_the_month_split_the_sale_by_form(self):
        paid = self._invoice()
        self._pay(paid, 500, self.cash, "2026-09-10")
        self._pay(paid, 300, self.bank, "2026-09-30")
        self._pay(paid, 80, self.bank, "2026-10-02")
        settled = self._invoice(price=100)
        self._pay(settled, 118, self.bank, "2026-09-12")

        lines = self._report().splitlines()[1:]

        self.assertEqual(
            lines,
            [
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf="B0100000001",
                    income_type="1",
                    date="20260905",
                    amount="1000.00",
                    itbis="180.00",
                    cash="500.00",
                    bank="300.00",
                    credit="380.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf="B0100000002",
                    income_type="1",
                    date="20260905",
                    amount="100.00",
                    itbis="18.00",
                    bank="118.00",
                ),
            ],
        )

    def test_a_payment_into_a_card_journal_is_reported_as_card(self):
        card = self.env["account.journal"].create(
            {"name": "Tarjetas", "type": "bank", "code": "TARJ", "l10n_do_payment_form": "card"}
        )
        self._pay(self._invoice(price=100), 118, card, "2026-09-12")
        [line] = self._report().splitlines()[1:]
        self.assertEqual(
            line,
            row(
                buyer_id=BUYER_RNC,
                id_type="1",
                ncf="B0100000001",
                income_type="1",
                date="20260905",
                amount="100.00",
                itbis="18.00",
                card="118.00",
            ),
        )

    def test_what_the_customer_withholds_at_payment_is_reported_with_its_date(self):
        # The chart's withholding on sales is recognized by its tax group, as a sale withholding has no classification.
        withholding = self.env["account.chart.template"].with_company(self.company).ref("ret_100_tax_person_sale")
        withholding.is_withholding_tax = True
        self.bank.inbound_payment_method_line_ids.payment_account_id = self.bank.default_account_id
        invoice = self._invoice()
        register = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({})
        )
        with Form(register) as form:
            form.journal_id = self.bank
            form.payment_date = "2026-09-20"
            form.withhold = "withhold_pay"
            with form.withholding_line_ids.new() as line:
                line.tax_id = withholding
                line.base_amount = 1000
        register._create_payments()

        self.assertEqual(
            self._report().splitlines()[1],
            row(
                buyer_id=BUYER_RNC,
                id_type="1",
                ncf="B0100000001",
                income_type="1",
                date="20260905",
                withholding_date="20260920",
                amount="1000.00",
                itbis="180.00",
                itbis_withheld="180.00",
                bank="1000.00",
                other_form="180.00",
            ),
        )

    def test_the_legal_tip_has_its_own_column(self):
        self.itbis |= self.env["account.chart.template"].with_company(self.company).ref("tax_tip_sale")
        self._invoice()

        self.assertEqual(
            self._report().splitlines()[1],
            row(
                buyer_id=BUYER_RNC,
                id_type="1",
                ncf="B0100000001",
                income_type="1",
                date="20260905",
                amount="1000.00",
                itbis="180.00",
                tip="100.00",
                credit="1280.00",
            ),
        )

    def test_a_cancelled_number_is_reported_with_its_reason(self):
        cancelled = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.company_buyer.id,
                "invoice_date": "2026-09-15",
                "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                "l10n_latam_document_number": "B0100000099",
            }
        )
        cancelled.button_cancel()

        with self.assertRaisesRegex(UserError, "B0100000099: choose its cancellation reason"):
            self._report("608")

        cancelled.l10n_do_fiscal_cancellation_type = "04"
        self.assertEqual(self._report("608"), f"608|{RNC}|202609|1\r\nB0100000099|20260915|04")
        self.assertEqual(self._report("608", month="10"), f"608|{RNC}|202610|0")

    def test_electronic_invoices_are_left_out_unless_asked_for(self):
        self._invoice()
        electronic = self._invoice(price=500, date="2026-09-06")
        # Stand in for an e-CF, which Timbro issues: its type, and the e-NCF Timbro gives it.
        self.env.cr.execute(
            "UPDATE account_move SET l10n_latam_document_type_id = %s WHERE id = %s",
            (self.env.ref("l10n_do.ecf_31").id, electronic.id),
        )
        electronic.invalidate_recordset()
        ncf = type(electronic)._l10n_do_get_ncf

        def e_ncf(move):
            return "E310000000001" if move == electronic else ncf(move)

        with patch.object(type(electronic), "_l10n_do_get_ncf", e_ncf):
            self.assertEqual(self._report().splitlines()[0], f"607|{RNC}|202609|1")
            included = self._report(include_electronic=True).splitlines()
        self.assertEqual(included[0], f"607|{RNC}|202609|2")
        self.assertEqual(included[2].split("|")[2], "E310000000001")

    def test_the_download_action_serves_the_file_to_the_browser(self):
        self._invoice()
        wizard = (
            self.env["l10n_do_fiscal.dgii.report"]
            .with_user(self.manager)
            .create({"report_type": "607", "month": "9", "year": 2026})
        )
        url = wizard.action_download()["url"]

        self.authenticate("dgii_manager", "dgii_manager")
        response = self.url_open(url)

        self.assertEqual(response.status_code, 200)
        self.assertIn(f"DGII_F_607_{RNC}_202609.TXT", response.headers["Content-Disposition"])
        self.assertEqual(response.content, wizard.file_data.content)

    def test_only_account_managers_generate_the_reports(self):
        accountant = new_test_user(
            self.env, login="dgii_invoicer", groups="account.group_account_invoice", company_id=self.company.id
        )
        with self.assertRaises(AccessError):
            self.env["l10n_do_fiscal.dgii.report"].with_user(accountant).create({"month": "9", "year": 2026})
