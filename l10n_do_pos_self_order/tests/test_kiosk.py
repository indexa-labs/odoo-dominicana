"""A self-order kiosk on a B-series register."""

from freezegun import freeze_time
from odoo.addons.l10n_do_pos.tests.common import BSeriesPosCommon
from odoo.tests import tagged

from .common import KioskCommon

MASKED_REFUSAL = "We cannot take orders here right now. You can order and pay at the counter."


@tagged("post_install", "-at_install")
class BSeriesKioskTests(KioskCommon, BSeriesPosCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.good = cls.env["product.product"].search([("name", "=", "B-series good")])
        kiosk_categ = cls.env["pos.category"].create({"name": "Kiosk test"})
        # Below RD$ 250,000.00 untaxed (RD$ 250,000.00 total with 18% ITBIS): allowed on B02 without buyer ID.
        cls.below_untaxed_threshold = cls.good.copy(
            {
                "name": "B-series below untaxed threshold",
                "list_price": 211864.41,
                "pos_categ_ids": [kiosk_categ.id],
            }
        )
        # Reaches RD$ 250,000.00 untaxed (DGII Format 607 B02 consumer identity threshold).
        cls.premium = cls.good.copy(
            {
                "name": "B-series premium",
                "list_price": 250000.00,
                "pos_categ_ids": [kiosk_categ.id],
            }
        )
        cls._make_kiosk(cls.main_pos_config)

    def _ordered(self, response):
        return self.env["pos.order"].browse(response["result"]["pos.order"][0]["id"])

    def test_a_kiosk_sale_is_invoiced_as_a_b02_with_its_ncf_once_paid(self):
        # The kiosk cannot choose the document or a customer with an RNC.
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        order = self._ordered(
            self.kiosk_order(
                self.main_pos_config,
                self.good,
                2,
                to_invoice=False,
                partner_id=self.rnc_customer.id,
                l10n_do_pos_document_type_id=b01.id,
            )
        )
        self.assertEqual(order.partner_id, self.main_pos_config.company_id.l10n_do_final_consumer_partner_id)
        self.assertEqual(order.l10n_do_pos_document_type_id, self.env.ref("l10n_do_fiscal.b02_ncf"))
        self.assertFalse(order.account_move)

        self.pay_at_kiosk(order, self.main_pos_config.payment_method_ids[:1])

        self.assertEqual(order.account_move.state, "posted")
        self.assertEqual(order.account_move.amount_total, 236)
        self.assertEqual(order.l10n_do_pos_fiscal_number, "B0200000001")
        printed = order._load_pos_self_data_read(order, self.main_pos_config)[0]
        self.assertEqual(printed["l10n_do_pos_fiscal_number"], "B0200000001")

    def test_a_kiosk_payment_reported_twice_invoices_the_sale_once(self):
        order = self._ordered(self.kiosk_order(self.main_pos_config, self.good))
        self.pay_at_kiosk(order, self.main_pos_config.payment_method_ids[:1])
        invoice = order.account_move
        order._send_payment_result("Success")
        self.assertEqual(order.account_move, invoice)
        self.assertEqual(self.authorizations["l10n_do_fiscal.b02_ncf"].next_number, 2)

    def test_the_kiosk_refuses_an_order_that_needs_the_buyers_identity(self):
        # Untaxed < 250,000 (even when total with 18% ITBIS >= 250,000) is allowed on a B-series kiosk.
        allowed = self._ordered(self.kiosk_order(self.main_pos_config, self.below_untaxed_threshold))
        self.assertTrue(allowed)
        allowed.unlink()

        response = self.kiosk_order(self.main_pos_config, self.premium)
        self.assertEqual(
            response["error"]["data"]["message"],
            "For orders of RD$ 250,000.00 or more before taxes, we need your RNC, cédula, or passport. "
            "You can order and pay at the counter.",
        )
        self.assertFalse(self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id)]))

    def test_the_kiosk_refuses_an_order_it_could_not_number(self):
        self.authorizations["l10n_do_fiscal.b02_ncf"].action_suspend()
        response = self.kiosk_order(self.main_pos_config, self.good)
        self.assertEqual(response["error"]["data"]["message"], MASKED_REFUSAL)

    def _assert_masked(self, reason):
        """An order is refused with the masked message, and the log keeps the real `reason`."""
        with self.assertLogs("odoo.addons.l10n_do_pos_self_order.models.pos_order", "WARNING") as logs:
            response = self.kiosk_order(self.main_pos_config, self.good)
        self.assertEqual(response["error"]["data"]["message"], MASKED_REFUSAL)
        self.assertIn(reason, logs.output[0])
        self.assertFalse(self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id)]))

    def test_an_open_kiosk_masks_a_passed_ecf_only_date(self):
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = "2020-01-01"
        self._assert_masked("this company issues only electronic invoices")

    def test_a_kiosk_behind_dominican_time_passes_its_numbering_check_on_a_contingencys_first_day(self):
        # The kiosk works as its default user.
        self.pos_user.tz = "America/Los_Angeles"
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = "2026-10-01"
        self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.main_pos_config.company_id.id,
                "contingency_type": "b_series_15d",
                "date_start": "2026-11-20",
                "authority_reference": "OFV contingencia total",
            }
        )
        # 00:30 on the 20th in Santo Domingo, the contingency's first day, and 20:30 on the 19th in Los Angeles:
        # the sale's invoice takes the Dominican date, so the kiosk's check lets the order through.
        with freeze_time("2026-11-20 04:30:00"):
            self.env["pos.order"].with_user(self.pos_user)._l10n_do_pos_check_self_order_numbering(
                self.main_pos_config.with_user(self.pos_user)
            )

    def test_a_kiosk_opening_its_session_masks_a_passed_ecf_only_date(self):
        self.main_pos_config.current_session_id.state = "closed"
        self.main_pos_config.company_id.l10n_do_fiscal_ecf_only_from = "2020-01-01"
        self._assert_masked("this company issues only electronic invoices")

    def test_a_kiosk_opens_its_session_once_the_date_allows_it(self):
        self.main_pos_config.current_session_id.state = "closed"
        self._ordered(self.kiosk_order(self.main_pos_config, self.good))
        self.assertTrue(self.main_pos_config.current_session_id)

    def test_a_kiosk_customer_is_sent_to_the_counter_for_an_order_that_needs_their_identity(self):
        self.start_tour(self.main_pos_config._get_self_order_route(), "l10n_do_pos_self_order_identity_threshold")
        self.assertFalse(self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id)]))
