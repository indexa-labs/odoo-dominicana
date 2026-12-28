from datetime import date

from lxml import etree
from odoo import Command
from odoo.exceptions import RedirectWarning, UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes

from ..models import account_journal
from .common import record_ecf_only_date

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
        record_ecf_only_date(cls.company)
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
        # The same short window as the setup page's company details.
        add_rnc = missing_rnc.exception.args[1]
        self.assertEqual((add_rnc["res_model"], add_rnc["res_id"]), ("res.company", self.company.id))
        self.assertEqual(add_rnc["views"], [(self.env.ref("account.res_company_form_view_onboarding").id, "form")])

        self.company.vat = RNC
        with self.assertRaises(RedirectWarning) as missing_authorization:
            invoice.action_post()
        action, button = missing_authorization.exception.args[1:3]
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        self.assertEqual(action["context"]["default_document_type_id"], b01.id)
        # The same dialog as the setup page's Add NCFs.
        self.assertEqual(button, "Add NCFs")
        self.assertEqual(
            (action["views"], action["target"]),
            ([(self.env.ref("l10n_do_fiscal.view_ncf_authorization_setup_form").id, "form")], "new"),
        )
        # Checking whether a document can be numbered refuses it exactly as numbering it does.
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"]
        with self.assertRaises(RedirectWarning) as check_refusal:
            authorizations._l10n_do_fiscal_check_numbering(self.company, b01, invoice.invoice_date)
        self.assertEqual(check_refusal.exception.args[0], missing_authorization.exception.args[0])

        with Form(self.env[action["res_model"]].with_context(**action["context"])) as form:
            form.sequence_start = 1
            form.sequence_end = 500
            form.authorized_on = "2026-10-01"
            form.valid_through = "2027-12-31"
            form.authority_reference = "DGII-2026-0001"
            form.evidence_file = BinaryBytes(b"%PDF-1.4", filename="autorizacion-b01.pdf")
        authorization = form.record
        self.assertEqual(authorization.display_name, "B01 · 1–500")
        self.assertEqual(authorization.evidence_file.filename, "autorizacion-b01.pdf")
        # The dialog saves and activates the range together.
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

    def test_b02_and_b04_authorizations_keep_valid_through(self):
        self.company.vat = RNC
        for xmlid in ("b02_ncf", "b04_ncf"):
            with self.subTest(document_type=xmlid):
                with Form(self.env["l10n_do_fiscal.ncf.authorization"]) as form:
                    form.document_type_id = self.env.ref("l10n_do_fiscal.b01_ncf")
                    form.sequence_start = 1
                    form.sequence_end = 500
                    form.authorized_on = "2026-10-01"
                    form.valid_through = "2027-12-31"
                    form.document_type_id = self.env.ref(f"l10n_do_fiscal.{xmlid}")
                    self.assertEqual(form.valid_through, "2027-12-31")
                self.assertEqual(form.record.valid_through, date(2027, 12, 31))

    def test_move_form_exposes_void_fiscal_number_button_for_managers(self):
        arch = etree.fromstring(self.env["account.move"].get_view(self.env.ref("account.view_move_form").id)["arch"])
        action_id = str(self.env.ref("l10n_do_fiscal.action_ncf_annulment").id)
        buttons = arch.xpath(f"//header//button[@name='{action_id}']")
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].get("string"), "Void Fiscal Number")
        self.assertEqual(len(arch.xpath("//div[@name='l10n_do_fiscal_ncf_annulled_banner']")), 1)
        self.assertTrue(arch.xpath("//widget[@name='web_ribbon'][@title='Voided']"))
        self.assertFalse(arch.xpath("//field[@name='l10n_do_fiscal_ncf_state'][@widget='badge']"))
        cancel_fields = arch.xpath("//field[@name='l10n_do_fiscal_cancellation_type']")
        self.assertEqual(len(cancel_fields), 1)
        self.assertIn("l10n_do_fiscal_ncf_number_ids", cancel_fields[0].get("invisible") or "")
        self.assertEqual(
            self.env["account.move"]._fields["l10n_do_fiscal_ncf_state"].string,
            "Fiscal Number Status",
        )

    def test_voided_invoice_hides_send_button_and_blocks_credit_and_debit_notes(self):
        self.company.vat = RNC
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": b01.id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-10-01",
                "valid_through": "2027-12-31",
            }
        )
        auth.action_activate()
        invoice = self._invoice()
        invoice.action_post()
        self.assertTrue(invoice.display_send_button)

        wizard = self.env["l10n_do_fiscal.ncf.annulment"].create(
            {
                "mode": "invoice",
                "move_id": invoice.id,
                "annulled_on": date(2026, 10, 18),
                "annulment_reason": "04",
            }
        )
        wizard.action_annul()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.l10n_do_fiscal_ncf_state, "annulled")
        self.assertEqual(invoice.l10n_do_fiscal_ncf_annulled_on, date(2026, 10, 18))
        self.assertFalse(invoice.display_send_button)

        # S2: neither a credit note nor a debit note may post against a voided invoice.
        credit_note = invoice._reverse_moves(
            [{"l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b04_ncf").id}]
        )
        with self.assertRaisesRegex(UserError, "fiscal number was voided"):
            credit_note.action_post()
        debit_note = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": invoice.partner_id.id,
                "debit_origin_id": invoice.id,
                "invoice_date": date(2026, 10, 19),
                "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 100})],
            }
        )
        with self.assertRaisesRegex(UserError, "fiscal number was voided"):
            debit_note.action_post()

        # F2: the void offsetting entry cannot be reversed or directly cancelled.
        void_move = invoice.l10n_do_fiscal_ncf_number_id.void_move_id
        self.assertTrue(void_move)
        with self.assertRaisesRegex(UserError, "cannot be reversed"):
            void_move._reverse_moves()
        with self.assertRaisesRegex(UserError, "cannot be changed to draft or cancelled"):
            void_move.write({"state": "cancel"})

    def test_registering_a_used_range_without_evidence_numbers_the_invoice_from_it(self):
        self.company.vat = RNC
        invoice = self._invoice()
        with self.assertRaises(RedirectWarning) as missing_authorization:
            invoice.action_post()
        action = missing_authorization.exception.args[1]
        with Form(self.env[action["res_model"]].with_context(**action["context"])) as form:
            form.sequence_start = 1
            form.sequence_end = 500
            form.authorized_on = "2026-10-01"
            form.valid_through = "2027-12-31"
            form.starting_number = 121
            self.assertEqual(form.next_ncf, "B0100000121")
        authorization = form.record
        self.assertEqual((authorization.state, invoice.state), ("active", "draft"))
        self.assertFalse(authorization.evidence_file)
        self.assertFalse(authorization.authority_reference)
        self.assertEqual(authorization.next_number, 121)
        invoice.action_post()
        self.assertEqual(invoice._l10n_do_get_ncf(), "B0100000121")
        self.assertEqual(authorization.next_number, 122)

    def test_the_journal_setup_opens_dominican_configuration(self):
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "sale")], limit=1
        )
        step = account_journal.AccountJournal._get_onboarding_action_data(journal)
        self.assertEqual(step["title"], "Set Up Your Company")
        self.assertEqual(
            (step["action"]["res_model"], step["action"]["target"], step["action"]["path"]),
            ("l10n_do_fiscal.setup.checklist", "current", "dominican-setup"),
        )
        self.assertEqual(
            self.env["l10n_do_fiscal.setup.checklist"].browse(step["action"]["res_id"]).company_id,
            self.company,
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
        authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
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
