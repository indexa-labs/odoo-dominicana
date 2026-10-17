from odoo import Command
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import convert_file

CEDULA = "00113918205"


@tagged("post_install", "-at_install")
class ExistingDatabaseTests(TransactionCase):
    """What the install does to a company that already had entries, taxes, and contacts."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Colmado Con Historia",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.journals = cls.env["account.journal"]

    def _sales_journal(self):
        return self.company._l10n_do_fiscal_default_sales_journal()

    def _sale_journals(self):
        return self.journals.search([("company_id", "=", self.company.id), ("type", "=", "sale")])

    def _post_legacy_sale(self, journal):
        """Post an invoice in a journal that does not use documents, as a database did before this add-on."""
        journal.l10n_latam_use_documents = False
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Cliente de siempre"}).id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Venta",
                            "quantity": 1,
                            "price_unit": 100,
                            "tax_ids": self.chart.ref("tax_18_sale").ids,
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        return invoice

    def test_a_sales_journal_with_posted_entries_gets_a_fiscal_one_ahead_of_it(self):
        legacy = self._sales_journal()
        self._post_legacy_sale(legacy)

        self.company._l10n_do_fiscal_ensure_sales_journal()

        fiscal = self._sales_journal()
        self.assertNotEqual(fiscal, legacy)
        self.assertRecordValues(
            fiscal,
            [
                {
                    "code": "FISC",
                    "type": "sale",
                    "l10n_latam_use_documents": True,
                    "default_account_id": legacy.default_account_id.id,
                }
            ],
        )
        self.assertFalse(legacy.l10n_latam_use_documents)
        # Odoo opens the next invoice in the fiscal journal.
        invoice = self.env["account.move"].create({"move_type": "out_invoice"})
        self.assertEqual(invoice.journal_id, fiscal)

        sale_journals = self._sale_journals()
        self.company._l10n_do_fiscal_ensure_sales_journal()
        self.assertEqual(self._sale_journals(), sale_journals)

    def test_a_taken_journal_code_is_not_reused(self):
        legacy = self._sales_journal()
        self._post_legacy_sale(legacy)
        self.journals.create({"name": "Mi diario", "code": "FISC", "type": "general", "company_id": self.company.id})

        self.company._l10n_do_fiscal_ensure_sales_journal()

        self.assertEqual(self._sales_journal().code, "FISC2")

    def test_a_sales_journal_without_entries_uses_documents_and_needs_no_new_one(self):
        journal = self._sales_journal()
        journal.l10n_latam_use_documents = False
        sale_journals = self._sale_journals()

        self.company._l10n_do_fiscal_enable_journal_documents()
        self.company._l10n_do_fiscal_ensure_sales_journal()

        self.assertTrue(journal.l10n_latam_use_documents)
        self.assertEqual(self._sale_journals(), sale_journals)

    def test_a_cedula_contact_is_recomputed_as_a_person(self):
        archived = self.env["res.partner"].create({"name": "Cliente archivado", "vat": CEDULA, "active": False})
        person = self.env["res.partner"].create({"name": "Juana Pérez", "vat": CEDULA})
        company = self.env["res.partner"].create({"name": "Ferretería Pérez", "vat": "131793916"})
        # What a database that predates this add-on holds: every contact with a tax ID is a company.
        (archived | person).is_company = True
        self.assertTrue(person.is_company)

        self.env["res.partner"]._l10n_do_fiscal_recompute_company_flag()

        self.assertRecordValues(archived | person | company, [{"is_company": False}] * 2 + [{"is_company": True}])

    def test_sales_taxes_without_a_classification_are_listed_with_a_suggestion(self):
        self.assertEqual(self.company.l10n_do_fiscal_unclassified_tax_count, 0)
        rates = {"ITBIS 18": 18, "ITBIS 16": 16, "Exento": 0, "Servicio 10": 10}
        taxes = self.env["account.tax"].create(
            [
                {"name": name, "amount": amount, "type_tax_use": "sale", "company_id": self.company.id}
                for name, amount in rates.items()
            ]
        )
        self.env["account.tax"].create(
            [
                {"name": "Compra 18", "amount": 18, "type_tax_use": "purchase", "company_id": self.company.id},
                {
                    "name": "Grupo",
                    "amount_type": "group",
                    "type_tax_use": "sale",
                    "company_id": self.company.id,
                    "children_tax_ids": [Command.set(taxes[:2].ids)],
                },
            ]
        )
        self.company.invalidate_recordset()

        self.assertEqual(self.company.l10n_do_fiscal_unclassified_tax_count, 4)
        listing = self.company.action_l10n_do_fiscal_classify_taxes()
        self.assertEqual(self.env["account.tax"].search(listing["domain"]), taxes)
        self.assertEqual(
            dict(zip(taxes.mapped("name"), taxes.mapped("l10n_do_tax_classification_suggestion"), strict=True)),
            {"ITBIS 18": "itbis_18", "ITBIS 16": "itbis_16", "Exento": False, "Servicio 10": False},
        )

        taxes.action_l10n_do_fiscal_accept_suggestion()

        self.assertEqual(taxes.mapped("l10n_do_tax_classification"), ["itbis_18", "itbis_16", False, False])
        self.company.invalidate_recordset()
        self.assertEqual(self.company.l10n_do_fiscal_unclassified_tax_count, 2)

    def test_an_account_with_the_withholding_base_code_is_reused(self):
        account = self.chart.ref("l10n_do_fiscal_withholding_base_account")
        # An account the accountant created: it has the code but not this add-on's external ID.
        self.env["ir.model.data"].search([("model", "=", "account.account"), ("res_id", "=", account.id)]).unlink()
        self.company.withholding_tax_base_account_id = False
        self.assertFalse(self.chart.ref("l10n_do_fiscal_withholding_base_account", raise_if_not_found=False))

        self.chart._l10n_do_fiscal_load_missing_withholding_data(self.company)

        self.assertEqual(self.company.withholding_tax_base_account_id, account)
        self.assertEqual(self.chart.ref("l10n_do_fiscal_withholding_base_account"), account)
        accounts = self.env["account.account"].with_company(self.company).search([("code", "=", "11080399")])
        self.assertEqual(accounts, account)

    def test_cash_differences_post_to_the_cash_surplus_and_shortage_accounts(self):
        surplus, shortage, discount_gain, discount_loss, exchange_gain = (
            self.chart.ref(xmlid)
            for xmlid in (
                "l10n_do_42040300",
                "l10n_do_61080100",
                "l10n_do_42040400",
                "l10n_do_61081000",
                "l10n_do_42040100",
            )
        )
        cash = self.journals.search([("company_id", "=", self.company.id), ("type", "=", "cash")])
        journals = cash | self.journals.create({"name": "Banco", "code": "BNC", "type": "bank"})
        new_company_accounts = {
            "default_cash_difference_income_account_id": surplus.id,
            "default_cash_difference_expense_account_id": shortage.id,
        }
        self.assertRecordValues(self.company, [new_company_accounts])
        self.assertRecordValues(
            journals, [{"profit_account_id": surplus.id, "loss_account_id": shortage.id}] * len(journals)
        )

        # A company set up before this version has the discount accounts, except where the accountant chose another.
        self.company.write(
            {
                "default_cash_difference_income_account_id": discount_gain.id,
                "default_cash_difference_expense_account_id": discount_loss.id,
            }
        )
        journals.write({"profit_account_id": discount_gain.id, "loss_account_id": discount_loss.id})
        journals[0].profit_account_id = exchange_gain

        # An upgrade of the add-on reloads its data.
        convert_file(self.env, "l10n_do_fiscal", "data/account_chart_template_data.xml", {}, mode="update")

        self.assertRecordValues(self.company, [new_company_accounts])
        self.assertRecordValues(
            journals,
            [
                {"profit_account_id": exchange_gain.id, "loss_account_id": shortage.id},
                *[{"profit_account_id": surplus.id, "loss_account_id": shortage.id}] * (len(journals) - 1),
            ],
        )
