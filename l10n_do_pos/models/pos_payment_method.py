# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.tools.payment_forms import PAYMENT_FORMS

_DEFAULT_PAYMENT_FORM_BY_TYPE = {
    "cash": "cash",
    "bank": "card",
    "online": "card",
    "pay_later": False,
}


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    country_code = fields.Char(related="company_id.account_fiscal_country_id.code")
    l10n_do_payment_form = fields.Selection(
        PAYMENT_FORMS,
        string="DGII Payment Form",
        compute="_compute_l10n_do_payment_form",
        store=True,
        precompute=True,
        readonly=False,
        help="DGII payment form declared for settlements taken with this point-of-sale payment method.",
    )

    @api.depends("type", "journal_id")
    def _compute_l10n_do_payment_form(self):
        for method in self:
            if method.country_code != "DO" or method.type == "pay_later":
                method.l10n_do_payment_form = False
                continue
            if method.journal_id and method.journal_id.l10n_do_payment_form:
                method.l10n_do_payment_form = method.journal_id.l10n_do_payment_form
                continue
            method.l10n_do_payment_form = _DEFAULT_PAYMENT_FORM_BY_TYPE.get(method.type, method.l10n_do_payment_form)
