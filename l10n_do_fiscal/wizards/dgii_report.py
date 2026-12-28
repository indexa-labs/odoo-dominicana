import re
from collections import defaultdict
from datetime import date
from urllib.parse import quote

from odoo import api, fields, models
from odoo.addons.account.models.company import MONTH_SELECTION
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import date_utils, float_repr
from odoo.tools.binary import BinaryBytes

from ..models.account_tax import DO_ISC_ADDITIONAL_TAX_CODES
from ..models.ncf_number import MAX_608_ROWS
from ..models.res_partner import CONSUMER_IDENTITY_THRESHOLD_DOP
from ..tools.payment_forms import (
    PAYMENT_FORMS as CANONICAL_PAYMENT_FORMS,
)
from ..tools.payment_forms import (
    resolve_payment_form,
    to_607_column,
)

# Norma General 10-18: a B02 consumer invoice is reported in the 607 only from this untaxed value, with buyer ID.
CONSUMER_DOCUMENT_CODES = ("02",)

_PAYMENT_FORM_KEYS = tuple(code for code, _label in CANONICAL_PAYMENT_FORMS)
PAYMENT_FORMS = (*_PAYMENT_FORM_KEYS[:3], "credit", *_PAYMENT_FORM_KEYS[3:])

# Fallback Dominican chart tax groups for taxes lacking concept tags or explicit codes.
_GROUP_FALLBACK_KINDS = {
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
    _description = "DGII sales and voided numbers report"

    company_id = fields.Many2one("res.company", required=True, readonly=True, default=lambda self: self.env.company)
    report_type = fields.Selection(
        [("607", "607 Sales"), ("608", "608 Voided Numbers")],
        string="Format",
        required=True,
        default="607",
        readonly=True,
    )
    month = fields.Selection(
        MONTH_SELECTION,
        required=True,
        default=lambda self: str(self._default_period().month),
    )
    year = fields.Integer(required=True, default=lambda self: self._default_period().year)
    date_from = fields.Date(compute="_compute_period")
    date_to = fields.Date(compute="_compute_period")
    consumer_count = fields.Integer(string="Invoices", compute="_compute_consumer_summary")
    consumer_amount = fields.Monetary(
        string="Untaxed Amount", currency_field="currency_id", compute="_compute_consumer_summary"
    )
    currency_id = fields.Many2one(related="company_id.currency_id")
    file_name = fields.Char(readonly=True)
    file_data = fields.Binary(readonly=True, attachment=False)

    @api.model
    def _default_period(self):
        """The month before today, the one that is filed now."""
        return date_utils.subtract(fields.Date.context_today(self), months=1)

    @api.constrains("year")
    def _check_year(self):
        if any(report.year < 2018 or report.year > 2999 for report in self):
            raise ValidationError(self.env._("The DGII formats start in 2018. Enter a four-digit year from 2018."))

    @api.depends("month", "year")
    def _compute_period(self):
        for report in self:
            if report.year and report.month:
                report.date_from, report.date_to = date_utils.get_month(date(report.year, int(report.month), 1))
            else:
                report.date_from = report.date_to = False

    def _tax_unit_scope(self, require_full_access=True):
        """Return (anchor, unit_companies, valid_rnc, has_archived) for the report's tax unit."""
        self.ensure_one()
        anchor_id = self.company_id._l10n_do_tax_unit_anchor_id()
        active_ids, archived_ids = self.company_id._l10n_do_tax_unit_company_groups()
        missing_ids = [cid for cid in active_ids if cid not in self.env.companies.ids]
        if missing_ids and require_full_access:
            missing_names = [
                row["name"]
                for row in self.env["res.company"].sudo().browse(missing_ids).read(["name"])
                if row.get("name")
            ]
            raise UserError(
                self.env._(
                    "Cannot generate Format %(format)s without access to every branch in this tax unit. "
                    "Enable: %(branches)s.",
                    format=self.report_type,
                    branches=", ".join(missing_names),
                )
            )
        fiscal_country_code, _partner_country_code, raw_vat, valid_rnc = self.company_id._l10n_do_tax_unit_rnc_info()
        rnc = valid_rnc or re.sub(r"\D", "", raw_vat or "")
        if require_full_access:
            if fiscal_country_code != "DO":
                raise UserError(self.env._("The DGII reports are for companies in the Dominican Republic."))
            if len(rnc) not in (9, 11):
                raise UserError(self.env._("Enter the company's RNC before generating a DGII report."))
        if require_full_access:
            unit_ids = active_ids + archived_ids
        else:
            unit_ids = [cid for cid in active_ids if cid in self.env.companies.ids] + archived_ids
            if not unit_ids:
                unit_ids = [self.company_id.id]
        anchor = self.env["res.company"].browse(anchor_id)
        unit_companies = self.env["res.company"].with_context(active_test=False).browse(unit_ids)
        return anchor, unit_companies, rnc, bool(archived_ids)

    def _model_for_scope(self, model_name, use_sudo=False):
        model = self.env[model_name]
        return model.sudo() if use_sudo else model

    @api.depends("company_id", "report_type", "month", "year")
    def _compute_consumer_summary(self):
        for report in self:
            report.consumer_count = 0
            report.consumer_amount = 0.0
            if report.report_type != "607" or not report.date_from:
                continue
            _anchor, unit_companies, _rnc, has_archived = report._tax_unit_scope(require_full_access=False)
            domain = report._sales_domain(unit_companies.ids) & Domain(
                "l10n_latam_document_type_id.code", "in", CONSUMER_DOCUMENT_CODES
            )
            domain &= Domain("move_type", "=", "out_invoice") & Domain("debit_origin_id", "=", False)
            moves = (
                report._model_for_scope("account.move", has_archived)
                .search(domain)
                .filtered(lambda move: move._l10n_do_get_ncf())
            )
            report.consumer_count = len(moves)
            report.consumer_amount = report.company_id.currency_id.round(sum(moves.mapped("amount_untaxed_signed")))

    # ------------------------------------------------------------------
    # Download
    # ------------------------------------------------------------------

    def action_download(self):
        """Build the TXT file for the month and hand it to the browser."""
        self.ensure_one()
        _anchor, unit_companies, rnc, has_archived = self._tax_unit_scope(require_full_access=True)
        period = f"{self.year:04d}{int(self.month):02d}"
        rows = (
            self._sales_rows(unit_companies, use_sudo=has_archived)
            if self.report_type == "607"
            else self._cancelled_rows(unit_companies, use_sudo=has_archived)
        )
        lines = [f"{self.report_type}|{rnc}|{period}|{len(rows)}", *("|".join(row) for row in rows)]
        # The DGII's own tool writes CRLF between lines and nothing after the last one.
        self.write(
            {
                # Odoo matches download extensions in lowercase, so ".TXT" would reach the browser as ".TXT.txt".
                "file_name": f"DGII_F_{self.report_type}_{rnc}_{period}.txt",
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

    def _sales_domain(self, company_ids=None):
        company_ids = company_ids or self.company_id.ids
        return Domain(
            [
                ("company_id", "in", company_ids),
                ("move_type", "in", ("out_invoice", "out_refund")),
                ("state", "=", "posted"),
                ("invoice_date", ">=", self.date_from),
                ("invoice_date", "<=", self.date_to),
                ("l10n_latam_document_type_id", "!=", False),
                ("l10n_latam_document_type_id.doc_code_prefix", "not =like", "E%"),
            ]
        ) & ~Domain("l10n_do_fiscal_ncf_number_ids.state", "=", "annulled")

    def _prior_month_withheld_moves(self, kinds, company_ids=None, use_sudo=False):
        """Return prior-month posted sales invoices that received a withholding in [date_from, date_to]."""
        company_ids = company_ids or self.company_id.ids
        company_id_set = set(company_ids)
        Move = self._model_for_scope("account.move", use_sudo)
        Payment = self._model_for_scope("account.payment", use_sudo)
        prior_moves = Move
        payments = Payment.search(
            [
                ("company_id", "in", company_ids),
                ("move_id.state", "=", "posted"),
                ("date", ">=", self.date_from),
                ("date", "<=", self.date_to),
                ("withhold", "!=", "payment"),
                ("withholding_line_ids", "!=", False),
            ]
        )
        for payment in payments:
            if not any(self._tax_kind(w.tax_id, kinds) in WITHHELD_KINDS for w in payment.withholding_line_ids):
                continue
            for line in payment.move_id.line_ids.filtered(
                lambda line: line.account_id.account_type == "asset_receivable"
            ):
                for partial in line.matched_debit_ids | line.matched_credit_ids:
                    counterpart = (partial.debit_move_id + partial.credit_move_id - line).move_id
                    if (
                        counterpart.company_id.id in company_id_set
                        and counterpart.move_type == "out_invoice"
                        and counterpart.state == "posted"
                        and counterpart.invoice_date
                        and counterpart.invoice_date < self.date_from
                        and counterpart.l10n_latam_document_type_id
                        and not (counterpart.l10n_latam_document_type_id.doc_code_prefix or "").startswith("E")
                        and counterpart.l10n_do_fiscal_ncf_state != "annulled"
                    ):
                        prior_moves |= counterpart

        wh_tags = self._model_for_scope("account.account.tag", use_sudo).search(
            [
                ("applicability", "=", "taxes"),
                "|",
                "|",
                ("name", "=like", "tax.wh.itbis.%"),
                ("name", "=like", "tax.wh.isr.%"),
                ("name", "in", ("A.50", "tax.isr.purchase")),
            ]
        )
        withholding_group_ids = [gid for gid, v in kinds.items() if v in WITHHELD_KINDS]
        tax_domain = Domain("line_ids.tax_line_id.l10n_do_isr_type", "!=", False)
        if wh_tags:
            tax_domain |= Domain("line_ids.tax_line_id.repartition_line_ids.tag_ids", "in", wh_tags.ids)
        if withholding_group_ids:
            tax_domain |= Domain("line_ids.tax_line_id.tax_group_id", "in", withholding_group_ids)
        inv_domain = (
            Domain(
                [
                    ("company_id", "in", company_ids),
                    ("move_type", "=", "out_invoice"),
                    ("state", "=", "posted"),
                    ("invoice_date", "<", self.date_from),
                    ("l10n_latam_document_type_id", "!=", False),
                    ("l10n_latam_document_type_id.doc_code_prefix", "not =like", "E%"),
                ]
            )
            & ~Domain("l10n_do_fiscal_ncf_number_ids.state", "=", "annulled")
            & tax_domain
        )
        for move in Move.search(inv_domain):
            if move in prior_moves:
                continue
            amounts = self._tax_amounts(move, kinds)
            if not amounts["invoice_withheld"]:
                continue
            settlements = self._settlements(move)
            if not settlements:
                continue
            currency = move.company_id.currency_id
            total = currency.round(abs(move.amount_total_signed))
            paid_up_to_end = sum(amt for _line, amt, _direct in settlements)
            paid_before_start = sum(amt for line, amt, _direct in settlements if line.date < self.date_from)
            has_period_real_payment = any(
                self.date_from <= line.date <= self.date_to and not line.move_id.is_invoice(include_receipts=True)
                for line, _amt, _direct in settlements
            )
            if (
                has_period_real_payment
                and not currency.compare_amounts(total, paid_up_to_end)
                and currency.compare_amounts(total, paid_before_start) > 0
            ):
                prior_moves |= move
        return prior_moves

    def _sales_rows(self, unit_companies=None, use_sudo=False):
        """One 607 detail row per fiscal document dated in the month (plus prior-month withheld invoices)."""
        unit_companies = unit_companies or self.company_id
        kinds = self._tax_group_kinds(unit_companies, use_sudo=use_sudo)
        Move = self._model_for_scope("account.move", use_sudo)
        moves = Move.search(self._sales_domain(unit_companies.ids)) | self._prior_month_withheld_moves(
            kinds, unit_companies.ids, use_sudo=use_sudo
        )
        issues, entries = [], []
        for move in moves:
            ncf = move._l10n_do_get_ncf()
            if not ncf:
                continue
            currency = move.company_id.currency_id
            untaxed = currency.round(abs(move.amount_untaxed_signed))
            total = currency.round(abs(move.amount_total_signed))
            is_consumer = move.l10n_latam_document_type_id.code in CONSUMER_DOCUMENT_CODES
            is_note = move.move_type == "out_refund" or bool(move.debit_origin_id)
            if is_consumer and not is_note and untaxed < CONSUMER_IDENTITY_THRESHOLD_DOP:
                continue  # Summarized in the Oficina Virtual, not listed.
            entries.append((move.invoice_date, ncf, move, total, untaxed))
        rows = []
        for _date, ncf, move, total, untaxed in sorted(entries, key=lambda entry: entry[:2]):
            row = self._sales_row(move, ncf, total, untaxed, kinds, issues)
            if row:
                rows.append(row)
        self._raise_issues(issues)
        return rows

    def _sales_row(self, move, ncf, total, untaxed, kinds, issues):
        company_currency = move.company_id.currency_id
        is_refund = move.move_type == "out_refund"
        is_prior_month = move.invoice_date < self.date_from
        original = move.reversed_entry_id or move.debit_origin_id
        amounts = self._tax_amounts(move, kinds)
        gross_total = company_currency.round(
            untaxed + amounts["itbis"] + amounts["isc"] + amounts["other"] + amounts["tip"]
        )

        buyer_id, id_type = self._buyer_identity(move)
        if original:
            original_buyer_id, original_id_type = self._buyer_identity(original)
            if not buyer_id:
                buyer_id, id_type = original_buyer_id, original_id_type
            elif original_buyer_id and buyer_id != original_buyer_id:
                issues.append(
                    self.env._(
                        "%(ncf)s: the customer's identification does not match the original document %(original)s.",
                        ncf=ncf,
                        original=original._l10n_do_get_ncf() or original.display_name,
                    )
                )
                return None
        original_is_consumer = bool(original and original.l10n_latam_document_type_id.code in CONSUMER_DOCUMENT_CODES)
        original_untaxed = company_currency.round(abs(original.amount_untaxed_signed)) if original else 0.0
        id_optional = bool(
            (is_refund or move.debit_origin_id)
            and original_is_consumer
            and original_untaxed < CONSUMER_IDENTITY_THRESHOLD_DOP
        )
        if not buyer_id and not id_optional:
            issues.append(self.env._("%s: the customer needs an RNC, cédula, or passport number.", ncf))
            return None

        all_settlements = [] if is_refund else self._settlements(move)
        period_settlements = [s for s in all_settlements if self.date_from <= s[0].date <= self.date_to]
        active_settlements = period_settlements if is_prior_month else all_settlements
        forms = dict.fromkeys(PAYMENT_FORMS, 0.0)
        withheld = {"itbis_withheld": 0.0, "isr_withheld": 0.0}
        withholding_dates = []
        for counterpart, amount, direct in active_settlements:
            retained = 0.0
            if direct:
                for kind, retained_amount, retained_date in self._payment_withholdings(counterpart, amount, kinds):
                    if self.date_from <= retained_date <= self.date_to:
                        withheld[kind] += retained_amount
                        withholding_dates.append(retained_date)
                    retained += retained_amount
            forms[self._payment_form(counterpart)] += amount - retained
            forms["other"] += retained
        if not is_refund:
            paid_net = sum(amount for _counterpart, amount, _direct in all_settlements)
            paid_before_start = sum(
                amount for counterpart, amount, _direct in all_settlements if counterpart.date < self.date_from
            )
            real_payment_settlements = [
                (counterpart, amount, direct)
                for counterpart, amount, direct in active_settlements
                if not counterpart.move_id.is_invoice(include_receipts=True)
            ]
            recognize_invoice_withholding = (
                bool(real_payment_settlements)
                and amounts["invoice_withheld"]
                and not company_currency.compare_amounts(total, paid_net)
                and (not is_prior_month or company_currency.compare_amounts(total, paid_before_start) > 0)
            )
            if recognize_invoice_withholding:
                # A withholding on the invoice itself is withheld when a real payment settles it.
                for kind in WITHHELD_KINDS:
                    withheld[kind] += amounts[kind]
                forms["other"] += amounts["itbis_withheld"] + amounts["isr_withheld"]
                withholding_dates.append(
                    max(counterpart.date for counterpart, _amount, _direct in real_payment_settlements)
                )
            forms["credit"] += max(gross_total - sum(forms.values()), 0.0)
        forms = {form: company_currency.round(amount) for form, amount in forms.items()}
        withheld = {kind: company_currency.round(amount) for kind, amount in withheld.items()}
        if is_prior_month and not any(withheld.values()):
            return None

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
        foreign_id = re.sub(r"[^0-9A-Za-z]", "", partner._l10n_do_foreign_tax_id()).upper()
        if foreign_id:
            return foreign_id, "3"
        return "", ""

    def _tax_group_kinds(self, companies=None, use_sudo=False):
        """Map each tax group of the tax unit's charts to the 607 column its taxes belong to."""
        kinds = {}
        Chart = self._model_for_scope("account.chart.template", use_sudo)
        for company in companies or self.company_id:
            chart = Chart.with_company(company)
            for xmlid, kind in _GROUP_FALLBACK_KINDS.items():
                group = chart.ref(xmlid, raise_if_not_found=False)
                if group:
                    kinds[group.id] = kind
        return kinds

    def _tax_kind(self, tax, kinds):
        wh_kind = tax._l10n_do_fiscal_withholding_kind()
        if wh_kind == "itbis_withholding":
            return "itbis_withheld"
        if wh_kind == "isr_withholding":
            return "isr_withheld"
        if tax.l10n_do_additional_tax_code == "001":
            return "tip"
        if tax.l10n_do_additional_tax_code in DO_ISC_ADDITIONAL_TAX_CODES:
            return "isc"
        if tax.l10n_do_additional_tax_code:
            return "other"
        if tax.l10n_do_invoicing_indicator:
            return "itbis"
        tag_names = set(tax.repartition_line_ids.tag_ids.mapped("name"))
        if any(name.startswith("tax.tip.") for name in tag_names):
            return "tip"
        if any(name.startswith("tax.isc.") for name in tag_names):
            return "isc"
        if any(name.startswith("tax.itbis.") for name in tag_names):
            return "itbis"
        if any(name.startswith(("tax.other.", "tax.cdt.")) for name in tag_names):
            return "other"
        return kinds.get(tax.tax_group_id.id, "other")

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
        partials, _exchange_moves = move._get_reconciled_invoices_partials()
        cause = {partial.exchange_move_id: line for partial, _amount, line in partials if partial.exchange_move_id}
        settlements = []
        for partial, _amount, line in partials:
            direct = line.move_id not in cause
            line = line if direct else cause[line.move_id]
            if line.date <= self.date_to:
                settlements.append((line, partial.amount, direct))
        return settlements

    def _payment_form(self, line):
        """Return the 607 payment-form column for a line that settled an invoice."""
        if line.move_id.is_invoice(include_receipts=True):
            return "other"  # A credit note applied to the invoice.
        if line.payment_id:
            source = line.payment_id
        elif pos_payments := getattr(line.move_id, "pos_payment_ids", False):
            source = pos_payments[0]
        else:
            source = line.statement_line_id or line.move_id
        return to_607_column(resolve_payment_form(source))

    def _payment_withholdings(self, line, amount, kinds):
        """Return (kind, DOP amount, date) for what the customer withheld at a payment, for the share it settled."""
        payment = line.payment_id
        if not payment or payment.withhold == "payment" or not payment.withholding_line_ids:
            return []
        matched = line.matched_debit_ids | line.matched_credit_ids
        share = amount / (sum(matched.mapped("amount")) or amount)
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

    def _cancelled_rows(self, unit_companies=None, use_sudo=False):
        """One 608 detail row per voided B-series fiscal number dated in the month: number, date, and reason code."""
        company_ids = (unit_companies or self.company_id).ids
        NcfNumber = self._model_for_scope("l10n_do_fiscal.ncf.number", use_sudo)
        Move = self._model_for_scope("account.move", use_sudo)
        annulled = NcfNumber.search(
            [
                ("company_id", "in", company_ids),
                ("state", "=", "annulled"),
                ("annulled_on", ">=", self.date_from),
                ("annulled_on", "<=", self.date_to),
                ("document_type_id.doc_code_prefix", "not =like", "E%"),
            ]
        )
        issues, entries, seen_ncfs = [], [], set()
        for number in annulled:
            ncf = number.fiscal_number
            if not ncf:
                continue
            seen_ncfs.add(ncf)
            if not number.annulment_reason:
                issues.append(self.env._("%s: choose its void reason.", ncf))
                continue
            entries.append((number.annulled_on, ncf, number.annulment_reason))

        document_date = Domain("invoice_date", ">=", self.date_from) & Domain("invoice_date", "<=", self.date_to)
        accounting_date = (
            Domain("invoice_date", "=", False)
            & Domain("date", ">=", self.date_from)
            & Domain("date", "<=", self.date_to)
        )
        legacy_cancelled = Move.search(
            Domain(
                [
                    ("company_id", "in", company_ids),
                    ("move_type", "in", ("out_invoice", "out_refund")),
                    ("state", "=", "cancel"),
                    ("l10n_latam_document_type_id", "!=", False),
                    ("l10n_latam_document_type_id.doc_code_prefix", "not =like", "E%"),
                    ("l10n_do_fiscal_ncf_number_ids", "=", False),
                ]
            )
            & (document_date | accounting_date)
        )
        legacy_with_ncf = [(move, ncf) for move in legacy_cancelled if (ncf := move._l10n_do_get_ncf())]
        if legacy_with_ncf:
            covered_ncfs = seen_ncfs | set(
                NcfNumber.search(
                    [
                        ("company_id", "in", company_ids),
                        ("fiscal_number", "in", [ncf for _move, ncf in legacy_with_ncf]),
                    ]
                ).mapped("fiscal_number")
            )
            for move, ncf in legacy_with_ncf:
                if ncf in covered_ncfs:
                    continue
                covered_ncfs.add(ncf)
                if not move.l10n_do_fiscal_cancellation_type:
                    issues.append(self.env._("%s: choose its void reason.", ncf))
                    continue
                entries.append((move.invoice_date or move.date, ncf, move.l10n_do_fiscal_cancellation_type))

        self._raise_issues(issues)
        if len(entries) > MAX_608_ROWS:
            raise UserError(
                self.env._(
                    "Format 608 accepts at most %(limit)s rows per file, but %(count)s voided numbers were found for "
                    "this period.",
                    limit=MAX_608_ROWS,
                    count=len(entries),
                )
            )
        return [[ncf, annulled_on.strftime("%Y%m%d"), code] for annulled_on, ncf, code in sorted(entries)]
