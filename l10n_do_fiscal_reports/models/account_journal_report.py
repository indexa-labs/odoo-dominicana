from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.tools.payment_forms import resolve_payment_form, to_606_code
from odoo.addons.l10n_do_reports.models.account_journal_report import ISR_WITHHELD_TAGS, ITBIS_WITHHELD_TAGS
from odoo.exceptions import UserError
from odoo.tools import float_repr

FOREIGN_VOUCHER_CODES = ("17", "47")
FOREIGN_VOUCHER_PREFIXES = ("B17", "E47")


class JournalReportCustomHandler(models.AbstractModel):
    _inherit = "account.journal.report.handler"

    @api.model
    def _l10n_do_check_606_tax_unit(self, company, date_from, date_to):
        """Refuse partial-RNC Format 606 exports when a tax unit has branch purchase bills in the period."""
        anchor_id = company._l10n_do_tax_unit_anchor_id()
        if company.id != anchor_id:
            raise UserError(
                self.env._(
                    "Export Format 606 from the tax filing unit company %(anchor)s instead of a branch.",
                    anchor=company._l10n_do_tax_unit_anchor_name(),
                )
            )
        other_ids = [cid for cid in company._l10n_do_tax_unit_company_ids(include_archived=True) if cid != anchor_id]
        if not other_ids:
            return
        branch_moves = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("company_id", "in", other_ids),
                    ("move_type", "in", ("in_invoice", "in_refund")),
                    ("state", "=", "posted"),
                    ("date", ">=", date_from),
                    ("date", "<=", date_to),
                ]
            )
        )
        if branch_moves:
            affected_ids = sorted(set(branch_moves.mapped("company_id").ids))
            branch_names = [
                row["name"]
                for row in self.env["res.company"]
                .sudo()
                .with_context(active_test=False)
                .browse(affected_ids)
                .read(["name"])
                if row.get("name")
            ]
            raise UserError(
                self.env._(
                    "Format 606 cannot consolidate branch bills in this Enterprise bridge. "
                    "Branches with posted purchase bills in this period: %(branches)s.",
                    branches=", ".join(branch_names),
                )
            )

    def l10n_do_export_606_to_txt(self, options):
        period = tuple(fields.Date.to_date(options["date"][key]) for key in ("date_from", "date_to"))
        self._l10n_do_check_606_tax_unit(self.env.company, period[0], period[1])
        handler = self.with_context(l10n_do_606_period=period)
        return super(JournalReportCustomHandler, handler).l10n_do_export_606_to_txt(options)

    @api.model
    def _l10n_do_is_foreign_payment_voucher(self, move):
        """Return True for posted non-reversed, non-voided B17/E47 foreign-payment purchase vouchers."""
        if move.move_type != "in_invoice" or move.state != "posted" or move.l10n_do_fiscal_ncf_state == "annulled":
            return False
        ncf = (move._l10n_do_get_ncf() or "").strip().upper()
        if not ncf:
            return False
        posted_reversals = move.reversal_move_ids.filtered(lambda rev: rev.state == "posted")
        if posted_reversals:
            currency = move.company_id.currency_id
            net_untaxed = abs(move.amount_untaxed_signed) - sum(
                abs(rev.amount_untaxed_signed) for rev in posted_reversals
            )
            net_total = abs(move.amount_total_signed) - sum(abs(rev.amount_total_signed) for rev in posted_reversals)
            if currency.compare_amounts(net_untaxed, 0.0) <= 0 or currency.compare_amounts(net_total, 0.0) <= 0:
                return False
        doc_type = move.l10n_latam_document_type_id
        return (
            (doc_type.code or "") in FOREIGN_VOUCHER_CODES
            or (doc_type.doc_code_prefix or "").upper() in FOREIGN_VOUCHER_PREFIXES
            or ncf.startswith(FOREIGN_VOUCHER_PREFIXES)
        )

    @api.model
    def _l10n_do_is_eligible_foreign_bill(self, move):
        return move.partner_id.country_code != "DO" and self._l10n_do_is_foreign_payment_voucher(move)

    @api.model
    def _l10n_do_build_foreign_606_row(self, move, data, date_to):
        """Build a 23-column 606 row for a foreign B17/E47 bill under the company's RNC without ISR."""
        currency = move.company_id.currency_id

        def amt(value, factor=1):
            return currency.round(factor * (value or 0.0))

        service_amount = amt(data.get("service_amount"))
        good_amount = amt(data.get("good_amount"))
        itbis_invoiced = amt(data.get("itbis_invoiced"))
        itbis_cost = amt(data.get("itbis_cost"))
        payment_date = data.get("payment_date")
        payment_type = (
            self._l10n_do_zfill_optional(move.l10n_do_payment_type)
            if move.l10n_do_payment_type
            else self._l10n_do_606_payment_type(move, date_to)
        )
        company_tax_id = self._l10n_do_format_rnc(
            move.company_id.vat or move.company_id.partner_id._l10n_do_domestic_tax_id()
        )
        company_id_type = "2" if len(company_tax_id) == 11 else "1"
        return [
            company_tax_id,
            company_id_type,
            self._l10n_do_zfill_optional(move.l10n_do_purchase_type),
            move._l10n_do_get_ncf(),
            "",
            move.invoice_date.strftime("%Y%m%d"),
            payment_date.strftime("%Y%m%d") if payment_date else "",
            float_repr(service_amount, 2),
            float_repr(good_amount, 2),
            float_repr(service_amount + good_amount, 2),
            float_repr(itbis_invoiced, 2),
            self._l10n_do_format_optional(amt(data.get("itbis_withheld"), -1)),
            "",
            self._l10n_do_format_optional(itbis_cost),
            float_repr(itbis_invoiced - itbis_cost, 2),
            "",
            "",
            "",
            "",
            self._l10n_do_format_optional(amt(data.get("isc_amount"))),
            "",
            self._l10n_do_format_optional(amt(data.get("tip_amount"))),
            payment_type,
        ]

    @api.model
    def _l10n_do_get_606_rows(self, moves):
        """Re-send earlier-month bills withheld at payment, emit foreign B17/E47 bills without ISR, and fill
        missing payment types while preserving move order."""
        if "l10n_do_606_period" not in self.env.context:
            return super()._l10n_do_get_606_rows(moves)
        date_from, date_to = self.env.context["l10n_do_606_period"]
        self._l10n_do_check_606_tax_unit(self.env.company, date_from, date_to)
        withholdings = self._l10n_do_606_payment_withholdings(date_from, date_to)
        moves |= self.env["account.move"].browse(list(withholdings)).filtered(lambda bill: bill.date < date_from)
        moves = moves.filtered(lambda move: move.l10n_do_fiscal_ncf_state != "annulled")

        domestic = moves.filtered(lambda move: move.partner_id.country_code == "DO")
        foreign_vouchers = moves.filtered(self._l10n_do_is_eligible_foreign_bill)

        missing_purchase_type = (domestic | foreign_vouchers).filtered(lambda move: not move.l10n_do_purchase_type)
        if missing_purchase_type:
            lines = "\n".join(
                self.env._("%s: choose its DGII purchase category before exporting Format 606.", move.display_name)
                for move in missing_purchase_type
            )
            raise UserError(self.env._("The following entries cannot be reported on the 606:\n%s", lines))

        handler = self.with_context(l10n_do_606_withholdings=withholdings)
        domestic_rows = super(JournalReportCustomHandler, handler)._l10n_do_get_606_rows(domestic) if domestic else []
        rows_by_move = {}
        for move, row in zip(domestic, domestic_rows, strict=True):
            if not move.l10n_do_payment_type:
                row[22] = self._l10n_do_606_payment_type(move, date_to)
            rows_by_move[move.id] = row

        if foreign_vouchers:
            foreign_amounts = handler._l10n_do_get_606_amounts(foreign_vouchers)
            for move in foreign_vouchers:
                rows_by_move[move.id] = self._l10n_do_build_foreign_606_row(move, foreign_amounts[move.id], date_to)

        return [rows_by_move[move.id] for move in moves if move.id in rows_by_move]

    @api.model
    def _l10n_do_get_606_amounts(self, moves):
        amounts = super()._l10n_do_get_606_amounts(moves)
        if "l10n_do_606_period" in self.env.context:
            _date_from, date_to = self.env.context["l10n_do_606_period"]
            for move in moves:
                data = amounts.get(move.id)
                if data and data.get("payment_date") and data["payment_date"] > date_to:
                    in_period_dates = [
                        line.move_id.date
                        for _partial, _amount, line in move._get_reconciled_invoices_partials()[0]
                        if line.move_id.date <= date_to
                    ]
                    data["payment_date"] = max(in_period_dates, default=None)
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
        currency = self.env.company.currency_id
        for payment, lines in withholding_lines.grouped("move_id").items():
            withheld = {
                column: sum(lines.filtered(lambda line, grid=grid: line.tax_tag_ids & grid).mapped("balance"))
                for column, grid in grids.items()
            }
            if not any(currency.round(amount) for amount in withheld.values()):
                continue
            isr_type = min(filter(None, lines.tax_line_id.mapped("l10n_do_isr_type")), default=False)
            for counterpart in payment.line_ids.filtered("balance"):
                for partial in counterpart.matched_debit_ids | counterpart.matched_credit_ids:
                    bill = (partial.debit_move_id + partial.credit_move_id - counterpart).move_id
                    if (
                        bill.move_type != "in_invoice"
                        or bill.l10n_do_fiscal_ncf_state == "annulled"
                        or self._l10n_do_is_foreign_payment_voucher(bill)
                    ):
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
        for _partial, _amount, line in move._get_reconciled_invoices_partials()[0]:
            counterpart = line.move_id
            if counterpart.date > date_to or counterpart.is_withhold_entry():
                continue
            if counterpart.is_purchase_document():
                types.add(to_606_code("credit_note"))
            else:
                source = line.payment_id or line.statement_line_id or counterpart
                types.add(to_606_code(resolve_payment_form(source)))
        if not types:
            return to_606_code("credit")
        return to_606_code("mixed") if len(types) > 1 else types.pop()
