from odoo import Command
from odoo.tests.common import HttpCase, new_test_user, tagged

RNC = "131793916"
BUYER_RNC = "101850043"
BUYER_CEDULA = "00113918205"

# The 23 fields of a 607 detail line, in file order.
COLUMNS = (
    "buyer id,id type,ncf,modified ncf,income type,date,withholding date,amount,itbis,itbis withheld,"
    "itbis perceived,isr withheld,isr perceived,isc,other taxes,tip,cash,bank,card,credit,gift,swap,other form"
).split(",")


def row(**values):
    """A 607 detail line from the named fields; the others stay empty."""
    names = {name.replace(" ", "_"): name for name in COLUMNS}
    unknown = set(values) - set(names)
    assert not unknown, unknown
    return "|".join(values.get(name.replace(" ", "_"), "") for name in COLUMNS)


@tagged("post_install", "-at_install")
class DgiiReportTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        dop, usd = cls.env.ref("base.DOP"), cls.env.ref("base.USD")
        dop.active = usd.active = True
        company = cls.env["res.company"].create(
            {"name": "Ferretería Reportada", "country_id": cls.env.ref("base.do").id, "currency_id": dop.id}
        )
        company.vat = RNC
        cls.manager = new_test_user(
            cls.env,
            login="dgii_manager",
            groups="account.group_account_manager",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        company._l10n_do_fiscal_enable_journal_documents()
        company._l10n_do_fiscal_ensure_final_consumer()
        cls.itbis = cls.env["account.chart.template"].with_company(cls.company).ref("tax_18_sale")
        cls.env["res.currency.rate"].create(
            {"currency_id": usd.id, "company_id": company.id, "name": "2026-01-01", "rate": 1 / 60}
        )
        for xmlid, valid_through in (("b01_ncf", "2099-12-31"), ("b02_ncf", False), ("b04_ncf", False)):
            authorization = cls.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": company.id,
                    "document_type_id": cls.env.ref(f"l10n_do_fiscal.{xmlid}").id,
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
        cls.company_buyer = cls.env["res.partner"].create({"name": "Cliente con RNC", "vat": BUYER_RNC})
        cls.person_buyer = cls.env["res.partner"].create({"name": "Cliente con cédula", "vat": BUYER_CEDULA})
        cls.cash = cls.env["account.journal"].create(
            {"name": "Caja", "type": "cash", "code": "CAJA", "company_id": company.id}
        )
        cls.bank = cls.env["account.journal"].create(
            {"name": "Banco", "type": "bank", "code": "BANC", "company_id": company.id}
        )

    def _invoice(self, partner=None, price=1000, date="2026-09-05", document="b01_ncf", currency=None, taxes=True):
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": (partner or self.company_buyer).id,
                "invoice_date": date,
                "l10n_latam_document_type_id": self.env.ref(f"l10n_do_fiscal.{document}").id,
                "currency_id": (currency or self.company.currency_id).id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Servicio",
                            "quantity": 1,
                            "price_unit": price,
                            "tax_ids": self.itbis.ids if taxes else [],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        return invoice

    def test_the_download_action_serves_the_file_to_the_browser(self):
        self._invoice()
        wizard = (
            self.env["l10n_do_fiscal.dgii.report"]
            .with_user(self.manager)
            .create({"report_type": "607", "month": "9", "year": 2026})
        )
        url = wizard.action_download()["url"]

        self.authenticate("dgii_manager", "dgii_manager")
        response = self.url_open(url)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["Content-Disposition"].endswith(f"DGII_F_607_{RNC}_202609.txt"))
        self.assertEqual(response.content, wizard.file_data.content)
