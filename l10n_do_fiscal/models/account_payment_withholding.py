import json

from odoo import api, fields, models
from odoo.exceptions import UserError

from .account_tax import DO_WITHHOLDING_CLASSIFICATIONS


class AccountPayment(models.Model):
    _inherit = "account.payment"

    def write(self, vals):
        financial_fields = {
            "amount",
            "date",
            "withhold",
            "currency_id",
            "company_id",
            "partner_id",
            "payment_type",
            "partner_type",
            "journal_id",
            "payment_method_line_id",
            "outstanding_account_id",
        }.intersection(vals)
        country_payments = (
            self.filtered(
                lambda payment: payment.withholding_line_ids.tax_id._l10n_do_fiscal_professional_withholdings()
            )
            if financial_fields
            else self.browse()
        )
        for payment in country_payments.filtered("move_id.posted_before"):
            if any(
                (payment[name].id if name.endswith("_id") else payment[name])
                != (fields.Date.to_date(vals[name]) if name == "date" else vals[name])
                for name in financial_fields
            ):
                raise UserError(
                    self.env._(
                        "The financial details of a posted withholding payment cannot be changed. Review any correction with your accountant."
                    )
                )
        draft_payments = country_payments.filtered(lambda payment: not payment.move_id.posted_before)
        if draft_payments and vals.get("state") in ("paid", "reconciled"):
            with self.env.cr.savepoint():
                result = super().write(vals)
                for payment in draft_payments:
                    payment._l10n_do_fiscal_check_withholding()
                return result
        return super().write(vals)

    def _l10n_do_fiscal_check_withholding(self):
        self.ensure_one()
        bills = self.invoice_ids.filtered(lambda move: move._l10n_do_fiscal_has_professional_withholding())
        if not bills and not self.withholding_line_ids.tax_id._l10n_do_fiscal_professional_withholdings():
            return
        bills._l10n_do_fiscal_lock_withholding()
        if self.withhold == "payment":
            return
        if (
            len(bills) != 1
            or self.invoice_ids != bills
            or self.currency_id != bills.currency_id
            or self.company_id != bills.company_id
            or self.partner_id.commercial_partner_id != bills.commercial_partner_id
            or self.payment_type != "outbound"
            or self.partner_type != "supplier"
        ):
            raise UserError(
                self.env._("Register professional-services withholding for one vendor bill in DOP at a time.")
            )
        values = bills._l10n_do_fiscal_withholding_values(payment=self)
        currency = self.currency_id
        target = sum(value["source_tax_amount_currency"] for value in values)
        if self.withhold == "withhold":
            expected_amount = target
            if not currency.is_zero(bills.amount_residual - target):
                raise UserError(
                    self.env._(
                        "Withhold Only requires the cash balance to have been paid first. Use Withhold and Pay to settle the bill."
                    )
                )
        else:
            expected_amount = bills.amount_residual
        if (
            currency.compare_amounts(self.amount, expected_amount)
            or self.date
            < max((bills | bills.reversal_move_ids.filtered(lambda move: move.state == "posted")).mapped("date"))
            or currency.compare_amounts(target, bills.amount_residual) > 0
        ):
            raise UserError(
                self.env._(
                    "Withholding requires full settlement of the current bill balance. Use Payment Only for an ordinary partial payment."
                )
            )
        expected = {
            (
                value["tax_id"],
                value["account_id"],
                json.dumps(value["analytic_distribution"], sort_keys=True),
            ): value
            for value in values
        }
        if len(self.withholding_line_ids) != len(expected):
            raise UserError(
                self.env._(
                    "The withholding proposal changed. Reopen Register Payment to use the current bill and credits."
                )
            )
        for line in self.withholding_line_ids:
            key = (
                line.tax_id.id,
                line.account_id.id,
                json.dumps(line.analytic_distribution, sort_keys=True),
            )
            value = expected.pop(key, None)
            if (
                not value
                or line.source_tax_id != line.tax_id
                or line.source_currency_id != currency
                or any(
                    currency.compare_amounts(line[name], value[name])
                    for name in (
                        "source_base_amount_currency",
                        "source_base_amount",
                        "source_tax_amount_currency",
                        "source_tax_amount",
                    )
                )
                or currency.compare_amounts(line.amount, value["source_tax_amount_currency"])
                or currency.compare_amounts(line.base_amount, value["source_base_amount_currency"])
            ):
                raise UserError(
                    self.env._(
                        "The withholding proposal changed. Reopen Register Payment to use the current bill and credits."
                    )
                )

    def _prepare_move_withholding_lines(self, default_values):
        self._l10n_do_fiscal_check_withholding()
        return super()._prepare_move_withholding_lines(default_values)


class AccountPaymentWithholdingLine(models.Model):
    _inherit = "account.payment.withholding.line"

    @api.depends("tax_id.l10n_do_tax_classification", "tax_id.is_withholding_tax")
    def _compute_comodel_percentage_paid_factor(self):
        result = super()._compute_comodel_percentage_paid_factor()
        # The DGII reports the whole withholding with the payment that settles the bill, not a share per payment.
        self.filtered(
            lambda line: line.tax_id.l10n_do_tax_classification in DO_WITHHOLDING_CLASSIFICATIONS
        ).comodel_percentage_paid_factor = 1.0
        return result

    @api.model_create_multi
    def create(self, vals_list):
        payments = self.env["account.payment"].browse(
            [value["payment_id"] for value in vals_list if value.get("payment_id")]
        )
        if payments.filtered(
            lambda payment: (
                payment.move_id.posted_before
                and payment.withholding_line_ids.tax_id._l10n_do_fiscal_professional_withholdings()
            )
        ):
            raise UserError(
                self.env._("Posted withholding lines cannot be changed. Review any correction with your accountant.")
            )
        return super().create(vals_list)

    def write(self, vals):
        if self.filtered(
            lambda line: (
                line.payment_id.move_id.posted_before
                and line.payment_id.withholding_line_ids.tax_id._l10n_do_fiscal_professional_withholdings()
            )
        ):
            raise UserError(
                self.env._("Posted withholding lines cannot be changed. Review any correction with your accountant.")
            )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_posted_dominican_withholding(self):
        if self.filtered(
            lambda line: (
                line.payment_id.move_id.posted_before
                and line.payment_id.withholding_line_ids.tax_id._l10n_do_fiscal_professional_withholdings()
            )
        ):
            raise UserError(
                self.env._("Posted withholding lines cannot be changed. Review any correction with your accountant.")
            )
