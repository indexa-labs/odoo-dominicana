"""Browser tour for a B-series register on Odoo 20."""

from datetime import date

from lxml import etree
from odoo import Command, fields
from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.exceptions import RedirectWarning, UserError
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class BSeriesPosTourTests(TestPointOfSaleHttpCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.main_pos_config.company_id
        do, dop = cls.env.ref("base.do"), cls.env.ref("base.DOP")
        dop.active = True
        company.write(
            {"country_id": do.id, "account_fiscal_country_id": do.id, "currency_id": dop.id, "vat": "131793916"}
        )
        company._l10n_do_fiscal_enable_journal_documents()
        company._l10n_do_fiscal_ensure_final_consumer()
        cls.rnc_customer = cls.env["res.partner"].create(
            {"name": "Cliente Crédito Fiscal", "vat": "101850043", "country_id": do.id}
        )
        tax_group = cls.env["account.tax.group"].create({"name": "B ITBIS", "company_id": company.id})
        tax = cls.env["account.tax"].create(
            {
                "name": "B ITBIS 18",
                "tax_group_id": tax_group.id,
                "amount": 18,
                "type_tax_use": "sale",
                "company_id": company.id,
                "l10n_do_tax_classification": "itbis_18",
            }
        )
        cls.env["product.product"].create(
            {"name": "B-series good", "available_in_pos": True, "list_price": 100, "taxes_id": tax.ids}
        )
        pricelist = cls.env["product.pricelist"].create({"name": "B DOP", "currency_id": dop.id})
        cls.authorizations = {}
        for xmlid, valid_through in (
            ("l10n_do_fiscal.b01_ncf", "2099-12-31"),
            ("l10n_do_fiscal.b02_ncf", False),
            # Credit notes do not expire (DGII Norma General 06-2018, article 9).
            ("l10n_do_fiscal.b04_ncf", False),
        ):
            authorization = cls.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": company.id,
                    "document_type_id": cls.env.ref(xmlid).id,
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
            cls.authorizations[xmlid] = authorization
        cls.main_pos_config.write(
            {
                "l10n_do_pos_fiscal_family": "b",
                "pricelist_id": pricelist.id,
                "available_pricelist_ids": [(6, 0, pricelist.ids)],
            }
        )

    def _sync(self, uuid, qty=1, partner=None, refunded_line=None, config=None):
        """Sync one paid POS order of `qty` B-series goods, a return when `refunded_line` is given."""
        config = config or self.main_pos_config
        session = config.current_session_id
        product = self.env["product.product"].search([("name", "=", "B-series good")])
        now = fields.Datetime.to_string(fields.Datetime.now())
        total = round(qty * 118.0, 2)
        line = {
            "product_id": product.id,
            "qty": qty,
            "price_unit": 100,
            "price_subtotal": qty * 100.0,
            "price_subtotal_incl": total,
            "tax_ids": [Command.set(product.taxes_id.ids)],
        }
        if refunded_line:
            line["refunded_orderline_id"] = refunded_line.id
        self.env["pos.order"].sync_from_ui(
            [
                {
                    "uuid": uuid,
                    "name": uuid,
                    "session_id": session.id,
                    "partner_id": partner.id if partner else False,
                    "pricelist_id": config.pricelist_id.id,
                    "user_id": self.env.uid,
                    "date_order": now,
                    "amount_paid": total,
                    "amount_return": 0,
                    "amount_tax": round(total - qty * 100.0, 2),
                    "amount_total": total,
                    "lines": [Command.create(line)],
                    "payment_ids": [
                        Command.create(
                            {
                                "amount": total,
                                "payment_method_id": config.payment_method_ids[:1].id,
                                "name": now,
                            }
                        )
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
        company = self.main_pos_config.company_id
        company.vat = "133662574"
        with self.assertRaisesRegex(RedirectWarning, "No active B02 authorization"):
            self.main_pos_config.open_ui()
        company.vat = "131793916"
        self.env["ir.config_parameter"].sudo().set_str("database.uuid", "restored-copy")
        with self.assertRaisesRegex(UserError, "different copy of the Odoo database"):
            self.main_pos_config.open_ui()
        self.assertEqual(self.authorizations["l10n_do_fiscal.b02_ncf"].next_number, 1)

    def test_the_register_shows_a_missing_authorization_as_a_message(self):
        self.main_pos_config.open_ui()
        sale = self._sync("b-sale")
        final_consumer = self.main_pos_config.company_id.l10n_do_final_consumer_partner_id
        self.authorizations["l10n_do_fiscal.b04_ncf"].action_suspend()
        with self.assertRaisesRegex(UserError, "^No active B04 authorization") as refusal, self.env.cr.savepoint():
            self._sync("b-return", qty=-1, partner=final_consumer, refunded_line=sale.lines)
        self.assertNotIsInstance(refusal.exception, RedirectWarning)
        self.assertFalse(self.env["pos.order"].search([("uuid", "=", "b-return")]))

    def test_returns_are_b04_credit_notes_and_the_session_closes(self):
        self.main_pos_config.open_ui()
        session = self.main_pos_config.current_session_id
        # A sale without a customer is the final consumer's B02.
        sale = self._sync("b-sale", qty=2)
        final_consumer = self.main_pos_config.company_id.l10n_do_final_consumer_partner_id
        self.assertEqual((sale.partner_id, sale.account_move.partner_id), (final_consumer, final_consumer))
        self.assertEqual(sale.l10n_do_pos_fiscal_number, "B0200000001")

        # Each partial return is a B04 credit note of the sale's invoice, modifying its NCF.
        for uuid, number in (("b-return-1", "B0400000001"), ("b-return-2", "B0400000002")):
            refund = self._sync(uuid, qty=-1, partner=final_consumer, refunded_line=sale.lines)
            note = refund.account_move
            self.assertEqual((note.move_type, note.reversed_entry_id), ("out_refund", sale.account_move))
            self.assertEqual(
                (refund.l10n_do_pos_fiscal_number, refund.l10n_do_pos_modified_ncf), (number, "B0200000001")
            )

        self.assertTrue(session.close_session_from_ui()["status"])
        self.assertEqual(session.state, "closed")

    def test_a_b01_invoice_is_credited_with_a_b04(self):
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.rnc_customer.id,
                "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                "invoice_line_ids": [Command.create({"name": "Servicio", "quantity": 1, "price_unit": 100})],
            }
        )
        invoice.action_post()
        self.assertEqual(invoice._l10n_do_get_ncf(), "B0100000001")

        def reverse():
            wizard = (
                self.env["account.move.reversal"]
                .with_context(active_model="account.move", active_ids=invoice.ids)
                .create({"journal_id": invoice.journal_id.id, "reason": "Devolución"})
            )
            self.assertEqual(wizard.l10n_latam_document_type_id, self.env.ref("l10n_do_fiscal.b04_ncf"))
            return self.env["account.move"].browse(wizard.refund_moves()["res_id"])

        note = reverse()
        note.action_post()
        self.assertEqual((note._l10n_do_get_ncf(), note._l10n_do_fiscal_modified_ncf()), ("B0400000001", "B0100000001"))

        # Without an active B04 authorization the credit note cannot be numbered.
        self.authorizations["l10n_do_fiscal.b04_ncf"].action_suspend()
        with self.assertRaisesRegex(RedirectWarning, "No active B04 authorization"), self.env.cr.savepoint():
            reverse().action_post()
