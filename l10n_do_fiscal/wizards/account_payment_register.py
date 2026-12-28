from odoo import Command, api, fields, models
from odoo.exceptions import UserError

from ..models.account_move_withholding import _WH_AMOUNT_FIELDS, _l10n_do_fiscal_withholding_key


class AccountPaymentRegister(models.TransientModel):
    _inherit = "account.payment.register"

    l10n_do_fiscal_full_settlement = fields.Boolean(compute="_compute_l10n_do_fiscal_full_settlement")

    @api.depends("line_ids")
    def _compute_l10n_do_fiscal_full_settlement(self):
        for wizard in self:
            wizard.l10n_do_fiscal_full_settlement = any(
                move._l10n_do_fiscal_has_withholding() for move in wizard.line_ids.move_id
            )

    def _l10n_do_fiscal_full_amount(self):
        self.ensure_one()
        batches = self._get_batches()
        if not batches:
            return 0.0
        return self._get_total_amounts_to_pay(batches)["full_amount"]

    def _l10n_do_fiscal_is_partial_payment(self):
        """Return True when the entered amount is a partial payment keeping the remaining balance open."""
        self.ensure_one()
        full_amount = self._l10n_do_fiscal_full_amount()
        return (
            self.payment_difference_handling == "open"
            and self.currency_id.compare_amounts(self.amount, full_amount) < 0
        )

    @api.depends(
        "line_ids",
        "withhold",
        "payment_date",
        "display_withholding",
        "can_edit_wizard",
        "amount",
        "currency_id",
        "payment_difference_handling",
    )
    def _compute_withholding_line_ids(self):
        result = super()._compute_withholding_line_ids()
        for wizard in self:
            if not wizard.display_withholding or not wizard.can_edit_wizard:
                continue
            bills = wizard.line_ids.move_id
            if bills.filtered(lambda move: move._l10n_do_fiscal_is_state_ecf_isr_exempt()):
                state_exempt_lines = wizard.withholding_line_ids.filtered(
                    lambda line: line.tax_id.l10n_do_exempt_state_ecf
                )
                if state_exempt_lines and all(move._l10n_do_fiscal_is_state_ecf_isr_exempt() for move in bills):
                    wizard.withholding_line_ids = [Command.unlink(line.id) for line in state_exempt_lines]
            do_bills = bills.filtered(lambda move: move._l10n_do_fiscal_has_withholding())
            if not do_bills:
                continue
            if wizard.withhold == "payment" or (
                wizard.withhold == "withhold_pay" and wizard._l10n_do_fiscal_is_partial_payment()
            ):
                wizard.withholding_line_ids = [Command.clear()]
                continue
            merged = {}
            failed = False
            for bill in bills:
                if bill._l10n_do_fiscal_has_withholding():
                    try:
                        bill_values = bill._l10n_do_fiscal_net_withholding_lines(payment_date=wizard.payment_date)
                    except UserError:
                        failed = True
                        break
                    sign = 1
                elif bill.move_type == "in_refund" and bill.reversed_entry_id in do_bills:
                    # Linked credit notes are already netted inside their original bill's lines.
                    continue
                elif bill.withholding_residual_amount_currency:
                    base_lines, _tax_lines = bill._get_rounded_base_and_tax_lines()
                    commands = self.env["account.withholding.line"]._prepare_withholding_lines_commands(
                        base_lines, wizard.company_id or self.env.company
                    )
                    bill_values = [values for _cmd, _rec_id, values in commands]
                    sign = -1 if bill.move_type in ("in_refund", "out_refund") else 1
                else:
                    continue
                for values in bill_values:
                    key = (
                        *_l10n_do_fiscal_withholding_key(
                            values["tax_id"], values["account_id"], values["analytic_distribution"]
                        ),
                        values.get("source_currency_id"),
                    )
                    source_currency = self.env["res.currency"].browse(values.get("source_currency_id"))
                    comp_currency = wizard.company_currency_id
                    if key not in merged:
                        merged[key] = {**values, **dict.fromkeys(_WH_AMOUNT_FIELDS, 0.0)}
                    for name in _WH_AMOUNT_FIELDS:
                        round_curr = (
                            comp_currency if name in ("source_base_amount", "source_tax_amount") else source_currency
                        )
                        merged[key][name] = round_curr.round(merged[key][name] + sign * values[name])
            if not failed:
                positive_lines = [
                    value
                    for value in merged.values()
                    if self.env["res.currency"]
                    .browse(value.get("source_currency_id"))
                    .compare_amounts(value["source_tax_amount_currency"], 0.0)
                    > 0
                ]
                wizard.withholding_line_ids = [
                    Command.clear(),
                    *[Command.create(value) for value in positive_lines],
                ]
        return result

    @api.depends("payment_date")
    def _compute_amount(self):
        result = super()._compute_amount()
        for wizard in self:
            if not (wizard.can_edit_wizard and wizard.display_withholding):
                continue
            bills = wizard._get_batches()[0]["lines"].move_id
            do_bills = bills.filtered(lambda move: move._l10n_do_fiscal_has_withholding())
            if not do_bills:
                continue
            try:
                due = sum(
                    bill._l10n_do_fiscal_remaining_withholding_amount(
                        payment_date=wizard.payment_date,
                        target_currency=wizard.currency_id,
                    )
                    for bill in do_bills
                )
            except UserError:
                continue
            if wizard.currency_id.is_zero(due):
                total_amount_values = wizard._get_total_amounts_to_pay(wizard._get_batches())
                base_amount = (
                    total_amount_values["amount_by_default"]
                    if total_amount_values["epd_applied"]
                    else max(0.0, total_amount_values["amount_by_default"] - wizard.unreconciled_paid_amount)
                )
                if wizard.withhold == "payment":
                    wizard.amount = base_amount
                elif wizard.withhold == "withhold":
                    wizard.amount = 0.0
        return result

    def _create_payment_vals_from_wizard(self, batch_result):
        bills = batch_result["lines"].move_id
        do_bills = bills.filtered(lambda move: move._l10n_do_fiscal_has_withholding())
        if do_bills:
            currency = self.currency_id
            full_amount = self._l10n_do_fiscal_full_amount()
            due = currency.round(
                sum(
                    bill._l10n_do_fiscal_remaining_withholding_amount(
                        payment_date=self.payment_date,
                        target_currency=currency,
                        check_date=self.withhold != "payment",
                    )
                    for bill in do_bills
                )
            )
            if currency.compare_amounts(due, 0.0) <= 0:
                if self.withhold == "withhold":
                    raise UserError(self.env._("Nothing to withhold on this payment date."))
                if self.withhold != "payment" and not self.withholding_line_ids:
                    self.write({"withhold": "payment", "amount": self.amount})
            elif self.withhold == "withhold" and len(bills) > 1:
                raise UserError(
                    self.env._(
                        "Grouped Withhold Only payments are not supported when bills have withholding due. "
                        "Register withholding one bill at a time, or choose Withhold and Pay."
                    )
                )
            elif self.withhold != "withhold":
                is_partial = self._l10n_do_fiscal_is_partial_payment()
                is_write_off = (
                    self.payment_difference_handling == "reconcile"
                    and currency.compare_amounts(self.amount, full_amount) < 0
                )
                if len(bills) > 1 and is_partial:
                    raise UserError(
                        self.env._(
                            "Grouped partial payments are not supported when bills have withholding due. "
                            "Pay the bills separately."
                        )
                    )
                if is_write_off and self.withhold == "payment":
                    raise UserError(
                        self.env._(
                            "Cannot settle this bill with a write-off while %(due)s is still due to withhold. "
                            "Keep the difference open or choose Withhold and Pay.",
                            due=currency.format(due),
                        )
                    )
                if is_partial or self.withhold == "payment":
                    if currency.compare_amounts(full_amount - self.amount, due) < 0:
                        if self.withhold == "payment" and not is_partial:
                            raise UserError(
                                self.env._(
                                    "This bill still has %(due)s to withhold. "
                                    "Choose Withhold and Pay to settle it in full.",
                                    due=currency.format(due),
                                )
                            )
                        raise UserError(
                            self.env._(
                                "This payment leaves less than the %(due)s still to withhold. "
                                "Pay the full balance or a smaller amount.",
                                due=currency.format(due),
                            )
                        )
                    if self.withhold != "payment":
                        # One write for both values: changing withhold alone recomputes amount.
                        self.write({"withhold": "payment", "amount": self.amount})
        values = super()._create_payment_vals_from_wizard(batch_result)
        if do_bills:
            values["invoice_ids"] = [Command.set(bills.ids)]
        return values

    def _create_payments(self):
        all_moves = self.line_ids.move_id
        do_bills = all_moves.filtered(lambda move: move._l10n_do_fiscal_has_withholding())
        do_bills._l10n_do_fiscal_lock_withholding()
        prof_bills = do_bills.filtered(lambda move: move._l10n_do_fiscal_has_professional_withholding())
        if prof_bills and self.withhold != "payment" and (len(all_moves) != 1 or not self.can_edit_wizard):
            raise UserError(
                self.env._("Register professional-services withholding for one vendor bill in DOP at a time.")
            )
        pending_do_bills = do_bills.filtered(
            lambda move: (
                move._l10n_do_fiscal_remaining_withholding_amount(payment_date=self.payment_date, check_date=False) > 0
            )
        )
        if pending_do_bills and (not self.display_withholding or not self.can_edit_wizard):
            raise UserError(
                self.env._("Pay bills with withholding one at a time, or turn on Group Payments for the same supplier.")
            )
        return super()._create_payments()


class AccountPaymentRegisterWithholdingLine(models.TransientModel):
    _inherit = "account.payment.register.withholding.line"

    @api.depends(
        "tax_id.is_withholding_tax",
        "tax_id.l10n_do_isr_type",
        "tax_id.tax_group_id",
        "tax_id.repartition_line_ids.tag_ids",
        "payment_register_id.line_ids.move_id",
    )
    def _compute_comodel_percentage_paid_factor(self):
        result = super()._compute_comodel_percentage_paid_factor()
        # Dominican vendor-bill lines already hold the exact remaining credit-note-netted settlement target
        # in source_*_amount_currency, so apply 100% of that net target without prorating by partial payments.
        for line in self:
            if line.tax_id._l10n_do_fiscal_withholding_kind() and line.payment_register_id.line_ids.move_id.filtered(
                lambda move: move._l10n_do_fiscal_has_withholding()
            ):
                line.comodel_percentage_paid_factor = 1.0
        return result
