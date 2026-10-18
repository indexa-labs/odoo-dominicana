from odoo import api, fields, models

PAYMENT_FORMS = [
    ("cash", "Cash"),
    ("bank", "Cheque, transfer, or deposit"),
    ("card", "Debit or credit card"),
    ("gift", "Gift voucher or certificate"),
    ("other", "Other"),
]
ECF_APP_URL = "https://apps.odoo.com/apps/modules/20.0/l10n_do_timbro"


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
        """A Dominican sales journal's e-invoicing step opens an e-CF add-on's page on the Odoo Apps Store.

        It installs nothing. An installed e-CF add-on replaces the step with its own.
        """
        self.ensure_one()
        if self.country_code != "DO":
            return super()._get_onboarding_action_data()
        return {
            "title": self.env._("Activate E-Invoicing"),
            "action": {"type": "ir.actions.act_url", "url": ECF_APP_URL, "target": "new"},
        }

    @api.depends("type")
    def _compute_l10n_do_payment_form(self):
        for journal in self:
            journal.l10n_do_payment_form = {"cash": "cash", "bank": "bank", "credit": "card"}.get(journal.type, False)
