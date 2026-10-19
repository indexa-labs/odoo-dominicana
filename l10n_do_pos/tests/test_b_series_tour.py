"""Browser tour for a B-series register on Odoo 20."""

from datetime import date, timedelta

from lxml import etree
from odoo import Command, fields
from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.exceptions import AccessError, RedirectWarning, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools import BinaryBytes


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
        company.l10n_do_final_consumer_partner_id = cls.env["res.partner"].create(
            {"name": "Consumidor final", "company_id": company.id}
        )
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
            authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
            authorization.action_activate()
            cls.authorizations[xmlid] = authorization
        cls.main_pos_config.write(
            {
                "l10n_do_pos_fiscal_family": "b",
                "pricelist_id": pricelist.id,
                "available_pricelist_ids": [(6, 0, pricelist.ids)],
            }
        )

    def _sync(self, uuid, qty=1, partner=None, refunded_line=None, config=None, draft=False):
        """Sync one paid POS order of `qty` B-series goods, a return when `refunded_line` is given.

        With `draft`, sync it as the register does before payment: unpaid and not yet numbered.
        """
        config = config or self.main_pos_config
        session = config.current_session_id
        product = self.env["product.product"].search([("name", "=", "B-series good")])
        now = fields.Datetime.to_string(fields.Datetime.now())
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

    def test_a_b_series_register_sells_until_the_ecf_only_date(self):
        self.main_pos_config.company_id.l10n_do_pos_ecf_only_from = self._days_ago(-1)
        self.main_pos_config.open_ui()
        self.assertEqual(self._sync("b-before-ecf").l10n_do_pos_fiscal_number, "B0200000001")

    def test_from_the_ecf_only_date_a_b_series_register_needs_a_declared_contingency(self):
        company = self.main_pos_config.company_id
        company.l10n_do_pos_ecf_only_from = self._days_ago(0)
        with self.assertRaisesRegex(UserError, "this company issues only electronic invoices") as refusal:
            self.main_pos_config.open_ui()
        self.assertNotIsInstance(refusal.exception, RedirectWarning)
        # A cashier is refused too; a date a month back keeps the cashier's time zone away from the boundary.
        company.l10n_do_pos_ecf_only_from = self._days_ago(30)
        with self.assertRaisesRegex(UserError, "this company issues only electronic invoices"):
            self.main_pos_config.with_user(self.pos_user).open_ui()
        self.assertFalse(self.main_pos_config.current_session_id)
        self.assertEqual(self.authorizations["l10n_do_fiscal.b02_ncf"].next_number, 1)

    def test_a_declared_contingency_lets_a_b_series_register_sell_for_15_calendar_days(self):
        company = self.main_pos_config.company_id
        company.write(
            {
                "l10n_do_pos_ecf_only_from": self._days_ago(30),
                "l10n_do_pos_contingency_start": self._days_ago(15),
                "l10n_do_pos_contingency_reference": "OFV contingencia total",
            }
        )
        # Today is the 16th calendar day of the contingency.
        with self.assertRaisesRegex(UserError, "covered sales through"):
            self.main_pos_config.open_ui()

        # Today is its 15th calendar day.
        company.l10n_do_pos_contingency_start = self._days_ago(14)
        self.main_pos_config.open_ui()
        self.assertEqual(self._sync("b-in-contingency").l10n_do_pos_fiscal_number, "B0200000001")

        # The session stays open after the contingency ends, and the next sale is refused.
        company.l10n_do_pos_contingency_start = self._days_ago(15)
        with self.assertRaisesRegex(UserError, "covered sales through"), self.env.cr.savepoint():
            self._sync("b-after-contingency")
        self.assertFalse(self.env["pos.order"].search([("uuid", "=", "b-after-contingency")]))
        self.assertEqual(self.authorizations["l10n_do_fiscal.b02_ncf"].next_number, 2)

    def test_from_the_ecf_only_date_a_b_series_return_goes_to_the_back_office(self):
        self.main_pos_config.open_ui()
        sale = self._sync("b-sale-before-ecf")
        self.main_pos_config.company_id.l10n_do_pos_ecf_only_from = self._days_ago(0)
        final_consumer = self.main_pos_config.company_id.l10n_do_final_consumer_partner_id
        with (
            self.assertRaisesRegex(UserError, "Issue it from the sale's invoice in Invoicing"),
            self.env.cr.savepoint(),
        ):
            self._sync("b-return-after-ecf", qty=-1, partner=final_consumer, refunded_line=sale.lines)
        self.assertFalse(self.env["pos.order"].search([("uuid", "=", "b-return-after-ecf")]))
        self.assertEqual(self.authorizations["l10n_do_fiscal.b04_ncf"].next_number, 1)

    def test_a_contingency_counts_only_with_its_oficina_virtual_reference(self):
        company = self.main_pos_config.company_id
        company.write(
            {"l10n_do_pos_ecf_only_from": self._days_ago(30), "l10n_do_pos_contingency_start": self._days_ago(0)}
        )
        for reference in (False, "  "):
            company.l10n_do_pos_contingency_reference = reference
            with self.assertRaisesRegex(UserError, "this company issues only electronic invoices"):
                self.main_pos_config.open_ui()

    def test_an_accountant_without_settings_rights_records_the_contingency(self):
        company = self.main_pos_config.company_id
        accountant = new_test_user(
            self.env,
            "do_accountant",
            groups="account.group_account_manager",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )
        self.assertFalse(accountant.has_group("base.group_erp_manager"))
        with self.assertRaises(AccessError):
            company.with_user(accountant).l10n_do_pos_contingency_reference = "OFV contingencia total"
        window = self.env["l10n_do_pos.ecf.contingency"]
        menu = self.env.ref("l10n_do_pos.menu_ecf_contingency")
        self.assertEqual(menu.with_user(accountant)._filter_visible_menus(), menu)
        self.assertFalse(menu.with_user(self.pos_user)._filter_visible_menus())
        # A week back keeps the cashier's time zone away from the contingency's first day.
        values = {
            "ecf_only_from": self._days_ago(30),
            "contingency_start": self._days_ago(7),
            "contingency_reference": "OFV contingencia total",
        }
        with self.assertRaises(AccessError):
            window.with_user(self.pos_user).create(values)
        window.with_user(accountant).create(values).action_save()
        self.assertEqual(company.l10n_do_pos_contingency_reference, "OFV contingencia total")
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.assertEqual(self.main_pos_config.current_session_id.l10n_do_pos_fiscal_family, "b")
        # The window opens with what was recorded and asks for both values of the declaration.
        self.assertEqual(window.with_user(accountant).create({}).contingency_start, self._days_ago(7))
        arch = etree.fromstring(window.get_view()["arch"])
        (reference,) = arch.xpath("//field[@name='contingency_reference']")
        self.assertEqual(reference.get("required"), "contingency_start")
