import json

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import SQL


class AccountMove(models.Model):
    _inherit = "account.move"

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

    def _l10n_do_fiscal_has_professional_withholding(self):
        self.ensure_one()
        return bool(
            self.country_code == "DO"
            and self.move_type == "in_invoice"
            and self.invoice_line_ids.tax_ids.flatten_taxes_hierarchy()._l10n_do_fiscal_professional_withholdings()
        )

    def _l10n_do_fiscal_withholding_source_values(self):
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
        if self.invoice_date < fields.Date.to_date("2026-07-01"):
            raise UserError(
                self.env._(
                    "The 15% professional-services treatment applies from July 1, 2026. Review earlier bills separately."
                )
            )
        documents = self | self.reversal_move_ids.filtered(lambda move: move.state == "posted")
        reference_taxes = self.invoice_line_ids.tax_ids.flatten_taxes_hierarchy()
        withholding_taxes = reference_taxes._l10n_do_fiscal_professional_withholdings()
        itbis = withholding_taxes.filtered(
            lambda tax: tax.l10n_do_tax_classification == "itbis_withholding_professional"
        )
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
                key = (
                    values["tax_id"],
                    values["account_id"],
                    json.dumps(values["analytic_distribution"], sort_keys=True),
                )
                if document != self and key not in groups:
                    raise UserError(
                        self.env._(
                            "The linked credit does not match the bill's withholding account and analytic allocation."
                        )
                    )
                if key not in groups:
                    groups[key] = {
                        **values,
                        **dict.fromkeys(
                            (
                                "source_base_amount_currency",
                                "source_base_amount",
                                "source_tax_amount_currency",
                                "source_tax_amount",
                            ),
                            0.0,
                        ),
                    }
                for name in (
                    "source_base_amount_currency",
                    "source_base_amount",
                    "source_tax_amount_currency",
                    "source_tax_amount",
                ):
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
        "invoice_line_ids.tax_ids.l10n_do_tax_classification",
        "invoice_line_ids.tax_ids.children_tax_ids.l10n_do_tax_classification",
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

    @api.depends("l10n_do_fiscal_withholding_target_amount_currency", "l10n_do_fiscal_withholding_supported")
    def _compute_residual_withholding_amount(self):
        result = super()._compute_residual_withholding_amount()
        for move in self:
            if move.l10n_do_fiscal_withholding_supported:
                move.withholding_residual_amount_currency = max(
                    move.l10n_do_fiscal_withholding_target_amount_currency - move.withholding_deducted_amount_currency,
                    0.0,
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

    def _l10n_do_fiscal_lock_withholding(self):
        """Lock these moves' bills with professional-services withholding, which payments and credit notes settle."""
        bills = self.filtered(lambda move: move._l10n_do_fiscal_has_professional_withholding())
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

    def _l10n_do_fiscal_withholding_values(self, payment=False):
        self.ensure_one()
        values = self._l10n_do_fiscal_withholding_source_values()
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
