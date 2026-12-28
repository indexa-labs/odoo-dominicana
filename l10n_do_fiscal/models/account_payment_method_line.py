# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

from ..tools.payment_forms import PAYMENT_FORMS


class AccountPaymentMethodLine(models.Model):
    _inherit = "account.payment.method.line"

    l10n_do_payment_form = fields.Selection(
        PAYMENT_FORMS,
        string="DGII Payment Form",
        help="Optional override of the journal's DGII payment form for settlements registered with this method line.",
    )
