# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..models.declaration import CARD_RETENTION_SOURCES
from ..tools.acquirer_csv import parse_acquirer_retention_csv
from .card_deposit_wizard import _decode_uploaded_csv, _translate_csv_error, format_csv_preview


class DgiiCardRetentionWizard(models.TransientModel):
    _name = "l10n_do_dgii_reports.card.retention.wizard"
    _description = "Confirm Card Retention (Retenciones Compañías Adquirencia / NG 06-2023)"

    declaration_id = fields.Many2one(
        "l10n_do_dgii_reports.declaration",
        required=True,
        readonly=True,
        ondelete="cascade",
    )
    company_id = fields.Many2one(
        "res.company",
        required=True,
        readonly=True,
        default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(related="declaration_id.currency_id", readonly=True)
    estimate_amount = fields.Monetary(
        related="declaration_id.card_retention_estimate_amount",
        currency_field="currency_id",
        readonly=True,
    )
    amount = fields.Monetary(
        string="Confirmed Amount",
        currency_field="currency_id",
        required=True,
        help=(
            "Total reported under «Consultas» › «Retenciones Compañías Adquirencia» "
            "in the DGII Oficina Virtual "
            "(currently governed by Norma General 06-2023)."
        ),
    )
    source = fields.Selection(
        CARD_RETENTION_SOURCES,
        required=True,
        default="ofv",
    )
    note = fields.Text()
    csv_file = fields.Binary(string="Acquirer CSV", attachment=False)
    csv_filename = fields.Char(string="CSV File Name")
    csv_preview_summary = fields.Text(string="CSV Preview", readonly=True)

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        decl_id = vals.get("declaration_id") or self.env.context.get("default_declaration_id")
        if decl_id:
            decl = self.env["l10n_do_dgii_reports.declaration"].browse(decl_id)
            if decl.exists():
                vals.setdefault("company_id", decl.company_id.id)
                if decl.card_retention_status in ("confirmed", "zero_confirmed"):
                    vals.setdefault("amount", decl.card_retention_confirmed_amount)
                    if decl.card_retention_source:
                        vals["source"] = decl.card_retention_source
                    vals.setdefault("note", decl.card_retention_note or False)
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        Declaration = self.env["l10n_do_dgii_reports.declaration"].sudo()
        for vals in vals_list:
            if vals.get("declaration_id") and not vals.get("company_id"):
                decl = Declaration.browse(vals["declaration_id"])
                if decl.exists():
                    vals["company_id"] = decl.company_id.id
        return super().create(vals_list)

    def action_preview_csv(self):
        self.ensure_one()
        decl = self.declaration_id
        if not decl or not decl.period_year or not decl.period_month:
            raise UserError(self.env._("Select a declaration with a valid period before previewing a CSV statement."))
        period = f"{decl.period_year:04d}-{int(decl.period_month):02d}"
        try:
            raw_bytes = _decode_uploaded_csv(self.env, self.csv_file)
            parsed = parse_acquirer_retention_csv(raw_bytes, period, translate=self.env._)
        except ValueError as err:
            raise ValidationError(_translate_csv_error(self.env, err)) from err

        preview = format_csv_preview(self.env, parsed, period)
        # Prefill for explicit user review only; never confirm Box 27 automatically.
        self.write(
            {
                "amount": float(parsed["in_period_retained_total"]),
                "source": "acquirer_statement",
                "note": preview,
                "csv_preview_summary": preview,
            }
        )
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Confirm Card Retention"),
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_confirm(self):
        self.ensure_one()
        return self.declaration_id.action_confirm_card_retention(
            self.amount,
            self.source,
            note=self.note,
        )
