from odoo import Command
from odoo.tests.common import TransactionCase, tagged

from ..tools.payment_forms import (
    from_ecf_code,
    normalize_payment_form,
    resolve_payment_form,
    to_606_code,
    to_607_column,
    to_ecf_code,
)


@tagged("post_install", "-at_install")
class DefaultPaymentTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Default payments",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"]

    def _journal(self, form):
        journals = self.env["account.journal"].search(
            [
                ("company_id", "=", self.company.id),
                ("l10n_do_payment_form", "=", form),
            ]
        )
        self.assertEqual(len(journals), 1, f"Expected one default {form} journal")
        return journals

    def test_cash_transfers_and_cards_have_distinct_ready_journals(self):
        cash, bank, card = (self._journal(form) for form in ("cash", "bank", "card"))
        self.assertEqual(card.type, "bank")
        self.assertEqual(len((cash | bank | card).default_account_id), 3)
        for journal in cash | bank | card:
            self.assertEqual(journal.suspense_account_id, self.company.account_journal_suspense_account_id)
            self.assertEqual(journal.profit_account_id, self.chart.ref("l10n_do_42040300"))
            self.assertEqual(journal.loss_account_id, self.chart.ref("l10n_do_61080100"))
            self.assertFalse(journal.bank_account_id)
            for direction, xmlid in (("inbound", "debit"), ("outbound", "credit")):
                line = journal[f"{direction}_payment_method_line_ids"].filtered(lambda line: line.code == "manual")
                expected = (
                    cash.default_account_id
                    if journal == cash
                    else self.chart.ref(f"account_journal_payment_{xmlid}_account_id")
                )
                self.assertEqual(line.payment_account_id, expected)
        self.assertEqual(self.chart.ref("sale").default_account_id, self.company.income_account_id)
        self.assertEqual(self.chart.ref("purchase").default_account_id, self.company.expense_account_id)

    def test_payment_form_mappers_and_method_line_override(self):
        self.assertEqual(normalize_payment_form("swap"), "barter")
        self.assertEqual(to_606_code("barter"), "05")
        self.assertEqual(to_607_column("swap"), "barter")
        self.assertEqual(to_ecf_code("barter"), "6")
        self.assertEqual(from_ecf_code("6"), "barter")

        bank = self._journal("bank")
        method_line = bank.inbound_payment_method_line_ids[:1]
        self.assertFalse(method_line.l10n_do_payment_form)
        self.assertEqual(resolve_payment_form(method_line), "bank")
        method_line.l10n_do_payment_form = "card"
        self.assertEqual(resolve_payment_form(method_line), "card")
        # Editing the journal's default payment form must never clobber an explicit method-line override.
        bank.l10n_do_payment_form = "other"
        self.assertEqual(method_line.l10n_do_payment_form, "card")
        self.assertEqual(resolve_payment_form(method_line), "card")
        self.assertEqual(resolve_payment_form(bank), "other")

    def test_setup_reuses_journals_and_preserves_configured_accounts(self):
        journals = self.env["account.journal"].search([("company_id", "=", self.company.id)])
        bank = self._journal("bank")
        bank.inbound_payment_method_line_ids.payment_account_id = self.company.transfer_account_id
        self._journal("card").name = "My acquirer"
        self.company._l10n_do_fiscal_setup_payment_journals()
        self.company._l10n_do_fiscal_setup_payment_journals()
        self.chart.try_loading("do", self.company, install_demo=False)
        self.assertEqual(self.env["account.journal"].search([("company_id", "=", self.company.id)]), journals)
        self.assertEqual(bank.inbound_payment_method_line_ids.payment_account_id, self.company.transfer_account_id)
        self.assertEqual(self._journal("card").name, "My acquirer")

    def test_an_existing_companys_own_payment_journals_are_reused(self):
        cash, card = self._journal("cash"), self._journal("card")
        self.env["ir.model.data"].search(
            [
                ("model", "=", "account.journal"),
                ("res_id", "in", (cash | card).ids),
            ]
        ).unlink()
        cash.name = "My cash drawer"
        card.name = "My card acquirer"
        self.chart.try_loading("do", self.company, install_demo=False)
        self.assertEqual(self._journal("cash"), cash)
        self.assertEqual(self._journal("card"), card)
        self.assertEqual(cash.name, "My cash drawer")
        self.assertEqual(card.name, "My card acquirer")

    def test_used_journal_with_no_outstanding_mapping_is_left_alone(self):
        bank = self._journal("bank")
        line = bank.inbound_payment_method_line_ids.filtered(lambda line: line.code == "manual")
        payment = self.env["account.payment"].create(
            {
                "journal_id": bank.id,
                "payment_method_line_id": line.id,
                "payment_type": "inbound",
                "partner_type": "customer",
                "amount": 100,
            }
        )
        payment.action_post()
        line.payment_account_id = False
        self.company._l10n_do_fiscal_setup_payment_journals()
        self.assertFalse(line.payment_account_id)

    def test_install_does_not_adopt_a_same_named_transfer_journal_for_cards(self):
        self.env["res.lang"]._activate_lang("es_DO")
        old_card = self._journal("card")
        self.env["ir.model.data"].search(
            [
                ("model", "=", "account.journal"),
                ("res_id", "=", old_card.id),
            ]
        ).unlink()
        old_card.l10n_do_payment_form = "bank"
        self.chart.try_loading("do", self.company, install_demo=False)
        card = self._journal("card")
        self.assertNotEqual(card, old_card)
        self.assertEqual(old_card.l10n_do_payment_form, "bank")
        self.assertEqual(old_card.name, "Card receipts")
        self.assertEqual(card.name, "Card receipts (2)")
        self.assertEqual(card.with_context(lang="es_DO").name, "Cobros con tarjeta (2)")

    def test_native_payment_registration_settles_customer_and_supplier_balances(self):
        # Numbering is covered by the fiscal journeys; these documents isolate payment accounting.
        (self.chart.ref("sale") | self.chart.ref("purchase")).l10n_latam_use_documents = False
        partner = self.env["res.partner"].create({"name": "Payment accounting fixture"})
        for move_type, form in (
            ("out_invoice", "cash"),
            ("out_invoice", "bank"),
            ("out_invoice", "card"),
            ("in_invoice", "bank"),
        ):
            with self.subTest(move_type=move_type, form=form):
                invoice = self.env["account.move"].create(
                    {
                        "move_type": move_type,
                        "partner_id": partner.id,
                        "invoice_date": "2026-10-21",
                        "invoice_line_ids": [Command.create({"name": "Service", "price_unit": 100, "tax_ids": []})],
                    }
                )
                invoice.action_post()
                journal = self._journal(form)
                payment = (
                    self.env["account.payment.register"]
                    .with_context(active_model="account.move", active_ids=invoice.ids)
                    .create({"journal_id": journal.id})
                    ._create_payments()
                )
                self.assertEqual(invoice.amount_residual, 0)
                self.assertTrue(payment.move_id)
                self.assertEqual(payment.journal_id, journal)

    def test_card_receipt_clears_on_net_bank_settlement_with_actual_fee(self):
        bank, card = self._journal("bank"), self._journal("card")
        payment = self.env["account.payment"].create(
            {
                "journal_id": card.id,
                "payment_method_line_id": card.inbound_payment_method_line_ids.filtered(
                    lambda line: line.code == "manual"
                ).id,
                "payment_type": "inbound",
                "partner_type": "customer",
                "amount": 100,
            }
        )
        payment.action_post()
        outstanding = self.chart.ref("account_journal_payment_debit_account_id")
        receipt = payment.move_id.line_ids.filtered(lambda line: line.account_id == outstanding)
        self.assertEqual(receipt.balance, 100)
        settlement = self.env["account.move"].create(
            {
                "journal_id": bank.id,
                "line_ids": [
                    Command.create({"account_id": bank.default_account_id.id, "debit": 97}),
                    Command.create({"account_id": self.chart.ref("l10n_do_61070500").id, "debit": 3}),
                    Command.create({"account_id": outstanding.id, "credit": 100}),
                ],
            }
        )
        settlement.action_post()
        (receipt | settlement.line_ids.filtered(lambda line: line.account_id == outstanding)).reconcile()
        self.assertTrue(receipt.reconciled)
        self.assertEqual(sum(settlement.line_ids.mapped("balance")), 0)

    def test_other_countries_and_branches_get_no_extra_journals(self):
        foreign = self.env["res.company"].create({"name": "Foreign company", "country_id": self.env.ref("base.us").id})
        branch = self.env["res.company"].create({"name": "Branch", "parent_id": self.company.id})
        before = self.env["account.journal"].search([("company_id", "in", (foreign | branch).ids)])
        (foreign | branch)._l10n_do_fiscal_setup_payment_journals()
        self.assertEqual(self.env["account.journal"].search([("company_id", "in", (foreign | branch).ids)]), before)
