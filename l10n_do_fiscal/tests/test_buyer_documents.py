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

    def test_one_rule_reads_the_rnc_or_cedula_of_a_dominican_buyer(self):
        do, us = self.env.ref("base.do"), self.env.ref("base.us")
        cases = {
            # The register saves a customer without a country; its RNC is still Dominican.
            "rnc_without_country": ({"vat": "101850043"}, "101850043", ["B01", "B02"]),
            "cedula_as_rnc": ({"vat": "00113918205", "country_id": do.id}, "00113918205", ["B01", "B02"]),
            "cedula_identifier": (
                {"country_id": do.id, "additional_identifiers": {"DO_CEDULA": "00113918205"}},
                "00113918205",
                ["B01", "B02"],
            ),
            # A mistyped RNC still asks for a tax-credit invoice, which then needs it corrected.
            "mistyped_rnc": ({"vat": "101850044"}, "", ["B01", "B02"]),
            "abroad": ({"vat": "X-9", "country_id": us.id}, "", ["B02"]),
            "no_tax_id": ({}, "", ["B02"]),
        }
        for case, (values, valid_tax_id, b_documents) in cases.items():
            with self.subTest(case=case):
                buyer = self._buyer(**values)
                self.assertEqual(buyer._l10n_do_valid_domestic_tax_id(), valid_tax_id)
                self.assertEqual(buyer.l10n_do_tax_id_valid, bool(valid_tax_id))
                self.assertEqual(buyer.l10n_do_document_prefixes["b"], b_documents)
                move = self.env["account.move"].new({"move_type": "out_invoice", "partner_id": buyer.id})
                self.assertEqual(buyer._l10n_do_has_rnc(), "B01" in b_documents)
                self.assertEqual(
                    move.l10n_latam_document_type_id.doc_code_prefix,
                    buyer.l10n_do_document_prefixes[move.l10n_latam_document_type_id.doc_code_prefix[0].lower()][0],
                )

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

    def test_dominican_document_types_are_named_and_found_by_their_series(self):
        DocumentType = self.env["l10n_latam.document.type"].with_context(lang="en_US")
        b02, e31 = DocumentType.browse([self.env.ref("l10n_do_fiscal.b02_ncf").id, self.env.ref("l10n_do.ecf_31").id])
        self.assertEqual(b02.display_name, "(B02) Factura de Consumo")
        self.assertEqual(e31.display_name, f"(E31) {e31.name}")
        self.assertEqual(DocumentType.search([("display_name", "ilike", "b02")]), b02)
        self.assertIn(e31, DocumentType.search([("display_name", "ilike", "E31")]))

        other = DocumentType.create(
            {"name": "Factura", "code": "99", "doc_code_prefix": "ZZ9", "country_id": self.env.ref("base.ar").id}
        )
        self.assertEqual(other.display_name, "(99) Factura")
        self.assertFalse(DocumentType.search([("display_name", "ilike", "ZZ9")]))
