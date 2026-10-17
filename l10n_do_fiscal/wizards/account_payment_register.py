from odoo import Command, api, fields, models
from odoo.exceptions import UserError

from ..models.account_tax import DO_WITHHOLDING_CLASSIFICATIONS


class AccountPaymentRegister(models.TransientModel):
    _inherit = "account.payment.register"

    l10n_do_fiscal_full_settlement = fields.Boolean(compute="_compute_l10n_do_fiscal_full_settlement")

    @api.depends("line_ids")
    def _compute_l10n_do_fiscal_full_settlement(self):
        for wizard in self:
            wizard.l10n_do_fiscal_full_settlement = any(
                move._l10n_do_fiscal_has_professional_withholding() for move in wizard.line_ids.move_id
            )

    @api.depends("line_ids", "withhold")
    def _compute_withholding_line_ids(self):
        result = super()._compute_withholding_line_ids()
        for wizard in self:
            bills = wizard.line_ids.move_id
            if len(bills) == 1 and bills._l10n_do_fiscal_has_professional_withholding():
                if wizard.withhold == "payment":
                    wizard.withholding_line_ids = [Command.clear()]
                else:
                    try:
                        values = bills._l10n_do_fiscal_withholding_values()
                    except UserError:
                        continue
                    wizard.withholding_line_ids = [
                        Command.clear(),
                        *[Command.create(value) for value in values],
                    ]
        return result

    def _create_payment_vals_from_wizard(self, batch_result):
        values = super()._create_payment_vals_from_wizard(batch_result)
        bills = batch_result["lines"].move_id
        if bills.filtered(lambda move: move._l10n_do_fiscal_has_professional_withholding()):
            values["invoice_ids"] = [Command.set(bills.ids)]
        return values

    def _create_payments(self):
        bills = self.line_ids.move_id.filtered(lambda move: move._l10n_do_fiscal_has_professional_withholding())
        bills._l10n_do_fiscal_lock_withholding()
        if bills and self.withhold != "payment" and (len(self.line_ids.move_id) != 1 or not self.can_edit_wizard):
            raise UserError(
                self.env._("Register professional-services withholding for one supplier bill in DOP at a time.")
            )
        return super()._create_payments()


class AccountPaymentRegisterWithholdingLine(models.TransientModel):
    _inherit = "account.payment.register.withholding.line"

    @api.depends("tax_id.l10n_do_tax_classification", "tax_id.is_withholding_tax")
    def _compute_comodel_percentage_paid_factor(self):
        result = super()._compute_comodel_percentage_paid_factor()
        # The DGII reports the whole withholding with the payment that settles the bill, not a share per payment.
        self.filtered(
            lambda line: line.tax_id.l10n_do_tax_classification in DO_WITHHOLDING_CLASSIFICATIONS
        ).comodel_percentage_paid_factor = 1.0
        return result
