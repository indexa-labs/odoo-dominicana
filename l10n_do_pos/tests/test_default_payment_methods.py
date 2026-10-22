# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class DominicanPosDefaultPaymentMethodTests(CommonPosTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Default Payment Register Company",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.company = company
        cls.chart = cls.env["account.chart.template"].with_company(company)
        cls.sale_journal = cls.chart.ref("sale")
        cls.transfer_journal = cls.env["account.journal"].search(
            [("company_id", "=", company.id), ("type", "=", "bank"), ("l10n_do_payment_form", "=", "bank")],
            limit=1,
        )
        cls.card_journal = cls.env["account.journal"].search(
            [("company_id", "=", company.id), ("type", "=", "bank"), ("l10n_do_payment_form", "=", "card")],
            limit=1,
        )

    def test_new_register_defaults_to_cash_transfer_and_card_without_rewriting_existing_config(self):
        company_env = self.env(
            context=dict(self.env.context, allowed_company_ids=[*self.env.companies.ids, self.company.id])
        )
        legacy_method = (
            company_env["pos.payment.method"]
            .with_company(self.company)
            .create(
                {
                    "name": "Existing bank setup",
                    "company_id": self.company.id,
                    "type": "bank",
                    "journal_id": self.transfer_journal.id,
                }
            )
        )
        existing_config = (
            company_env["pos.config"]
            .with_company(self.company)
            .create(
                {
                    "name": "Existing register",
                    "company_id": self.company.id,
                    "journal_id": self.sale_journal.id,
                    "payment_method_ids": [(6, 0, legacy_method.ids)],
                    "l10n_do_pos_fiscal_family": False,
                }
            )
        )
        legacy_values = (legacy_method.name, legacy_method.journal_id.id)
        existing_config_methods = existing_config.payment_method_ids.ids

        config = (
            company_env["pos.config"]
            .with_company(self.company)
            .create(
                {
                    "name": "New Dominican register",
                    "company_id": self.company.id,
                    "journal_id": self.sale_journal.id,
                    "l10n_do_pos_fiscal_family": False,
                }
            )
        )

        methods = config.payment_method_ids
        cash_methods = methods.filtered(lambda method: method.type == "cash")
        self.assertTrue(cash_methods)
        self.assertTrue(methods.filtered(lambda method: method.journal_id == self.transfer_journal))
        self.assertTrue(methods.filtered(lambda method: method.journal_id == self.card_journal))
        self.assertEqual(
            cash_methods.journal_id.l10n_do_payment_form,
            "cash",
        )
        self.assertEqual(existing_config.payment_method_ids.ids, existing_config_methods)
        self.assertEqual((legacy_method.name, legacy_method.journal_id.id), legacy_values)

        second_config = (
            company_env["pos.config"]
            .with_company(self.company)
            .create(
                {
                    "name": "Second Dominican register",
                    "company_id": self.company.id,
                    "journal_id": self.sale_journal.id,
                    "l10n_do_pos_fiscal_family": False,
                }
            )
        )
        self.assertNotEqual(
            second_config.payment_method_ids.filtered(lambda method: method.type == "cash").journal_id,
            cash_methods.journal_id,
        )

    def test_native_journal_creation_seeds_transfer_and_card_once(self):
        pos_config = self.env["pos.config"].with_company(self.company)
        payment_journals = self.env["account.journal"].search(
            [
                ("company_id", "=", self.company.id),
                ("type", "=", "bank"),
                ("l10n_do_payment_form", "in", ("bank", "card")),
            ]
        )
        payment_journal_ids = payment_journals.ids
        chart_template = self.chart.with_context(allowed_company_ids=self.company.root_id.ids)
        outstanding_account = chart_template.ref("account_journal_payment_debit_account_id")
        for _ in range(2):
            _journal, payment_method_ids = pos_config._create_journal_and_payment_methods()
            self.assertTrue(payment_method_ids)

        self.assertEqual(
            payment_journals.search([("company_id", "=", self.company.id)])
            .filtered(lambda journal: journal.type == "bank" and journal.l10n_do_payment_form in ("bank", "card"))
            .ids,
            payment_journal_ids,
        )

        payment_methods = self.env["pos.payment.method"].with_company(self.company)
        for journal in (self.transfer_journal, self.card_journal):
            methods = payment_methods.search(
                [("company_id", "=", self.company.id), ("journal_id", "=", journal.id), ("type", "=", "bank")]
            )
            self.assertEqual(len(methods), 1)
            self.assertEqual(methods.outstanding_account_id, outstanding_account)
