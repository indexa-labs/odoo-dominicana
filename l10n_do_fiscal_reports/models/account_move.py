from odoo import fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    # Empty means the 606 derives it from the bill's payments; a chosen value is reported as is.
    l10n_do_payment_type = fields.Selection(default=False)
