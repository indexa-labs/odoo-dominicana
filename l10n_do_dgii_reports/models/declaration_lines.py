# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.account_move import CANCELLATION_TYPES
from odoo.exceptions import UserError
from odoo.tools import float_repr


class DgiiDeclarationLineGuardMixin(models.AbstractModel):
    _name = "l10n_do_dgii_reports.line.guard.mixin"
    _description = "DGII Declaration Line Guard Mixin"

    _allow_inline_amount_edit = False

    def _is_internal_write(self):
        return bool(self.env.su and self.env.context.get("l10n_do_dgii_internal_write"))

    def _check_declarations_mutable(self, declarations):
        declarations = declarations.exists()
        if not declarations:
            return
        declarations._check_anchor_write_access()
        for decl in declarations:
            if decl.state in ("filed", "amended"):
                raise UserError(self.env._("Filed or amended declarations cannot be modified."))

    @api.model_create_multi
    def create(self, vals_list):
        is_internal = self._is_internal_write()
        if not is_internal:
            decl_ids = {vals["declaration_id"] for vals in vals_list if vals.get("declaration_id")}
            if decl_ids:
                self._check_declarations_mutable(self.env["l10n_do_dgii_reports.declaration"].browse(sorted(decl_ids)))
        records = super().create(vals_list)
        if not is_internal:
            self._check_declarations_mutable(records.mapped("declaration_id"))
        return records

    def write(self, vals):
        if self._is_internal_write():
            return super().write(vals)
        target_decls = self.mapped("declaration_id")
        if vals.get("declaration_id"):
            target_decls |= self.env["l10n_do_dgii_reports.declaration"].browse(vals["declaration_id"])
        self._check_declarations_mutable(target_decls)
        if not self._allow_inline_amount_edit:
            raise UserError(self.env._("Generated declaration lines cannot be edited directly."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_guard_declaration(self):
        if self._is_internal_write():
            return
        self._check_declarations_mutable(self.mapped("declaration_id"))


class DgiiDeclarationLine606(models.Model):
    _name = "l10n_do_dgii_reports.line_606"
    _inherit = ["l10n_do_dgii_reports.line.guard.mixin"]
    _description = "DGII Format 606 Declaration Line"
    _order = "sequence, id"

    sequence = fields.Integer(default=10)
    declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="declaration_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="declaration_id.currency_id")
    source_company_id = fields.Many2one("res.company", string="Branch", ondelete="set null", index=True)
    move_id = fields.Many2one("account.move", string="Document", ondelete="set null", index=True)
    partner_id = fields.Many2one("res.partner", string="Supplier", ondelete="set null")
    tax_id = fields.Char(string="RNC or Cedula")
    id_type = fields.Char(string="ID Type")
    purchase_type = fields.Char(string="Purchase Category")
    ncf = fields.Char(string="NCF")
    modified_ncf = fields.Char(string="Modified NCF")
    invoice_date = fields.Date()
    payment_date = fields.Date()
    service_amount = fields.Monetary(string="Services Amount", currency_field="currency_id")
    good_amount = fields.Monetary(string="Goods Amount", currency_field="currency_id")
    total_amount = fields.Monetary(currency_field="currency_id")
    itbis_invoiced = fields.Monetary(string="ITBIS Invoiced", currency_field="currency_id")
    itbis_withheld = fields.Monetary(string="ITBIS Withheld", currency_field="currency_id")
    itbis_proportionality = fields.Monetary(string="ITBIS Proportionality", currency_field="currency_id")
    itbis_cost = fields.Monetary(string="ITBIS Cost", currency_field="currency_id")
    itbis_advance = fields.Monetary(string="ITBIS Advance", currency_field="currency_id")
    itbis_perceived = fields.Monetary(string="ITBIS Perceived", currency_field="currency_id")
    isr_type = fields.Char(string="ISR Type")
    isr_withheld = fields.Monetary(string="ISR Withheld", currency_field="currency_id")
    isr_perceived = fields.Monetary(string="ISR Perceived", currency_field="currency_id")
    isc_amount = fields.Monetary(string="ISC", currency_field="currency_id")
    other_tax_amount = fields.Monetary(string="Other Taxes", currency_field="currency_id")
    legal_tip_amount = fields.Monetary(string="Legal Tip", currency_field="currency_id")
    payment_form = fields.Char()
    is_resend = fields.Boolean(string="Later-Month Withholding Resend")
    is_foreign_voucher = fields.Boolean(string="Foreign Voucher (B17/E47)")


class DgiiDeclarationLine607(models.Model):
    _name = "l10n_do_dgii_reports.line_607"
    _inherit = ["l10n_do_dgii_reports.line.guard.mixin"]
    _description = "DGII Format 607 Declaration Line"
    _order = "sequence, id"

    sequence = fields.Integer(default=10)
    declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="declaration_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="declaration_id.currency_id")
    source_company_id = fields.Many2one("res.company", string="Branch", ondelete="set null", index=True)
    move_id = fields.Many2one("account.move", string="Document", ondelete="set null", index=True)
    partner_id = fields.Many2one("res.partner", string="Customer", ondelete="set null")
    buyer_id = fields.Char(string="Buyer ID")
    id_type = fields.Char(string="ID Type")
    ncf = fields.Char(string="NCF")
    modified_ncf = fields.Char(string="Modified NCF")
    income_type = fields.Char()
    invoice_date = fields.Date()
    withholding_date = fields.Date()
    untaxed_amount = fields.Monetary(currency_field="currency_id")
    itbis_amount = fields.Monetary(string="ITBIS Invoiced", currency_field="currency_id")
    itbis_withheld = fields.Monetary(string="ITBIS Withheld", currency_field="currency_id")
    itbis_perceived = fields.Monetary(string="ITBIS Perceived", currency_field="currency_id")
    isr_withheld = fields.Monetary(string="ISR Withheld", currency_field="currency_id")
    isr_perceived = fields.Monetary(string="ISR Perceived", currency_field="currency_id")
    isc_amount = fields.Monetary(string="ISC", currency_field="currency_id")
    other_tax_amount = fields.Monetary(string="Other Taxes", currency_field="currency_id")
    legal_tip_amount = fields.Monetary(string="Legal Tip", currency_field="currency_id")
    cash_amount = fields.Monetary(string="Cash", currency_field="currency_id")
    bank_amount = fields.Monetary(string="Bank Transfer", currency_field="currency_id")
    card_amount = fields.Monetary(string="Card", currency_field="currency_id")
    credit_amount = fields.Monetary(string="Credit", currency_field="currency_id")
    gift_amount = fields.Monetary(string="Gift Voucher", currency_field="currency_id")
    barter_amount = fields.Monetary(string="Barter", currency_field="currency_id")
    other_amount = fields.Monetary(string="Other Forms", currency_field="currency_id")
    is_resend = fields.Boolean(string="Later-Month Withholding Resend")


class DgiiDeclarationLine608(models.Model):
    _name = "l10n_do_dgii_reports.line_608"
    _inherit = ["l10n_do_dgii_reports.line.guard.mixin"]
    _description = "DGII Format 608 Declaration Line"
    _order = "sequence, id"

    sequence = fields.Integer(default=10)
    declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="declaration_id.company_id", store=True, index=True)
    source_company_id = fields.Many2one("res.company", string="Branch", ondelete="set null", index=True)
    ncf_number_id = fields.Many2one("l10n_do_fiscal.ncf.number", string="NCF Record", ondelete="set null")
    move_id = fields.Many2one("account.move", string="Document", ondelete="set null")
    ncf = fields.Char(string="NCF")
    annulled_on = fields.Date(string="Void Date")
    annulment_reason = fields.Selection(CANCELLATION_TYPES, string="Void Reason")


class DgiiDeclarationLine609(models.Model):
    _name = "l10n_do_dgii_reports.line_609"
    _inherit = ["l10n_do_dgii_reports.line.guard.mixin"]
    _description = "DGII Format 609 Declaration Line"
    _order = "sequence, id"

    sequence = fields.Integer(default=10)
    declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="declaration_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="declaration_id.currency_id")
    source_company_id = fields.Many2one("res.company", string="Branch", ondelete="set null", index=True)
    move_id = fields.Many2one("account.move", string="Document", ondelete="set null", index=True)
    partner_id = fields.Many2one("res.partner", string="Foreign Supplier", ondelete="set null")
    partner_name = fields.Char(string="Supplier Name")
    tax_id_type = fields.Char(string="Tax ID Type")
    tax_id = fields.Char(string="Foreign Tax ID")
    country_code = fields.Char()
    service_type = fields.Char()
    service_detail = fields.Char()
    is_related_party = fields.Boolean(string="Related Party")
    document_number = fields.Char(string="Foreign Document Number")
    invoice_date = fields.Date(string="Document Date")
    untaxed_amount = fields.Monetary(string="Invoiced Amount", currency_field="currency_id")
    withholding_date = fields.Date()
    presumed_income = fields.Monetary(currency_field="currency_id")
    isr_withheld = fields.Monetary(string="ISR Withheld", currency_field="currency_id")


class DgiiDeclarationReturnLine(models.Model):
    _name = "l10n_do_dgii_reports.return_line"
    _inherit = ["l10n_do_dgii_reports.line.guard.mixin"]
    _description = "DGII Tax Return Box Line"
    _order = "sequence, id"

    _allow_inline_amount_edit = True

    sequence = fields.Integer(default=10)
    declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="declaration_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="declaration_id.currency_id")
    report_code = fields.Char(string="Schedule")
    schedule_label = fields.Char(compute="_compute_box_display")
    box_number = fields.Char(compute="_compute_box_display")
    section_name = fields.Char(string="Section")
    code = fields.Char(string="Box Code", index=True)
    name = fields.Char(string="Description")
    report_line_id = fields.Many2one("account.report.line", ondelete="set null")
    expression_id = fields.Many2one("account.report.expression", ondelete="set null")
    engine = fields.Char()
    is_editable = fields.Boolean(string="Editable")
    quantity = fields.Integer()
    amount = fields.Monetary(currency_field="currency_id")
    ratio_value = fields.Float(digits=(16, 6))
    copy_amount = fields.Char(string="Copy Value", compute="_compute_copy_amount")

    @api.depends("code", "report_code")
    def _compute_box_display(self):
        for line in self:
            code = (line.code or "").strip()
            report_code = (line.report_code or "").strip().lower()
            if code.startswith("ANEXO_A_"):
                schedule = "Anexo A"
                raw_box = code.removeprefix("ANEXO_A_")
            elif code.startswith("IT1_"):
                schedule = "IT-1"
                raw_box = code.removeprefix("IT1_")
            elif code.startswith("R9C_"):
                schedule = "R9C"
                raw_box = code.removeprefix("R9C_")
            elif code.startswith("IR17_25_"):
                schedule = "IR-17"
                raw_box = code.removeprefix("IR17_25_")
            elif code.startswith("IR17_"):
                schedule = "IR-17"
                raw_box = code.removeprefix("IR17_")
            else:
                schedule = line.report_code or ""
                if "anexo" in report_code:
                    schedule = "Anexo A"
                elif "it1" in report_code or "it-1" in report_code:
                    schedule = "IT-1"
                elif "r9c" in report_code:
                    schedule = "R9C"
                elif "ir17" in report_code or "ir-17" in report_code:
                    schedule = "IR-17"
                raw_box = code
            if raw_box.endswith("IR9_BASE"):
                box_num = "IR-9"
            elif raw_box.isdigit():
                box_num = str(int(raw_box))
            else:
                box_num = raw_box
            line.schedule_label = schedule
            line.box_number = box_num

    @api.depends("code", "amount", "ratio_value")
    def _compute_copy_amount(self):
        for line in self:
            if line.code == "ANEXO_A_54":
                line.copy_amount = f"{line.ratio_value or 0.0:.6f}"
            else:
                line.copy_amount = float_repr(line.amount or 0.0, 2)

    def write(self, vals):
        if self._is_internal_write():
            return super().write(vals)
        for line in self:
            if line.declaration_id.state in ("filed", "amended"):
                raise UserError(self.env._("Filed or amended declarations cannot be modified."))
            if set(vals) - {"amount"}:
                raise UserError(self.env._("Only manual adjustment box amounts can be edited inline."))
            if "amount" in vals and line.code == "ANEXO_A_27":
                raise UserError(self.env._("Use card retention confirmation to update Anexo A Box 27."))
            if "amount" in vals and not line.is_editable:
                raise UserError(self.env._("Only manual adjustment boxes can be edited inline."))
        result = super().write(vals)
        if "amount" in vals:
            ExternalValue = self.env["account.report.external.value"]
            declarations_to_refresh = self.env["l10n_do_dgii_reports.declaration"]
            for line in self.filtered(lambda rec: rec.is_editable and rec.expression_id):
                decl = line.declaration_id
                existing = ExternalValue.search(
                    [
                        ("company_id", "=", decl.company_id.id),
                        ("target_report_expression_id", "=", line.expression_id.id),
                        ("date", "=", decl.date_to),
                    ],
                    limit=1,
                )
                if existing:
                    existing.write({"value": line.amount})
                else:
                    ExternalValue.create(
                        {
                            "name": line.code or line.name or "Manual adjustment",
                            "value": line.amount,
                            "date": decl.date_to,
                            "company_id": decl.company_id.id,
                            "target_report_expression_id": line.expression_id.id,
                        }
                    )
                declarations_to_refresh |= decl
            if declarations_to_refresh:
                declarations_to_refresh._refresh_return_evaluation()
        return result


class DgiiDeclarationWithholdingSummary(models.Model):
    _name = "l10n_do_dgii_reports.withholding_summary"
    _inherit = ["l10n_do_dgii_reports.line.guard.mixin"]
    _description = "DGII Supplier Withholding Summary (Art. 77)"
    _order = "partner_name, id"

    declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="declaration_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="declaration_id.currency_id")
    partner_id = fields.Many2one("res.partner", string="Supplier", ondelete="set null", index=True)
    partner_name = fields.Char(string="Supplier Name")
    partner_tax_id = fields.Char(string="RNC or Cedula")
    partner_address = fields.Char(string="Legal Domicile", compute="_compute_partner_address")
    has_partner_address = fields.Boolean(compute="_compute_partner_address")
    document_count = fields.Integer(string="Documents")
    document_rows = fields.Json(string="Document Breakdown", readonly=True)
    base_amount = fields.Monetary(string="Taxable Base", currency_field="currency_id")
    total_paid_amount = fields.Monetary(string="Total Paid", currency_field="currency_id")
    itbis_base_amount = fields.Monetary(string="ITBIS Withholding Base", currency_field="currency_id")
    isr_base_amount = fields.Monetary(string="ISR Withholding Base", currency_field="currency_id")
    itbis_withheld = fields.Monetary(string="ITBIS Withheld", currency_field="currency_id")
    isr_withheld = fields.Monetary(string="ISR Withheld", currency_field="currency_id")
    total_withheld = fields.Monetary(currency_field="currency_id")
    remitted_on = fields.Date(related="declaration_id.remitted_on")
    itbis_remitted_on = fields.Date(string="ITBIS Paid to DGII On")
    pooled_ir17_total = fields.Monetary(string="Pooled IR-17 Remittance", currency_field="currency_id")
    pooled_itbis_total = fields.Monetary(string="Pooled IT-1 Withholding Remittance", currency_field="currency_id")
    provisional_reasons = fields.Char(compute="_compute_is_provisional")
    is_provisional = fields.Boolean(string="Provisional", compute="_compute_is_provisional")
    certificate_state = fields.Selection(
        [("provisional", "Provisional"), ("official", "Official")],
        string="Certificate",
        compute="_compute_is_provisional",
    )

    @api.depends(
        "partner_id.street", "partner_id.street2", "partner_id.city", "partner_id.state_id", "partner_id.country_id"
    )
    def _compute_partner_address(self):
        for summary in self:
            partner = summary.partner_id
            parts = [
                part.strip()
                for part in (
                    partner.street,
                    partner.street2,
                    partner.city,
                    partner.state_id.name if partner.state_id else "",
                    partner.country_id.name if partner.country_id else "",
                )
                if part and part.strip()
            ]
            summary.partner_address = ", ".join(parts)
            summary.has_partner_address = bool(
                (partner.street or "").strip() or (partner.street2 or "").strip() or (partner.city or "").strip()
            )

    @api.depends("remitted_on", "itbis_remitted_on", "itbis_withheld", "isr_withheld", "has_partner_address")
    def _compute_is_provisional(self):
        for summary in self:
            currency = summary.currency_id or summary.company_id.currency_id
            has_isr = (
                bool(currency.compare_amounts(summary.isr_withheld or 0.0, 0.0) > 0)
                if currency
                else bool(summary.isr_withheld)
            )
            has_itbis = (
                bool(currency.compare_amounts(summary.itbis_withheld or 0.0, 0.0) > 0)
                if currency
                else bool(summary.itbis_withheld)
            )
            reasons = []
            if not summary.has_partner_address:
                reasons.append(self.env._("Missing supplier legal domicile"))
            if has_isr and not summary.remitted_on:
                reasons.append(self.env._("IR-17 payment date not recorded"))
            if has_itbis and not summary.itbis_remitted_on:
                reasons.append(self.env._("IT-1 payment date not recorded"))
            if not has_isr and not has_itbis and not summary.remitted_on:
                reasons.append(self.env._("DGII payment date not recorded"))
            provisional = bool(reasons)
            summary.provisional_reasons = "; ".join(reasons) if reasons else False
            summary.is_provisional = provisional
            summary.certificate_state = "provisional" if provisional else "official"

    def _has_recorded_paid_amounts(self):
        self.ensure_one()
        return any("paid_amount" in row and row.get("paid_amount") is not None for row in (self.document_rows or ()))

    def _get_certificate_document_rows(self):
        self.ensure_one()
        rows = self.document_rows or []
        return sorted(rows, key=lambda row: (row.get("payment_date") or "", row.get("ncf") or ""))
