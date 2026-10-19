from odoo import Command
from odoo.exceptions import RedirectWarning
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class ExchangeRateTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        dop, cls.usd = cls.env.ref("base.DOP"), cls.env.ref("base.USD")
        dop.active = cls.usd.active = True
        company = cls.env["res.company"].create(
            {"name": "Importadora Nueva", "country_id": cls.env.ref("base.do").id, "currency_id": dop.id}
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.env["res.currency.rate"].sudo().search([("currency_id", "=", cls.usd.id)]).unlink()
        journals = cls.env["account.journal"].search(
            [("company_id", "=", company.id), ("type", "in", ("sale", "purchase"))]
        )
        journals.l10n_latam_use_documents = False
        cls.partner = cls.env["res.partner"].create({"name": "Cliente"})

    def _document(self, move_type="out_invoice"):
        return self.env["account.move"].create(
            {
                "move_type": move_type,
                "partner_id": self.partner.id,
                "invoice_date": "2026-10-15",
                "currency_id": self.usd.id,
                "invoice_line_ids": [
                    Command.create({"name": "Servicio", "quantity": 1, "price_unit": 100, "tax_ids": []})
                ],
            }
        )

    def _rate(self, date, pesos):
        return self.env["res.currency.rate"].create(
            {"currency_id": self.usd.id, "company_id": self.env.company.id, "name": date, "inverse_company_rate": pesos}
        )

    def test_a_document_without_a_rate_is_refused_until_its_rate_is_registered(self):
        invoice = self._document()
        self.assertEqual(invoice.invoice_currency_rate, 1)
        with self.assertRaisesRegex(RedirectWarning, "no USD exchange rate for 10/15/2026") as refusal:
            invoice.action_post()
        action = refusal.exception.args[1]
        self.assertEqual(action["res_model"], "res.currency.rate")

        with Form(self.env[action["res_model"]].with_context(**action["context"])) as form:
            form.inverse_company_rate = 61.25
        self.assertEqual((form.record.currency_id, str(form.record.name)), (self.usd, "2026-10-15"))
        invoice.action_post()

        self.assertAlmostEqual(invoice.amount_total_signed, 6125)

    def test_every_kind_of_foreign_document_needs_a_rate(self):
        for move_type in ("out_invoice", "out_refund", "in_invoice", "in_refund", "out_receipt", "in_receipt"):
            with self.subTest(move_type=move_type), self.assertRaises(RedirectWarning):
                self._document(move_type).action_post()

    def test_a_later_rate_does_not_count(self):
        self._rate("2026-10-16", 61.25)
        invoice = self._document()
        # Odoo would book the invoice at the first rate it has, from a day after the invoice.
        self.assertAlmostEqual(1 / invoice.invoice_currency_rate, 61.25)
        with self.assertRaises(RedirectWarning):
            invoice.action_post()

    def test_a_rate_on_the_invoice_date_counts(self):
        self._rate("2026-10-15", 61.25)
        invoice = self._document()
        invoice.action_post()
        self.assertAlmostEqual(invoice.amount_total_signed, 6125)

    def test_a_rate_typed_on_the_document_counts_unless_it_is_one(self):
        invoice = self._document()
        invoice.invoice_currency_rate = 1 / 60.5
        invoice.action_post()
        self.assertAlmostEqual(invoice.amount_total_signed, 6050)

        self._rate("2026-10-16", 61.25)
        invoice = self._document()
        invoice.invoice_currency_rate = 1
        with self.assertRaises(RedirectWarning):
            invoice.action_post()
