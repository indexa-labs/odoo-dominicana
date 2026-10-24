"""A self-order kiosk on a B-series register."""

from odoo.addons.l10n_do_pos.tests.common import BSeriesPosCommon
from odoo.tests import tagged

from .common import KioskCommon


@tagged("post_install", "-at_install")
class BSeriesKioskTests(KioskCommon, BSeriesPosCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.good = cls.env["product.product"].search([("name", "=", "B-series good")])
        # With 18% ITBIS it totals RD$ 250,000.00, the DGII's consumer identity threshold.
        cls.premium = cls.good.copy(
            {
                "name": "B-series premium",
                "list_price": 211864.41,
                "pos_categ_ids": [cls.env["pos.category"].create({"name": "Kiosk test"}).id],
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
        response = self.kiosk_order(self.main_pos_config, self.premium)
        self.assertEqual(
            response["error"]["data"]["message"],
            "For orders of RD$ 250,000.00 or more, we need your RNC or cédula. You can order and pay at the counter.",
        )
        self.assertFalse(self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id)]))

    def test_the_kiosk_refuses_an_order_it_could_not_number(self):
        self.authorizations["l10n_do_fiscal.b02_ncf"].action_suspend()
        response = self.kiosk_order(self.main_pos_config, self.good)
        self.assertEqual(
            response["error"]["data"]["message"],
            "We cannot take orders at this kiosk right now. You can order and pay at the counter.",
        )

    def test_a_kiosk_customer_is_sent_to_the_counter_for_an_order_that_needs_their_identity(self):
        self.start_tour(self.main_pos_config._get_self_order_route(), "l10n_do_pos_self_order_identity_threshold")
        self.assertFalse(self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id)]))
