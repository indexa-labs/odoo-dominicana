from odoo import api, fields, models
from odoo.addons.l10n_do_reports.models.account_journal_report import ISR_WITHHELD_TAGS, ITBIS_WITHHELD_TAGS

# 606 payment types of the journals' DGII payment forms; gift vouchers and other forms have none.
PAYMENT_TYPES = {"cash": "1", "bank": "2", "card": "3"}
CREDIT_PURCHASE, CREDIT_NOTE, MIXED = "4", "6", "7"


class JournalReportCustomHandler(models.AbstractModel):
    _inherit = "account.journal.report.handler"

    def l10n_do_export_606_to_txt(self, options):
        period = tuple(fields.Date.to_date(options["date"][key]) for key in ("date_from", "date_to"))
        handler = self.with_context(l10n_do_606_period=period)
        return super(JournalReportCustomHandler, handler).l10n_do_export_606_to_txt(options)

    @api.model
    def _l10n_do_get_606_rows(self, moves):
        """Re-send a bill of an earlier month in the month its supplier was withheld, as the DGII asks, and fill in the
        payment type of the bills that do not state one."""
        if "l10n_do_606_period" not in self.env.context:
            return super()._l10n_do_get_606_rows(moves)
        date_from, date_to = self.env.context["l10n_do_606_period"]
        withholdings = self._l10n_do_606_payment_withholdings(date_from, date_to)
        moves |= self.env["account.move"].browse(list(withholdings)).filtered(lambda bill: bill.date < date_from)
        rows = super(
            JournalReportCustomHandler, self.with_context(l10n_do_606_withholdings=withholdings)
        )._l10n_do_get_606_rows(moves)
        # The parent reports every move of a Dominican supplier, in order, and raises for any it cannot report.
        reported = moves.filtered(lambda move: move.partner_id.country_code == "DO")
        for move, row in zip(reported, rows, strict=True):
            if not move.l10n_do_payment_type:
                row[22] = self._l10n_do_606_payment_type(move, date_to)
        return rows

    @api.model
    def _l10n_do_get_606_amounts(self, moves):
        amounts = super()._l10n_do_get_606_amounts(moves)
        for bill_id, paid in self.env.context.get("l10n_do_606_withholdings", {}).items():
            if data := amounts.get(bill_id):
                data["itbis_withheld"] = (data.get("itbis_withheld") or 0.0) + paid["itbis_withheld"]
                data["isr_withheld"] = (data.get("isr_withheld") or 0.0) + paid["isr_withheld"]
                data["isr_type"] = data.get("isr_type") or paid["isr_type"]
                data["payment_date"] = paid["payment_date"]
        return amounts

    @api.model
    def _l10n_do_606_payment_withholdings(self, date_from, date_to):
        """The withholdings of the payments made in the period, per supplier bill id.

        A payment for several bills withholds once for all of them; like the native withheld amount of a bill, each
        bill takes the share of the payment that was reconciled with it.
        """
        tags = self.env["account.account.tag"]
        country_id = self.env.ref("base.do").id
        grids = {
            column: tags.union(*(tags._get_tax_tags(name, country_id) for name in names))
            for column, names in (("itbis_withheld", ITBIS_WITHHELD_TAGS), ("isr_withheld", ISR_WITHHELD_TAGS))
        }
        withholding_lines = self.env["account.move.line"].search(
            [
                ("company_id", "=", self.env.company.id),
                ("parent_state", "=", "posted"),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
                ("tax_line_id.is_withholding_tax", "=", True),
            ]
        )
        withholdings = {}
        for payment, lines in withholding_lines.grouped("move_id").items():
            withheld = {
                column: sum(lines.filtered(lambda line, grid=grid: line.tax_tag_ids & grid).mapped("balance"))
                for column, grid in grids.items()
            }
            isr_type = min(filter(None, lines.tax_line_id.mapped("l10n_do_isr_type")), default=False)
            for counterpart in payment.line_ids.filtered("balance"):
                for partial in counterpart.matched_debit_ids | counterpart.matched_credit_ids:
                    bill = (partial.debit_move_id + partial.credit_move_id - counterpart).move_id
                    if bill.move_type != "in_invoice":
                        continue
                    share = partial.amount / abs(counterpart.balance)
                    paid = withholdings.setdefault(
                        bill.id,
                        {"itbis_withheld": 0.0, "isr_withheld": 0.0, "isr_type": False, "payment_date": payment.date},
                    )
                    for column, amount in withheld.items():
                        paid[column] += share * amount
                    paid["isr_type"] = paid["isr_type"] or isr_type
                    paid["payment_date"] = max(paid["payment_date"], payment.date)
        return withholdings

    @api.model
    def _l10n_do_606_payment_type(self, move, date_to):
        """The 606 payment type of a bill as of the end of the period, from what settled it by then."""
        types = set()
        for line in move.line_ids.filtered(lambda line: line.display_type == "payment_term"):
            for partial in line.matched_debit_ids | line.matched_credit_ids:
                counterpart = (partial.debit_move_id + partial.credit_move_id - line).move_id
                if counterpart.date > date_to or counterpart.is_withhold_entry():
                    continue
                if counterpart.is_purchase_document():
                    types.add(CREDIT_NOTE)
                else:
                    types.add(PAYMENT_TYPES.get(counterpart.journal_id.l10n_do_payment_form, ""))
        if not types:
            return self._l10n_do_zfill_optional(CREDIT_PURCHASE)
        return self._l10n_do_zfill_optional(MIXED if len(types) > 1 else types.pop())
