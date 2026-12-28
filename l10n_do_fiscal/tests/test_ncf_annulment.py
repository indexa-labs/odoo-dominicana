"""Tests for Phase 0 B-series expiry (D2), future-grant guard (D10), and Format 608 annulments (D8)."""

from datetime import date

from freezegun import freeze_time
from odoo import Command
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

RNC = "131793916"
BUYER_RNC = "101850043"


@tagged("post_install", "-at_install")
class NcfExpiryFutureGrantAndAnnulmentTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Ferretería Anulación",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
                "vat": RNC,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.b02 = cls.env.ref("l10n_do_fiscal.b02_ncf")
        cls.b04 = cls.env.ref("l10n_do_fiscal.b04_ncf")
        cls.buyer = cls.env["res.partner"].create({"name": "Cliente Empresarial", "vat": BUYER_RNC})
        cls.consumer = cls.env["res.partner"].create({"name": "Consumidor Final"})
        cls.service = cls.env["product.product"].create({"name": "Servicio", "type": "service"})
        cls.manager = new_test_user(
            cls.env,
            login="do_annul_manager",
            groups="account.group_account_manager",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )
        cls.billing_user = new_test_user(
            cls.env,
            login="do_annul_clerk",
            groups="account.group_account_invoice",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )

    def _authorize(
        self,
        document_type,
        start,
        end,
        *,
        authorized_on="2026-01-01",
        valid_through=False,
        authority_reference="DGII-TEST",
        with_evidence=True,
        activate=True,
    ):
        vals = {
            "company_id": self.company.id,
            "document_type_id": document_type.id,
            "sequence_start": start,
            "sequence_end": end,
            "authorized_on": authorized_on,
            "valid_through": valid_through,
            "authority_reference": authority_reference,
        }
        if with_evidence:
            vals["evidence_file"] = BinaryBytes(b"%PDF-1.4", filename="dgii.pdf")
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(vals)
        if activate:
            auth.action_activate()
        return auth

    def _invoice(self, document_type, invoice_date, partner=None, price=1000):
        default_partner = self.buyer if document_type == self.b01 else self.consumer
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": (partner or default_partner).id,
                "invoice_date": invoice_date,
                "l10n_latam_document_type_id": document_type.id,
                "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": price})],
            }
        )

    # ── D2: B02/B04 expiry & Aviso 20-26 ────────────────────────────────────────

    def test_valid_through_allowed_on_b02_and_b04_with_smart_default(self):
        for document_type in (self.b02, self.b04):
            with self.subTest(prefix=document_type.doc_code_prefix):
                with Form(self.env["l10n_do_fiscal.ncf.authorization"]) as form:
                    form.document_type_id = document_type
                    form.sequence_start = 1
                    form.sequence_end = 50
                    form.authorized_on = "2026-03-15"
                    self.assertEqual(form.valid_through, date(2027, 12, 31))
                    # Changing authorized_on to another year refreshes valid_through automatically.
                    form.authorized_on = "2025-03-15"
                    self.assertEqual(form.valid_through, date(2026, 12, 31))
                    form.authorized_on = "2026-03-15"
                    self.assertEqual(form.valid_through, date(2027, 12, 31))
                auth = form.record
                self.assertEqual(auth.valid_through, date(2027, 12, 31))
                auth.action_activate()
                auths = self.env["l10n_do_fiscal.ncf.authorization"]
                with freeze_time("2027-12-31 16:00:00"):
                    auths._l10n_do_fiscal_check_numbering(self.company, document_type, date(2027, 12, 31))
                with freeze_time("2028-01-01 16:00:00"):
                    with self.assertRaisesRegex(RedirectWarning, "has expired"):
                        auths._l10n_do_fiscal_check_numbering(self.company, document_type, date(2028, 1, 1))

        # Explicitly editing valid_through to a custom date saves that custom date.
        with Form(self.env["l10n_do_fiscal.ncf.authorization"]) as form:
            form.document_type_id = self.b02
            form.sequence_start = 51
            form.sequence_end = 100
            form.authorized_on = "2026-03-15"
            self.assertEqual(form.valid_through, date(2027, 12, 31))
            form.valid_through = "2027-06-30"
        self.assertEqual(form.record.valid_through, date(2027, 6, 30))

        # Explicitly clearing valid_through on a 2025 B02 keeps it blank and triggers Aviso 20-26.
        with Form(self.env["l10n_do_fiscal.ncf.authorization"]) as form:
            form.document_type_id = self.b02
            form.sequence_start = 101
            form.sequence_end = 150
            form.authorized_on = "2025-03-15"
            self.assertEqual(form.valid_through, date(2026, 12, 31))
            form.valid_through = False
        self.assertFalse(form.record.valid_through)
        self.assertTrue(form.record.aviso_20_26_applies)

    def test_2025_b02_lapses_on_2027_01_01_and_active_range_can_be_extended_via_override_wizard(self):
        auths = self.env["l10n_do_fiscal.ncf.authorization"]
        b02_2025 = self._authorize(self.b02, 1, 50, authorized_on="2025-04-10", valid_through=False)
        self.assertEqual(b02_2025.effective_valid_through, date(2026, 12, 31))
        self.assertTrue(b02_2025.aviso_20_26_applies)

        with freeze_time("2026-12-31 16:00:00"):
            inv = self._invoice(self.b02, date(2026, 12, 31))
            inv.action_post()
            self.assertEqual(inv._l10n_do_get_ncf(), "B0200000001")

        with freeze_time("2027-01-01 16:00:00"):
            with self.assertRaisesRegex(RedirectWarning, "B02 authorization has expired"):
                self._invoice(self.b02, date(2027, 1, 1)).action_post()
            self.assertEqual(b02_2025.next_number, 2)

            # Non-manager cannot open or apply the expiry override.
            with self.assertRaises(AccessError):
                b02_2025.with_user(self.billing_user).action_open_expiry_override()

            # Manager records a documented DGII expiry override on the SAME active range.
            action = b02_2025.with_user(self.manager).action_open_expiry_override()
            self.assertEqual(action["res_model"], "l10n_do_fiscal.ncf.expiry.override")
            # Shortening an active range via override is refused (F4).
            shorten_wizard = (
                self.env["l10n_do_fiscal.ncf.expiry.override"]
                .with_user(self.manager)
                .with_context(**action["context"])
                .create(
                    {
                        "new_valid_through": date(2026, 6, 30),
                        "authority_reference": "DGII-SHORT",
                        "evidence_file": BinaryBytes(b"%PDF-1.4\nshort\n", filename="short.pdf"),
                    }
                )
            )
            with self.assertRaisesRegex(ValidationError, "earlier than the current expiry date"):
                shorten_wizard.action_apply()

            pdf_bytes = b"%PDF-1.4\n%DGII override extension 2027\n%%EOF\n"
            wizard = (
                self.env["l10n_do_fiscal.ncf.expiry.override"]
                .with_user(self.manager)
                .with_context(**action["context"])
                .create(
                    {
                        "new_valid_through": date(2027, 12, 31),
                        "authority_reference": "DGII-EXT-2027",
                        "evidence_file": BinaryBytes(pdf_bytes, filename="extension.pdf"),
                    }
                )
            )
            wizard.action_apply()

            self.assertEqual(b02_2025.valid_through, date(2027, 12, 31))
            self.assertEqual(b02_2025.effective_valid_through, date(2027, 12, 31))
            self.assertFalse(b02_2025.aviso_20_26_applies)
            latest_message = b02_2025.message_ids[0]
            self.assertIn("DGII-TEST", latest_message.body)
            self.assertIn("DGII-EXT-2027", latest_message.body)
            # N1: Chatter attachment preserves uploaded PDF bytes byte-for-byte.
            self.assertEqual(len(latest_message.attachment_ids), 1)
            raw = latest_message.attachment_ids.raw
            self.assertEqual(raw.content if hasattr(raw, "content") else bytes(raw), pdf_bytes)

            auths._l10n_do_fiscal_check_numbering(self.company, self.b02, date(2027, 1, 1))
            inv_2027 = self._invoice(self.b02, date(2027, 1, 1))
            inv_2027.action_post()
            self.assertEqual(inv_2027._l10n_do_get_ncf(), "B0200000002")

    def test_blank_b02_from_2024_and_2026_follows_two_calendar_year_expiry_without_aviso_banner(self):
        b02_2024 = self._authorize(self.b02, 1, 20, authorized_on="2024-06-01", valid_through=False)
        self.assertEqual(b02_2024.effective_valid_through, date(2025, 12, 31))
        self.assertFalse(b02_2024.aviso_20_26_applies)
        with freeze_time("2026-01-01 16:00:00"):
            with self.assertRaisesRegex(RedirectWarning, "B02 authorization has expired"):
                self._invoice(self.b02, date(2026, 1, 1)).action_post()
        b02_2024.action_suspend()

        b02_2026 = self._authorize(self.b02, 21, 40, authorized_on="2026-06-01", valid_through=False)
        self.assertEqual(b02_2026.effective_valid_through, date(2027, 12, 31))
        self.assertFalse(b02_2026.aviso_20_26_applies)
        with freeze_time("2028-01-01 16:00:00"):
            with self.assertRaisesRegex(RedirectWarning, "B02 authorization has expired"):
                self._invoice(self.b02, date(2028, 1, 1)).action_post()

    def test_valid_through_preceding_authorized_on_rejected_for_b02(self):
        with self.assertRaises(ValidationError):
            self._authorize(self.b02, 1, 10, authorized_on="2026-06-01", valid_through="2026-05-31", activate=False)

    # ── D10: Future-grant guard & NG 06-2018 citation ───────────────────────────

    def test_backdated_invoice_cannot_consume_future_authorization(self):
        auth = self._authorize(self.b01, 1, 20, authorized_on="2026-06-15", valid_through="2027-12-31")
        with freeze_time("2026-06-20 16:00:00"):
            backdated = self._invoice(self.b01, date(2026, 6, 10))
            with self.assertRaisesRegex(RedirectWarning, "granted on 06/15/2026"):
                backdated.action_post()
            self.assertEqual((backdated.state, auth.next_number), ("draft", 1))

            # An invoice dated on authorized_on succeeds.
            valid_inv = self._invoice(self.b01, date(2026, 6, 15))
            valid_inv.action_post()
            self.assertEqual(valid_inv._l10n_do_get_ncf(), "B0100000001")

    def test_ng_06_2018_citation_references_articles_6_and_7c(self):
        help_text = self.env["l10n_do_fiscal.ncf.authorization"]._fields["valid_through"].help
        self.assertIn("articles 6 and 7(c)", help_text)
        self.assertNotIn("article 9", help_text)

    # ── D8: Format 608 annulment dispositions & manager wizard ──────────────────

    def test_void_posted_b_series_invoice_preserves_immutability_and_posts_offsetting_entry(self):
        b01_auth = self._authorize(self.b01, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        b04_auth = self._authorize(self.b04, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        with freeze_time("2026-10-16 16:00:00"):
            invoice = self._invoice(self.b01, date(2026, 10, 15))
            invoice.action_post()
            ncf_number = invoice.l10n_do_fiscal_ncf_number_id
            self.assertEqual((ncf_number.state, ncf_number.fiscal_number), ("assigned", "B0100000001"))

            # Billing clerk without manager rights cannot void.
            with self.assertRaises(AccessError):
                ncf_number.with_user(self.billing_user)._l10n_do_fiscal_annul(date(2026, 10, 16), "04")

            wizard = (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_user(self.manager)
                .with_context(active_model="account.move", active_id=invoice.id)
                .create({"annulled_on": date(2026, 10, 16), "annulment_reason": "04"})
            )
            self.assertEqual((wizard.mode, wizard.move_id, wizard.fiscal_number), ("invoice", invoice, "B0100000001"))
            wizard.action_annul()

            # NCF number transitioned to voided; invoice stays posted & immutable; no B04 consumed.
            self.assertEqual(ncf_number.state, "annulled")
            self.assertEqual(ncf_number.annulled_on, date(2026, 10, 16))
            self.assertEqual(ncf_number.annulment_reason, "04")
            self.assertEqual(invoice.state, "posted")
            self.assertFalse(invoice.show_reset_to_draft_button)
            self.assertEqual(invoice.payment_state, "paid")
            self.assertEqual((b01_auth.next_number, b04_auth.next_number), (2, 1))
            reversal = ncf_number.void_move_id
            self.assertTrue(reversal)
            self.assertEqual(reversal.ref, "Voided fiscal number B0100000001")
            self.assertIn("10/16/2026", invoice.message_ids[0].body)
            self.assertIn("Correction of the information", invoice.message_ids[0].body)
            self.assertEqual(
                invoice.l10n_do_fiscal_ncf_annulled_banner,
                "Fiscal number voided on 10/16/2026. Reported on Format 608 and excluded from Format 607.",
            )

            # S1: Offsetting reversal cannot be reset to draft, deleted, or manually unreconciled.
            with self.assertRaises(UserError):
                reversal.button_draft()
            with self.assertRaises(UserError):
                reversal.unlink()
            with self.assertRaisesRegex(UserError, "unreconcile"):
                reversal.line_ids.remove_move_reconcile()
            partials = reversal.line_ids.matched_debit_ids | reversal.line_ids.matched_credit_ids
            self.assertTrue(partials)
            with self.assertRaisesRegex(UserError, "unreconcile"):
                partials.unlink()

            with self.assertRaises(UserError):
                invoice.button_draft()
            with self.assertRaises(UserError):
                ncf_number.write({"annulment_reason": "05"})
            with self.assertRaises(UserError):
                ncf_number.unlink()
            with self.assertRaisesRegex(UserError, "already voided"):
                ncf_number.with_user(self.manager)._l10n_do_fiscal_annul(date(2026, 10, 16), "04")

            # S2 (direction 2): Posting a credit note against a voided invoice is refused.
            credit_note = invoice._reverse_moves([{"l10n_latam_document_type_id": self.b04.id}])
            with self.assertRaises(UserError):
                credit_note.action_post()

    def test_cannot_void_invoice_that_already_has_posted_credit_note(self):
        self._authorize(self.b01, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        self._authorize(self.b04, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        with freeze_time("2026-10-16 16:00:00"):
            invoice = self._invoice(self.b01, date(2026, 10, 15))
            invoice.action_post()
            credit_note = invoice._reverse_moves([{"l10n_latam_document_type_id": self.b04.id}])
            credit_note.action_post()
            wizard = (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_user(self.manager)
                .create(
                    {
                        "mode": "invoice",
                        "move_id": invoice.id,
                        "annulled_on": date(2026, 10, 16),
                        "annulment_reason": "04",
                    }
                )
            )
            with self.assertRaisesRegex(UserError, "posted credit note"):
                wizard.action_annul()

    def test_void_date_rejects_future_and_locked_period(self):
        auth = self._authorize(self.b01, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        with freeze_time("2026-11-05 16:00:00"):
            invoice = self._invoice(self.b01, date(2026, 10, 15))
            invoice.action_post()
            # Future date rejected.
            future_wizard = (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_user(self.manager)
                .create(
                    {
                        "mode": "invoice",
                        "move_id": invoice.id,
                        "annulled_on": date(2026, 11, 6),
                        "annulment_reason": "04",
                    }
                )
            )
            with self.assertRaisesRegex(ValidationError, "future"):
                future_wizard.action_annul()

            # Locked period rejected.
            self.company.fiscalyear_lock_date = date(2026, 10, 31)
            locked_wizard = (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_user(self.manager)
                .create(
                    {
                        "mode": "invoice",
                        "move_id": invoice.id,
                        "annulled_on": date(2026, 10, 20),
                        "annulment_reason": "04",
                    }
                )
            )
            with self.assertRaisesRegex(UserError, "locked"):
                locked_wizard.action_annul()
            self.assertEqual(invoice.l10n_do_fiscal_ncf_number_id.state, "assigned")

            # Unused range in locked period (fiscalyear_lock_date and hard_lock_date) also rejected (F3).
            for lock_field in ("fiscalyear_lock_date", "hard_lock_date"):
                self.company.write(
                    {"fiscalyear_lock_date": False, "hard_lock_date": False, lock_field: date(2026, 10, 31)}
                )
                locked_range = (
                    self.env["l10n_do_fiscal.ncf.annulment"]
                    .with_user(self.manager)
                    .create(
                        {
                            "mode": "unused_range",
                            "authorization_id": auth.id,
                            "sequence_start": 2,
                            "sequence_end": 3,
                            "annulled_on": date(2026, 10, 20),
                            "annulment_reason": "01",
                        }
                    )
                )
                with self.assertRaisesRegex(UserError, "locked"):
                    locked_range.action_annul()

    def test_unused_range_exceeding_608_monthly_cap_is_blocked(self):
        auth = self._authorize(self.b01, 1, 6000, authorized_on="2026-01-01", valid_through="2027-12-31")
        with freeze_time("2026-10-15 16:00:00"):
            wizard = (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_user(self.manager)
                .create(
                    {
                        "mode": "unused_range",
                        "authorization_id": auth.id,
                        "sequence_start": 1,
                        "sequence_end": 5000,
                        "annulled_on": date(2026, 10, 15),
                        "annulment_reason": "10",
                    }
                )
            )
            with self.assertRaisesRegex(UserError, "4999"):
                wizard.action_annul()
            self.assertEqual(auth.next_number, 1)

    def test_annul_spoiled_unused_sub_ranges_contiguous_and_non_contiguous(self):
        auth = self._authorize(self.b01, 1, 10, authorized_on="2026-01-01", valid_through="2027-12-31")
        with freeze_time("2026-10-15 16:00:00"):
            # Annul contiguous range 1..2 starting at next_number -> advances next_number to 3.
            wizard = (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_user(self.manager)
                .create(
                    {
                        "mode": "unused_range",
                        "authorization_id": auth.id,
                        "sequence_start": 1,
                        "sequence_end": 2,
                        "annulled_on": date(2026, 10, 15),
                        "annulment_reason": "01",
                    }
                )
            )
            self.assertEqual(wizard.preview_range, "B0100000001 – B0100000002 (2 numbers)")
            wizard.action_annul()
            self.assertEqual(auth.next_number, 3)

            annulled = self.env["l10n_do_fiscal.ncf.number"].search(
                [("authorization_id", "=", auth.id), ("state", "=", "annulled")], order="sequence_number"
            )
            self.assertEqual(annulled.mapped("fiscal_number"), ["B0100000001", "B0100000002"])
            self.assertEqual(annulled.mapped("move_id"), self.env["account.move"])

            # Annul non-contiguous spoiled forms 5..6 ahead of next_number (3) -> invoices issue 3, 4, then skip to 7!
            self.env["l10n_do_fiscal.ncf.annulment"].with_user(self.manager).create(
                {
                    "mode": "unused_range",
                    "authorization_id": auth.id,
                    "sequence_start": 5,
                    "sequence_end": 6,
                    "annulled_on": date(2026, 10, 15),
                    "annulment_reason": "10",
                }
            ).action_annul()
            self.assertEqual(auth.next_number, 3)
            self.assertEqual(auth.numbers_left, 6)
            self.assertEqual(auth.usage_percent, 40.0)

            invs = (
                self._invoice(self.b01, date(2026, 10, 15))
                | self._invoice(self.b01, date(2026, 10, 15))
                | self._invoice(self.b01, date(2026, 10, 15))
            )
            invs.action_post()
            self.assertEqual([inv._l10n_do_get_ncf() for inv in invs], ["B0100000003", "B0100000004", "B0100000007"])
            self.assertEqual(auth.next_number, 8)

            # Annul remaining 8..10 -> exhausts authorization.
            self.env["l10n_do_fiscal.ncf.annulment"].with_user(self.manager).create(
                {
                    "mode": "unused_range",
                    "authorization_id": auth.id,
                    "sequence_start": 8,
                    "sequence_end": 10,
                    "annulled_on": date(2026, 10, 15),
                    "annulment_reason": "09",
                }
            ).action_annul()
            self.assertEqual((auth.state, auth.numbers_left, auth.usage_percent), ("exhausted", 0, 100.0))

    def test_passively_expired_unused_stock_cannot_be_annulled(self):
        auth = self._authorize(self.b01, 1, 10, authorized_on="2025-01-01", valid_through="2026-12-31")
        with freeze_time("2027-01-05 16:00:00"):
            wizard = (
                self.env["l10n_do_fiscal.ncf.annulment"]
                .with_user(self.manager)
                .create(
                    {
                        "mode": "unused_range",
                        "authorization_id": auth.id,
                        "sequence_start": 1,
                        "sequence_end": 5,
                        "annulled_on": date(2027, 1, 5),
                        "annulment_reason": "01",
                    }
                )
            )
            with self.assertRaisesRegex(UserError, "lapse passively"):
                wizard.action_annul()
            self.assertEqual(auth.next_number, 1)
