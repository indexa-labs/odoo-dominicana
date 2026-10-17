import calendar
import re
from collections import defaultdict
from datetime import timedelta
from urllib.parse import quote

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import float_repr
from odoo.tools.binary import BinaryBytes

# Norma General 10-18: a consumer invoice is reported in the 607 only from this value, with the buyer's identity.
CONSUMER_THRESHOLD = 250000.0
CONSUMER_DOCUMENT_CODES = ("02", "32")

PAYMENT_FORMS = ("cash", "bank", "card", "credit", "gift", "swap", "other")

CLASSIFICATION_KINDS = {
    "itbis_18": "itbis",
    "itbis_16": "itbis",
    "zero_rated": "itbis",
    "exempt": "itbis",
    "non_billable": "itbis",
    "legal_tip": "tip",
    "itbis_withholding": "itbis_withheld",
    "itbis_withholding_professional": "itbis_withheld",
    "isr_withholding": "isr_withheld",
    "isr_withholding_professional": "isr_withheld",
}
# The Dominican chart's tax groups, for the taxes that have no classification (ISC has none).
GROUP_KINDS = {
    "tax_group_isc": "isc",
    "tax_group_tip": "tip",
    "tax_group_itbis_18": "itbis",
    "tax_group_itbis_16": "itbis",
    "tax_group_itbis_0": "itbis",
    "tax_group_itbis_tax_0": "itbis",
    "tax_group_ret": "itbis_withheld",
    "tax_group_itbis_retencion_30": "itbis_withheld",
    "tax_group_itbis_retencion_100": "itbis_withheld",
    "tax_group_isr": "isr_withheld",
    "tax_group_isr_retencion_2": "isr_withheld",
    "tax_group_isr_retencion_10": "isr_withheld",
    "tax_group_isr_retencion_27": "isr_withheld",
}
WITHHELD_KINDS = ("itbis_withheld", "isr_withheld")

MAX_LISTED_ISSUES = 15


class L10nDoFiscalDgiiReport(models.TransientModel):
    _name = "l10n_do_fiscal.dgii.report"
    _description = "DGII sales and cancelled numbers report"

    company_id = fields.Many2one("res.company", required=True, readonly=True, default=lambda self: self.env.company)
    report_type = fields.Selection(
        [("607", "607 Sales"), ("608", "608 Cancelled numbers")],
        string="Format",
        required=True,
        default="607",
        readonly=True,
    )
    month = fields.Selection(
        [(str(number), calendar.month_name[number]) for number in range(1, 13)],
        required=True,
        default=lambda self: str(self._default_period().month),
    )
    year = fields.Integer(required=True, default=lambda self: self._default_period().year)
    date_from = fields.Date(compute="_compute_period")
    date_to = fields.Date(compute="_compute_period")
    include_electronic = fields.Boolean(
        string="Include electronic invoices",
        help="The DGII receives e-CF directly, so an electronic invoice issuer leaves them out of the 607. "
        "Include them only to compare with another system.",
    )
    consumer_count = fields.Integer(string="Consumer Invoices", compute="_compute_consumer_summary")
    consumer_amount = fields.Monetary(
        string="Consumer Invoices Amount", currency_field="currency_id", compute="_compute_consumer_summary"
    )
    currency_id = fields.Many2one(related="company_id.currency_id")
    file_name = fields.Char(readonly=True)
    file_data = fields.Binary(readonly=True, attachment=False)

    @api.model
    def _default_period(self):
        """The month before today, the one that is filed now."""
        return fields.Date.context_today(self).replace(day=1) - timedelta(days=1)

    @api.constrains("year")
    def _check_year(self):
        if any(report.year < 2018 or report.year > 2999 for report in self):
            raise ValidationError(self.env._("The DGII formats start in 2018. Enter a four-digit year from 2018."))

    @api.depends("month", "year")
    def _compute_period(self):
        for report in self:
            if report.year and report.month:
                month = int(report.month)
                report.date_from = fields.Date.to_date(f"{report.year:04d}-{month:02d}-01")
                report.date_to = report.date_from.replace(day=calendar.monthrange(report.year, month)[1])
            else:
                report.date_from = report.date_to = False

    @api.depends("company_id", "report_type", "month", "year", "include_electronic")
    def _compute_consumer_summary(self):
        for report in self:
            report.consumer_count = 0
            report.consumer_amount = 0.0
            if report.report_type != "607" or not report.date_from:
                continue
            domain = report._sales_domain() & Domain("l10n_latam_document_type_id.code", "in", CONSUMER_DOCUMENT_CODES)
            domain &= Domain("move_type", "=", "out_invoice") & Domain("debit_origin_id", "=", False)
            if not report.include_electronic:
                domain &= Domain("l10n_latam_document_type_id.doc_code_prefix", "not like", "E%")
            [(count, amount)] = self.env["account.move"]._read_group(
                domain, aggregates=["__count", "amount_untaxed_signed:sum"]
            )
            report.consumer_count = count
            report.consumer_amount = amount or 0.0

    # ------------------------------------------------------------------
    # Download
    # ------------------------------------------------------------------

    def action_download(self):
        """Build the TXT file for the month and hand it to the browser."""
        self.ensure_one()
        company = self.company_id
        if company.account_fiscal_country_id.code != "DO":
            raise UserError(self.env._("The DGII reports are for companies in the Dominican Republic."))
        rnc = re.sub(r"\D", "", company.vat or "")
        if len(rnc) not in (9, 11):
            raise UserError(self.env._("Enter the company's RNC before generating a DGII report."))
        period = f"{self.year:04d}{int(self.month):02d}"
        rows = self._sales_rows() if self.report_type == "607" else self._cancelled_rows()
        lines = [f"{self.report_type}|{rnc}|{period}|{len(rows)}", *("|".join(row) for row in rows)]
        # The DGII's own tool writes CRLF between lines and nothing after the last one.
        self.write(
            {
                "file_name": f"DGII_F_{self.report_type}_{rnc}_{period}.TXT",
                "file_data": BinaryBytes("\r\n".join(lines).encode()),
            }
        )
        url = f"/web/content/{self._name}/{self.id}/file_data/{quote(self.file_name)}?download=true"
        return {"type": "ir.actions.act_url", "url": url, "target": "self"}

    def _raise_issues(self, issues):
        if issues:
            listed = "\n".join(issues[:MAX_LISTED_ISSUES])
            more = len(issues) - MAX_LISTED_ISSUES
            if more > 0:
                listed += "\n" + self.env._("and %s more", more)
            raise UserError(self.env._("The report cannot be generated until this is fixed:\n%s", listed))

    # ------------------------------------------------------------------
    # 607: sales
    # ------------------------------------------------------------------

    def _sales_domain(self):
        return Domain(
            [
                ("company_id", "=", self.company_id.id),
                ("move_type", "in", ("out_invoice", "out_refund")),
                ("state", "=", "posted"),
                ("invoice_date", ">=", self.date_from),
                ("invoice_date", "<=", self.date_to),
                ("l10n_latam_document_type_id", "!=", False),
            ]
        )

    def _is_electronic(self, move):
        return (move.l10n_latam_document_type_id.doc_code_prefix or "").startswith("E")

    def _sales_rows(self):
        """One 607 detail row per fiscal document dated in the month, as lists of the 23 fields in file order."""
        moves = self.env["account.move"].search(self._sales_domain())
        if not self.include_electronic:
            moves = moves.filtered(lambda move: not self._is_electronic(move))
        kinds = self._tax_group_kinds()
        issues, entries = [], []
        for move in moves:
            ncf = move._l10n_do_get_ncf()
            if not ncf:
                continue
            total = move.company_id.currency_id.round(abs(move.amount_total_signed))
            is_consumer = move.l10n_latam_document_type_id.code in CONSUMER_DOCUMENT_CODES
            is_note = move.move_type == "out_refund" or bool(move.debit_origin_id)
            if is_consumer and not is_note and total < CONSUMER_THRESHOLD:
                continue  # Summarized in the Oficina Virtual, not listed.
            entries.append((move.invoice_date, ncf, move, total))
        rows = []
        for _date, ncf, move, total in sorted(entries, key=lambda entry: entry[:2]):
            row = self._sales_row(move, ncf, total, kinds, issues)
            if row:
                rows.append(row)
        self._raise_issues(issues)
        return rows

    def _sales_row(self, move, ncf, total, kinds, issues):
        company_currency = move.company_id.currency_id
        is_refund = move.move_type == "out_refund"
        original = move.reversed_entry_id or move.debit_origin_id
        amounts = self._tax_amounts(move, kinds)
        untaxed = company_currency.round(abs(move.amount_untaxed_signed))

        buyer_id, id_type = self._buyer_identity(move)
        original_is_consumer = original.l10n_latam_document_type_id.code in CONSUMER_DOCUMENT_CODES
        id_optional = (is_refund or move.debit_origin_id) and original_is_consumer and untaxed < CONSUMER_THRESHOLD
        if not buyer_id and not id_optional:
            issues.append(self.env._("%s: the customer needs an RNC, cédula, or passport number.", ncf))
            return None

        settlements = [] if is_refund else self._settlements(move)
        forms = dict.fromkeys(PAYMENT_FORMS, 0.0)
        withheld = {"itbis_withheld": 0.0, "isr_withheld": 0.0}
        withholding_dates = []
        for counterpart, amount, direct in settlements:
            retained = 0.0
            if direct:
                for kind, retained_amount, retained_date in self._payment_withholdings(counterpart, amount):
                    withheld[kind] += retained_amount
                    retained += retained_amount
                    withholding_dates.append(retained_date)
            forms[self._payment_form(counterpart)] += amount - retained
            forms["other"] += retained
        paid = sum(forms.values())
        if not is_refund:
            forms["credit"] += max(total - paid, 0.0)
            if settlements and amounts["invoice_withheld"] and not company_currency.compare_amounts(total, paid):
                # A withholding on the invoice itself is withheld when the customer settles it.
                for kind in WITHHELD_KINDS:
                    withheld[kind] += amounts[kind]
                withholding_dates.append(max(counterpart.date for counterpart, _amount, _direct in settlements))
        forms = {form: company_currency.round(amount) for form, amount in forms.items()}
        withheld = {kind: company_currency.round(amount) for kind, amount in withheld.items()}

        def optional(amount):
            return float_repr(amount, 2) if amount else ""

        return [
            buyer_id,
            id_type,
            ncf,
            original._l10n_do_get_ncf() if original else "",
            str(int(move.l10n_do_fiscal_income_type or move.company_id.l10n_do_fiscal_default_income_type)),
            move.invoice_date.strftime("%Y%m%d"),
            max(withholding_dates).strftime("%Y%m%d") if any(withheld.values()) else "",
            float_repr(untaxed, 2),
            float_repr(amounts["itbis"], 2),
            optional(withheld["itbis_withheld"]),
            "",  # ITBIS percibido: no perception regime exists yet.
            optional(withheld["isr_withheld"]),
            "",  # ISR percibido
            optional(amounts["isc"]),
            optional(amounts["other"]),
            optional(amounts["tip"]),
            *(optional(forms[form]) for form in PAYMENT_FORMS),
        ]

    def _buyer_identity(self, move):
        """Return the buyer's identification and its DGII type: 1 RNC, 2 cédula, 3 passport or foreign tax ID."""
        partner = move.commercial_partner_id
        tax_id = partner._l10n_do_valid_domestic_tax_id()
        if tax_id:
            return tax_id, "1" if len(tax_id) == 9 else "2"
        foreign_id = re.sub(r"[^0-9A-Za-z]", "", partner.vat or "")
        if foreign_id and partner._l10n_do_is_foreign_buyer():
            return foreign_id, "3"
        return "", ""

    @api.model
    def _tax_group_kinds(self):
        """Map each tax group of the company's chart to the 607 column its taxes belong to."""
        kinds = {}
        for company in self.company_id:
            chart = self.env["account.chart.template"].with_company(company)
            for xmlid, kind in GROUP_KINDS.items():
                group = chart.ref(xmlid, raise_if_not_found=False)
                if group:
                    kinds[group.id] = kind
        return kinds

    def _tax_kind(self, tax, kinds):
        return CLASSIFICATION_KINDS.get(tax.l10n_do_tax_classification) or kinds.get(tax.tax_group_id.id, "other")

    def _tax_amounts(self, move, kinds):
        """Sum the move's tax lines in the company currency by 607 column, positive for a tax charged."""
        sign = -1 if move.move_type == "out_invoice" else 1
        totals = defaultdict(float)
        for line in move.line_ids.filtered("tax_line_id"):
            totals[self._tax_kind(line.tax_line_id, kinds)] += sign * line.balance
        currency = move.company_id.currency_id
        amounts = {kind: currency.round(totals[kind]) for kind in ("itbis", "tip", "isc", "other")}
        for kind in WITHHELD_KINDS:
            amounts[kind] = currency.round(-totals[kind])
        amounts["invoice_withheld"] = any(amounts[kind] for kind in WITHHELD_KINDS)
        return amounts

    def _settlements(self, move):
        """Return what settled the invoice by the end of the month as (counterpart line, DOP amount, direct) tuples.

        An exchange difference settles the invoice through its own entry. It is attributed to the payment that
        caused it, and is not direct, so it adds no withholding of its own.
        """
        receivable = move.line_ids.filtered(lambda line: line.display_type == "payment_term")
        partials = receivable.matched_debit_ids | receivable.matched_credit_ids

        def counterpart(partial):
            return partial.credit_move_id if partial.debit_move_id in receivable else partial.debit_move_id

        cause = {partial.exchange_move_id: counterpart(partial) for partial in partials if partial.exchange_move_id}
        settlements = []
        for partial in partials:
            line = counterpart(partial)
            direct = line.move_id not in cause
            line = line if direct else cause[line.move_id]
            if line.date <= self.date_to:
                settlements.append((line, partial.amount, direct))
        return settlements

    def _payment_form(self, line):
        """Return the 607 payment-form column for a line that settled an invoice.

        A cash journal is cash and a bank journal is a cheque, transfer, or deposit. A card payment cannot be
        told from a transfer in a bank journal, so add-ons that know the instrument extend this method.
        """
        if line.move_id.is_invoice(include_receipts=True):
            return "other"  # A credit note applied to the invoice.
        journal_type = (line.payment_id.journal_id or line.move_id.journal_id).type
        return {"cash": "cash", "bank": "bank"}.get(journal_type, "other")

    def _payment_withholdings(self, line, amount):
        """Return (kind, DOP amount, date) for what the customer withheld at a payment, for the share it settled."""
        payment = line.payment_id
        if not payment or payment.withhold == "payment" or not payment.withholding_line_ids:
            return []
        matched = line.matched_debit_ids | line.matched_credit_ids
        share = amount / (sum(matched.mapped("amount")) or amount)
        kinds = self._tax_group_kinds()
        withheld = []
        for withholding in payment.withholding_line_ids:
            kind = self._tax_kind(withholding.tax_id, kinds)
            if kind in WITHHELD_KINDS:
                converted = payment.currency_id._convert(
                    withholding.amount, payment.company_id.currency_id, payment.company_id, payment.date
                )
                withheld.append((kind, converted * share, payment.date))
        return withheld

    # ------------------------------------------------------------------
    # 608: cancelled numbers
    # ------------------------------------------------------------------

    def _cancelled_rows(self):
        """One 608 detail row per cancelled fiscal number dated in the month: number, date, and reason code."""
        document_date = Domain("invoice_date", ">=", self.date_from) & Domain("invoice_date", "<=", self.date_to)
        accounting_date = Domain("invoice_date", "=", False) & Domain("date", ">=", self.date_from)
        accounting_date &= Domain("date", "<=", self.date_to)
        moves = self.env["account.move"].search(
            Domain(
                [
                    ("company_id", "=", self.company_id.id),
                    ("move_type", "in", ("out_invoice", "out_refund")),
                    ("state", "=", "cancel"),
                    ("l10n_latam_document_type_id", "!=", False),
                ]
            )
            & (document_date | accounting_date)
        )
        issues, entries = [], []
        for move in moves.filtered(lambda move: not self._is_electronic(move)):
            ncf = move._l10n_do_get_ncf()
            if not ncf:
                continue
            if not move.l10n_do_fiscal_cancellation_type:
                issues.append(self.env._("%s: choose its cancellation reason.", ncf))
                continue
            date = move.invoice_date or move.date
            entries.append((date, ncf, move.l10n_do_fiscal_cancellation_type))
        self._raise_issues(issues)
        return [[ncf, date.strftime("%Y%m%d"), code] for date, ncf, code in sorted(entries)]
