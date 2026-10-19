from odoo.exceptions import ValidationError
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
        self.assertEqual(abroad.l10n_do_document_prefixes["b"], ["B02"])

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
