from odoo import api, fields, models
from odoo.exceptions import UserError

from ..tools.payment_forms import PAYMENT_FORMS, resolve_payment_form
from .account_move_withholding import _l10n_do_fiscal_withholding_key


class AccountPayment(models.Model):
    _inherit = "account.payment"

    l10n_do_payment_form = fields.Selection(
        PAYMENT_FORMS,
        string="DGII Payment Form",
        copy=False,
        readonly=True,
    )

    def action_post(self):
        for payment in self:
            if (
                not payment.l10n_do_payment_form or payment.state not in ("paid", "reconciled")
            ) and payment.company_id.account_fiscal_country_id.code == "DO":
                pos_method = getattr(payment, "pos_payment_method_id", False)
                form = (
                    resolve_payment_form(pos_method)
                    or resolve_payment_form(payment.payment_method_line_id)
                    or resolve_payment_form(payment.journal_id)
                )
                payment.l10n_do_payment_form = form or False
        return super().action_post()

    def action_draft(self):
        result = super().action_draft()
        for payment in self:
            if payment.company_id.account_fiscal_country_id.code == "DO" and payment.l10n_do_payment_form:
                payment.l10n_do_payment_form = False
        return result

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
        withholding_payments = (
            self.filtered(
                lambda payment: payment.withholding_line_ids.tax_id._l10n_do_fiscal_professional_withholdings()
            )
            if financial_fields
            else self.browse()
        )
        for payment in withholding_payments.filtered("move_id.posted_before"):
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
        draft_payments = withholding_payments.filtered(lambda payment: not payment.move_id.posted_before)
        if draft_payments and vals.get("state") in ("paid", "reconciled"):
            with self.env.cr.savepoint():
                result = super().write(vals)
                for payment in draft_payments:
                    payment._l10n_do_fiscal_check_withholding()
                return result
        return super().write(vals)

    def _l10n_do_fiscal_check_withholding(self):
        self.ensure_one()
        exempt_lines = (
            self.withholding_line_ids.filtered(lambda line: line.tax_id.l10n_do_exempt_ng0226)
            if self.withhold != "payment"
            else self.env["account.payment.withholding.line"]
        )
        if exempt_lines and self.invoice_ids.filtered(
            lambda move: (
                move._l10n_do_fiscal_has_withholding() and move._l10n_do_fiscal_is_ng0226_exempt(payment_date=self.date)
            )
        ):
            allowed = self.currency_id.round(
                sum(
                    bill._l10n_do_fiscal_remaining_withholding_amount(
                        payment_date=self.date,
                        target_currency=self.currency_id,
                        check_date=False,
                    )
                    for bill in self.invoice_ids.filtered(
                        lambda move: (
                            move._l10n_do_fiscal_has_withholding()
                            and not move._l10n_do_fiscal_is_ng0226_exempt(payment_date=self.date)
                        )
                    )
                )
            )
            withheld_exempt = self.currency_id.round(sum(exempt_lines.mapped("amount")))
            if self.currency_id.compare_amounts(withheld_exempt, allowed) > 0:
                if self.currency_id.compare_amounts(allowed, 0.0) > 0:
                    raise UserError(
                        self.env._(
                            "Reduce the withholding to at most %(allowed)s. The electronic bill in this mixed payment "
                            "is exempt from ITBIS withholding from September 16, 2026 (Norma General 02-2026).",
                            allowed=self.currency_id.format(allowed),
                        )
                    )
                raise UserError(
                    self.env._(
                        "This e-CF payment is exempt from ITBIS withholding from September 16, 2026 "
                        "(Norma General 02-2026). Remove the exempt withholding line."
                    )
                )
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
        values = bills._l10n_do_fiscal_withholding_values(payment=self, payment_date=self.date)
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
        latest_doc_date = max(
            (bills | bills.reversal_move_ids.filtered(lambda move: move.state == "posted")).mapped("date")
        )
        if self.date < latest_doc_date:
            raise UserError(
                self.env._(
                    "The withholding payment date cannot be earlier than the bill or credit-note accounting date."
                )
            )
        if (
            currency.compare_amounts(self.amount, expected_amount)
            or currency.compare_amounts(target, bills.amount_residual) > 0
        ):
            raise UserError(
                self.env._(
                    "Withholding requires full settlement of the current bill balance. Use Payment Only for an ordinary partial payment."
                )
            )
        expected = {
            _l10n_do_fiscal_withholding_key(value["tax_id"], value["account_id"], value["analytic_distribution"]): value
            for value in values
        }
        if len(self.withholding_line_ids) != len(expected):
            raise UserError(
                self.env._(
                    "The withholding proposal changed. Reopen Register Payment to use the current bill and credits."
                )
            )
        for line in self.withholding_line_ids:
            key = _l10n_do_fiscal_withholding_key(line.tax_id.id, line.account_id.id, line.analytic_distribution)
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

    def _l10n_do_fiscal_check_posted_withholding_unchanged(self):
        if self.filtered(
            lambda payment: (
                payment.move_id.posted_before
                and payment.withholding_line_ids.tax_id._l10n_do_fiscal_professional_withholdings()
            )
        ):
            raise UserError(
                self.env._("Posted withholding lines cannot be changed. Review any correction with your accountant.")
            )

    def _prepare_move_withholding_lines(self, default_values):
        self._l10n_do_fiscal_check_withholding()
        return super()._prepare_move_withholding_lines(default_values)


class AccountPaymentWithholdingLine(models.Model):
    _inherit = "account.payment.withholding.line"

    @api.model_create_multi
    def create(self, vals_list):
        self.env["account.payment"].browse(
            [value["payment_id"] for value in vals_list if value.get("payment_id")]
        )._l10n_do_fiscal_check_posted_withholding_unchanged()
        return super().create(vals_list)

    def write(self, vals):
        self.payment_id._l10n_do_fiscal_check_posted_withholding_unchanged()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_posted_dominican_withholding(self):
        self.payment_id._l10n_do_fiscal_check_posted_withholding_unchanged()
