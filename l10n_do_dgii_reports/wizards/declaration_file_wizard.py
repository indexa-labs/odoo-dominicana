# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import UserError


class DgiiDeclarationFileWizard(models.TransientModel):
    _name = "l10n_do_dgii_reports.declaration.file.wizard"
    _description = "DGII Declaration Filing Wizard"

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
    declaration_type = fields.Selection(related="declaration_id.declaration_type", readonly=True)
    mode = fields.Selection(
        [
            ("file", "Mark as Filed"),
            ("remittance", "Record Payment to DGII"),
        ],
        required=True,
        default="file",
    )
    dgii_receipt_number = fields.Char(string="DGII Receipt Number")
    filed_on = fields.Date(default=fields.Date.context_today)
    remitted_on = fields.Date(string="Paid to DGII On", default=fields.Date.context_today)
    evidence_file = fields.Binary(string="Supporting Document", attachment=False)
    evidence_filename = fields.Char(string="File Name")
    lock_tax_period = fields.Boolean(
        string="Lock Tax Period Through Month End",
        compute="_compute_lock_tax_period",
        store=True,
        readonly=False,
    )

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        decl_id = vals.get("declaration_id") or self.env.context.get("default_declaration_id")
        if decl_id:
            decl = self.env["l10n_do_dgii_reports.declaration"].browse(decl_id)
            if decl.exists():
                vals.setdefault("company_id", decl.company_id.id)
                if "lock_tax_period" in fields_list and "lock_tax_period" not in vals:
                    vals["lock_tax_period"] = decl.declaration_type == "it1"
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

    @api.depends("declaration_id", "declaration_id.declaration_type")
    def _compute_lock_tax_period(self):
        for wizard in self:
            wizard.lock_tax_period = wizard.declaration_id.declaration_type == "it1"

    def action_confirm(self):
        self.ensure_one()
        declaration = self.declaration_id
        if self.mode == "remittance":
            if not self.remitted_on:
                raise UserError(self.env._("Enter the date the payment was remitted to the DGII."))
            return declaration.action_record_remittance(
                remitted_on=self.remitted_on,
                evidence_file=self.evidence_file,
                evidence_filename=self.evidence_filename,
            )

        if not self.dgii_receipt_number or not self.dgii_receipt_number.strip():
            raise UserError(self.env._("Enter the DGII receipt number before marking this declaration as filed."))
        if not self.filed_on:
            raise UserError(self.env._("Enter the filing date."))
        return declaration._finalize_filing(
            dgii_receipt_number=self.dgii_receipt_number.strip(),
            filed_on=self.filed_on,
            evidence_file=self.evidence_file,
            evidence_filename=self.evidence_filename,
            lock_tax_period=bool(self.lock_tax_period and self.declaration_type == "it1"),
        )
