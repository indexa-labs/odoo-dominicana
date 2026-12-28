"""What a company's e-CF only date and DGII contingency allow in the back office."""

from datetime import date, timedelta
from unittest.mock import patch

from freezegun import freeze_time
from lxml import etree
from odoo import Command
from odoo.exceptions import AccessError, RedirectWarning, UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

RNC = "139000012"
OTHER_RNC = "136000006"
BUYER_RNC = "101000007"
# Noon in Santo Domingo.
NOW = "2026-11-20 16:00:00"
TODAY = date(2026, 11, 20)
ELECTRONIC_ONLY = "this company issues only electronic invoices"
CONTINGENCY_OVER = "covered documents through"
OUTSIDE_THE_WINDOW = "outside the DGII contingency recorded for"
ON_OR_AFTER_THE_DATE = "Change the invoice date to a day before"


def days_ago(days):
    return TODAY - timedelta(days=days)


@tagged("post_install", "-at_install")
@freeze_time(NOW)
class BSeriesDateTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        cls.company = cls._dominican_company("Colmado Fechado", RNC)
        cls.other_company = cls._dominican_company("Otra Empresa", OTHER_RNC)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=(cls.company | cls.other_company).ids))
        cls.company = cls.company.with_env(cls.env)
        cls.other_company = cls.other_company.with_env(cls.env)
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.b02 = cls.env.ref("l10n_do_fiscal.b02_ncf")
        cls.b04 = cls.env.ref("l10n_do_fiscal.b04_ncf")
        for company in cls.company | cls.other_company:
            cls._authorize(company)
        cls.buyer = cls.env["res.partner"].create({"name": "Cliente", "vat": BUYER_RNC})
        cls.service = cls.env["product.product"].create({"name": "Consultoría", "type": "service"})
        cls.manager = cls._user("do_date_manager", "account.group_account_manager")
        cls.billing_user = cls._user("do_date_billing", "account.group_account_invoice")

    @classmethod
    def _dominican_company(cls, name, vat):
        company = cls.env["res.company"].create(
            {
                "name": name,
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
                "vat": vat,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        return company

    @classmethod
    def _authorize(cls, company, sequence_start=1):
        for document_type in (cls.b01, cls.b02, cls.b04):
            authorization = cls.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": company.id,
                    "document_type_id": document_type.id,
                    "sequence_start": sequence_start,
                    "sequence_end": sequence_start + 99,
                    "authorized_on": "2020-01-01",
                    "valid_through": "2099-12-31",
                    "authority_reference": "DGII-TEST",
                }
            )
            authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
            authorization.action_activate()

    @classmethod
    def _user(cls, login, groups):
        return new_test_user(
            cls.env,
            login=login,
            groups=groups,
            company_id=cls.company.id,
            company_ids=[Command.set(cls.company.ids)],
        )

    def _as(self, user, records):
        return records.with_user(user).with_context(allowed_company_ids=self.company.ids)

    def _record(self, ecf_only_from, contingency_start=False, reference="OFV contingencia total", company=None):
        target = company or self.company
        target.write({"l10n_do_fiscal_ecf_only_from": ecf_only_from})
        Contingency = self.env["l10n_do_fiscal.contingency"].sudo()
        anchor_id = target._l10n_do_tax_unit_anchor_id()
        Contingency.search(
            [("company_id", "=", anchor_id), ("contingency_type", "=", "b_series_15d"), ("state", "=", "active")]
        ).write({"state": "closed"})
        if contingency_start and (reference or "").strip():
            Contingency.create(
                {
                    "company_id": anchor_id,
                    "contingency_type": "b_series_15d",
                    "date_start": contingency_start,
                    "authority_reference": reference.strip(),
                }
            )

    def _invoice(self, invoice_date=TODAY, company=None, **values):
        company = company or self.company
        return (
            self.env["account.move"]
            .with_company(company)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.buyer.id,
                    "invoice_date": invoice_date,
                    "l10n_latam_document_type_id": self.b01.id,
                    "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 1000})],
                    **values,
                }
            )
        )

    def _assert_numbered(self, invoice, number="B0100000001"):
        self.assertEqual((invoice.state, invoice._l10n_do_get_ncf()), ("posted", number))

    def _assert_refused(self, invoice, message):
        with self.assertRaisesRegex(RedirectWarning, message):
            invoice.action_post()
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(invoice.l10n_do_fiscal_ncf_number_id)
        self.assertFalse(invoice.l10n_latam_document_number)

    def _assert_date_refused(self, invoice, message):
        """The invoice's own date is at fault: no button to the wizard, which cannot change that date."""
        with self.assertRaisesRegex(UserError, message) as refusal:
            invoice.action_post()
        self.assertNotIsInstance(refusal.exception, RedirectWarning)
        self.assertIn(invoice.invoice_date.strftime("%m/%d/%Y"), refusal.exception.args[0])
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(invoice.l10n_do_fiscal_ncf_number_id)
        self.assertFalse(invoice.l10n_latam_document_number)

    def _confirm_entries(self, moves, user=None):
        """Run Action > Confirm Entries on `moves`."""
        wizard = self.env["validate.account.move"].with_context(active_model="account.move", active_ids=moves.ids)
        if user:
            wizard = self._as(user, wizard)
        return wizard.create({}).validate_move()

    def _next_number(self, document_type, company=None):
        return (
            self.env["l10n_do_fiscal.ncf.authorization"]
            .search([("company_id", "=", (company or self.company).id), ("document_type_id", "=", document_type.id)])
            .next_number
        )

    def _credit_note(self, invoice):
        return invoice._reverse_moves([{"l10n_latam_document_type_id": self.b04.id}])

    def test_without_a_date_of_its_own_a_company_allows_b_series(self):
        self.assertFalse(self.company.l10n_do_fiscal_ecf_only_from)
        self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal())
        invoice = self._invoice()
        invoice.action_post()
        self._assert_numbered(invoice)
        self.assertEqual(self._next_number(self.b01), 2)

    def test_a_date_of_its_own_comes_before_the_dgii_general_date(self):
        # A company classified as Grande Local or Mediano issues only e-CF from 1 November 2026.
        self._record(date(2026, 11, 1))
        with freeze_time("2026-11-10 16:00:00"):
            self._assert_refused(self._invoice(invoice_date=date(2026, 11, 10)), f"From 11/01/2026 {ELECTRONIC_ONLY}")
        # A later date of its own, which its accountant confirmed, lets it number B-series documents after it.
        self._record(TODAY + timedelta(days=1))
        invoice = self._invoice()
        invoice.action_post()
        self._assert_numbered(invoice)

    def test_an_invoice_is_numbered_before_the_date(self):
        self._record(days_ago(-1))
        invoice = self._invoice()
        invoice.action_post()
        self._assert_numbered(invoice)

    def test_an_invoice_on_the_date_is_refused(self):
        self._record(TODAY)
        self._assert_refused(self._invoice(), ELECTRONIC_ONLY)

    def test_a_b02_after_the_date_is_refused_too(self):
        self._record(days_ago(30))
        consumer = self.env["res.partner"].create({"name": "Consumidor"})
        self._assert_refused(
            self._invoice(partner_id=consumer.id, l10n_latam_document_type_id=self.b02.id), ELECTRONIC_ONLY
        )
        self.assertEqual(self._next_number(self.b02), 1)

    def test_the_refusal_comes_before_the_buyers_identity_is_asked_for(self):
        self._record(days_ago(30))
        consumer = self.env["res.partner"].create({"name": "Consumidor"})
        self._assert_refused(self._invoice(partner_id=consumer.id), ELECTRONIC_ONLY)

    def test_an_undated_invoice_is_checked_on_the_date_it_receives(self):
        self._record(TODAY)
        invoice = self._invoice(invoice_date=False)
        self._assert_refused(invoice, ELECTRONIC_ONLY)

    def test_inside_the_contingency_window_an_invoice_is_numbered(self):
        self._record(days_ago(30), contingency_start=days_ago(3))
        invoice = self._invoice()
        invoice.action_post()
        self._assert_numbered(invoice)

    def test_the_first_day_of_the_window_is_the_day_it_starts(self):
        self._record(days_ago(30), contingency_start=TODAY)
        invoice = self._invoice()
        invoice.action_post()
        self._assert_numbered(invoice)

    def test_the_last_day_of_the_window_is_its_15th_calendar_day(self):
        self._record(days_ago(30), contingency_start=days_ago(14))
        invoice = self._invoice()
        invoice.action_post()
        self._assert_numbered(invoice)

    def test_the_day_after_the_window_is_refused(self):
        self._record(days_ago(30), contingency_start=days_ago(15))
        self._assert_refused(self._invoice(), CONTINGENCY_OVER)

    def test_a_contingency_counts_only_with_its_reference(self):
        self._record(days_ago(30))
        for reference in (False, "  "):
            with self.subTest(reference=reference):
                self._record(days_ago(30), contingency_start=days_ago(3), reference=reference)
                self._assert_refused(self._invoice(), ELECTRONIC_ONLY)

    def test_closing_or_deleting_contingency_blocks_b_series_and_future_does_not_hide_active(self):
        self._record(days_ago(30), contingency_start=days_ago(2), reference="OFV-ACTIVE")
        active = self.env["l10n_do_fiscal.contingency"].search(
            [("company_id", "=", self.company.id), ("authority_reference", "=", "OFV-ACTIVE")]
        )
        self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal())
        # A future scheduled contingency must not hide the currently active window.
        future = self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "date_start": days_ago(-10),
                "authority_reference": "OFV-FUTURE",
            }
        )
        self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal())
        future.unlink()
        # Closing the active contingency blocks B-series immediately.
        active.write({"state": "closed"})
        self._assert_refused(self._invoice(), ELECTRONIC_ONLY)
        # Re-creating and deleting an unused active contingency also blocks B-series immediately.
        unused = self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "date_start": days_ago(1),
                "authority_reference": "OFV-TEMP",
            }
        )
        self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal())
        unused.unlink()
        self._assert_refused(self._invoice(), ELECTRONIC_ONLY)

    def test_a_contingency_that_has_not_started_does_not_allow_today(self):
        self._record(days_ago(30), contingency_start=days_ago(-2))
        self._assert_refused(self._invoice(), ELECTRONIC_ONLY)

    def test_an_invoice_backdated_past_the_date_is_refused(self):
        self._record(days_ago(30))
        self._assert_refused(self._invoice(invoice_date=days_ago(5)), ELECTRONIC_ONLY)

    def test_an_invoice_dated_on_the_date_while_today_is_before_it_is_refused(self):
        self._record(days_ago(-3))
        self._assert_date_refused(self._invoice(invoice_date=days_ago(-3)), ON_OR_AFTER_THE_DATE)

    def test_an_invoice_dated_before_the_date_and_posted_during_a_contingency_is_refused(self):
        self._record(days_ago(10), contingency_start=days_ago(2))
        self._assert_date_refused(self._invoice(invoice_date=days_ago(20)), OUTSIDE_THE_WINDOW)

    def test_an_invoice_dated_in_the_window_before_it_started_is_refused(self):
        self._record(days_ago(10), contingency_start=days_ago(2))
        self._assert_date_refused(self._invoice(invoice_date=days_ago(3)), OUTSIDE_THE_WINDOW)

    def test_an_invoice_dated_after_the_window_and_posted_inside_it_is_refused(self):
        self._record(days_ago(10), contingency_start=days_ago(14))
        self._assert_date_refused(self._invoice(invoice_date=days_ago(-1)), OUTSIDE_THE_WINDOW)

    def test_a_billing_user_is_told_to_change_an_invoice_date_outside_the_window(self):
        self._record(days_ago(10), contingency_start=days_ago(2))
        self._assert_date_refused(
            self._as(self.billing_user, self._invoice(invoice_date=days_ago(3))), OUTSIDE_THE_WINDOW
        )

    def test_a_refusal_of_today_offers_a_contingency_only_to_a_company_that_cannot_issue_e_cf(self):
        self._record(days_ago(30))
        self.assertIn(
            "It numbers B-series documents only during a contingency that it declares in the DGII's Oficina Virtual "
            "because it technically cannot issue e-CF, and that an accounting manager then records in Invoicing.",
            self.company._l10n_do_fiscal_b_series_refusal(),
        )
        self._record(days_ago(30), contingency_start=days_ago(15))
        refusal = self.company._l10n_do_fiscal_b_series_refusal()
        self.assertIn(
            "the 15 calendar days the DGII allows, so this company issues only electronic invoices again.", refusal
        )
        self.assertIn("only during a new contingency that it declares in the DGII's Oficina Virtual", refusal)

    def test_a_contingency_is_over_only_once_today_has_passed_its_last_day(self):
        self._record(days_ago(30), contingency_start=days_ago(-2))
        refusal = self.company._l10n_do_fiscal_b_series_refusal(days_ago(-30))
        self.assertIn("only during a contingency that it declares", refusal)
        self.assertNotIn(CONTINGENCY_OVER, refusal)

    def test_an_invoice_dated_inside_the_window_and_posted_after_it_is_refused(self):
        self._record(days_ago(30), contingency_start=days_ago(20))
        self._assert_refused(self._invoice(invoice_date=days_ago(10)), CONTINGENCY_OVER)

    def test_a_credit_note_is_blocked_post_cutover_outside_contingency(self):
        self._record(days_ago(-1))
        invoices = [self._invoice() for _state in range(4)]
        for invoice in invoices:
            invoice.action_post()
        # Pre-cutover and inside an active contingency: B04 posts and assigns an NCF.
        for number, (invoice, ecf_only_from, contingency_start) in enumerate(
            ((invoices[0], False, False), (invoices[2], days_ago(30), days_ago(3))), start=1
        ):
            with self.subTest(allowed=True, ecf_only_from=ecf_only_from, contingency_start=contingency_start):
                self._record(ecf_only_from, contingency_start=contingency_start)
                credit_note = self._credit_note(invoice)
                credit_note.action_post()
                self.assertEqual(credit_note._l10n_do_get_ncf(), f"B040000000{number}")
        # Post-cutover without contingency and after contingency ended: manual B04 is blocked, guiding to E34.
        for invoice, ecf_only_from, contingency_start in (
            (invoices[1], days_ago(30), False),
            (invoices[3], days_ago(30), days_ago(15)),
        ):
            with self.subTest(allowed=False, ecf_only_from=ecf_only_from, contingency_start=contingency_start):
                self._record(ecf_only_from, contingency_start=contingency_start)
                credit_note = self._credit_note(invoice)
                with self.assertRaisesRegex(UserError, "E34"):
                    credit_note.action_post()

    def test_another_company_keeps_its_own_date(self):
        self._record(days_ago(30))
        self._record(days_ago(-30), company=self.other_company)
        self._assert_refused(self._invoice(), ELECTRONIC_ONLY)
        other_invoice = self._invoice(company=self.other_company)
        other_invoice.action_post()
        self._assert_numbered(other_invoice)

    def test_a_branch_reads_its_own_date_not_its_roots(self):
        branch = self.env["res.company"].create(
            {
                "name": "Sucursal con RNC",
                "parent_id": self.company.id,
                "country_id": self.env.ref("base.do").id,
                "vat": "138000001",
            }
        )
        self.env.user.company_ids |= branch
        branch = branch.with_env(self.env(context=dict(self.env.context, allowed_company_ids=branch.ids)))
        self._authorize(branch, sequence_start=101)
        self.buyer.with_company(branch).property_account_receivable_id = self.buyer.with_company(
            self.company
        ).property_account_receivable_id
        self._record(days_ago(30))
        # Without a date of its own, the branch is not blocked by its root's e-CF only date.
        self.assertFalse(branch._l10n_do_fiscal_b_series_refusal())
        invoice = self._invoice(company=branch)
        self.assertEqual(invoice.company_id, branch)
        invoice.action_post()
        self._assert_numbered(invoice, "B0100000101")
        self._assert_refused(self._invoice(), ELECTRONIC_ONLY)

        branch.l10n_do_fiscal_ecf_only_from = days_ago(30)
        self.company.l10n_do_fiscal_ecf_only_from = days_ago(-30)
        self._assert_refused(self._invoice(company=branch), ELECTRONIC_ONLY)
        root_invoice = self._invoice()
        root_invoice.action_post()
        self._assert_numbered(root_invoice)

    def test_an_invoice_that_holds_its_number_is_untouched(self):
        self._record(days_ago(-1))
        invoice = self._invoice()
        invoice.action_post()
        for values in (
            {"l10n_do_fiscal_ecf_only_from": False},
            {"l10n_do_fiscal_ecf_only_from": days_ago(30)},
        ):
            self.company.write(values)
            self.assertFalse(invoice._l10n_do_fiscal_reserve_number(soft=False))
            self._assert_numbered(invoice)

    def test_a_move_posted_before_keeps_its_own_refusal(self):
        self._record(days_ago(30))
        invoice = self._invoice()
        invoice.posted_before = True
        with self.assertRaisesRegex(UserError, "posted without a B-series assignment"):
            invoice.action_post()

    def test_paying_a_posted_invoice_after_the_date_is_untouched(self):
        self._record(days_ago(-1))
        invoice = self._invoice()
        invoice.action_post()
        self._record(days_ago(30))
        payment = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"payment_date": TODAY})
        )
        payment._create_payments()
        self.assertIn(invoice.payment_state, ("in_payment", "paid"))

    def test_a_vendor_bill_is_untouched(self):
        supplier = self.env["res.partner"].create({"name": "Suplidor", "vat": BUYER_RNC})
        bill = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": supplier.id,
                    "invoice_date": TODAY,
                    "l10n_latam_document_type_id": self.b01.id,
                    "l10n_latam_document_number": "B0100000042",
                    "invoice_line_ids": [Command.create({"name": "Insumos", "price_unit": 100, "tax_ids": []})],
                }
            )
        )
        bill.action_post()
        self.assertEqual(bill.state, "posted")

    def test_auto_post_stops_only_the_refused_invoice_and_leaves_a_note(self):
        self._record(days_ago(30))
        self._record(days_ago(-30), company=self.other_company)
        refused = self._invoice(auto_post="at_date")
        allowed = self._invoice(company=self.other_company, auto_post="at_date")
        self.env.flush_all()
        # The cron commits and rolls back, which a test does only on a cursor of its own.
        with self.registry_test_mode(), self.registry.cursor() as cr:
            self.env(cr=cr)["account.move"]._autopost_draft_entries()
        self.env.invalidate_all()

        self.assertEqual((refused.state, refused.auto_post), ("draft", "no"))
        self.assertFalse(refused.l10n_do_fiscal_ncf_number_id)
        self.assertIn(ELECTRONIC_ONLY, refused.message_ids[0].body)
        self._assert_numbered(allowed)

    def test_confirm_entries_refuses_an_undated_invoice_with_a_future_accounting_date(self):
        self.company.write({"l10n_do_fiscal_ecf_only_from": days_ago(30)})
        invoice = self._invoice(invoice_date=False)
        invoice.date = days_ago(-5)
        with self.assertRaisesRegex(UserError, ELECTRONIC_ONLY):
            self._confirm_entries(invoice, self.billing_user)
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(invoice.l10n_latam_document_number)
        self.assertEqual(self._next_number(self.b01), 1)

    def test_confirm_entries_numbers_an_undated_invoice_with_a_future_accounting_date(self):
        self._record(days_ago(-30))
        invoice = self._invoice(invoice_date=False)
        invoice.date = days_ago(-5)
        self._confirm_entries(invoice)
        self._assert_numbered(invoice)
        self.assertEqual(invoice.invoice_date, TODAY)
        self.assertTrue(invoice.l10n_do_fiscal_ncf_number_id)
        self.assertEqual(self._next_number(self.b01), 2)
        # The next invoice takes the next number, which a number from Odoo's own sequence would have collided with.
        following = self._invoice()
        following.action_post()
        self._assert_numbered(following, "B0100000002")

    def test_confirm_entries_still_leaves_a_dated_future_invoice_for_its_date(self):
        self._record(days_ago(30))
        invoice = self._invoice(invoice_date=days_ago(-5))
        self._confirm_entries(invoice)
        self.assertEqual((invoice.state, invoice.auto_post), ("draft", "at_date"))
        self.assertFalse(invoice.l10n_latam_document_number)

    def test_soft_posting_never_raises_the_redirect(self):
        self._record(days_ago(30))
        invoice = self._invoice()
        with self.assertRaisesRegex(UserError, ELECTRONIC_ONLY):
            invoice._post(soft=True)

    def test_a_manager_gets_a_button_to_the_wizard_of_the_invoices_company(self):
        self._record(days_ago(30), company=self.other_company)
        self.manager.company_ids |= self.other_company
        invoice = (
            self._invoice(company=self.other_company)
            .with_user(self.manager)
            .with_context(allowed_company_ids=(self.company | self.other_company).ids)
        )
        self.assertEqual(invoice.env.company, self.company)
        with self.assertRaises(RedirectWarning) as refusal:
            invoice.action_post()
        action, button = refusal.exception.args[1:3]
        self.assertEqual(action["res_model"], "l10n_do_fiscal.ecf.contingency")
        self.assertEqual(action["context"]["default_company_id"], self.other_company.id)
        self.assertEqual(button, "Review the date and contingency")

    def test_a_draft_that_would_be_refused_shows_the_refusal_before_confirming(self):
        # The localization's own alert: a setup page step that ends the refusal would lead there instead.
        self.enterContext(
            patch.object(type(self.company), "_l10n_do_fiscal_setup_leads_past_refusal", lambda self: False)
        )
        self._record(days_ago(30))
        invoice = self._invoice()
        manager_invoice = self._as(self.manager, invoice)
        self.assertEqual(
            manager_invoice.alerts["l10n_do_fiscal_b_series_date"],
            {
                "level": "danger",
                "message": self.company._l10n_do_fiscal_b_series_refusal(TODAY),
                "action": manager_invoice._l10n_do_fiscal_b_series_date_action(),
                "action_text": "Review the date and contingency",
            },
        )
        # A billing user, and a manager whose invoice date alone is at fault, get the message without the button.
        invoice.invalidate_recordset(["alerts"])
        self.assertNotIn("action", self._as(self.billing_user, invoice).alerts["l10n_do_fiscal_b_series_date"])
        self._record(days_ago(30), contingency_start=days_ago(2))
        invoice.invoice_date = days_ago(3)
        alert = self._as(self.manager, invoice).alerts["l10n_do_fiscal_b_series_date"]
        self.assertIn(OUTSIDE_THE_WINDOW, alert["message"])
        self.assertNotIn("action", alert)
        # An allowed date clears it, and an undated draft is checked on the date confirming would give it.
        invoice.invoice_date = TODAY
        self.assertNotIn("l10n_do_fiscal_b_series_date", invoice.alerts or {})
        self._record(TODAY)
        invoice.invoice_date = False
        self.assertIn(ELECTRONIC_ONLY, invoice.alerts["l10n_do_fiscal_b_series_date"]["message"])
        # A posted invoice carries no alert; a post-cutover B04 credit note outside contingency guides to E34.
        self._record(days_ago(-1))
        invoice.action_post()
        self.assertNotIn("l10n_do_fiscal_b_series_date", invoice.alerts or {})
        self._record(days_ago(30))
        credit_alert = self._credit_note(invoice).alerts["l10n_do_fiscal_b_series_date"]
        self.assertIn("E34", credit_alert["message"])

    def test_the_alert_follows_the_invoice_date_on_the_form(self):
        self._record(days_ago(30), contingency_start=days_ago(2))
        with Form(self._invoice(invoice_date=days_ago(3))) as form:
            self.assertIn("l10n_do_fiscal_b_series_date", form.alerts)
            form.invoice_date = TODAY
            self.assertNotIn("l10n_do_fiscal_b_series_date", form.alerts or {})

    def test_a_billing_user_gets_only_the_message(self):
        self._record(days_ago(30))
        invoice = self._as(self.billing_user, self._invoice())
        with self.assertRaisesRegex(UserError, ELECTRONIC_ONLY):
            invoice.action_post()

    def test_the_wizard_writes_the_chosen_company_not_the_active_one(self):
        self._record(days_ago(30), company=self.other_company)
        self.manager.company_ids |= self.other_company
        window = (
            self.env["l10n_do_fiscal.ecf.contingency"]
            .with_user(self.manager)
            .with_context(allowed_company_ids=(self.company | self.other_company).ids)
        )
        self.assertEqual(window.env.company, self.company)
        with Form(window.with_context(default_company_id=self.other_company.id)) as form:
            self.assertEqual(form.ecf_only_from, days_ago(30))
            form.ecf_only_from = days_ago(1)
            form.contingency_start = days_ago(1)
            form.contingency_reference = "OFV parcial"
        form.record.action_save()
        self.assertEqual(self.other_company.l10n_do_fiscal_ecf_only_from, days_ago(1))
        log = self.env["l10n_do_fiscal.contingency"].search(
            [("company_id", "=", self.other_company.id), ("state", "=", "active")], limit=1
        )
        self.assertEqual((log.date_start, log.authority_reference), (days_ago(1), "OFV parcial"))
        self.assertFalse(self.company.l10n_do_fiscal_ecf_only_from)

    def test_the_wizard_shows_the_recorded_values_of_the_company_it_opens_for(self):
        self._record(days_ago(30))
        self._record(days_ago(1), company=self.other_company)
        window = self.env["l10n_do_fiscal.ecf.contingency"].with_company(self.company)
        with Form(window) as form:
            self.assertEqual(form.ecf_only_from, days_ago(30))
        # An invoice's alert opens it for the invoice's company.
        with Form(window.with_context(default_company_id=self.other_company.id)) as form:
            self.assertEqual(form.ecf_only_from, days_ago(1))

    def test_the_wizard_starts_blank_and_saves_contingency_cleanly(self):
        with Form(self.env["l10n_do_fiscal.ecf.contingency"]) as form:
            self.assertFalse(form.ecf_only_from)
            form.ecf_only_from = days_ago(30)
            form.contingency_start = days_ago(1)
            form.contingency_reference = "OFV contingencia total"
        self.assertEqual(form.record.action_save(), {"type": "ir.actions.act_window_close"})
        # Opened from an invoice's alert or refusal, saving reloads the invoice, whose alert the date changes.
        reloading = form.record.with_context(form.record.env.context, l10n_do_fiscal_reload_on_save=True)
        self.assertEqual(reloading.action_save(), {"type": "ir.actions.client", "tag": "soft_reload"})
        self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal())

    def test_the_last_allowed_day_follows_the_date_and_the_contingency(self):
        self._record(days_ago(-5))
        self.assertEqual(self.company._l10n_do_fiscal_b_series_allowed_through(), days_ago(-4))
        # A contingency that starts by the date carries on past it.
        self._record(days_ago(-5), contingency_start=days_ago(-2))
        self.assertEqual(self.company._l10n_do_fiscal_b_series_allowed_through(), days_ago(-16))
        # One that starts after the date leaves a gap, so the date ends the run.
        self._record(days_ago(-5), contingency_start=days_ago(-7))
        self.assertEqual(self.company._l10n_do_fiscal_b_series_allowed_through(), days_ago(-4))
        self._record(days_ago(30), contingency_start=days_ago(3))
        self.assertEqual(self.company._l10n_do_fiscal_b_series_allowed_through(), days_ago(-11))
        self._record(days_ago(30))
        self.assertFalse(self.company._l10n_do_fiscal_b_series_allowed_through())

    def test_the_wizard_refuses_a_company_outside_the_users_companies(self):
        window = self._as(self.manager, self.env["l10n_do_fiscal.ecf.contingency"])
        with self.assertRaises(AccessError):
            window.create({"company_id": self.other_company.id, "ecf_only_from": days_ago(30)})
        self.assertFalse(self.other_company.l10n_do_fiscal_ecf_only_from)

    def test_an_accountant_without_settings_rights_records_the_date_and_contingency(self):
        self.assertFalse(self.manager.has_group("base.group_erp_manager"))
        with self.assertRaises(AccessError):
            self._as(self.manager, self.company).l10n_do_fiscal_ecf_only_from = days_ago(30)
        window = self.env["l10n_do_fiscal.ecf.contingency"]
        menu = self.env.ref("l10n_do_fiscal.menu_ecf_contingency")
        self.assertEqual(self._as(self.manager, menu)._filter_visible_menus(), menu)
        self.assertFalse(self._as(self.billing_user, menu)._filter_visible_menus())
        values = {
            "ecf_only_from": days_ago(30),
            "contingency_start": days_ago(7),
            "contingency_reference": "OFV contingencia total",
        }
        with self.assertRaises(AccessError):
            self._as(self.billing_user, window).create(values)
        self._as(self.manager, window).create(values).action_save()
        log = self.env["l10n_do_fiscal.contingency"].search(
            [("company_id", "=", self.company.id), ("state", "=", "active")], limit=1
        )
        self.assertEqual(log.authority_reference, "OFV contingencia total")
        # The window opens with what was recorded and asks for both values of the declaration.
        self.assertEqual(self._as(self.manager, window).create({}).contingency_start, days_ago(7))
        arch = etree.fromstring(window.get_view()["arch"])
        (reference,) = arch.xpath("//field[@name='contingency_reference']")
        self.assertEqual(reference.get("required"), "contingency_start")

    def test_a_user_without_several_companies_opens_the_wizard_on_their_own(self):
        self._record(days_ago(30))
        self.assertFalse(self.manager.has_group("base.group_multi_company"))
        with Form(self._as(self.manager, self.env["l10n_do_fiscal.ecf.contingency"])) as form:
            self.assertEqual(form.ecf_only_from, days_ago(30))
        self.assertEqual(form.record.company_id, self.company)

    def test_the_setup_page_says_which_date_applies_and_whether_b_series_is_allowed_today(self):
        company = self.company
        self.assertEqual(
            company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_setup_ecf_only, "No e-CF only date recorded"
        )
        self._record(days_ago(30))
        self.assertEqual(
            company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_setup_ecf_only,
            "Since October 21, 2026, you can only issue electronic invoices. You can use B-series NCFs only during "
            "a contingency you declared to the DGII.",
        )
        self._record(days_ago(30), contingency_start=days_ago(1))
        self.assertEqual(
            company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_setup_ecf_only,
            "Since October 21, 2026, you can only issue electronic invoices. Because of your contingency, you can use "
            "B-series NCFs until December 3, 2026.",
        )
        self._record(days_ago(-1))
        self.assertEqual(
            company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_setup_ecf_only,
            "From November 21, 2026, you can only issue electronic invoices",
        )
        action = company.action_l10n_do_fiscal_setup_ecf_contingency()
        self.assertEqual(action["res_model"], "l10n_do_fiscal.ecf.contingency")
        self.assertEqual(action["target"], "new")
        self.assertEqual(action["context"]["default_company_id"], self.company.id)

    def test_the_ncf_rows_stay_about_capacity(self):
        self.assertFalse(self.company.l10n_do_fiscal_ecf_only_from)
        checklist = self.company._l10n_do_fiscal_setup_checklist()
        self.assertEqual(
            (checklist.l10n_do_fiscal_setup_b01_state, checklist.l10n_do_fiscal_setup_b02_state),
            ("ready", "ready"),
        )

    def test_in_utc_the_date_has_not_started_in_santo_domingo(self):
        self.env.user.tz = False
        self._record(date(2026, 11, 1))
        invoice = self._invoice(invoice_date=date(2026, 10, 31))
        late = self._invoice(invoice_date=date(2026, 10, 31))
        with freeze_time("2026-11-01 01:00:00"):
            self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal())
            invoice.action_post()
            self._assert_numbered(invoice)
        with freeze_time("2026-11-01 04:00:00"):
            self.assertIn(ELECTRONIC_ONLY, self.company._l10n_do_fiscal_b_series_refusal())
            self._assert_refused(late, ELECTRONIC_ONLY)

    def test_with_no_time_zone_an_undated_invoice_takes_the_dominican_date(self):
        self.env.user.tz = False
        self._record(date(2026, 11, 1))
        with freeze_time("2026-11-01 01:00:00"):
            invoice = self._invoice(invoice_date=False)
            invoice.action_post()
            self._assert_numbered(invoice)
            self.assertEqual(invoice.invoice_date, date(2026, 10, 31))

    def test_with_no_time_zone_a_b01_authorization_numbers_through_its_last_dominican_evening(self):
        self.env.user.tz = False
        self._record(days_ago(-30))
        self.env["l10n_do_fiscal.ncf.authorization"].search(
            [("company_id", "=", self.company.id), ("document_type_id", "=", self.b01.id)]
        ).action_suspend()
        with freeze_time("2026-10-20 16:00:00"):
            authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": self.company.id,
                    "document_type_id": self.b01.id,
                    "sequence_start": 101,
                    "sequence_end": 200,
                    "authorized_on": "2020-01-01",
                    "valid_through": "2026-10-31",
                    "authority_reference": "DGII-TEST",
                }
            )
            authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
            authorization.action_activate()
        # 21:00 on 31 October in Santo Domingo, already 1 November in UTC.
        with freeze_time("2026-11-01 01:00:00"):
            invoice = self._invoice(invoice_date=False)
            invoice.action_post()
        self.assertEqual(invoice.invoice_date, date(2026, 10, 31))
        self._assert_numbered(invoice, "B0100000101")

    def test_a_document_numbered_on_an_earlier_day_is_checked_for_that_day_instead_of_today(self):
        # Today is the e-CF only date, and yesterday was the last day of a B01 authorization.
        yesterday = days_ago(1)
        self._record(TODAY)
        self.env["l10n_do_fiscal.ncf.authorization"].search(
            [("company_id", "=", self.company.id), ("document_type_id", "=", self.b01.id)]
        ).action_suspend()
        with freeze_time("2026-11-10 16:00:00"):
            authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": self.company.id,
                    "document_type_id": self.b01.id,
                    "sequence_start": 101,
                    "sequence_end": 200,
                    "authorized_on": "2020-01-01",
                    "valid_through": yesterday,
                    "authority_reference": "DGII-TEST",
                }
            )
            authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
            authorization.action_activate()
        self._assert_refused(self._invoice(invoice_date=yesterday), ELECTRONIC_ONLY)
        self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal(yesterday, numbered_on=yesterday))
        self.assertIn(ELECTRONIC_ONLY, self.company._l10n_do_fiscal_b_series_refusal(TODAY, numbered_on=yesterday))

        with patch.object(type(self.env["account.move"]), "_l10n_do_fiscal_numbered_on", lambda move: yesterday):
            invoice = self._invoice(invoice_date=yesterday)
            invoice.action_post()
        self._assert_numbered(invoice, "B0100000101")

    def test_with_no_time_zone_the_last_evening_of_a_contingency_is_inside_it(self):
        self.env.user.tz = False
        self._record(date(2026, 10, 1), contingency_start=date(2026, 11, 1))
        with freeze_time("2026-11-16 01:00:00"):
            invoice = self._invoice(invoice_date=False)
            invoice.action_post()
            self._assert_numbered(invoice)
            self.assertEqual(invoice.invoice_date, date(2026, 11, 15))

    def test_a_user_behind_dominican_time_confirms_on_the_first_day_of_a_contingency(self):
        self.env.user.tz = "America/Los_Angeles"
        self._record(date(2026, 10, 1), contingency_start=date(2026, 11, 20))
        # 00:30 on the 20th in Santo Domingo, the contingency's first day, and 20:30 on the 19th in Los Angeles.
        with freeze_time("2026-11-20 04:30:00"):
            invoice = self._invoice(invoice_date=False)
            invoice.action_post()
            self._assert_numbered(invoice)
            self.assertEqual(invoice.invoice_date, date(2026, 11, 20))
            # A soft post would set aside an invoice dated after the user's today, so it keeps the user's date.
            with self.assertRaisesRegex(UserError, OUTSIDE_THE_WINDOW) as refusal:
                self._invoice(invoice_date=False)._post(soft=True)
            self.assertIn("11/19/2026", refusal.exception.args[0])

    def test_a_user_behind_dominican_time_keeps_their_own_today(self):
        self.env.user.tz = "America/Los_Angeles"
        self._record(date(2026, 12, 1))
        # 00:30 on the 20th in Santo Domingo and 20:30 on the 19th in Los Angeles.
        with freeze_time("2026-11-20 04:30:00"):
            invoice = self._invoice(invoice_date=False)
            invoice._post(soft=True)
            self._assert_numbered(invoice)
            self.assertEqual(invoice.invoice_date, date(2026, 11, 19))
