from odoo import api, fields, models

PAYMENT_FORMS = [
    ("cash", "Cash"),
    ("bank", "Cheque, transfer, or deposit"),
    ("card", "Debit or credit card"),
    ("gift", "Gift voucher or certificate"),
    ("swap", "Barter"),
    ("other", "Other"),
]


class AccountJournal(models.Model):
    _inherit = "account.journal"

    l10n_do_payment_form = fields.Selection(
        PAYMENT_FORMS,
        string="DGII Payment Form",
        compute="_compute_l10n_do_payment_form",
        store=True,
        readonly=False,
        precompute=True,
        help=(
            "How the DGII classifies payments in this journal on the 606, the 607, and the e-CF. A bank journal "
            "cannot tell a card settlement from a transfer, so choose Debit or credit card on the journal that "
            "receives card payments."
        ),
    )

    def _get_onboarding_action_data(self):
        self.ensure_one()
        if self.country_code != "DO" or not self.company_id._l10n_do_fiscal_setup_allowed():
            return super()._get_onboarding_action_data()
        return {
            "title": self.env._("Set Up Your Company"),
            "action": self.company_id.action_open_l10n_do_fiscal_setup(),
        }

    @api.depends("type")
    def _compute_l10n_do_payment_form(self):
        for journal in self:
            journal.l10n_do_payment_form = {"cash": "cash", "bank": "bank", "credit": "card"}.get(journal.type, False)
