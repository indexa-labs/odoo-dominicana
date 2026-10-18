from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import requests
from lxml import etree
from odoo.exceptions import ValidationError
from odoo.tests import HttpCase, new_test_user
from odoo.tests.common import TransactionCase, tagged

from .common import (
    INDEXA,
    INDEXA_PAYLOAD,
    SUN LABS,
    SUN LABS_PAYLOAD,
    directory_response,
    error_response,
    fake_taxpayer_directory,
    payload_response,
    taxpayer_response,
)

UNAVAILABLE = "The taxpayer directory is unavailable. Try again."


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
    def test_the_live_directory_answers_fill_the_contact(self):
        for payload, taxpayer in ((SUN LABS_PAYLOAD, SUN LABS), (INDEXA_PAYLOAD, INDEXA)):
            tax_id = taxpayer["taxId"]
            with self.subTest(tax_id=tax_id), fake_taxpayer_directory({tax_id: payload_response(payload)}):
                [found] = self.Partner.l10n_do_taxpayer_lookup(tax_id)["taxpayers"]
                self.assertNotIn("notice", found)
                self.assertEqual(
                    (found["name"], found["commercial_name"], found["dgii_status"]),
                    (taxpayer["registeredName"], taxpayer["commercialName"], "ACTIVO"),
                )
                partner = self.Partner.create(found["values"])
                self.assertRecordValues(
                    partner,
                    [
                        {
                            "name": taxpayer["registeredName"],
                            "vat": tax_id,
                            "country_id": self.do.id,
                            "l10n_do_dgii_status": "ACTIVO",
                            "l10n_do_dgii_payment_regime": "NORMAL",
                            "l10n_do_dgii_issued_exception": False,
                            "l10n_do_tax_id_valid": True,
                        }
                    ],
                )

    def test_an_issued_exception_is_a_valid_tax_id_despite_the_check_digit(self):
        # 131793917 fails the RNC check digit, which Odoo's own check enforces.
        self.assertFalse(self.env["res.partner"]._check_vat_number("DO", "131793917"))
        issued = taxpayer_response(taxId="131793917", checksumStatus="issued_exception")
        with fake_taxpayer_directory({"131793917": issued}):
            [taxpayer] = self.Partner.l10n_do_taxpayer_lookup("131793917")["taxpayers"]
        self.assertNotIn("notice", taxpayer)
        self.assertEqual(
            (taxpayer["values"]["vat"], taxpayer["values"]["l10n_do_dgii_issued_exception"]), ("131793917", True)
        )
        partner = self.Partner.create(taxpayer["values"])
        self.assertRecordValues(partner, [{"vat": "131793917", "l10n_do_tax_id_valid": True}])
        self.assertEqual(partner.l10n_do_document_prefixes["b"][0], "B01")
        # The exception belongs to that tax ID: another one that fails the check is still refused.
        with self.assertRaises(ValidationError):
            partner.write({"vat": "131793918"})
        with self.assertRaises(ValidationError):
            self.Partner.create({"name": "Sin directorio", "vat": "131793917", "country_id": self.do.id})

    def test_a_tax_id_that_fails_the_check_fills_the_name_only(self):
        cases = {
            "directory": taxpayer_response(checksumStatus="unknown"),
            "odoo": taxpayer_response(taxId="131793917"),
        }
        for case, response in cases.items():
            tax_id = response.json()["taxpayer"]["taxId"]
            with self.subTest(case=case), fake_taxpayer_directory({tax_id: response}):
                [taxpayer] = self.Partner.l10n_do_taxpayer_lookup(tax_id)["taxpayers"]
                self.assertEqual(taxpayer["values"], {"name": "INDEXA SRL"})
                self.assertIn("only the name was filled", taxpayer["notice"])

    def test_an_unavailable_directory_returns_a_reason_instead_of_failing(self):
        cases = {
            "not_found": (error_response(404, "taxpayer_not_found"), "Not found in the taxpayer directory."),
            "unavailable": (directory_response(503), UNAVAILABLE),
            "redirect": (directory_response(302, headers={"Location": "https://example.com"}), UNAVAILABLE),
            "rate_limited": (
                error_response(429, "rate_limited", {"Retry-After": "30"}),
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
            limited = error_response(429, "rate_limited", {"Retry-After": retry_after})
            with self.subTest(retry_after=retry_after):
                with fake_taxpayer_directory({"131793916": limited, "101850043": taxpayer_response()}) as made:
                    self.assertRegex(self.Partner.l10n_do_taxpayer_lookup("131793916")["message"], expected)
                    # The next lookup waits without calling the directory.
                    self.assertRegex(self.Partner.l10n_do_taxpayer_lookup("101850043")["message"], expected)
                self.assertEqual([path for path, _params in made], ["131793916"])


@tagged("post_install", "-at_install")
class CompanyTaxpayerLookupTests(TaxpayerLookupCase):
    def _lookup(self, tax_id, response):
        with fake_taxpayer_directory({tax_id: response}):
            [taxpayer] = self.env["res.partner"].l10n_do_taxpayer_lookup(tax_id)["taxpayers"]
        return taxpayer["values"]

    def test_the_company_form_looks_up_its_name_and_rnc(self):
        arch = etree.fromstring(self.env["res.company"].get_view(view_type="form")["arch"])
        fields = arch.xpath("//field[@name='name' or @name='vat'][not(ancestor::field)]")
        widgets = {node.get("name"): node.get("widget") for node in fields}
        self.assertEqual(widgets, {"name": "l10n_do_taxpayer_lookup", "vat": "l10n_do_taxpayer_lookup"})
        self.assertTrue(arch.xpath("//div[@name='l10n_do_dgii_status_warning']"))

    def test_a_lookup_sets_the_company_and_its_contact(self):
        values = self._lookup("133662574", payload_response(SUN LABS_PAYLOAD))
        self.company.write(values)
        self.assertRecordValues(self.company, [{"name": "SUN LABS SRL", "vat": "133662574"}])
        self.assertRecordValues(
            self.company.partner_id,
            [
                {
                    "name": "SUN LABS SRL",
                    "vat": "133662574",
                    "l10n_do_dgii_status": "ACTIVO",
                    "l10n_do_dgii_payment_regime": "NORMAL",
                    "l10n_do_fiscal_tax_regime": False,
                }
            ],
        )
        self.assertTrue(self.company.l10n_do_dgii_checked_on)
        # A new RNC typed without a lookup clears what was looked up for the previous one.
        self.company.vat = "131793916"
        self.assertFalse(self.company.partner_id.l10n_do_dgii_status)

    def test_a_company_keeps_an_issued_exception(self):
        values = self._lookup("131793917", taxpayer_response(taxId="131793917", checksumStatus="issued_exception"))
        self.company.write(values)
        self.assertRecordValues(self.company.partner_id, [{"vat": "131793917", "l10n_do_dgii_issued_exception": True}])
        company = self.env["res.company"].create({**values, "name": "Sucursal"})
        self.assertEqual(company.partner_id.vat, "131793917")
        with self.assertRaises(ValidationError):
            self.env["res.company"].create({"name": "Sin directorio", "vat": "131793917", "country_id": self.do.id})


@tagged("post_install", "-at_install")
class CompanyTaxpayerLookupTourTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.company.write(
            {
                "name": "My Company",
                "vat": False,
                "country_id": self.env.ref("base.do").id,
                "account_fiscal_country_id": self.env.ref("base.do").id,
            }
        )
        self.url = f"/odoo/action-base.action_res_company_form/{self.company.id}"

    def test_a_typed_rnc_names_a_new_database_company(self):
        with fake_taxpayer_directory({"133662574": payload_response(SUN LABS_PAYLOAD)}) as requests_made:
            self.start_tour(self.url, "l10n_do_fiscal_company_typed_rnc", login="admin")
        self.assertEqual(requests_made, [("133662574", None)])
        self.assertRecordValues(self.company, [{"name": "SUN LABS SRL", "vat": "133662574"}])
        self.assertRecordValues(
            self.company.partner_id,
            [{"name": "SUN LABS SRL", "l10n_do_dgii_status": "ACTIVO", "l10n_do_dgii_payment_regime": "NORMAL"}],
        )
        self.assertTrue(self.company.partner_id.l10n_do_dgii_checked_on)

    def test_choosing_a_suggestion_names_the_company(self):
        self.company.name = "Colmado Mi Negocio"
        search = directory_response(
            200,
            {"taxpayers": [{"taxId": "133662574", "registeredName": "SUN LABS SRL", "commercialName": "SUN LABS"}]},
        )
        exact = directory_response(200, {"taxpayer": {**SUN LABS, "dgiiStatus": "SUSPENDIDO"}})
        with fake_taxpayer_directory({"search": search, "133662574": exact}):
            self.start_tour(self.url, "l10n_do_fiscal_company_name_search", login="admin")
        self.assertRecordValues(self.company, [{"name": "SUN LABS SRL", "vat": "133662574"}])
        self.assertEqual(self.company.partner_id.l10n_do_dgii_status, "SUSPENDIDO")


@tagged("post_install", "-at_install")
class TaxpayerLookupTourTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.env.company.write(
            {"country_id": self.env.ref("base.do").id, "account_fiscal_country_id": self.env.ref("base.do").id}
        )

    def test_an_invoice_customer_comes_from_the_directory(self):
        with fake_taxpayer_directory({"131793916": taxpayer_response()}):
            self.start_tour(
                "/odoo/action-account.action_move_out_invoice_type/new",
                "l10n_do_fiscal_customer_from_directory",
                login="admin",
            )
        self.assertRecordValues(
            self.env["res.partner"].search([("vat", "=", "131793916")]),
            [{"name": "INDEXA SRL", "country_id": self.env.ref("base.do").id, "l10n_do_dgii_status": "ACTIVO"}],
        )
        self.assertFalse(self.env["res.partner"].search_count([("name", "=", "131793916")]))

    def test_an_invoice_lists_the_customer_with_a_typed_rnc_without_the_directory(self):
        self.env["res.partner"].create(
            {"name": "INDEXA SRL", "vat": "131793916", "country_id": self.env.ref("base.do").id}
        )
        with fake_taxpayer_directory({"131793916": taxpayer_response()}) as requests_made:
            self.start_tour(
                "/odoo/action-account.action_move_out_invoice_type/new",
                "l10n_do_fiscal_customer_with_rnc",
                login="admin",
            )
        self.assertEqual(requests_made, [])
