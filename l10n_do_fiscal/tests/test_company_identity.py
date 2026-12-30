from datetime import date

from lxml import etree
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from ..models.res_partner import LOOKUP_FIELDS
from ..tools.provinces import province_code_for_state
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
        self.assertEqual(
            self.company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_setup_ecf_only,
            "No e-CF only date recorded",
        )

    def test_tax_unit_anchor_resolution_and_rnc_immutability(self):
        parent = self.company
        parent.vat = "131793916"
        branch = self.env["res.company"].create(
            {"name": "Sucursal Sin RNC", "parent_id": parent.id, "country_id": self.env.ref("base.do").id}
        )
        subsidiary = self.env["res.company"].create(
            {
                "name": "Filial Propia",
                "parent_id": parent.id,
                "country_id": self.env.ref("base.do").id,
                "vat": "101850043",
            }
        )
        self.assertEqual(parent._l10n_do_tax_unit_company(), parent)
        self.assertEqual(branch._l10n_do_tax_unit_company(), parent)
        self.assertTrue(branch.l10n_do_is_tax_unit_branch)
        self.assertEqual(subsidiary._l10n_do_tax_unit_company(), subsidiary)
        self.assertFalse(subsidiary.l10n_do_is_tax_unit_branch)
        self.assertEqual(parent._l10n_do_tax_unit_companies(), parent | branch)
        self.assertEqual(subsidiary._l10n_do_tax_unit_companies(), subsidiary)

        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": parent.id,
                "document_type_id": self.env.ref("l10n_do_fiscal.b02_ncf").id,
                "sequence_start": 1,
                "sequence_end": 10,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
            }
        )
        auth.action_activate()
        with self.assertRaisesRegex(UserError, "cannot be changed"):
            parent.vat = "101850043"

        # Branch inherits Anchor's e-CF cutoff and contingency log, and refuses diverging overrides.
        parent.l10n_do_fiscal_ecf_only_from = date(2026, 12, 1)
        self.assertEqual(branch._l10n_do_fiscal_ecf_only_date(), date(2026, 12, 1))
        self.assertTrue(branch._l10n_do_fiscal_b_series_refusal(date(2026, 12, 27), date(2026, 12, 27)))
        with self.assertRaisesRegex(UserError, "Tax Filing Unit"):
            branch.l10n_do_fiscal_ecf_only_from = date(2027, 6, 1)
        with self.assertRaisesRegex(UserError, "Tax Filing Unit"):
            branch.l10n_do_fiscal_tax_regime = "rst"
        with self.assertRaisesRegex(UserError, "Tax Filing Unit"):
            branch.l10n_do_fiscal_tax_regime_from = date(2027, 1, 1)
        with self.assertRaisesRegex(UserError, "Tax Filing Unit"):
            branch.l10n_do_fiscal_tax_regime_history = [{"from": "2027-01-01", "regime": "rst"}]

        # Recording a contingency via ecf_contingency syncs to l10n_do_fiscal.contingency and unblocks both.
        wizard = self.env["l10n_do_fiscal.ecf.contingency"].create(
            {
                "company_id": branch.id,
                "ecf_only_from": date(2026, 12, 1),
                "contingency_start": date(2026, 12, 20),
                "contingency_reference": "OFV-UNIT-1",
            }
        )
        wizard.action_save()
        log = self.env["l10n_do_fiscal.contingency"].search(
            [("company_id", "=", parent.id), ("authority_reference", "=", "OFV-UNIT-1")]
        )
        self.assertEqual(len(log), 1)
        self.assertFalse(parent._l10n_do_fiscal_b_series_refusal(date(2026, 12, 27), date(2026, 12, 27)))
        self.assertFalse(branch._l10n_do_fiscal_b_series_refusal(date(2026, 12, 27), date(2026, 12, 27)))

    def test_province_xmlid_crosswalk_maps_dominican_provinces(self):
        self.assertEqual(province_code_for_state(self.env.ref("base.state_DO_01")), "010000")
        self.assertEqual(province_code_for_state(self.env.ref("base.state_DO_25")), "250000")
        self.assertEqual(province_code_for_state(self.env.ref("base.state_DO_32")), "320000")
        self.assertEqual(province_code_for_state(self.env.ref("base.state_us_5")), "")
