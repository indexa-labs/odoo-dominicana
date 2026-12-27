from datetime import date

from lxml import etree
from odoo.tests.common import TransactionCase, tagged

from ..models.res_partner import LOOKUP_FIELDS
from .common import INDEXA_PAYLOAD, fake_taxpayer_directory, payload_response


@tagged("post_install", "-at_install")
class CompanyIdentityTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Colmado Identidad",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)

    def test_the_company_regime_is_the_editable_taxpayer_regime(self):
        company = self.company
        company.partner_id.l10n_do_dgii_payment_regime = "RST"

        company.l10n_do_fiscal_tax_regime = "ordinary"

        self.assertEqual(company.partner_id.l10n_do_fiscal_tax_regime, "ordinary")
        self.assertTrue(company.l10n_do_dgii_payment_regime_differs)

        company.l10n_do_fiscal_tax_regime = "rst"
        self.assertFalse(company.l10n_do_dgii_payment_regime_differs)

    def test_a_company_lookup_does_not_overwrite_other_setup(self):
        company = self.company
        company.write(
            {
                "street": "Calle Principal 12",
                "phone": "809-555-0142",
                "email": "caja@example.do",
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )

        with fake_taxpayer_directory({"131793916": payload_response(INDEXA_PAYLOAD)}):
            [taxpayer] = self.env["res.partner"].l10n_do_taxpayer_lookup("131793916")["taxpayers"]

        company.write(taxpayer["values"])

        self.assertRecordValues(
            company,
            [
                {
                    "phone": "809-555-0142",
                    "street": "Calle Principal 12",
                    "email": "caja@example.do",
                    "l10n_do_fiscal_tax_regime": "rst",
                    "l10n_do_dgii_payment_regime": "NORMAL",
                    "l10n_do_dgii_payment_regime_differs": True,
                }
            ],
        )

    def test_company_and_accounting_onboarding_forms_show_the_regime_and_directory_hint(self):
        Company = self.env["res.company"]
        views = (
            Company.get_view(view_type="form"),
            Company.get_view(view_id=self.env.ref("account.res_company_form_view_onboarding").id, view_type="form"),
        )

        for view in views:
            with self.subTest(view=view.get("name")):
                arch = etree.fromstring(view["arch"])
                self.assertTrue(arch.xpath("//field[@name='l10n_do_fiscal_tax_regime']"))
                self.assertTrue(arch.xpath("//div[@name='l10n_do_dgii_payment_regime_hint']"))
                view_fields = {node.get("name") for node in arch.xpath("//field")}
                self.assertTrue(set(LOOKUP_FIELDS) <= view_fields)

    def test_blank_ecf_only_from_means_unannounced_and_never_blocks_b_series(self):
        self.company.l10n_do_fiscal_ecf_only_from = False
        self.assertFalse(self.company._l10n_do_fiscal_ecf_only_date())
        self.assertFalse(self.company._l10n_do_fiscal_b_series_refusal(date(2027, 1, 15), date(2027, 1, 15)))
        self.assertEqual(self.company._l10n_do_fiscal_b_series_allowed_through(), date.max)
        self.assertEqual(self.company.l10n_do_fiscal_setup_ecf_only, "No e-CF only date recorded")
