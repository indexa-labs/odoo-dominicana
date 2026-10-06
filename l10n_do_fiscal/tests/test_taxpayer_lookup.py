from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import requests
from lxml import etree
from odoo import Command
from odoo.tests import HttpCase, new_test_user
from odoo.tests.common import TransactionCase, tagged

from .common import INDEXA, directory_response, fake_taxpayer_directory, taxpayer_response

UNAVAILABLE = "The taxpayer directory is unavailable. Try again."


def search_response(*rows):
    return directory_response(200, {"taxpayers": list(rows)})


class TaxpayerLookupCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Colmado Directorio",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.clerk = new_test_user(
            cls.env,
            "directory_clerk",
            groups="base.group_user,base.group_partner_manager",
            company_id=company.id,
            company_ids=company.ids,
        )
        cls.Partner = cls.env["res.partner"].with_user(cls.clerk)
        cls.do = cls.env.ref("base.do")


@tagged("post_install", "-at_install")
class TaxpayerLookupTests(TaxpayerLookupCase):
    def test_an_rnc_returns_the_taxpayer_and_the_contact_it_fills(self):
        with fake_taxpayer_directory({"131793916": taxpayer_response()}) as requests_made:
            result = self.Partner.l10n_do_taxpayer_lookup("1-31-79391-6")
        self.assertEqual(requests_made, [("131793916", None)])
        self.assertEqual(result["message"], "")
        [taxpayer] = result["taxpayers"]
        self.assertEqual(
            (taxpayer["tax_id"], taxpayer["name"], taxpayer["commercial_name"], taxpayer["dgii_status"]),
            ("131793916", "INDEXA SRL", "INDEXA", "ACTIVO"),
        )
        self.assertEqual((taxpayer["partner_id"], taxpayer["partner_archived"]), (False, False))

        partner = self.Partner.create(taxpayer["values"])
        self.assertRecordValues(
            partner,
            [
                {
                    "name": "INDEXA SRL",
                    "vat": "131793916",
                    "country_id": self.do.id,
                    "is_company": True,
                    "l10n_do_dgii_status": "ACTIVO",
                    "l10n_do_dgii_payment_regime": "NORMAL",
                    "l10n_do_tax_id_valid": True,
                }
            ],
        )
        self.assertTrue(partner.l10n_do_dgii_checked_on)
        self.assertEqual(partner.l10n_do_document_prefixes["e"][0], "E31")

    def test_the_directory_regime_is_an_observation_with_a_hint(self):
        with fake_taxpayer_directory({"131793916": taxpayer_response(paymentRegime="RST")}):
            [taxpayer] = self.Partner.l10n_do_taxpayer_lookup("131793916")["taxpayers"]
        self.assertNotIn("l10n_do_fiscal_tax_regime", taxpayer["values"])
        partner = self.Partner.create({**taxpayer["values"], "l10n_do_fiscal_tax_regime": "ordinary"})
        self.assertEqual(partner.l10n_do_fiscal_tax_regime, "ordinary")
        self.assertTrue(partner.l10n_do_dgii_payment_regime_differs)
        partner.l10n_do_fiscal_tax_regime = "rst"
        self.assertFalse(partner.l10n_do_dgii_payment_regime_differs)
        hint = etree.fromstring(self.env["res.partner"].get_view(view_type="form")["arch"]).xpath(
            "//div[@name='l10n_do_dgii_payment_regime_hint']"
        )
        self.assertTrue(hint)

    def test_a_cedula_fills_a_person_under_the_buyer_rule(self):
        cedula = taxpayer_response(
            taxId="00113918205", kind="cedula", registeredName="JUANA PEREZ", commercialName=None, dgiiStatus=None
        )
        with fake_taxpayer_directory({"00113918205": cedula}):
            [taxpayer] = self.Partner.l10n_do_taxpayer_lookup("001-1391820-5")["taxpayers"]
        partner = self.Partner.create(taxpayer["values"])
        self.assertRecordValues(partner, [{"vat": "00113918205", "is_company": False, "l10n_do_dgii_status": False}])
        self.assertEqual(partner.l10n_do_document_prefixes["b"], ["B01", "B02"])
        # As in the buyer rule, a cédula without a country is Dominican too.
        self.assertFalse(self.Partner.create({"name": "Sin país", "vat": "40212345678"}).is_company)

    def test_a_tax_id_that_fails_the_check_fills_the_name_only(self):
        cases = {
            "directory": taxpayer_response(checksumStatus="invalid"),
            "odoo": taxpayer_response(taxId="131793917"),
        }
        for case, response in cases.items():
            tax_id = response.json()["taxpayer"]["taxId"]
            with self.subTest(case=case), fake_taxpayer_directory({tax_id: response}):
                [taxpayer] = self.Partner.l10n_do_taxpayer_lookup(tax_id)["taxpayers"]
                self.assertEqual(taxpayer["values"], {"name": "INDEXA SRL"})
                self.assertIn("only the name was filled", taxpayer["notice"])

    def test_a_name_search_returns_valid_names_only(self):
        rows = [
            {"taxId": "131793916", "registeredName": " INDEXA SRL ", "commercialName": "INDEXA"},
            {"taxId": "13179391", "registeredName": "SHORT RNC"},
            {"taxId": 101850043, "registeredName": "NUMERIC RNC"},
            {"taxId": "101850043", "registeredName": ""},
            {"taxId": "101850043", "registeredName": "X" * 300, "commercialName": None},
            *({"taxId": "131246796", "registeredName": f"EXTRA {index}"} for index in range(10)),
        ]
        with fake_taxpayer_directory({"search": search_response(*rows)}) as requests_made:
            result = self.Partner.l10n_do_taxpayer_lookup("  indexa ")
        self.assertEqual(requests_made, [("search", {"q": "indexa", "limit": 10})])
        taxpayers = result["taxpayers"]
        self.assertEqual(
            taxpayers[0],
            {
                "tax_id": "131793916",
                "name": "INDEXA SRL",
                "commercial_name": "INDEXA",
                "partner_id": False,
                "partner_archived": False,
            },
        )
        self.assertEqual(len(taxpayers[1]["name"]), 250)
        # Ten rows are read at most, and the invalid ones are dropped.
        self.assertEqual(len(taxpayers), 7)

    def test_an_exact_answer_for_another_tax_id_is_unavailable(self):
        with fake_taxpayer_directory({"101850043": taxpayer_response()}):
            self.assertEqual(
                self.Partner.l10n_do_taxpayer_lookup("101850043"), {"taxpayers": [], "message": UNAVAILABLE}
            )

    def test_an_existing_contact_is_found_by_the_buyer_rule(self):
        Partner = self.env["res.partner"]
        dashed = Partner.create({"name": "Sin país", "vat": "1-31-79391-6"})
        person = Partner.create(
            {"name": "Juana", "country_id": self.do.id, "additional_identifiers": {"DO_CEDULA": "00113918205"}}
        )
        archived = Partner.create({"name": "Archivado", "vat": "101850043", "active": False})
        responses = {
            "131793916": taxpayer_response(),
            "00113918205": taxpayer_response(taxId="00113918205"),
            "101850043": taxpayer_response(taxId="101850043"),
        }
        with fake_taxpayer_directory(responses):
            found = {
                query: self.Partner.l10n_do_taxpayer_lookup(query)["taxpayers"][0]
                for query in ("131793916", "00113918205", "101850043")
            }
        self.assertEqual(
            {query: (taxpayer["partner_id"], taxpayer["partner_archived"]) for query, taxpayer in found.items()},
            {
                "131793916": (dashed.id, False),
                "00113918205": (person.id, False),
                "101850043": (archived.id, True),
            },
        )

    def test_an_unavailable_directory_returns_a_reason_instead_of_failing(self):
        cases = {
            "not_found": (directory_response(404, {"error": "not_found"}), "Not found in the taxpayer directory."),
            "unavailable": (directory_response(503), UNAVAILABLE),
            "redirect": (directory_response(302, headers={"Location": "https://example.com"}), UNAVAILABLE),
            "rate_limited": (
                directory_response(429, {"error": "rate_limited"}, {"Retry-After": "30"}),
                "Too many lookups. Wait 30 seconds.",
            ),
            "timeout": (requests.Timeout(), UNAVAILABLE),
            "not_json": (directory_response(200), UNAVAILABLE),
            "unexpected_body": (directory_response(200, {"data": []}), UNAVAILABLE),
            "no_name": (taxpayer_response(registeredName=None), UNAVAILABLE),
        }
        for case, (response, message) in cases.items():
            with self.subTest(case=case), fake_taxpayer_directory({"131793916": response}):
                self.assertEqual(
                    self.Partner.l10n_do_taxpayer_lookup("131793916"), {"taxpayers": [], "message": message}
                )

    def test_a_rate_limit_suspends_lookups_until_retry_after(self):
        for retry_after, expected in (
            ("120", "Wait 120 seconds"),
            (format_datetime(datetime.now(UTC) + timedelta(seconds=300), usegmt=True), "Wait (29\\d|300) seconds"),
        ):
            limited = directory_response(429, {"error": "rate_limited"}, {"Retry-After": retry_after})
            with self.subTest(retry_after=retry_after):
                with fake_taxpayer_directory({"131793916": limited, "101850043": taxpayer_response()}) as made:
                    self.assertRegex(self.Partner.l10n_do_taxpayer_lookup("131793916")["message"], expected)
                    # The next lookup waits without calling the directory.
                    self.assertRegex(self.Partner.l10n_do_taxpayer_lookup("101850043")["message"], expected)
                self.assertEqual([path for path, _params in made], ["131793916"])

    def test_answers_are_cached_and_failures_are_not(self):
        responses = {"131793916": taxpayer_response(), "search": [directory_response(503), search_response(INDEXA)]}
        with fake_taxpayer_directory(responses) as requests_made:
            first = self.Partner.l10n_do_taxpayer_lookup("131793916")
            self.assertEqual(self.Partner.l10n_do_taxpayer_lookup("131-79391-6"), first)
            self.assertEqual(self.Partner.l10n_do_taxpayer_lookup("indexa")["message"], UNAVAILABLE)
            self.assertEqual(len(self.Partner.l10n_do_taxpayer_lookup("indexa")["taxpayers"]), 1)
        self.assertEqual([path for path, _params in requests_made], ["131793916", "search", "search"])

    def test_private_or_partial_text_is_never_sent(self):
        with fake_taxpayer_directory({}) as requests_made:
            for query in (
                "",
                "ab",
                "a-b-c",
                "x" * 121,
                "cliente@example.com",
                "+1 809 555 0100",
                "(809) 555-0100",
                "809-555-0100",
                "13179391",
                "1317939166",
                "Cliente 13179",
            ):
                self.assertEqual(self.Partner.l10n_do_taxpayer_lookup(query), {"taxpayers": [], "message": ""})
            foreign = self.env["res.company"].create({"name": "Abroad", "country_id": self.env.ref("base.us").id})
            self.clerk.company_ids |= foreign
            self.assertEqual(
                self.Partner.with_company(foreign).l10n_do_taxpayer_lookup("131793916"),
                {"taxpayers": [], "message": ""},
            )
        self.assertEqual(requests_made, [])

    def test_a_user_who_cannot_create_contacts_gets_nothing(self):
        reader = new_test_user(self.env, "directory_reader", groups="base.group_user", company_id=self.company.id)
        with fake_taxpayer_directory({}) as requests_made:
            self.assertEqual(
                self.env["res.partner"].with_user(reader).l10n_do_taxpayer_lookup("131793916"),
                {"taxpayers": [], "message": ""},
            )
        self.assertEqual(requests_made, [])

    def _form_widgets(self, company):
        arch = etree.fromstring(self.env["res.partner"].with_company(company).get_view(view_type="form")["arch"])
        fields = arch.xpath("//field[@name='name' or @name='vat'][not(ancestor::field)]")
        self.assertEqual(len(fields), 2)
        return {node.get("widget") for node in fields} & {"l10n_do_taxpayer_lookup"}

    def test_only_a_dominican_company_looks_up_on_the_contact_form(self):
        # Partner Autocomplete, when installed, keeps the name and tax ID of other companies' contacts.
        foreign = self.env["res.company"].create({"name": "Abroad", "country_id": self.env.ref("base.us").id})
        self.env.user.company_ids |= foreign
        self.assertEqual(self._form_widgets(self.company), {"l10n_do_taxpayer_lookup"})
        self.assertEqual(self._form_widgets(foreign), set())
        # The cached form follows a change of the company's fiscal country.
        self.company.account_fiscal_country_id = self.env.ref("base.us")
        self.assertEqual(self._form_widgets(self.company), set())

    def test_a_new_tax_id_clears_what_was_looked_up_for_the_old_one(self):
        partner = self.Partner.create(
            {
                "name": "INDEXA SRL",
                "vat": "131793916",
                "l10n_do_dgii_status": "SUSPENDIDO",
                "l10n_do_dgii_payment_regime": "RST",
                "l10n_do_dgii_checked_on": "2026-10-01",
            }
        )
        partner.write({"vat": "1-31-79391-6"})
        self.assertEqual(partner.l10n_do_dgii_status, "SUSPENDIDO")
        partner.write({"vat": "101850043"})
        self.assertRecordValues(
            partner,
            [{"l10n_do_dgii_status": False, "l10n_do_dgii_payment_regime": False, "l10n_do_dgii_checked_on": False}],
        )
        # The lookup date alone goes too.
        partner.write({"l10n_do_dgii_checked_on": "2026-10-01"})
        partner.write({"vat": "131793916"})
        self.assertFalse(partner.l10n_do_dgii_checked_on)


@tagged("post_install", "-at_install")
class CedulaWithholdingTests(TaxpayerLookupCase):
    """A Dominican 11-digit tax ID makes a person: the professional-services withholding concerns payments by a
    company to a resident individual."""

    def _professional_bill(self, supplier):
        chart = self.env["account.chart.template"].with_company(self.company)
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        if journal.l10n_latam_use_documents:
            journal.l10n_latam_use_documents = False
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": supplier.id,
                "invoice_date": "2026-07-15",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Honorarios",
                            "quantity": 1,
                            "price_unit": 1000,
                            "tax_ids": [Command.set(chart.ref("l10n_do_fiscal_professional_tax_group").ids)],
                        }
                    )
                ],
            }
        )
        bill.action_post()
        return bill

    def _supplier(self, vat):
        return self.env["res.partner"].create(
            {"name": "Abogada", "vat": vat, "country_id": self.do.id, "l10n_do_fiscal_tax_regime": "ordinary"}
        )

    def test_a_supplier_with_a_cedula_is_withheld_as_an_individual(self):
        self.company.partner_id.write({"vat": "131793916", "l10n_do_fiscal_tax_regime": "ordinary"})
        supplier = self._supplier("00113918205")
        self.assertFalse(supplier.is_company)
        bill = self._professional_bill(supplier)
        self.assertFalse(bill.l10n_do_fiscal_withholding_issue)
        self.assertTrue(bill.l10n_do_fiscal_withholding_supported)
        # A supplier with an RNC is a company, which this treatment does not cover.
        self.assertIn(
            "Confirm the payer", self._professional_bill(self._supplier("101850043")).l10n_do_fiscal_withholding_issue
        )

    def test_a_payer_identified_by_a_cedula_does_not_withhold(self):
        self.company.partner_id.write({"vat": "40212345678", "l10n_do_fiscal_tax_regime": "ordinary"})
        self.assertFalse(self.company.partner_id.is_company)
        bill = self._professional_bill(self._supplier("00113918205"))
        self.assertIn("Confirm the payer", bill.l10n_do_fiscal_withholding_issue)


@tagged("post_install", "-at_install")
class TaxpayerLookupTourTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.env.company.write(
            {"country_id": self.env.ref("base.do").id, "account_fiscal_country_id": self.env.ref("base.do").id}
        )

    def test_a_suggestion_fills_the_contact(self):
        search = search_response({"taxId": "131793916", "registeredName": "INDEXA SRL", "commercialName": "INDEXA"})
        # A second exact lookup would fail; the contact keeps the status of the first.
        exact = [taxpayer_response(dgiiStatus="SUSPENDIDO", paymentRegime="RST"), directory_response(503)]
        with fake_taxpayer_directory({"search": search, "131793916": exact}) as requests_made:
            self.start_tour(
                "/odoo/action-base.action_partner_form/new", "l10n_do_fiscal_taxpayer_lookup", login="admin"
            )
        self.assertEqual([path for path, _params in requests_made], ["search", "131793916"])
        partner = self.env["res.partner"].search([("vat", "=", INDEXA["taxId"])])
        self.assertRecordValues(
            partner,
            [
                {
                    "name": "INDEXA SRL",
                    "country_id": self.env.ref("base.do").id,
                    "l10n_do_fiscal_tax_regime": False,
                    "l10n_do_dgii_payment_regime": "RST",
                    "l10n_do_dgii_status": "SUSPENDIDO",
                }
            ],
        )

    def test_a_typed_tax_id_fills_an_empty_name_only(self):
        responses = {
            "131793916": taxpayer_response(dgiiStatus="SUSPENDIDO"),
            "131246796": taxpayer_response(
                taxId="131246796", registeredName="FERRETERIA SRL", dgiiStatus="CESE TEMPORAL"
            ),
        }
        with fake_taxpayer_directory(responses) as requests_made:
            self.start_tour("/odoo/action-base.action_partner_form/new", "l10n_do_fiscal_typed_tax_id", login="admin")
        # Typing an RNC looks it up once, for the suggestions and the name together.
        self.assertEqual([path for path, _params in requests_made if path != "search"], ["131793916", "131246796"])
        Partner = self.env["res.partner"]
        self.assertRecordValues(
            Partner.search([("vat", "in", ("131793916", "131246796"))], order="vat"),
            [
                {"vat": "131246796", "name": "Mi ferretería", "l10n_do_dgii_status": "CESE TEMPORAL"},
                {"vat": "131793916", "name": "INDEXA SRL", "l10n_do_dgii_status": "SUSPENDIDO"},
            ],
        )

    def test_a_foreign_contact_keeps_partner_autocomplete(self):
        if "partner_autocomplete" not in self.env["ir.module.module"]._installed():
            self.skipTest("Partner Autocomplete is not installed.")
        with fake_taxpayer_directory({}) as requests_made:
            self.start_tour(
                "/odoo/action-base.action_partner_form/new", "l10n_do_fiscal_foreign_contact", login="admin"
            )
        self.assertEqual(requests_made, [])
