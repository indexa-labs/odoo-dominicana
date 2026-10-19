from datetime import date

from odoo import Command
from odoo.exceptions import RedirectWarning, UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes

from ..models import account_journal

RNC = "131793916"
BUYER_RNC = "101850043"


@tagged("post_install", "-at_install")
class FirstInvoiceTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Colmado Nuevo",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.service = cls.env["product.product"].create({"name": "Consultoría", "type": "service"})

    def _invoice(self):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.env["res.partner"].create({"name": "Cliente", "vat": BUYER_RNC}).id,
                "invoice_date": "2026-10-17",
                "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 1000})],
            }
        )

    def test_a_first_b01_leads_to_the_rnc_then_to_the_authorization_it_needs(self):
        invoice = self._invoice()
        with self.assertRaises(RedirectWarning) as missing_rnc:
            invoice.action_post()
        self.assertEqual(missing_rnc.exception.args[1]["res_model"], "res.company")

        self.company.vat = RNC
        with self.assertRaises(RedirectWarning) as missing_authorization:
            invoice.action_post()
        action = missing_authorization.exception.args[1]
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        self.assertEqual(action["context"]["default_document_type_id"], b01.id)
        # Checking whether a document can be numbered refuses it exactly as numbering it does.
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"]
        with self.assertRaises(RedirectWarning) as check_refusal:
            authorizations._l10n_do_fiscal_check_numbering(self.company, b01, invoice.invoice_date)
        self.assertEqual(check_refusal.exception.args, missing_authorization.exception.args)

        with Form(self.env[action["res_model"]].with_context(**action["context"])) as form:
            form.sequence_start = 1
            form.sequence_end = 500
            form.authorized_on = "2026-10-01"
            form.valid_through = "2027-12-31"
            form.authority_reference = "DGII-2026-0001"
            form.evidence_file = BinaryBytes(b"%PDF-1.4", filename="autorizacion-b01.pdf")
        authorization = form.record
        self.assertEqual(authorization.display_name, "B01 · 1–500")
        self.assertEqual(authorization.evidence_attachment_id.name, "autorizacion-b01.pdf")
        authorization.action_activate()
        authorizations._l10n_do_fiscal_check_numbering(self.company, b01, invoice.invoice_date)
        self.assertEqual((authorization.next_number, authorization.state), (1, "active"))
        invoice.action_post()
        self.assertEqual(invoice._l10n_do_get_ncf(), "B0100000001")
        with self.assertRaisesRegex(RedirectWarning, "B01 authorization has expired"):
            authorizations._l10n_do_fiscal_check_numbering(self.company, b01, date(2028, 1, 1))
        self.assertEqual((authorization.next_number, authorization.state), (2, "active"))
        self.assertFalse(invoice.show_reset_to_draft_button)

        html = self.env["ir.actions.report"]._render_qweb_html("account.account_invoices", invoice.ids)[0].decode()
        self.assertIn("B01 00000001", html)
        self.assertRegex(html, r"Valid Through</strong>\s*<div[^>]*>12/31/2027</div>")
        # The issuer's name is printed even when the company has no logo.
        self.assertRegex(html, r'name="l10n_do_fiscal_issuer"[^>]*>\s*<strong[^>]*>Colmado Nuevo</strong>')

    def test_the_e_invoicing_step_links_to_an_e_cf_add_on(self):
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "sale")], limit=1
        )
        # An installed e-CF add-on replaces the step, so ask for this add-on's own.
        step = account_journal.AccountJournal._get_onboarding_action_data(journal)
        self.assertEqual(
            step,
            {
                "title": "Activate E-Invoicing",
                "action": {"type": "ir.actions.act_url", "url": account_journal.ECF_APP_URL, "target": "new"},
            },
        )

    def test_an_authorization_numbers_only_within_its_range_dates_and_database(self):
        self.company.vat = RNC
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"]
        authorization = authorizations.create(
            {
                "company_id": self.company.id,
                "document_type_id": b01.id,
                "sequence_start": 1,
                "sequence_end": 1,
                "authorized_on": "2026-10-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-2026-0002",
            }
        )
        authorization.evidence_attachment_id = self.env["ir.attachment"].create(
            {"name": "dgii.pdf", "raw": b"%PDF", "res_model": authorization._name, "res_id": authorization.id}
        )
        authorization.action_activate()

        with self.assertRaises(RedirectWarning) as expired_reservation:
            authorizations._l10n_do_fiscal_reserve_next_number(self.company, b01, date(2028, 1, 1))
        self.assertIn("B01 authorization has expired", expired_reservation.exception.args[0])
        with self.assertRaises(RedirectWarning) as expired_check:
            authorizations._l10n_do_fiscal_check_numbering(self.company, b01, date(2028, 1, 1))
        self.assertEqual(expired_check.exception.args, expired_reservation.exception.args)

        parameters = self.env["ir.config_parameter"].sudo()
        database_uuid = parameters.get_str("database.uuid")
        parameters.set_str("database.uuid", "restored-copy")
        for numbering in (
            authorizations._l10n_do_fiscal_reserve_next_number,
            authorizations._l10n_do_fiscal_check_numbering,
        ):
            with self.assertRaisesRegex(UserError, "different copy of the Odoo database"):
                numbering(self.company, b01, date(2026, 10, 17))
        parameters.set_str("database.uuid", database_uuid)
        self.assertEqual((authorization.next_number, authorization.state), (1, "active"))

        self._invoice().action_post()
        self.assertEqual((authorization.next_number, authorization.state), (2, "exhausted"))
        with self.assertRaisesRegex(RedirectWarning, "No active B01 authorization"):
            self._invoice().action_post()
