from odoo import api, fields, models

PAYMENT_FORMS = [
    ("cash", "Cash"),
    ("bank", "Cheque, transfer, or deposit"),
    ("card", "Debit or credit card"),
    ("gift", "Gift voucher or certificate"),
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
        """A Dominican sales journal's e-invoicing step installs Timbro, then opens its settings."""
        self.ensure_one()
        timbro = self.env["ir.module.module"]._get("l10n_do_timbro")
        if self.country_code != "DO" or not timbro:
            return super()._get_onboarding_action_data()
        if timbro.state != "installed":
            return {
                "title": self.env._("Activate E-Invoicing"),
                "action": self.env.ref("l10n_do_fiscal.action_activate_timbro")._get_action_dict(),
            }
        return {
            "title": self.env._("E-Invoicing Settings"),
            "action": self.env.ref("account.action_account_config")._get_action_dict(),
        }

    @api.depends("type")
    def _compute_l10n_do_payment_form(self):
        for journal in self:
            journal.l10n_do_payment_form = {"cash": "cash", "bank": "bank", "credit": "card"}.get(journal.type, False)
