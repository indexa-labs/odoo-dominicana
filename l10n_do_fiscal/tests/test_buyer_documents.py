from datetime import date
from unittest.mock import patch

from freezegun import freeze_time
from lxml import etree
from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class DominicanBuyerDocumentTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Colmado Documentado",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)

    def _buyer(self, **values):
        return self.env["res.partner"].create({"name": "Comprador", **values})

    def test_a_vendor_bill_proposes_the_series_its_supplier_issues(self):
        ordinary = self._buyer(name="Proveedor ordinario", vat="101850043")
        electronic = self._buyer(name="Proveedor electrónico", vat="131793916", l10n_do_dgii_electronic_issuer=True)
        for supplier, prefix in ((ordinary, "B01"), (electronic, "E31")):
            with self.subTest(supplier=supplier.name):
                bill = self.env["account.move"].create({"move_type": "in_invoice", "partner_id": supplier.id})
                self.assertEqual(bill.l10n_latam_document_type_id.doc_code_prefix, prefix)

    def test_the_customer_default_proposes_the_invoice_document(self):
        buyer = self._buyer(vat="101850043", l10n_do_default_document="consumer")
        move = self.env["account.move"].create({"move_type": "out_invoice", "partner_id": buyer.id})
        self.assertEqual(move.l10n_latam_document_type_id.doc_code_prefix, "B02")
        consumer_type = move.l10n_latam_document_type_id

        # Without a default, a customer with an RNC gets fiscal credit, and the user can still change it. A company
        # that does not issue e-CF gets the B series, also with an electronic invoicing add-on installed.
        move.partner_id = self._buyer(vat="101850043")
        self.assertEqual(move.l10n_latam_document_type_id.doc_code_prefix, "B01")
        move.l10n_latam_document_type_id = consumer_type
        self.assertEqual(move.l10n_latam_document_type_id, consumer_type)

        with self.assertRaises(ValidationError):
            self._buyer(l10n_do_default_document="fiscal_credit")
        # A changed tax ID clears a default it no longer supports, with a note, instead of blocking the change.
        credit_buyer = self._buyer(vat="101850043", l10n_do_default_document="fiscal_credit")
        credit_buyer.vat = False
        self.assertFalse(credit_buyer.l10n_do_default_document)
        self.assertIn("was cleared", credit_buyer.message_ids[:1].body)

    def test_the_buyer_identity_decides_whether_a_customer_receives_e44_or_e46(self):
        abroad = self._buyer(l10n_do_buyer_identity="foreign", l10n_do_default_document="export")
        self.assertTrue(abroad._l10n_do_is_foreign_buyer())
        self.assertEqual(abroad.l10n_do_document_prefixes["e"], ["E46", "E32"])
        self.assertEqual(abroad.l10n_do_document_prefixes["b"], ["B16", "B02"])

        # Without an identity, a contact without a country is Dominican and cannot buy as an exporter.
        self.assertFalse(self._buyer()._l10n_do_is_foreign_buyer())
        with self.assertRaises(ValidationError):
            self._buyer(l10n_do_default_document="export")

        taxpayer = self._buyer(vat="101850043", l10n_do_buyer_identity="special_regime")
        self.assertFalse(taxpayer._l10n_do_is_foreign_buyer())
        self.assertEqual(taxpayer.l10n_do_document_prefixes["e"], ["E31", "E32", "E45", "E44"])
        diplomat = self._buyer(l10n_do_buyer_identity="foreign_diplomat")
        self.assertEqual(diplomat.l10n_do_document_prefixes["e"], ["E32", "E44", "E46"])

        # A changed identity clears a default it no longer supports.
        abroad.l10n_do_buyer_identity = "automatic"
        self.assertFalse(abroad.l10n_do_default_document)

    def test_partner_form_shows_foreign_passport_caption_without_duplicating_vat_field(self):
        foreign = self._buyer(country_id=self.env.ref("base.us").id)
        domestic = self._buyer(country_id=self.env.ref("base.do").id)
        self.assertTrue(foreign.l10n_do_is_foreign_buyer)
        self.assertFalse(domestic.l10n_do_is_foreign_buyer)

        arch = etree.fromstring(self.env["res.partner"].get_view(view_type="form")["arch"])
        self.assertEqual(len(arch.xpath("//div[@name='identifiers']//field[@name='vat']")), 1)
        labels = arch.xpath("//div[@name='identifiers']/label[@for='vat']")
        self.assertEqual(len(labels), 2)
        self.assertEqual(labels[1].get("string"), "Passport / Foreign ID")

    def test_l10n_do_payment_type_defaults_blank_in_community(self):
        move = self.env["account.move"].create(
            {"move_type": "in_invoice", "partner_id": self._buyer(vat="101850043").id}
        )
        self.assertFalse(move.l10n_do_payment_type)

    def test_has_rnc_keeps_strict_upstream_semantics_while_invoices_use_domestic_tax_id(self):
        rnc_do = self._buyer(name="Empresa DO", vat="101850043", country_id=self.env.ref("base.do").id)
        cedula_id_only = self._buyer(
            name="Persona DO",
            additional_identifiers={"DO_CEDULA": "00113918205"},
            country_id=self.env.ref("base.do").id,
        )
        rnc_no_country = self._buyer(name="Sin país", vat="101850043")

        self.assertTrue(rnc_do._l10n_do_has_rnc())
        self.assertFalse(cedula_id_only._l10n_do_has_rnc())
        self.assertFalse(rnc_no_country._l10n_do_has_rnc())

        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        for partner in (rnc_do, cedula_id_only, rnc_no_country):
            with self.subTest(partner=partner.name):
                move = self.env["account.move"].create({"move_type": "out_invoice", "partner_id": partner.id})
                self.assertIn(b01, move.l10n_latam_available_document_type_ids)
                self.assertEqual(move.l10n_latam_document_type_id, b01)

    def test_high_value_b02_accepts_foreign_passport_and_uses_untaxed_threshold(self):
        b02 = self.env.ref("l10n_do_fiscal.b02_ncf")
        dop = self.env.ref("base.DOP")
        foreign_with_passport = self._buyer(name="Turista", country_id=self.env.ref("base.us").id, vat="US-P987654")
        foreign_without_id = self._buyer(name="Turista sin ID", country_id=self.env.ref("base.us").id)
        domestic_without_id = self._buyer(name="Consumidor local", country_id=self.env.ref("base.do").id)
        domestic_bad_id = self._buyer(name="RNC malo", country_id=self.env.ref("base.do").id)
        domestic_bad_id.with_context(no_vat_validation=True).vat = "101850044"

        # Below 250,000 untaxed (e.g. 220,000 untaxed + 18% ITBIS = 259,600 total) requires no buyer ID on B02.
        self.assertEqual(domestic_without_id._l10n_do_fiscal_check_buyer_policy(b02, dop, 220000), "")
        self.assertEqual(foreign_without_id._l10n_do_fiscal_check_buyer_policy(b02, dop, 220000), "")

        # At or above 250,000 untaxed: foreign buyer with passport/ID passes (DGII CA3465).
        self.assertTrue(foreign_with_passport.l10n_do_consumer_id_valid)
        self.assertFalse(foreign_with_passport.l10n_do_tax_id_valid)
        self.assertFalse(foreign_without_id.l10n_do_consumer_id_valid)
        self.assertFalse(domestic_without_id.l10n_do_consumer_id_valid)
        self.assertFalse(domestic_bad_id.l10n_do_consumer_id_valid)
        self.assertEqual(foreign_with_passport._l10n_do_fiscal_check_buyer_policy(b02, dop, 250000), "US-P987654")
        with self.assertRaisesRegex(UserError, "passport or foreign identification"):
            foreign_without_id._l10n_do_fiscal_check_buyer_policy(b02, dop, 250000)
        with self.assertRaisesRegex(UserError, "valid Dominican RNC or cédula"):
            domestic_without_id._l10n_do_fiscal_check_buyer_policy(b02, dop, 250000)
        with self.assertRaisesRegex(UserError, "valid Dominican RNC or cédula"):
            domestic_bad_id._l10n_do_fiscal_check_buyer_policy(b02, dop, 250000)

    @freeze_time("2026-11-10 16:00:00")
    def test_post_cutover_credit_and_debit_notes_allow_e34_e33_and_stop_proposing_b04(self):
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        b04 = self.env.ref("l10n_do_fiscal.b04_ncf")
        e34 = self.env.ref("l10n_do.ecf_34")
        e33 = self.env.ref("l10n_do.ecf_33")
        buyer = self._buyer(vat="101850043")

        origin = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": buyer.id,
                "invoice_date": date(2026, 10, 15),
                "l10n_latam_document_type_id": b01.id,
            }
        )
        self.company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 1)

        # With an e-CF issuer owning E34/E33, both are eligible on historical B-series invoices and E34 is proposed.
        with patch.object(type(origin), "_l10n_do_fiscal_e_document_types", lambda self: e34 | e33):
            credit_note = self.env["account.move"].create(
                {
                    "move_type": "out_refund",
                    "partner_id": buyer.id,
                    "reversed_entry_id": origin.id,
                    "invoice_date": date(2026, 11, 10),
                }
            )
            self.assertIn(e34, credit_note.l10n_latam_available_document_type_ids)
            self.assertEqual(credit_note.l10n_latam_document_type_id, e34)

            debit_note = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "partner_id": buyer.id,
                    "debit_origin_id": origin.id,
                    "invoice_date": date(2026, 11, 10),
                }
            )
            self.assertIn(e33, debit_note.l10n_latam_available_document_type_ids)

        # Without an e-CF issuer after cutover (and no contingency), B04 is NOT proposed.
        credit_no_ecf = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": buyer.id,
                "reversed_entry_id": origin.id,
                "invoice_date": date(2026, 11, 10),
            }
        )
        self.assertFalse(credit_no_ecf.l10n_latam_document_type_id)

        # Inside an active Decreto 587-24 contingency, B04 is proposed again.
        self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "date_start": date(2026, 11, 5),
                "authority_reference": "OFV-587",
            }
        )
        credit_contingency = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": buyer.id,
                "reversed_entry_id": origin.id,
                "invoice_date": date(2026, 11, 10),
            }
        )
        self.assertEqual(credit_contingency.l10n_latam_document_type_id, b04)

    def test_ng0226_draft_bill_preserves_fiscal_position_and_manual_taxes_are_never_overwritten(self):
        chart = self.env["account.chart.template"].with_company(self.company)
        legal_fp = chart.ref("position_service_moral")
        tax_18_purch = chart.ref("tax_18_purch")
        tax_18_sale = chart.ref("tax_18_sale")
        tax_0_sale = chart.ref("tax_0_sale")
        supplier = self._buyer(
            name="Bufete Electrónico SRL",
            vat="131793916",
            is_company=True,
            l10n_do_dgii_electronic_issuer=True,
            l10n_do_fiscal_tax_regime="ordinary",
            property_account_position_id=legal_fp.id,
        )
        service = self.env["product.product"].create(
            {
                "name": "Asesoría legal",
                "type": "service",
                "taxes_id": [Command.set(tax_18_sale.ids)],
                "supplier_taxes_id": [Command.set(tax_18_purch.ids)],
            }
        )
        # Explicit 18% on a draft vendor bill stays 18% even when date/document/partner regime change.
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": supplier.id,
                "invoice_date": date(2026, 9, 20),
                "invoice_line_ids": [
                    Command.create(
                        {"product_id": service.id, "price_unit": 1000, "tax_ids": [Command.set(tax_18_purch.ids)]}
                    )
                ],
            }
        )
        self.assertEqual(bill.fiscal_position_id, legal_fp)
        bill.invoice_date = date(2026, 9, 25)
        supplier.l10n_do_fiscal_tax_regime = "rst"
        self.assertEqual(bill.invoice_line_ids.tax_ids, tax_18_purch)

        # Explicit "ITBIS Exempt" (0%) on a customer invoice posts at RD$ 1,000.00 (never overwritten to 18%).
        self.company.vat = "131793916"
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": b01.id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
            }
        )
        auth.action_activate()
        customer = self._buyer(name="Cliente Exento", vat="101850043", l10n_do_fiscal_tax_regime="ordinary")
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": customer.id,
                "invoice_date": date(2026, 10, 15),
                "l10n_latam_document_type_id": b01.id,
                "invoice_line_ids": [
                    Command.create(
                        {"product_id": service.id, "price_unit": 1000, "tax_ids": [Command.set(tax_0_sale.ids)]}
                    )
                ],
            }
        )
        invoice.invoice_date = date(2026, 10, 16)
        self.assertEqual(invoice.invoice_line_ids.tax_ids, tax_0_sale)
        invoice.action_post()
        self.assertEqual(invoice.amount_total, 1000.0)
        # Editing partner regime or e-CF flag never alters line taxes on a posted NCF invoice.
        customer.write({"l10n_do_fiscal_tax_regime": "rst", "l10n_do_dgii_electronic_issuer": True})
        self.assertEqual(invoice.invoice_line_ids.tax_ids, tax_0_sale)

    def test_switching_bill_from_e31_to_b01_or_earlier_date_keeps_withholding_tax(self):
        chart = self.env["account.chart.template"].with_company(self.company)
        legal_fp = chart.ref("position_service_moral")
        tax_18_purch = chart.ref("tax_18_purch")
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        e31 = self.env.ref("l10n_do.ecf_31")
        supplier = self._buyer(
            name="Bufete Switch SRL",
            vat="131793916",
            is_company=True,
            l10n_do_dgii_electronic_issuer=True,
            l10n_do_fiscal_tax_regime="ordinary",
            property_account_position_id=legal_fp.id,
        )
        service = self.env["product.product"].create(
            {"name": "Asesoría switch", "type": "service", "supplier_taxes_id": [Command.set(tax_18_purch.ids)]}
        )
        # Enter an E31 in Form, add service line, switch to B01, save, post, and pay RD$ 1,180.00 -> RD$ 54.00 withheld.
        with Form(self.env["account.move"].with_context(default_move_type="in_invoice")) as form:
            form.partner_id = supplier
            form.invoice_date = date(2026, 10, 15)
            form.l10n_latam_document_type_id = e31
            with form.invoice_line_ids.new() as line:
                line.product_id = service
                line.price_unit = 1000
            form.l10n_latam_document_type_id = b01
            form.l10n_latam_document_number = "B0100000001"
        bill = form.save()
        bill.action_post()
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=bill.ids)
            .create({"payment_date": date(2026, 10, 20), "amount": 1180.0})
        )
        payments = wizard._create_payments()
        self.assertAlmostEqual(sum(payments.withholding_line_ids.mapped("amount")), 54.0, places=2)

        # Switching an E31 bill's date from Oct to Aug 10 (pre-NG 02-2026) keeps the withholding tax intact.
        with Form(self.env["account.move"].with_context(default_move_type="in_invoice")) as form:
            form.partner_id = supplier
            form.invoice_date = date(2026, 10, 15)
            form.l10n_latam_document_type_id = e31
            form.l10n_latam_document_number = "E310000000001"
            with form.invoice_line_ids.new() as line:
                line.product_id = service
                line.price_unit = 1000
            form.invoice_date = date(2026, 8, 10)
        aug_bill = form.save()
        self.assertTrue(aug_bill.invoice_line_ids.tax_ids.flatten_taxes_hierarchy().filtered("l10n_do_exempt_ng0226"))

    def test_item_kind_defaults_productless_lines_to_service_and_derives_purchase_type(self):
        consu = self.env["product.product"].create({"name": "Silla", "type": "consu"})
        service = self.env["product.product"].create({"name": "Soporte", "type": "service"})
        self.assertEqual(consu.l10n_do_item_kind, "goods")
        self.assertEqual(service.l10n_do_item_kind, "service")

        expense_account = self.company.expense_account_id
        expense_account.l10n_do_purchase_type = "2"
        supplier = self._buyer(name="Suplidor 606", vat="101850043")
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": supplier.id,
                "invoice_line_ids": [
                    Command.create({"name": "Sin producto", "account_id": expense_account.id, "price_unit": 500}),
                    Command.create({"product_id": consu.id, "account_id": expense_account.id, "price_unit": 200}),
                ],
            }
        )
        self.assertEqual(bill.invoice_line_ids.mapped("l10n_do_item_kind"), ["service", "goods"])
        self.assertEqual(bill.l10n_do_purchase_type, "2")

        # Posting immediately without reading l10n_do_purchase_type first still populates it before posting.
        immediate_bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": supplier.id,
                "invoice_date": date(2026, 10, 15),
                "l10n_latam_document_number": "B0100000099",
                "invoice_line_ids": [
                    Command.create({"name": "Servicio inmediato", "account_id": expense_account.id, "price_unit": 300})
                ],
            }
        )
        immediate_bill.action_post()
        self.assertEqual(immediate_bill.l10n_do_purchase_type, "2")

        # Vendor NCF paste normalizes and auto-detects prefix.
        with Form(self.env["account.move"].with_context(default_move_type="in_invoice")) as form:
            form.partner_id = supplier
            form.l10n_latam_document_number = " e31-0000000007 "
            self.assertEqual(form.l10n_latam_document_number, "E310000000007")
            self.assertEqual(form.l10n_latam_document_type_id.doc_code_prefix, "E31")

    def test_dominican_document_type_display_name_leads_with_dgii_name(self):
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        self.assertTrue(b01.display_name.endswith("(B01)"))
        self.assertFalse(b01.display_name.startswith("(B01)"))

    def test_cross_series_paper_credit_and_debit_notes_on_ecf_blocked(self):
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        b03 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B03")], limit=1
        ) or self.env["l10n_latam.document.type"].create(
            {
                "name": "Nota de Débito",
                "code": "03",
                "doc_code_prefix": "B03",
                "internal_type": "debit_note",
                "country_id": self.env.ref("base.do").id,
            }
        )
        b04 = self.env.ref("l10n_do_fiscal.b04_ncf")
        e31 = self.env.ref("l10n_do.ecf_31")
        e34 = self.env.ref("l10n_do.ecf_34")
        partner = self._buyer(vat="101850043")

        # Sales cross-series B04 / B03 referencing an E31 invoice are blocked and guide to E34 / E33.
        sale_e31 = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": partner.id,
                "invoice_date": date(2026, 10, 15),
                "l10n_latam_document_type_id": e31.id,
                "l10n_latam_document_number": "E310000000001",
                "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 100.0, "tax_ids": []})],
            }
        )
        sale_b04 = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": partner.id,
                "reversed_entry_id": sale_e31.id,
                "invoice_date": date(2026, 10, 16),
                "l10n_latam_document_type_id": b04.id,
                "invoice_line_ids": [Command.create({"name": "Ajuste", "price_unit": 100.0, "tax_ids": []})],
            }
        )
        with self.assertRaisesRegex(UserError, "E34"):
            sale_b04.action_post()

        sale_b03 = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": partner.id,
                "debit_origin_id": sale_e31.id,
                "invoice_date": date(2026, 10, 16),
                "l10n_latam_document_type_id": b03.id,
                "invoice_line_ids": [Command.create({"name": "Cargo", "price_unit": 50.0, "tax_ids": []})],
            }
        )
        # B03 is excluded from sales available_document_types; force it directly to test the _post() guard.
        if sale_b03.l10n_latam_document_type_id != b03:
            sale_b03.write({"l10n_latam_document_type_id": b03.id})
        self.assertEqual(sale_b03.l10n_latam_document_type_id, b03)
        with self.assertRaisesRegex(UserError, "E33"):
            sale_b03.action_post()

        # Purchase cross-series B04 / B03 referencing an E31 vendor bill are blocked and guide to E34 / E33.
        electronic_supplier = self._buyer(
            name="Proveedor Electrónico", vat="101850043", l10n_do_dgii_electronic_issuer=True
        )
        bill_e31 = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": electronic_supplier.id,
                "invoice_date": date(2026, 10, 15),
                "l10n_latam_document_type_id": e31.id,
                "l10n_latam_document_number": "E310000000002",
                "l10n_do_purchase_type": "2",
                "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 100.0, "tax_ids": []})],
            }
        )
        bill_e31.action_post()

        purch_b04 = self.env["account.move"].create(
            {
                "move_type": "in_refund",
                "partner_id": electronic_supplier.id,
                "reversed_entry_id": bill_e31.id,
                "invoice_date": date(2026, 10, 16),
                "l10n_latam_document_type_id": b04.id,
                "l10n_latam_document_number": "B0400000001",
                "l10n_do_purchase_type": "2",
                "invoice_line_ids": [Command.create({"name": "Ajuste", "price_unit": 100.0, "tax_ids": []})],
            }
        )
        with self.assertRaisesRegex(UserError, "E34"):
            purch_b04.action_post()

        purch_b03 = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": electronic_supplier.id,
                "debit_origin_id": bill_e31.id,
                "invoice_date": date(2026, 10, 16),
                "l10n_latam_document_type_id": b03.id,
                "l10n_latam_document_number": "B0300000001",
                "l10n_do_purchase_type": "2",
                "invoice_line_ids": [Command.create({"name": "Cargo", "price_unit": 50.0, "tax_ids": []})],
            }
        )
        self.assertEqual(purch_b03.l10n_latam_document_type_id, b03)
        with self.assertRaisesRegex(UserError, "E33"):
            purch_b03.action_post()

        # E34 modifying a B01 invoice remains allowed (DGII fn. 79).
        self.company.vat = "131793916"
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": b01.id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
            }
        )
        auth.action_activate()
        sale_b01 = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": partner.id,
                "invoice_date": date(2026, 10, 15),
                "l10n_latam_document_type_id": b01.id,
                "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 100.0, "tax_ids": []})],
            }
        )
        sale_b01.action_post()
        with patch.object(type(sale_b01), "_l10n_do_fiscal_e_document_types", lambda self: e34):
            sale_e34 = self.env["account.move"].create(
                {
                    "move_type": "out_refund",
                    "partner_id": partner.id,
                    "reversed_entry_id": sale_b01.id,
                    "invoice_date": date(2026, 10, 16),
                    "l10n_latam_document_type_id": e34.id,
                    "l10n_latam_document_number": "E340000000001",
                    "invoice_line_ids": [Command.create({"name": "Ajuste", "price_unit": 100.0, "tax_ids": []})],
                }
            )
            sale_e34.action_post()
        self.assertEqual(sale_e34.state, "posted")

        # Paper B04 modifying a B01 invoice also remains allowed pre-cutover.
        auth_b04 = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": b04.id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
            }
        )
        auth_b04.action_activate()
        b04_on_b01 = sale_b01._reverse_moves(
            [{"l10n_latam_document_type_id": b04.id, "invoice_date": date(2026, 10, 16)}]
        )
        b04_on_b01.action_post()
        self.assertEqual(b04_on_b01._l10n_do_get_ncf(), "B0400000001")
