"""Browser tour for a B-series register on Odoo 20."""

from datetime import date, timedelta
from unittest.mock import patch

from freezegun import freeze_time
from lxml import etree
from odoo import Command, fields
from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory
from odoo.exceptions import AccessError, RedirectWarning, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools import BinaryBytes

from ..models.pos_order import _RegisterPayment
from .common import BSeriesPosCommon

# Noon in Santo Domingo: an order's invoice takes the date of the user's time zone, which may be UTC.
NOON = "2026-11-20 16:00:00"


@tagged("post_install", "-at_install")
class BSeriesPosTourTests(BSeriesPosCommon):
    def _sync(self, uuid, qty=1, partner=None, refunded_line=None, config=None, draft=False, paid_at=None, live=False):
        """Sync one paid POS order of `qty` B-series goods, a return when `refunded_line` is given.

        With `draft`, sync it as the register does before payment: unpaid and not yet numbered. `paid_at` is when the
        register took the payment, and `live` syncs the order the register still shows, as right after payment.
        """
        config = config or self.main_pos_config
        session = config.current_session_id
        product = self.env["product.product"].search([("name", "=", "B-series good")])
        now = paid_at or fields.Datetime.to_string(fields.Datetime.now())
        total = round(qty * 118.0, 2)
        line = {
            "uuid": f"{uuid}-line",
            "product_id": product.id,
            "qty": qty,
            "price_unit": 100,
            "price_subtotal": qty * 100.0,
            "price_subtotal_incl": total,
            "tax_ids": [Command.set(product.taxes_id.ids)],
        }
        if refunded_line:
            line["refunded_orderline_id"] = refunded_line.id
        orders = self.env["pos.order"].with_context(current_order_uuid=uuid if live else False)
        orders.sync_from_ui(
            [
                {
                    "uuid": uuid,
                    "name": uuid,
                    "session_id": session.id,
                    "partner_id": partner.id if partner else False,
                    "pricelist_id": config.pricelist_id.id,
                    "user_id": self.env.uid,
                    "date_order": now,
                    "state": "draft" if draft else "paid",
                    "amount_paid": 0 if draft else total,
                    "amount_return": 0,
                    "amount_tax": round(total - qty * 100.0, 2),
                    "amount_total": total,
                    # The register sends JSON lists; core edits a line command in place when a draft is synced again.
                    "lines": [[0, 0, line]],
                    "payment_ids": []
                    if draft
                    else [
                        [
                            0,
                            0,
                            {"amount": total, "payment_method_id": config.payment_method_ids[:1].id, "name": now},
                        ]
                    ],
                }
            ]
        )
        return self.env["pos.order"].search([("uuid", "=", uuid)])

    def test_cashier_invoices_a_fiscal_credit_sale_as_b01(self):
        # A typed RNC looks up the taxpayer directory; the tour never reaches the real one.
        self.enterContext(fake_taxpayer_directory({}))
        self.start_pos_tour("l10n_do_pos_fiscal_credit_sale", pos_config=self.main_pos_config)
        order = self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id)])
        self.assertEqual(order.partner_id, self.rnc_customer)
        self.assertEqual(order.l10n_do_pos_document_type_id, self.env.ref("l10n_do_fiscal.b01_ncf"))
        self.assertTrue(order.to_invoice)
        # The invoice allocator gives the invoice its NCF when it posts.
        invoice = order.account_move
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_do_fiscal_ncf_number_id.fiscal_number, "B0100000001")
        self.assertEqual(order.l10n_do_pos_fiscal_number, "B0100000001")
        # The ticket shows the NCF and how long its B01 sequence is valid.
        self.assertEqual(order.l10n_do_pos_ncf_valid_through, date(2099, 12, 31))
        receipt = order.order_receipt_generate_html()
        self.assertRegex(receipt, r"NCF: </strong>\s*<span>B0100000001<")
        self.assertRegex(receipt, r"Valid until: </strong>\s*<span>12/31/2099<")

    def test_cashier_returns_a_b_series_sale_with_a_b04(self):
        self.start_pos_tour("l10n_do_pos_return_a_sale", pos_config=self.main_pos_config)
        refund = self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id), ("is_refund", "=", True)])
        self.assertEqual(
            (refund.state, refund.l10n_do_pos_fiscal_number, refund.l10n_do_pos_modified_ncf),
            ("paid", "B0400000001", "B0200000001"),
        )

    def test_a_sale_refused_at_sync_goes_back_to_payment(self):
        # Another register took the other B02 numbers, so the second sale is refused although the register loaded one.
        self.authorizations["l10n_do_fiscal.b02_ncf"].sudo().with_context(
            l10n_do_fiscal_authorization_internal=True
        ).write({"next_number": 100})
        self.start_pos_tour("l10n_do_pos_refused_sale_stays_unpaid", pos_config=self.main_pos_config)
        paid = self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id), ("state", "!=", "draft")])
        self.assertEqual(paid.mapped("l10n_do_pos_fiscal_number"), ["B0200000100"])

    def test_a_sale_without_b02_numbers_is_stopped_before_payment(self):
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.authorizations["l10n_do_fiscal.b02_ncf"].action_suspend()
        self.start_pos_tour("l10n_do_pos_sale_without_numbers_is_stopped", pos_config=self.main_pos_config)
        self.assertFalse(
            self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id), ("state", "!=", "draft")])
        )

    def test_a_return_without_b04_numbers_is_stopped_before_payment(self):
        self.authorizations["l10n_do_fiscal.b04_ncf"].action_suspend()
        self.start_pos_tour("l10n_do_pos_return_without_numbers_is_stopped", pos_config=self.main_pos_config)
        self.assertFalse(
            self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id), ("is_refund", "=", True)])
        )

    def test_the_register_loads_the_documents_it_cannot_number(self):
        self.assertEqual(self.main_pos_config._l10n_do_pos_unnumbered_documents(), [])
        self.authorizations["l10n_do_fiscal.b04_ncf"].action_suspend()
        self.assertEqual(self.main_pos_config._l10n_do_pos_unnumbered_documents(), ["B04"])

    def test_a_register_created_after_install_invoices_its_first_b02_sale(self):
        company = self.main_pos_config.company_id
        fiscal = company._l10n_do_fiscal_default_sales_journal()
        # A new business creates its shop from the point of sale's own onboarding.
        config = self.env["pos.config"].browse(self.env["pos.config"].load_onboarding_retail_scenario()["config_id"])
        config.write(
            {
                "pricelist_id": self.main_pos_config.pricelist_id.id,
                "available_pricelist_ids": [Command.set(self.main_pos_config.pricelist_id.ids)],
            }
        )
        self.assertEqual(config.journal_id, fiscal)
        self.assertEqual(config.l10n_do_pos_fiscal_family, "b")

        config.open_ui()
        # Opening the session checks the B02 numbering without reserving a number.
        self.assertEqual(self.authorizations["l10n_do_fiscal.b02_ncf"].next_number, 1)
        sale = self._sync("new-shop-sale", config=config)
        self.assertEqual(sale.account_move.journal_id, fiscal)
        self.assertEqual(sale.l10n_do_pos_fiscal_number, "B0200000001")

    def test_only_a_dominican_register_starts_with_a_fiscal_family(self):
        foreign = self.env["res.company"].create({"name": "Foreign shop", "country_id": self.env.ref("base.us").id})
        self.assertFalse(self.env["pos.config"]._l10n_do_pos_default_fiscal_family(foreign))
        self.assertEqual(
            self.env["pos.config"].default_get(["l10n_do_pos_fiscal_family"]), {"l10n_do_pos_fiscal_family": "b"}
        )

    def test_the_pos_settings_choose_the_fiscal_family(self):
        self.env["res.config.settings"].create(
            {"pos_config_id": self.main_pos_config.id, "pos_l10n_do_pos_fiscal_family": False}
        )
        self.assertFalse(self.main_pos_config.l10n_do_pos_fiscal_family)
        # The family cannot change while a session is open.
        arch = etree.fromstring(self.env["res.config.settings"].get_view()["arch"])
        (field,) = arch.xpath("//field[@name='pos_l10n_do_pos_fiscal_family']")
        self.assertEqual(field.get("readonly"), "pos_has_active_session")

    def test_a_b_series_session_opens_only_with_b02_numbering(self):
        self.authorizations["l10n_do_fiscal.b02_ncf"].action_suspend()
        with self.assertRaisesRegex(RedirectWarning, "No active B02 authorization"):
            self.main_pos_config.open_ui()
        # A cashier cannot register authorizations, and the register's address shows only an error's message.
        with self.assertRaisesRegex(UserError, "No active B02 authorization"):
            self.main_pos_config.with_user(self.pos_user).open_ui()
        self.authenticate("pos_user", "pos_user")
        response = self.url_open(f"/pos/ui/{self.main_pos_config.id}")
        self.assertEqual(response.status_code, 422)
        self.assertIn("No active B02 authorization", response.text)
        self.assertFalse(self.main_pos_config.current_session_id)

    def test_a_b_series_session_needs_b02_numbering_its_company_and_database_own(self):
        b02_auth = self.authorizations["l10n_do_fiscal.b02_ncf"]
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE l10n_do_fiscal_ncf_authorization SET issuer_rnc = '133662574' WHERE id = %s",
            [b02_auth.id],
        )
        self.env.invalidate_all()
        with self.assertRaisesRegex(RedirectWarning, "No active B02 authorization"):
            self.main_pos_config.open_ui()
        self.env.cr.execute(
            "UPDATE l10n_do_fiscal_ncf_authorization SET issuer_rnc = '131793916' WHERE id = %s",
            [b02_auth.id],
        )
        self.env.invalidate_all()
        self.env["ir.config_parameter"].sudo().set_str("database.uuid", "restored-copy")
        with self.assertRaisesRegex(UserError, "different copy of the Odoo database"):
            self.main_pos_config.open_ui()
        self.assertEqual(b02_auth.next_number, 1)

    def test_the_register_shows_a_missing_authorization_as_a_message(self):
        self.main_pos_config.open_ui()
        sale = self._sync("b-sale")
        final_consumer = self.main_pos_config.company_id.l10n_do_final_consumer_partner_id
        self.authorizations["l10n_do_fiscal.b04_ncf"].action_suspend()
        with self.assertRaisesRegex(UserError, "^No active B04 authorization") as refusal, self.env.cr.savepoint():
            self._sync("b-return", qty=-1, partner=final_consumer, refunded_line=sale.lines)
        self.assertNotIsInstance(refusal.exception, RedirectWarning)
        self.assertFalse(self.env["pos.order"].search([("uuid", "=", "b-return")]))

    def test_a_draft_sale_and_return_are_numbered_when_they_are_paid(self):
        self.main_pos_config.open_ui()
        final_consumer = self.main_pos_config.company_id.l10n_do_final_consumer_partner_id
        sale = self._sync("b-sale", draft=True)
        self.assertEqual((sale.state, sale.account_move), ("draft", self.env["account.move"]))
        sale = self._sync("b-sale")
        self.assertEqual((sale.state, sale.l10n_do_pos_fiscal_number), ("paid", "B0200000001"))

        # A return first refused for want of a B04 authorization is paid once it exists.
        self.authorizations["l10n_do_fiscal.b04_ncf"].action_suspend()
        self._sync("b-return", qty=-1, partner=final_consumer, refunded_line=sale.lines, draft=True)
        with self.assertRaisesRegex(UserError, "^No active B04 authorization"), self.env.cr.savepoint():
            self._sync("b-return", qty=-1, partner=final_consumer, refunded_line=sale.lines)
        replacement = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.main_pos_config.company_id.id,
                "document_type_id": self.env.ref("l10n_do_fiscal.b04_ncf").id,
                "sequence_start": 101,
                "sequence_end": 200,
                "authorized_on": "2020-01-01",
                "valid_through": "2099-12-31",
                "authority_reference": "DGII-TEST-2",
            }
        )
        replacement.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
        replacement.action_activate()
        refund = self._sync("b-return", qty=-1, partner=final_consumer, refunded_line=sale.lines)
        self.assertEqual(
            (refund.state, refund.l10n_do_pos_fiscal_number, refund.l10n_do_pos_modified_ncf),
            ("paid", "B0400000101", "B0200000001"),
        )

    def _days_ago(self, days):
        return fields.Date.context_today(self.main_pos_config) - timedelta(days=days)

    @freeze_time(NOON)
    def test_a_b_series_register_sells_until_the_ecf_only_date(self):
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = self._days_ago(-1)
        self.main_pos_config.open_ui()
        self.assertEqual(self._sync("b-before-ecf").l10n_do_pos_fiscal_number, "B0200000001")

    @freeze_time(NOON)
    def test_from_the_ecf_only_date_a_b_series_register_needs_a_declared_contingency(self):
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = self._days_ago(0)
        with self.assertRaisesRegex(UserError, "this company issues only electronic invoices") as refusal:
            self.main_pos_config.open_ui()
        self.assertNotIsInstance(refusal.exception, RedirectWarning)
        with self.assertRaisesRegex(UserError, "this company issues only electronic invoices"):
            self.main_pos_config.with_user(self.pos_user).open_ui()
        self.assertFalse(self.main_pos_config.current_session_id)
        self.assertEqual(self.authorizations["l10n_do_fiscal.b02_ncf"].next_number, 1)

    def _set_contingency(self, start=False, reference="OFV contingencia total"):
        company = self.main_pos_config.company_id
        Contingency = self.env["l10n_do_fiscal.contingency"].sudo()
        anchor_id = company._l10n_do_tax_unit_anchor_id()
        Contingency.search(
            [("company_id", "=", anchor_id), ("contingency_type", "=", "b_series_15d"), ("state", "=", "active")]
        ).write({"state": "closed"})
        if start and (reference or "").strip():
            Contingency.create(
                {
                    "company_id": anchor_id,
                    "contingency_type": "b_series_15d",
                    "date_start": start,
                    "authority_reference": reference.strip(),
                }
            )

    @freeze_time(NOON)
    def test_a_declared_contingency_lets_a_b_series_register_sell_for_15_calendar_days(self):
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = self._days_ago(30)
        self._set_contingency(self._days_ago(15))
        # Today is the 16th calendar day of the contingency.
        with self.assertRaisesRegex(UserError, "covered documents through"):
            self.main_pos_config.open_ui()

        # Today is its 15th calendar day.
        self._set_contingency(self._days_ago(14))
        self.main_pos_config.open_ui()
        self.assertEqual(self._sync("b-in-contingency").l10n_do_pos_fiscal_number, "B0200000001")

        # The session stays open after the contingency ends, and the next sale is refused.
        self._set_contingency(self._days_ago(15))
        with self.assertRaisesRegex(UserError, "covered documents through"), self.env.cr.savepoint():
            self._sync("b-after-contingency")
        self.assertFalse(self.env["pos.order"].search([("uuid", "=", "b-after-contingency")]))
        self.assertEqual(self.authorizations["l10n_do_fiscal.b02_ncf"].next_number, 2)

    @freeze_time(NOON)
    def test_from_the_ecf_only_date_a_b_series_return_goes_to_the_back_office(self):
        self.main_pos_config.open_ui()
        sale = self._sync("b-sale-before-ecf")
        company = self.main_pos_config.company_id
        final_consumer = company.l10n_do_final_consumer_partner_id
        company.l10n_do_fiscal_ecf_only_from = self._days_ago(0)
        for uuid, start in (("b-return-after-ecf", False), ("b-return-after-window", self._days_ago(15))):
            self._set_contingency(start)
            with (
                self.assertRaisesRegex(UserError, "Issue it from the sale's invoice in Invoicing"),
                self.env.cr.savepoint(),
            ):
                self._sync(uuid, qty=-1, partner=final_consumer, refunded_line=sale.lines)
            self.assertFalse(self.env["pos.order"].search([("uuid", "=", uuid)]))
        self.assertEqual(self.authorizations["l10n_do_fiscal.b04_ncf"].next_number, 1)

    @freeze_time(NOON)
    def test_inside_a_contingency_a_b_series_register_returns_a_sale(self):
        self.main_pos_config.open_ui()
        sale = self._sync("b-sale-before-ecf")
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = self._days_ago(30)
        self._set_contingency(self._days_ago(3))
        refund = self._sync(
            "b-return-in-contingency",
            qty=-1,
            partner=company.l10n_do_final_consumer_partner_id,
            refunded_line=sale.lines,
        )
        self.assertEqual(refund.l10n_do_pos_fiscal_number, "B0400000001")

    @freeze_time(NOON)
    def test_a_b_series_register_sells_on_the_day_a_contingency_starts(self):
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = self._days_ago(30)
        self._set_contingency(self._days_ago(0))
        self.main_pos_config.open_ui()
        self.assertEqual(self._sync("b-on-start-day").l10n_do_pos_fiscal_number, "B0200000001")

    def test_with_no_time_zone_a_b_series_sale_takes_the_dominican_date(self):
        self.env.user.tz = False
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 1)
        # 21:00 on 31 October in Santo Domingo.
        with freeze_time("2026-11-01 01:00:00"):
            self.main_pos_config.open_ui()
            order = self._sync("b-evening-before")
        self.assertEqual(order.l10n_do_pos_fiscal_number, "B0200000001")
        self.assertEqual(order.account_move.invoice_date, date(2026, 10, 31))

    def test_a_contingency_counts_only_with_its_oficina_virtual_reference(self):
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = self._days_ago(30)
        for reference in (False, "  "):
            self._set_contingency(self._days_ago(0), reference=reference)
            with self.assertRaisesRegex(UserError, "this company issues only electronic invoices"):
                self.main_pos_config.open_ui()

    def test_without_a_date_of_its_own_a_register_is_not_blocked_until_a_date_is_recorded(self):
        with freeze_time(NOON):
            self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
            with self.assertRaisesRegex(UserError, "From 11/15/2026 this company issues only electronic invoices"):
                self.main_pos_config.with_user(self.pos_user).open_ui()
            self.assertFalse(self.main_pos_config.current_session_id)
            self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = False
            self.main_pos_config.open_ui()
            self.assertEqual(self._sync("b-without-a-date").l10n_do_pos_fiscal_number, "B0200000001")

    def test_pos_loads_consumer_id_valid_for_domestic_and_foreign_passport_buyers(self):
        foreign_buyer = self.env["res.partner"].create(
            {"name": "Turista", "country_id": self.env.ref("base.us").id, "vat": "US-P12345"}
        )
        self.main_pos_config.open_ui()
        data = self.main_pos_config.current_session_id.load_data({"models": ["res.partner"], "only_records": True})
        by_id = {row["id"]: row for row in data["res.partner"]}
        self.assertTrue(by_id[self.rnc_customer.id]["l10n_do_consumer_id_valid"])
        self.assertTrue(by_id[foreign_buyer.id]["l10n_do_consumer_id_valid"])
        self.assertFalse(by_id[foreign_buyer.id]["l10n_do_tax_id_valid"])
        self.assertFalse(
            by_id[self.main_pos_config.company_id.l10n_do_final_consumer_partner_id.id]["l10n_do_consumer_id_valid"]
        )

    def test_a_company_without_e_cf_does_not_send_the_cashier_to_an_e_series_register(self):
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = date(2020, 1, 1)
        with self.assertRaises(UserError) as refusal:
            self.main_pos_config.open_ui()
        self.assertNotIn("E-series register", refusal.exception.args[0])

    def test_a_register_without_a_fiscal_series_still_loads_the_last_b_series_day(self):
        # Its earlier B-series sales are returned as B-series, so it checks the same day before payment.
        self.main_pos_config.l10n_do_pos_fiscal_family = False
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = date(2099, 1, 1)
        self.main_pos_config.open_ui()
        data = self.main_pos_config.current_session_id.load_data({"models": ["pos.config"], "only_records": True})
        self.assertEqual(data["pos.config"][0]["_l10n_do_pos_b_series_through"], "2098-12-31")

    def test_a_cashier_behind_dominican_time_is_stopped_on_a_b01_authorization_expired_in_santo_domingo(self):
        self.authorizations["l10n_do_fiscal.b01_ncf"].action_suspend()
        with freeze_time("2026-10-20 16:00:00"):
            authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": self.main_pos_config.company_id.id,
                    "document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                    "sequence_start": 1001,
                    "sequence_end": 1100,
                    "authorized_on": "2020-01-01",
                    "valid_through": "2026-10-31",
                    "authority_reference": "DGII-TEST",
                }
            )
            authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
            authorization.action_activate()
        self.pos_user.tz = "America/Los_Angeles"
        # 00:30 on 1 November in Santo Domingo, 20:30 on 31 October in Los Angeles: the invoice takes 1 November.
        with freeze_time("2026-11-01 04:30:00"):
            self.assertIn("B01", self.main_pos_config.with_user(self.pos_user)._l10n_do_pos_unnumbered_documents())

    def test_the_register_loads_the_last_day_it_can_number_b_series_sales(self):
        company = self.main_pos_config.company_id

        def through():
            data = self.main_pos_config.current_session_id.load_data({"models": ["pos.config"], "only_records": True})
            return data["pos.config"][0]["_l10n_do_pos_b_series_through"]

        with freeze_time(NOON):
            company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 25)
            self.main_pos_config.open_ui()
            self.assertEqual(through(), "2026-11-24")
            # A session opened earlier loads False once today is refused, and the register stops every sale.
            company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 20)
            self.assertFalse(through())

    def test_a_sale_after_the_last_b_series_day_is_stopped_before_payment(self):
        self.main_pos_config.with_user(self.pos_user).open_ui()
        # The session loaded a last B-series day that has passed in Santo Domingo, whatever the real date.
        with patch.object(
            type(self.env["res.company"]), "_l10n_do_fiscal_b_series_allowed_through", lambda company: date(2026, 1, 1)
        ):
            self.start_pos_tour(
                "l10n_do_pos_sale_after_the_last_b_series_day_is_stopped", pos_config=self.main_pos_config
            )
        self.assertFalse(
            self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id), ("state", "!=", "draft")])
        )

    def test_a_register_user_behind_dominican_time_sells_on_a_contingencys_first_day(self):
        company = self.main_pos_config.company_id
        self.env.user.tz = "America/Los_Angeles"
        company.l10n_do_fiscal_ecf_only_from = date(2026, 10, 1)
        self._set_contingency(date(2026, 11, 20))
        # 00:30 on the 20th in Santo Domingo, the contingency's first day, and 20:30 on the 19th in Los Angeles.
        with freeze_time("2026-11-20 04:30:00"):
            self.main_pos_config.open_ui()
            order = self._sync("b-first-contingency-day")
        self.assertEqual(order.l10n_do_pos_fiscal_number, "B0200000001")
        self.assertEqual(order.account_move.invoice_date, date(2026, 11, 20))
        self.assertEqual(order.account_move.state, "posted")

    def test_the_date_the_accountant_records_opens_the_register_for_the_cashier(self):
        company = self.main_pos_config.company_id
        accountant = new_test_user(
            self.env,
            "do_accountant",
            groups="account.group_account_manager",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )
        window = self.env["l10n_do_fiscal.ecf.contingency"]
        values = {
            "ecf_only_from": self._days_ago(30),
            "contingency_start": self._days_ago(7),
            "contingency_reference": "OFV contingencia total",
        }
        with self.assertRaises(AccessError):
            window.with_user(self.pos_user).create(values)
        window.with_user(accountant).create(values).action_save()
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.assertEqual(self.main_pos_config.current_session_id.l10n_do_pos_fiscal_family, "b")

    def _open_session(self):
        """Open the register's session as its cashier does, counting the cash."""
        self.main_pos_config.open_ui()
        self.main_pos_config.current_session_id.set_opening_control(0, "")

    def test_a_sale_paid_before_the_ecf_only_date_keeps_its_b_series_ncf_when_it_syncs_after_midnight(self):
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        # 23:30 on 14 November in Santo Domingo.
        with freeze_time("2026-11-15 03:30:00"):
            self._open_session()
            self._sync("b-drafted-before-midnight", draft=True)
        # 00:05 on 15 November: one sale waited offline, and two reached the server late, right after their payment.
        # The register had synced one of those two unpaid before.
        with freeze_time("2026-11-15 04:05:00"):
            queued = self._sync("b-queued-before-midnight", paid_at="2026-11-15 03:58:00")
            live = self._sync("b-live-before-midnight", paid_at="2026-11-15 03:59:30", live=True)
            drafted = self._sync("b-drafted-before-midnight", paid_at="2026-11-15 03:59:40", live=True)
            with self.assertRaisesRegex(UserError, "issues only electronic invoices"), self.env.cr.savepoint():
                self._sync("b-after-midnight", paid_at="2026-11-15 04:01:00")
        self.assertEqual(
            [(order.l10n_do_pos_fiscal_number, order.account_move.invoice_date) for order in queued + live + drafted],
            [
                ("B0200000001", date(2026, 11, 14)),
                ("B0200000002", date(2026, 11, 14)),
                ("B0200000003", date(2026, 11, 14)),
            ],
        )
        # Odoo still dates the sale the register showed with its own clock.
        self.assertEqual(live.date_order, fields.Datetime.to_datetime("2026-11-15 04:05:00"))
        self.assertFalse(self.env["pos.order"].search([("uuid", "=", "b-after-midnight")]))

    def test_a_sale_keeps_its_payment_day_only_within_its_session_and_the_delay_of_its_sync(self):
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        # 23:00 on 13 November in Santo Domingo.
        with freeze_time("2026-11-14 03:00:00"):
            self._open_session()
        # 00:05 on 15 November.
        with freeze_time("2026-11-15 04:05:00"):
            for uuid, values in (
                ("b-queued-over-a-day", {"paid_at": "2026-11-14 04:00:00"}),
                # Right after payment, a register clock 25 minutes behind Odoo's.
                ("b-slow-clock", {"paid_at": "2026-11-15 03:40:00", "live": True}),
            ):
                with self.assertRaisesRegex(UserError, "issues only electronic invoices"), self.env.cr.savepoint():
                    self._sync(uuid, **values)
                self.assertFalse(self.env["pos.order"].search([("uuid", "=", uuid)]))
            # Paid at 00:10 on 14 November, 23 hours and 55 minutes before it syncs.
            queued = self._sync("b-queued-under-a-day", paid_at="2026-11-14 04:10:00")
        self.assertEqual(
            (queued.l10n_do_pos_fiscal_number, queued.account_move.invoice_date), ("B0200000001", date(2026, 11, 14))
        )

    def test_a_sale_paid_before_its_session_opened_counts_the_day_it_syncs(self):
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        # 23:50 on 14 November.
        with freeze_time("2026-11-15 03:50:00"):
            self._open_session()
        with (
            freeze_time("2026-11-15 04:05:00"),
            self.assertRaisesRegex(UserError, "issues only electronic invoices"),
            self.env.cr.savepoint(),
        ):
            self._sync("b-before-session", paid_at="2026-11-15 03:45:00")
        self.assertFalse(self.env["pos.order"].search([("uuid", "=", "b-before-session")]))

    def test_a_sale_dated_after_odoos_clock_counts_today(self):
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        with freeze_time("2026-11-15 03:30:00"):
            self._open_session()
        # At 23:58 on 14 November, a register clock already past midnight.
        with freeze_time("2026-11-15 03:58:00"):
            ahead = self._sync("b-clock-ahead", paid_at="2026-11-15 04:01:00")
        self.assertEqual(
            (ahead.l10n_do_pos_fiscal_number, ahead.account_move.invoice_date), ("B0200000001", date(2026, 11, 14))
        )

    def test_only_a_sale_the_register_took_carries_the_day_of_its_payment(self):
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        with freeze_time("2026-11-15 03:30:00"):
            self._open_session()
            sale = self._sync("b-sale-before-midnight")
        session = self.main_pos_config.current_session_id
        orders = self.env["pos.order"]
        paid = {"uuid": "b-paid", "state": "paid", "source": "pos", "date_order": "2026-11-15 03:58:00"}
        with freeze_time("2026-11-15 04:05:00"):
            for variant in ({}, {"source": False}):
                payment = orders._l10n_do_pos_register_payment({**paid, **variant}, session)
                self.assertEqual(payment, _RegisterPayment("b-paid", date(2026, 11, 14)))
            for variant in ({"state": "draft"}, {"source": "kiosk"}, {"date_order": False}):
                self.assertIsNone(orders._l10n_do_pos_register_payment({**paid, **variant}, session))
            # A JSON context cannot carry a payment, and a payment counts only for its own sale.
            for payment, day in (
                ({"uuid": sale.uuid, "day": "2026-11-14"}, date(2026, 11, 15)),
                (_RegisterPayment("another-sale", date(2026, 11, 14)), date(2026, 11, 15)),
                (_RegisterPayment(sale.uuid, date(2026, 11, 14)), date(2026, 11, 14)),
            ):
                self.assertEqual(sale.with_context(l10n_do_pos_register_payment=payment)._l10n_do_pos_sale_day(), day)

    def test_a_sale_paid_outside_the_register_after_midnight_counts_the_day_of_its_payment(self):
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        with freeze_time("2026-11-15 03:30:00"):
            self._open_session()
            draft = self._sync("b-paid-online", draft=True)
        # 00:05 on 15 November, an online payment completes the order the register synced unpaid at 23:30.
        with freeze_time("2026-11-15 04:05:00"):
            draft.add_payment(
                {
                    "amount": draft.amount_total,
                    "payment_method_id": self.main_pos_config.payment_method_ids[:1].id,
                    "pos_order_id": draft.id,
                }
            )
            with self.assertRaisesRegex(UserError, "issues only electronic invoices"):
                draft._process_saved_order(False)

    def test_a_return_paid_before_the_ecf_only_date_gets_its_b04_when_it_syncs_after_midnight(self):
        company = self.main_pos_config.company_id
        company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        with freeze_time("2026-11-15 03:30:00"):
            self._open_session()
            sale = self._sync("b-sale-before-midnight")
        with freeze_time("2026-11-15 04:05:00"):
            refund = self._sync(
                "b-return-before-midnight",
                qty=-1,
                partner=company.l10n_do_final_consumer_partner_id,
                refunded_line=sale.lines,
                paid_at="2026-11-15 03:58:00",
            )
        self.assertEqual(
            (refund.l10n_do_pos_fiscal_number, refund.account_move.invoice_date), ("B0400000001", date(2026, 11, 14))
        )

    def test_a_sale_paid_on_the_last_day_of_its_ncfs_is_numbered_when_it_syncs_after_midnight(self):
        self.authorizations["l10n_do_fiscal.b01_ncf"].action_suspend()
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.main_pos_config.company_id.id,
                "document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                "sequence_start": 501,
                "sequence_end": 600,
                "authorized_on": "2020-01-01",
                "valid_through": "2026-10-31",
                "authority_reference": "DGII-TEST",
            }
        )
        authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
        with freeze_time("2026-10-20 16:00:00"):
            authorization.action_activate()
        # 23:30 on 31 October in Santo Domingo.
        with freeze_time("2026-11-01 03:30:00"):
            self._open_session()
        # 00:05 on 1 November.
        with freeze_time("2026-11-01 04:05:00"):
            order = self._sync("b-last-ncf-day", partner=self.rnc_customer, paid_at="2026-11-01 03:59:00")
        self.assertEqual(
            (order.l10n_do_pos_fiscal_number, order.account_move.invoice_date), ("B0100000501", date(2026, 10, 31))
        )

    def test_zero_total_b_series_sale_syncs_without_invoice_and_session_closes(self):
        self._open_session()
        config = self.main_pos_config
        session = config.current_session_id
        product = self.env["product.product"].search([("name", "=", "B-series good")])
        now = fields.Datetime.to_string(fields.Datetime.now())
        uuid = "b-zero-total-sale"
        self.env["pos.order"].with_context(current_order_uuid=uuid).sync_from_ui(
            [
                {
                    "uuid": uuid,
                    "name": uuid,
                    "session_id": session.id,
                    "partner_id": False,
                    "pricelist_id": config.pricelist_id.id,
                    "user_id": self.env.uid,
                    "date_order": now,
                    "state": "paid",
                    "amount_paid": 0.0,
                    "amount_return": 0.0,
                    "amount_tax": 0.0,
                    "amount_total": 0.0,
                    "lines": [
                        [
                            0,
                            0,
                            {
                                "uuid": f"{uuid}-line",
                                "product_id": product.id,
                                "qty": 1,
                                "price_unit": 100.0,
                                "discount": 100.0,
                                "price_subtotal": 0.0,
                                "price_subtotal_incl": 0.0,
                                "tax_ids": [Command.set(product.taxes_id.ids)],
                            },
                        ]
                    ],
                    "payment_ids": [],
                }
            ]
        )
        order = self.env["pos.order"].search([("uuid", "=", uuid)])
        self.assertEqual(order.state, "paid")
        self.assertFalse(order.to_invoice)
        self.assertFalse(order.account_move)
        self.assertFalse(order.l10n_do_pos_fiscal_status_message)
        session.close_session_from_ui()
        self.assertEqual(session.state, "closed")
        self.assertEqual(order.state, "done")
        self.assertFalse(order._l10n_do_pos_fiscal_series_is_unresolved())

    def test_zero_total_b_series_sale_preserves_extra_closing_entries(self):
        self._open_session()
        config = self.main_pos_config
        session = config.current_session_id
        company = config.company_id
        has_pos_stock = bool(
            self.env["ir.module.module"]
            .sudo()
            .search_count([("name", "=", "pos_stock"), ("state", "=", "installed")])
        )
        now = fields.Datetime.to_string(fields.Datetime.now())
        uuid = "b-zero-total-extra-lines"
        if has_pos_stock:
            base_product = self.env["product.product"].search([("name", "=", "B-series good")], limit=1)
            categ = self.env["product.category"].create(
                {
                    "name": "B-series Stock Valuation Test",
                    "property_valuation": "real_time",
                    "property_cost_method": "standard",
                }
            )
            expense_account = categ.property_account_expense_categ_id
            stock_account = categ.property_stock_valuation_account_id
            if not expense_account:
                expense_account = self.env["account.account"].search(
                    [("account_type", "=", "expense"), ("company_ids", "in", [company.id])], limit=1
                )
                categ.property_account_expense_categ_id = expense_account
            if not stock_account:
                stock_account = self.env["account.account"].search(
                    [("account_type", "=", "asset_current"), ("company_ids", "in", [company.id])], limit=1
                )
                categ.property_stock_valuation_account_id = stock_account
            product = self.env["product.product"].create(
                {
                    "name": "B-series storable good",
                    "available_in_pos": True,
                    "is_storable": True,
                    "standard_price": 45.0,
                    "list_price": 100.0,
                    "categ_id": categ.id,
                    "taxes_id": [Command.set(base_product.taxes_id.ids)],
                }
            )
            self.env["pos.order"].with_context(current_order_uuid=uuid).sync_from_ui(
                [
                    {
                        "uuid": uuid,
                        "name": uuid,
                        "session_id": session.id,
                        "partner_id": False,
                        "pricelist_id": config.pricelist_id.id,
                        "user_id": self.env.uid,
                        "date_order": now,
                        "state": "paid",
                        "amount_paid": 0.0,
                        "amount_return": 0.0,
                        "amount_tax": 0.0,
                        "amount_total": 0.0,
                        "lines": [
                            [
                                0,
                                0,
                                {
                                    "uuid": f"{uuid}-line",
                                    "product_id": product.id,
                                    "qty": 1,
                                    "price_unit": 100.0,
                                    "discount": 100.0,
                                    "price_subtotal": 0.0,
                                    "price_subtotal_incl": 0.0,
                                    "tax_ids": [Command.set(product.taxes_id.ids)],
                                },
                            ]
                        ],
                        "payment_ids": [],
                    }
                ]
            )
            order = self.env["pos.order"].search([("uuid", "=", uuid)])
            self.assertEqual(order.state, "paid")
            self.assertFalse(order.account_move)
            session.close_session_from_ui()
            self.assertEqual(session.state, "closed")
            self.assertEqual(order.state, "done")
            closing_moves = session.sale_move_ids.filtered(lambda m: m.state == "posted")
            self.assertTrue(closing_moves, "Expected posted closing entry for real-time stock valuation")
            lines = closing_moves.line_ids
            self.assertAlmostEqual(
                sum(lines.filtered(lambda l: l.account_id == expense_account).mapped("debit")), 45.0, places=2
            )
            self.assertAlmostEqual(
                sum(lines.filtered(lambda l: l.account_id == stock_account).mapped("credit")), 45.0, places=2
            )
        else:
            product = self.env["product.product"].search([("name", "=", "B-series good")], limit=1)
            expense_account = self.env["account.account"].search(
                [("account_type", "=", "expense"), ("company_ids", "in", [company.id])], limit=1
            )
            asset_account = self.env["account.account"].search(
                [("account_type", "=", "asset_current"), ("company_ids", "in", [company.id])], limit=1
            )
            self.env["pos.order"].with_context(current_order_uuid=uuid).sync_from_ui(
                [
                    {
                        "uuid": uuid,
                        "name": uuid,
                        "session_id": session.id,
                        "partner_id": False,
                        "pricelist_id": config.pricelist_id.id,
                        "user_id": self.env.uid,
                        "date_order": now,
                        "state": "paid",
                        "amount_paid": 0.0,
                        "amount_return": 0.0,
                        "amount_tax": 0.0,
                        "amount_total": 0.0,
                        "lines": [
                            [
                                0,
                                0,
                                {
                                    "uuid": f"{uuid}-line",
                                    "product_id": product.id,
                                    "qty": 1,
                                    "price_unit": 100.0,
                                    "discount": 100.0,
                                    "price_subtotal": 0.0,
                                    "price_subtotal_incl": 0.0,
                                    "tax_ids": [Command.set(product.taxes_id.ids)],
                                },
                            ]
                        ],
                        "payment_ids": [],
                    }
                ]
            )
            order = self.env["pos.order"].search([("uuid", "=", uuid)])
            extra = [
                Command.create({"name": "COGS test", "account_id": expense_account.id, "debit": 45.0, "credit": 0.0}),
                Command.create({"name": "Stock test", "account_id": asset_account.id, "debit": 0.0, "credit": 45.0}),
            ]
            with patch.object(type(session), "_prepare_session_closing_extra_line_commands", return_value=extra):
                session.close_session_from_ui()
            self.assertEqual(session.state, "closed")
            self.assertEqual(order.state, "done")
            closing_moves = session.sale_move_ids.filtered(lambda m: m.state == "posted")
            self.assertTrue(closing_moves)
            self.assertAlmostEqual(sum(closing_moves.line_ids.mapped("debit")), 45.0, places=2)
            self.assertAlmostEqual(sum(closing_moves.line_ids.mapped("credit")), 45.0, places=2)
