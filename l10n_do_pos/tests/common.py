"""A Dominican company with a B-series register, its final consumer, and B01, B02 and B04 authorizations."""

from odoo.addons.l10n_do_fiscal.tests.common import record_ecf_only_date
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.tools import BinaryBytes


class BSeriesPosCommon(TestPointOfSaleHttpCommon):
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
        record_ecf_only_date(company)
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
