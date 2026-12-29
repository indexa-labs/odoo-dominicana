import json

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import SQL

from .account_tax import (
    DO_LEY3026_EFFECTIVE_DATE,
    DO_NG0226_EFFECTIVE_DATE,
)

_WH_AMOUNT_FIELDS = (
    "source_base_amount_currency",
    "source_base_amount",
    "source_tax_amount_currency",
    "source_tax_amount",
)


def _l10n_do_fiscal_withholding_key(tax_id, account_id, analytic_distribution):
    return (tax_id, account_id, json.dumps(analytic_distribution, sort_keys=True))


class AccountMove(models.Model):
    _inherit = "account.move"

    withholding_total_amount_currency = fields.Monetary(recursive=True)
    l10n_do_fiscal_withholding_target_amount_currency = fields.Monetary(
        string="Withholding Due After Credit Notes",
        compute="_compute_l10n_do_fiscal_withholding_target",
        store=True,
        # Only moves with a professional-services withholding have a value; the tax classification recomputes them.
        init_storage=lambda model: None,
        currency_field="currency_id",
    )
    l10n_do_fiscal_withholding_supported = fields.Boolean(
        string="Dominican Withholding Supported",
        compute="_compute_l10n_do_fiscal_withholding_target",
        store=True,
        init_storage=lambda model: None,
    )
    l10n_do_fiscal_withholding_issue = fields.Char(
        string="Dominican Withholding Issue",
        compute="_compute_l10n_do_fiscal_withholding_issue",
    )
    l10n_do_fiscal_withholding_excess_amount_currency = fields.Monetary(
        string="Excess Withholding",
        compute="_compute_l10n_do_fiscal_withholding_excess",
        currency_field="currency_id",
        help="Withholding above the amount adjusted for credit notes. Review it with your accountant; it does not create an automatic refund or offset.",
    )
    l10n_do_fiscal_is_credit_note_over_30_days = fields.Boolean(
        string="Credit Note Over 30 Days",
        compute="_compute_l10n_do_fiscal_is_credit_note_over_30_days",
    )

    def _l10n_do_fiscal_has_withholding(self):
        self.ensure_one()
        return bool(
            self.country_code == "DO"
            and self.move_type == "in_invoice"
            and self.invoice_line_ids.tax_ids.flatten_taxes_hierarchy().filtered(
                lambda tax: tax.is_withholding_tax and bool(tax._l10n_do_fiscal_withholding_kind())
            )
        )

    def _l10n_do_fiscal_is_ng0226_exempt(self, payment_date=None):
        """Norma General 02-2026: payments from September 16, 2026 to a corporate non-RST supplier
        for an e-CF operation (E% prefix) are exempt from taxes marked l10n_do_exempt_ng0226."""
        self.ensure_one()
        if self.country_code != "DO" or not self.is_purchase_document():
            return False
        supplier = self.commercial_partner_id
        prefix = (self.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        number = (self.l10n_latam_document_number or "").strip().upper()
        if not (
            supplier.is_company
            and supplier.l10n_do_fiscal_tax_regime != "rst"
            and (prefix.startswith("E") or number.startswith("E"))
        ):
            return False
        effective_date = (
            fields.Date.to_date(payment_date)
            if payment_date
            else (self.invoice_date or fields.Date.context_today(self))
        )
        return bool(effective_date and effective_date >= DO_NG0226_EFFECTIVE_DATE)

    def _l10n_do_fiscal_is_state_ecf_isr_exempt(self):
        """Ley 32-23 Art. 34: electronic invoices (E45/E31) issued to government entities are exempt
        from the 5% State ISR withholding while keeping 18% ITBIS."""
        self.ensure_one()
        if self.country_code != "DO" or not self.is_sale_document():
            return False
        prefix = (self.l10n_latam_document_type_id.doc_code_prefix or "").upper()
        number = (self.l10n_latam_document_number or "").strip().upper()
        if not (prefix.startswith("E") or number.startswith("E")):
            return False
        gov_pos = (
            self.env["account.chart.template"]
            .with_company(self.company_id)
            .ref("position_gov", raise_if_not_found=False)
        )
        partner = self.commercial_partner_id
        return bool(
            prefix == "E45"
            or number.startswith("E45")
            or (gov_pos and self.fiscal_position_id == gov_pos)
            or self.l10n_do_government_entity_kind
            or partner.l10n_do_default_document == "government"
            or partner.l10n_do_government_entity_kind
        )

    def _l10n_do_fiscal_is_credit_note_over_30_days(self):
        """Art. 338 CT: credit notes issued more than 30 days after the original invoice date do not return ITBIS.
        Always compares credit-note invoice_date against origin invoice_date (never today)."""
        self.ensure_one()
        origin = self.reversed_entry_id
        if (
            self.move_type not in ("out_refund", "in_refund")
            or not origin
            or not self.invoice_date
            or not origin.invoice_date
        ):
            return False
        return (self.invoice_date - origin.invoice_date).days > 30

    @api.depends("move_type", "invoice_date", "reversed_entry_id.invoice_date")
    def _compute_l10n_do_fiscal_is_credit_note_over_30_days(self):
        for move in self:
            move.l10n_do_fiscal_is_credit_note_over_30_days = move._l10n_do_fiscal_is_credit_note_over_30_days()

    def _l10n_do_fiscal_has_professional_withholding(self):
        self.ensure_one()
        return bool(
            self.country_code == "DO"
            and self.move_type == "in_invoice"
            and self.invoice_line_ids.tax_ids.flatten_taxes_hierarchy()._l10n_do_fiscal_professional_withholdings()
        )

    def _l10n_do_fiscal_withholding_source_values(self, payment_date=None):
        self.ensure_one()
        company = self.company_id
        supplier = self.commercial_partner_id
        if self.state != "posted" or self.currency_id.name != "DOP" or self.currency_id != company.currency_id:
            raise UserError(
                self.env._(
                    "This withholding treatment requires a posted vendor bill in DOP, with DOP as the company currency."
                )
            )
        if (
            not company.partner_id.is_company
            or company.partner_id.l10n_do_fiscal_tax_regime != "ordinary"
            or supplier.is_company
            or supplier.country_id.code != "DO"
            or supplier.l10n_do_fiscal_tax_regime != "ordinary"
            or not supplier._l10n_do_valid_domestic_tax_id()
        ):
            raise UserError(
                self.env._(
                    "On the contacts, confirm the ordinary tax regime of the payer and of the resident individual supplier, and the supplier's tax ID."
                )
            )
        if payment_date and fields.Date.to_date(payment_date) < DO_LEY3026_EFFECTIVE_DATE:
            raise UserError(
                self.env._(
                    "The 15% professional-services withholding applies to payments made on or after July 1, 2026."
                )
            )
        documents = self | self.reversal_move_ids.filtered(lambda move: move.state == "posted")
        reference_taxes = self.invoice_line_ids.tax_ids.flatten_taxes_hierarchy()
        withholding_taxes = reference_taxes._l10n_do_fiscal_professional_withholdings()
        itbis = withholding_taxes.filtered(lambda tax: tax._l10n_do_fiscal_is_professional_itbis_withholding())
        isr = withholding_taxes - itbis
        if len(itbis) != 1 or len(isr) != 1:
            raise UserError(
                self.env._("Use the professional-services tax group with one ITBIS and one ISR withholding tax.")
            )
        withholding_taxes._check_l10n_do_fiscal_withholding_tax()
        billed_itbis = itbis.l10n_do_fiscal_withholding_itbis_tax_id
        supported_taxes = withholding_taxes | billed_itbis
        if (
            set(reference_taxes.ids) != set(supported_taxes.ids)
            or billed_itbis.price_include
            or billed_itbis.include_base_amount
            or billed_itbis.tax_exigibility != "on_invoice"
        ):
            raise UserError(
                self.env._(
                    "This treatment applies only to professional services with tax-excluded prices and 18% billed ITBIS."
                )
            )
        groups = {}
        for document in documents:
            if document != self and (
                document.move_type != "in_refund"
                or document.company_id != company
                or document.currency_id != self.currency_id
                or document.commercial_partner_id != supplier
            ):
                raise UserError(
                    self.env._("Review the linked credit note's company, supplier, and currency before withholding.")
                )
            lines = document.invoice_line_ids.filtered(lambda line: line.display_type == "product")
            if not lines or any(
                line.price_unit < 0
                or line.quantity <= 0
                or set(line.tax_ids.flatten_taxes_hierarchy().ids) != set(supported_taxes.ids)
                for line in lines
            ):
                raise UserError(
                    self.env._(
                        "Every service line and linked credit must use the same professional-services tax group and a positive quantity."
                    )
                )
            if (
                len(lines.account_id) != 1
                or len({json.dumps(line.analytic_distribution, sort_keys=True) for line in lines}) != 1
            ):
                raise UserError(
                    self.env._("Register this withholding for one expense account and analytic allocation per bill.")
                )
            base_lines, _tax_lines = document._get_rounded_base_and_tax_lines()
            commands = self.env["account.withholding.line"]._prepare_withholding_lines_commands(base_lines, company)
            calculated_itbis = sum(
                values["source_tax_amount_currency"]
                for _command, _record_id, values in commands
                if values["tax_id"] == itbis.id
            )
            billed_amount = abs(
                sum(document.line_ids.filtered(lambda line: line.tax_line_id == billed_itbis).mapped("amount_currency"))
            )
            if self.currency_id.compare_amounts(calculated_itbis, billed_amount):
                raise UserError(
                    self.env._(
                        "Billed ITBIS differs from the withholding calculation. Review manual tax adjustments before withholding."
                    )
                )
            sign = 1 if document == self else -1
            for _command, _record_id, values in commands:
                key = _l10n_do_fiscal_withholding_key(
                    values["tax_id"], values["account_id"], values["analytic_distribution"]
                )
                if document != self and key not in groups:
                    raise UserError(
                        self.env._(
                            "The linked credit does not match the bill's withholding account and analytic allocation."
                        )
                    )
                if key not in groups:
                    groups[key] = {**values, **dict.fromkeys(_WH_AMOUNT_FIELDS, 0.0)}
                for name in _WH_AMOUNT_FIELDS:
                    groups[key][name] = self.currency_id.round(groups[key][name] + sign * values[name])
        if any(values["source_base_amount_currency"] < 0 for values in groups.values()):
            raise UserError(
                self.env._(
                    "Linked credits exceed the original professional-services base. Review the correction before withholding."
                )
            )
        for values in groups.values():
            if values["tax_id"] == itbis.id and (
                values["source_tax_amount_currency"] < 0
                or (
                    self.currency_id.is_zero(values["source_base_amount_currency"])
                    and not self.currency_id.is_zero(values["source_tax_amount_currency"])
                )
            ):
                raise UserError(
                    self.env._(
                        "ITBIS rounding does not allow this withholding treatment. Review the bill and the linked credit notes."
                    )
                )
            if values["tax_id"] == isr.id:
                base_line = self.env["account.tax"]._prepare_base_line_for_taxes_computation(
                    {},
                    tax_ids=isr,
                    price_unit=values["source_base_amount_currency"],
                    quantity=1,
                    currency_id=self.currency_id,
                    account_id=self.env["account.account"].browse(values["account_id"]),
                    analytic_distribution=values["analytic_distribution"],
                )
                recalculated = self.env["account.withholding.line"]._prepare_withholding_lines_commands(
                    [base_line], company
                )[0][2]
                for name in ("source_tax_amount_currency", "source_tax_amount"):
                    values[name] = recalculated[name]
        return list(groups.values())

    @api.depends(
        "state",
        "company_id.country_id",
        "company_id.account_fiscal_country_id",
        "move_type",
        "invoice_date",
        "currency_id",
        "company_id.currency_id",
        "company_id.tax_calculation_rounding_method",
        "company_id.partner_id.is_company",
        "company_id.partner_id.l10n_do_fiscal_tax_regime",
        "commercial_partner_id.is_company",
        "commercial_partner_id.country_id",
        "commercial_partner_id.l10n_do_fiscal_tax_regime",
        "commercial_partner_id.vat",
        "commercial_partner_id.additional_identifiers",
        "line_ids.tax_line_id",
        "line_ids.amount_currency",
        "invoice_line_ids.tax_ids",
        "invoice_line_ids.tax_ids.children_tax_ids",
        "invoice_line_ids.tax_ids.repartition_line_ids.tag_ids",
        "invoice_line_ids.tax_ids.children_tax_ids.repartition_line_ids.tag_ids",
        "invoice_line_ids.tax_ids.amount",
        "invoice_line_ids.tax_ids.children_tax_ids.amount",
        "invoice_line_ids.tax_ids.price_include",
        "invoice_line_ids.tax_ids.children_tax_ids.price_include",
        "invoice_line_ids.tax_ids.children_tax_ids.l10n_do_fiscal_withholding_itbis_tax_id",
        "invoice_line_ids.tax_ids.l10n_do_fiscal_withholding_itbis_tax_id",
        "invoice_line_ids.tax_ids.amount_type",
        "invoice_line_ids.tax_ids.children_tax_ids.amount_type",
        "invoice_line_ids.tax_ids.type_tax_use",
        "invoice_line_ids.tax_ids.children_tax_ids.type_tax_use",
        "invoice_line_ids.tax_ids.tax_exigibility",
        "invoice_line_ids.tax_ids.children_tax_ids.tax_exigibility",
        "invoice_line_ids.tax_ids.include_base_amount",
        "invoice_line_ids.tax_ids.children_tax_ids.include_base_amount",
        "invoice_line_ids.tax_ids.is_base_affected",
        "invoice_line_ids.tax_ids.children_tax_ids.is_base_affected",
        "invoice_line_ids.tax_ids.is_withholding_tax",
        "invoice_line_ids.tax_ids.children_tax_ids.is_withholding_tax",
        "invoice_line_ids.tax_ids.l10n_do_isr_type",
        "invoice_line_ids.tax_ids.children_tax_ids.l10n_do_isr_type",
        "invoice_line_ids.price_unit",
        "invoice_line_ids.quantity",
        "invoice_line_ids.discount",
        "invoice_line_ids.account_id",
        "invoice_line_ids.analytic_distribution",
        "reversal_move_ids.state",
        "reversal_move_ids.company_id",
        "reversal_move_ids.currency_id",
        "reversal_move_ids.commercial_partner_id",
        "reversal_move_ids.line_ids.tax_line_id",
        "reversal_move_ids.line_ids.amount_currency",
        "reversal_move_ids.invoice_line_ids.tax_ids",
        "reversal_move_ids.invoice_line_ids.price_unit",
        "reversal_move_ids.invoice_line_ids.quantity",
        "reversal_move_ids.invoice_line_ids.discount",
        "reversal_move_ids.invoice_line_ids.account_id",
        "reversal_move_ids.invoice_line_ids.analytic_distribution",
    )
    def _compute_l10n_do_fiscal_withholding_target(self):
        for move in self:
            target = 0.0
            issue = False
            if move._l10n_do_fiscal_has_professional_withholding() and move.state == "posted":
                try:
                    target = sum(
                        values["source_tax_amount_currency"]
                        for values in move._l10n_do_fiscal_withholding_source_values()
                    )
                except UserError:
                    issue = True
            move.l10n_do_fiscal_withholding_target_amount_currency = target
            move.l10n_do_fiscal_withholding_supported = bool(
                move._l10n_do_fiscal_has_professional_withholding() and move.state == "posted" and not issue
            )

    @api.depends("l10n_do_fiscal_withholding_supported")
    @api.depends_context("lang")
    def _compute_l10n_do_fiscal_withholding_issue(self):
        for move in self:
            issue = False
            if (
                move._l10n_do_fiscal_has_professional_withholding()
                and move.state == "posted"
                and not move.l10n_do_fiscal_withholding_supported
            ):
                try:
                    move._l10n_do_fiscal_withholding_source_values()
                except UserError as error:
                    issue = str(error)
            move.l10n_do_fiscal_withholding_issue = issue

    @api.depends("l10n_do_fiscal_withholding_target_amount_currency", "withholding_deducted_amount_currency")
    def _compute_l10n_do_fiscal_withholding_excess(self):
        for move in self:
            move.l10n_do_fiscal_withholding_excess_amount_currency = (
                max(
                    move.withholding_deducted_amount_currency - move.l10n_do_fiscal_withholding_target_amount_currency,
                    0.0,
                )
                if move._l10n_do_fiscal_has_professional_withholding() and not move.l10n_do_fiscal_withholding_issue
                else 0.0
            )

    @api.depends("withholding_total_amount_currency", "line_ids.matched_debit_ids", "line_ids.matched_credit_ids")
    def _compute_deducted_withholding_amount(self):
        result = super()._compute_deducted_withholding_amount()
        for move in self:
            if move._l10n_do_fiscal_has_withholding():
                # Dominican bills already subtract reversal_move_ids from withholding_total_amount_currency,
                # so avoid double-netting reconciled credit notes once upstream nets them too.
                move.withholding_deducted_amount_currency = move.currency_id.round(
                    sum(curr for curr, _comp in move._l10n_do_fiscal_already_withheld_by_tax().values())
                )
            elif (
                move.move_type in ("in_refund", "out_refund")
                and move.company_id.account_fiscal_country_id.code == "DO"
                and move.withholding_total_amount_currency
            ):
                deducted = sum(curr for curr, _comp in move._l10n_do_fiscal_already_withheld_by_tax().values())
                move_total = abs(
                    sum(
                        move.line_ids.filtered(lambda item: item.display_type == "payment_term").mapped(
                            "amount_currency"
                        )
                    )
                )
                if move_total:
                    for line in move.line_ids.filtered(lambda item: item.display_type == "payment_term"):
                        partial_fname, counterpart_fname, move_amount_fname = (
                            ("matched_credit_ids", "credit_move_id", "debit_amount_currency")
                            if line.debit
                            else ("matched_debit_ids", "debit_move_id", "credit_amount_currency")
                        )
                        for counterpart_move, partials in (
                            line[partial_fname]
                            .grouped(lambda partial, field=counterpart_fname: partial[field].move_id)
                            .items()
                        ):
                            if counterpart_move.move_type in ("in_invoice", "out_invoice"):
                                applied_ratio = sum(partial[move_amount_fname] for partial in partials) / move_total
                                deducted += move.withholding_total_amount_currency * applied_ratio
                move.withholding_deducted_amount_currency = move.currency_id.round(deducted)
        return result

    @api.depends(
        "l10n_do_fiscal_withholding_target_amount_currency",
        "l10n_do_fiscal_withholding_supported",
        "amount_residual",
        "withholding_deducted_amount_currency",
        "reconciled_payment_ids.date",
    )
    def _compute_residual_withholding_amount(self):
        result = super()._compute_residual_withholding_amount()
        for move in self:
            if move.l10n_do_fiscal_withholding_supported:
                move.withholding_residual_amount_currency = max(
                    move.l10n_do_fiscal_withholding_target_amount_currency - move.withholding_deducted_amount_currency,
                    0.0,
                )
            elif (
                move._l10n_do_fiscal_has_withholding()
                and move.state == "posted"
                and move.currency_id.is_zero(move.amount_residual)
                and move.currency_id.is_zero(move.withholding_deducted_amount_currency)
                and any(
                    move._l10n_do_fiscal_is_ng0226_exempt(payment_date=payment.date)
                    for payment in move.reconciled_payment_ids
                )
            ):
                # Pre-2026-09-16 E31 bill settled on or after 2026-09-16 under NG 02-2026 leaves 0.00 due.
                exempt_date = max(move.reconciled_payment_ids.mapped("date"))
                move.withholding_residual_amount_currency = move._l10n_do_fiscal_remaining_withholding_amount(
                    payment_date=exempt_date,
                    check_date=False,
                )
        return result

    def _compute_sql_residual_withholding_amount(self, table):
        native = super()._compute_sql_residual_withholding_amount(table)
        return SQL(
            "CASE WHEN %s THEN GREATEST(%s - %s, 0) ELSE %s END",
            table.l10n_do_fiscal_withholding_supported,
            table.l10n_do_fiscal_withholding_target_amount_currency,
            table.withholding_deducted_amount_currency,
            native,
        )

    def _l10n_do_fiscal_already_withheld_by_tax(self):
        """Return already-withheld tax amounts per tax_id in the bill's currency and company currency."""
        self.ensure_one()
        deducted = {}
        for line in self.line_ids.filtered(lambda item: item.display_type == "payment_term"):
            partial_fname, counterpart_fname, amount_fname = (
                ("matched_credit_ids", "credit_move_id", "credit_amount_currency")
                if line.debit
                else ("matched_debit_ids", "debit_move_id", "debit_amount_currency")
            )
            for counterpart_move, partials in (
                line[partial_fname].grouped(lambda partial, field=counterpart_fname: partial[field].move_id).items()
            ):
                ratio = sum(
                    partial[amount_fname] / counterpart_amount
                    for partial in partials
                    if (counterpart_amount := partial[counterpart_fname].amount_currency)
                )
                for wh_line in counterpart_move.line_ids.filtered("tax_line_id.is_withholding_tax"):
                    tax_id = wh_line.tax_line_id.id
                    tax_curr = wh_line.currency_id._convert(
                        from_amount=-wh_line.amount_currency * ratio,
                        to_currency=self.currency_id,
                        company=self.company_id,
                        date=counterpart_move.date,
                        round=False,
                    )
                    tax_comp = -wh_line.balance * ratio
                    prev_curr, prev_comp = deducted.get(tax_id, (0.0, 0.0))
                    deducted[tax_id] = (prev_curr + tax_curr, prev_comp + tax_comp)
        return deducted

    def _l10n_do_fiscal_net_withholding_lines(self, payment_date=None, check_date=True):
        """Compute remaining credit-note-netted withholding lines per (tax_id, account_id, analytic_distribution).

        Covers all Dominican withholding taxes using native _get_rounded_base_and_tax_lines and
        _prepare_withholding_lines_commands, subtracting posted credit notes and already-withheld amounts,
        and excluding l10n_do_exempt_ng0226 taxes when NG 02-2026 applies on payment_date.
        """
        self.ensure_one()
        if not self._l10n_do_fiscal_has_withholding() or self.state != "posted":
            return []
        if self._l10n_do_fiscal_has_professional_withholding():
            return self._l10n_do_fiscal_withholding_values(payment_date=payment_date if check_date else None)
        company = self.company_id
        currency = self.currency_id
        comp_currency = company.currency_id
        exempt_ng0226 = bool(payment_date) and self._l10n_do_fiscal_is_ng0226_exempt(payment_date=payment_date)
        documents = self | self.reversal_move_ids.filtered(lambda move: move.state == "posted")
        groups = {}
        for document in documents:
            base_lines, _tax_lines = document._get_rounded_base_and_tax_lines()
            commands = self.env["account.withholding.line"]._prepare_withholding_lines_commands(base_lines, company)
            sign = 1 if document == self else -1
            for _command, _record_id, values in commands:
                tax = self.env["account.tax"].browse(values["tax_id"])
                if exempt_ng0226 and tax.l10n_do_exempt_ng0226:
                    continue
                key = _l10n_do_fiscal_withholding_key(
                    values["tax_id"], values["account_id"], values["analytic_distribution"]
                )
                if key not in groups:
                    groups[key] = {**values, **dict.fromkeys(_WH_AMOUNT_FIELDS, 0.0)}
                for name in _WH_AMOUNT_FIELDS:
                    round_curr = comp_currency if name in ("source_base_amount", "source_tax_amount") else currency
                    groups[key][name] = round_curr.round(groups[key][name] + sign * values[name])
        deducted = self._l10n_do_fiscal_already_withheld_by_tax()
        result = []
        for values in groups.values():
            tax_curr = values["source_tax_amount_currency"]
            base_curr = values["source_base_amount_currency"]
            if currency.compare_amounts(tax_curr, 0.0) <= 0 or currency.compare_amounts(base_curr, 0.0) <= 0:
                continue
            ded_curr, ded_comp = deducted.get(values["tax_id"], (0.0, 0.0))
            if currency.compare_amounts(ded_curr, 0.0) > 0:
                take_curr = min(tax_curr, ded_curr)
                take_comp = min(values["source_tax_amount"], ded_comp)
                deducted[values["tax_id"]] = (ded_curr - take_curr, ded_comp - take_comp)
                rem_ratio = (tax_curr - take_curr) / tax_curr if tax_curr else 0.0
                values["source_tax_amount_currency"] = currency.round(tax_curr - take_curr)
                values["source_tax_amount"] = comp_currency.round(values["source_tax_amount"] - take_comp)
                values["source_base_amount_currency"] = currency.round(base_curr * rem_ratio)
                values["source_base_amount"] = comp_currency.round(values["source_base_amount"] * rem_ratio)
            if (
                currency.compare_amounts(values["source_tax_amount_currency"], 0.0) > 0
                and currency.compare_amounts(values["source_base_amount_currency"], 0.0) > 0
            ):
                result.append(values)
        return result

    def _l10n_do_fiscal_remaining_withholding_amount(self, payment_date=None, target_currency=None, check_date=True):
        """Return remaining net Dominican withholding due on payment_date, in target_currency (default bill currency)."""
        self.ensure_one()
        if (
            self._l10n_do_fiscal_has_professional_withholding()
            and self.l10n_do_fiscal_withholding_supported
            and self.currency_id.compare_amounts(self.withholding_residual_amount_currency, 0.0) <= 0
        ):
            return 0.0
        lines = self._l10n_do_fiscal_net_withholding_lines(payment_date=payment_date, check_date=check_date)
        amount = sum(line["source_tax_amount_currency"] for line in lines)
        if target_currency and target_currency != self.currency_id:
            return self.currency_id._convert(
                amount,
                target_currency,
                self.company_id,
                fields.Date.to_date(payment_date)
                if payment_date
                else (self.invoice_date or fields.Date.context_today(self)),
            )
        return self.currency_id.round(amount)

    @api.depends(
        "invoice_date",
        "fiscal_position_id",
        "l10n_do_government_entity_kind",
        "l10n_latam_document_type_id.doc_code_prefix",
        "l10n_latam_document_number",
        "commercial_partner_id.is_company",
        "commercial_partner_id.l10n_do_fiscal_tax_regime",
        "commercial_partner_id.l10n_do_default_document",
        "commercial_partner_id.l10n_do_government_entity_kind",
        "line_ids.tax_ids.l10n_do_exempt_ng0226",
        "line_ids.tax_ids.children_tax_ids.l10n_do_exempt_ng0226",
        "line_ids.tax_ids.l10n_do_exempt_state_ecf",
        "line_ids.tax_ids.children_tax_ids.l10n_do_exempt_state_ecf",
        "reversal_move_ids.state",
        "reversal_move_ids.withholding_total_amount_currency",
        "amount_residual",
        "withholding_deducted_amount_currency",
        "reconciled_payment_ids.date",
    )
    def _compute_withholding_total_amount(self):
        result = super()._compute_withholding_total_amount()
        AccountTax = self.env["account.tax"]
        for sale in self.filtered(
            lambda move: (
                move._l10n_do_fiscal_is_state_ecf_isr_exempt()
                and move.line_ids.tax_ids.flatten_taxes_hierarchy().filtered("l10n_do_exempt_state_ecf")
            )
        ):
            total = 0.0
            for line in sale.line_ids.filtered(lambda item: item.tax_ids):
                non_exempt = line.tax_ids.flatten_taxes_hierarchy().filtered(
                    lambda tax: tax.is_withholding_tax and not tax.l10n_do_exempt_state_ecf
                )
                if not non_exempt:
                    continue
                base_line = AccountTax._prepare_base_line_for_taxes_computation(
                    line,
                    tax_ids=non_exempt,
                    price_unit=line.price_unit,
                    quantity=line.quantity,
                    currency_id=sale.currency_id,
                    calculate_withholding_taxes=True,
                )
                AccountTax._add_tax_details_in_base_line(base_line, sale.company_id)
                AccountTax._round_base_lines_tax_details([base_line], sale.company_id)
                for tax_data in base_line.get("tax_details", {}).get("taxes_data", []):
                    tax = tax_data.get("tax")
                    if tax and tax.is_withholding_tax:
                        total += tax_data.get("tax_amount_currency", 0.0)
            sale.withholding_total_amount_currency = sale.currency_id.round(-total)
        for bill in self.filtered(lambda move: move._l10n_do_fiscal_has_withholding()):
            exempt_payment_date = (
                max(bill.reconciled_payment_ids.mapped("date"))
                if bill.state == "posted"
                and bill.currency_id.is_zero(bill.amount_residual)
                and bill.currency_id.is_zero(bill.withholding_deducted_amount_currency)
                and bill.reconciled_payment_ids
                else None
            )
            if bill._l10n_do_fiscal_is_ng0226_exempt(payment_date=exempt_payment_date):
                total = 0.0
                for line in bill.line_ids.filtered(lambda item: item.tax_ids):
                    non_exempt = line.tax_ids.flatten_taxes_hierarchy().filtered(
                        lambda tax: tax.is_withholding_tax and not tax.l10n_do_exempt_ng0226
                    )
                    if not non_exempt:
                        continue
                    base_line = AccountTax._prepare_base_line_for_taxes_computation(
                        line,
                        tax_ids=non_exempt,
                        price_unit=line.price_unit,
                        quantity=line.quantity,
                        currency_id=bill.currency_id,
                        calculate_withholding_taxes=True,
                    )
                    AccountTax._add_tax_details_in_base_line(base_line, bill.company_id)
                    AccountTax._round_base_lines_tax_details([base_line], bill.company_id)
                    for tax_data in base_line.get("tax_details", {}).get("taxes_data", []):
                        tax = tax_data.get("tax")
                        if tax and tax.is_withholding_tax:
                            total += tax_data.get("tax_amount_currency", 0.0)
                bill.withholding_total_amount_currency = bill.currency_id.round(-total)
            credits = bill.reversal_move_ids.filtered(lambda move: move.state == "posted")
            if credits:
                credit_total = sum(
                    credit.currency_id._convert(
                        credit.withholding_total_amount_currency,
                        bill.currency_id,
                        bill.company_id,
                        credit.invoice_date or credit.date,
                    )
                    if credit.currency_id != bill.currency_id
                    else credit.withholding_total_amount_currency
                    for credit in credits
                )
                bill.withholding_total_amount_currency = max(
                    bill.currency_id.round(bill.withholding_total_amount_currency - credit_total),
                    0.0,
                )
        return result

    def _l10n_do_fiscal_lock_withholding(self):
        """Lock these moves' bills with Dominican withholding, which payments and credit notes settle."""
        bills = self.filtered(lambda move: move._l10n_do_fiscal_has_withholding())
        for bill in bills.sorted("id"):
            if not bill.try_lock_for_update(allow_referencing=True):
                raise UserError(
                    self.env._(
                        "Another payment or credit note is being processed for this bill. Try again when it finishes."
                    )
                )
        bills.invalidate_recordset()
        bills.line_ids.invalidate_recordset()
        bills.reversal_move_ids.invalidate_recordset()

    def _l10n_do_fiscal_withholding_values(self, payment=False, payment_date=None):
        self.ensure_one()
        values = self._l10n_do_fiscal_withholding_source_values(payment_date=payment_date)
        if self.withholding_deducted_amount_currency:
            raise UserError(
                self.env._(
                    "This bill already has withholding. Review the existing payment before creating another withholding entry."
                )
            )
        for credit in self.reversal_move_ids.filtered(lambda move: move.state == "posted"):
            payable = credit.line_ids.filtered(lambda line: line.account_id.account_type == "liability_payable")
            matched = sum(
                partial.debit_amount_currency
                for partial in payable.matched_credit_ids
                if partial.credit_move_id.move_id == self
            )
            if credit.currency_id.compare_amounts(matched, credit.amount_total):
                raise UserError(self.env._("Apply the linked credit to this bill before registering withholding."))
        pending = (self.reconciled_payment_ids - payment if payment else self.reconciled_payment_ids).filtered(
            lambda record: (
                record.state in ("paid", "reconciled")
                and (
                    not record.move_id
                    or any(
                        not line.reconciled
                        for line in record.move_id.line_ids.filtered(
                            lambda item: item.account_id.account_type == "liability_payable"
                        )
                    )
                )
            )
        )
        if pending:
            raise UserError(
                self.env._("Reconcile the existing payment with this bill before registering another payment.")
            )
        return [value for value in values if not self.currency_id.is_zero(value["source_tax_amount_currency"])]

    def write(self, vals):
        if {"state", "reversed_entry_id"}.intersection(vals):
            if "reversed_entry_id" in vals and any(
                move.posted_before
                and move.reversed_entry_id._l10n_do_fiscal_has_professional_withholding()
                and move.reversed_entry_id.id != vals["reversed_entry_id"]
                for move in self
                if move.reversed_entry_id
            ):
                raise UserError(self.env._("A posted credit note cannot be unlinked from its original bill."))
            (
                self | self.reversed_entry_id | self.browse(vals.get("reversed_entry_id", []))
            )._l10n_do_fiscal_lock_withholding()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_posted_dominican_withholding_payment(self):
        self.filtered("posted_before").origin_payment_id._l10n_do_fiscal_check_posted_withholding_unchanged()

    def _post(self, soft=True):
        self.reversed_entry_id._l10n_do_fiscal_lock_withholding()
        for move in self.filtered("origin_payment_id"):
            move.origin_payment_id._l10n_do_fiscal_check_withholding()
        return super()._post(soft=soft)
