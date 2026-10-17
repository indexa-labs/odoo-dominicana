from odoo.tests.common import TransactionCase, tagged
from odoo.tools import convert_file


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
