# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date

from odoo import api, fields, models
from odoo.addons.account.models.company import MONTH_SELECTION
from odoo.tools import date_utils, format_date

from ..tools.holidays import compute_due_date
from .declaration import FILING_OBLIGATIONS

OBLIGATION_ORDER = ("ir17", "606", "607", "608", "609", "it1")
_RST_NOT_DUE_TYPES = frozenset({"606", "607", "608", "it1"})
OBLIGATION_STATE_SELECTION = [
    ("not_started", "Not Started"),
    ("draft", "Draft"),
    ("ready", "Ready"),
    ("filed", "Filed"),
    ("amended", "Amended"),
]


# pylint: disable=no-wizard-in-models
class DgiiMonthlyClose(models.TransientModel):
    _name = "l10n_do_dgii_reports.monthly.close"
    _description = "DGII Monthly Close Cockpit"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        readonly=True,
        default=lambda self: self.env.company,
    )
    anchor_company_id = fields.Many2one(
        "res.company",
        string="Tax Filing Unit",
        compute="_compute_anchor_company",
    )
    period_month = fields.Selection(
        MONTH_SELECTION,
        string="Month",
        required=True,
        default=lambda self: str(self._default_period().month),
    )
    period_year = fields.Integer(
        string="Year",
        required=True,
        default=lambda self: self._default_period().year,
    )
    period_code = fields.Char(string="Period", compute="_compute_period")
    date_from = fields.Date(compute="_compute_period")
    date_to = fields.Date(compute="_compute_period")
    tax_regime = fields.Selection(
        [("ordinary", "Ordinary regime"), ("rst", "Simplified Tax Regime (RST)"), ("other", "Other regime")],
        compute="_compute_obligations",
    )

    # Day 10: IR-17 + R9C
    ir17_declaration_id = fields.Many2one("l10n_do_dgii_reports.declaration", compute="_compute_obligations")
    ir17_state = fields.Selection(OBLIGATION_STATE_SELECTION, compute="_compute_obligations")
    ir17_filing_obligation = fields.Selection(FILING_OBLIGATIONS, compute="_compute_obligations")
    ir17_due_date = fields.Date(compute="_compute_obligations")
    ir17_row_count = fields.Integer(compute="_compute_obligations")
    ir17_count_label = fields.Char(compute="_compute_obligations")

    # Day 15: 606, 607, 608, 609
    d606_declaration_id = fields.Many2one("l10n_do_dgii_reports.declaration", compute="_compute_obligations")
    d606_state = fields.Selection(OBLIGATION_STATE_SELECTION, compute="_compute_obligations")
    d606_filing_obligation = fields.Selection(FILING_OBLIGATIONS, compute="_compute_obligations")
    d606_due_date = fields.Date(compute="_compute_obligations")
    d606_row_count = fields.Integer(compute="_compute_obligations")
    d606_count_label = fields.Char(compute="_compute_obligations")

    d607_declaration_id = fields.Many2one("l10n_do_dgii_reports.declaration", compute="_compute_obligations")
    d607_state = fields.Selection(OBLIGATION_STATE_SELECTION, compute="_compute_obligations")
    d607_filing_obligation = fields.Selection(FILING_OBLIGATIONS, compute="_compute_obligations")
    d607_due_date = fields.Date(compute="_compute_obligations")
    d607_row_count = fields.Integer(compute="_compute_obligations")
    d607_count_label = fields.Char(compute="_compute_obligations")

    d608_declaration_id = fields.Many2one("l10n_do_dgii_reports.declaration", compute="_compute_obligations")
    d608_state = fields.Selection(OBLIGATION_STATE_SELECTION, compute="_compute_obligations")
    d608_filing_obligation = fields.Selection(FILING_OBLIGATIONS, compute="_compute_obligations")
    d608_due_date = fields.Date(compute="_compute_obligations")
    d608_row_count = fields.Integer(compute="_compute_obligations")
    d608_count_label = fields.Char(compute="_compute_obligations")

    d609_declaration_id = fields.Many2one("l10n_do_dgii_reports.declaration", compute="_compute_obligations")
    d609_state = fields.Selection(OBLIGATION_STATE_SELECTION, compute="_compute_obligations")
    d609_filing_obligation = fields.Selection(FILING_OBLIGATIONS, compute="_compute_obligations")
    d609_due_date = fields.Date(compute="_compute_obligations")
    d609_row_count = fields.Integer(compute="_compute_obligations")
    d609_count_label = fields.Char(compute="_compute_obligations")

    # Day 20: IT-1 + Anexo A
    it1_declaration_id = fields.Many2one("l10n_do_dgii_reports.declaration", compute="_compute_obligations")
    it1_state = fields.Selection(OBLIGATION_STATE_SELECTION, compute="_compute_obligations")
    it1_filing_obligation = fields.Selection(FILING_OBLIGATIONS, compute="_compute_obligations")
    it1_due_date = fields.Date(compute="_compute_obligations")
    it1_row_count = fields.Integer(compute="_compute_obligations")
    it1_count_label = fields.Char(compute="_compute_obligations")

    @api.depends("period_month", "period_year")
    def _compute_display_name(self):
        for cockpit in self:
            if cockpit.period_month and cockpit.period_year:
                month_date = date(cockpit.period_year, int(cockpit.period_month), 1)
                period_label = format_date(self.env, month_date, date_format="MMMM y")
                cockpit.display_name = self.env._("Monthly Close · %(period)s", period=period_label)
            else:
                cockpit.display_name = self.env._("Monthly Close")

    @api.model
    def _default_period(self):
        return date_utils.subtract(fields.Date.context_today(self), months=1)

    @api.depends("company_id")
    def _compute_anchor_company(self):
        for cockpit in self:
            anchor_id = cockpit.company_id._l10n_do_tax_unit_anchor_id() if cockpit.company_id else False
            cockpit.anchor_company_id = self.env["res.company"].browse(anchor_id) if anchor_id else False

    @api.depends("period_month", "period_year")
    def _compute_period(self):
        for cockpit in self:
            if cockpit.period_year and cockpit.period_month:
                start = date(cockpit.period_year, int(cockpit.period_month), 1)
                cockpit.date_from, cockpit.date_to = date_utils.get_month(start)
                cockpit.period_code = f"{cockpit.period_year:04d}{int(cockpit.period_month):02d}"
            else:
                cockpit.date_from = cockpit.date_to = False
                cockpit.period_code = False

    def _due_date_for(self, declaration_type):
        self.ensure_one()
        return compute_due_date(self.period_year, self.period_month, declaration_type)

    @api.depends("anchor_company_id", "period_month", "period_year")
    def _compute_obligations(self):
        Declaration = self.env["l10n_do_dgii_reports.declaration"]
        field_prefix = {
            "ir17": "ir17",
            "606": "d606",
            "607": "d607",
            "608": "d608",
            "609": "d609",
            "it1": "it1",
        }
        for cockpit in self:
            if cockpit.anchor_company_id and cockpit.date_to:
                regime = cockpit.anchor_company_id._l10n_do_tax_unit_tax_regime_for_date(cockpit.date_to)
            elif cockpit.anchor_company_id:
                regime = cockpit.anchor_company_id.l10n_do_effective_tax_regime
            else:
                regime = False
            cockpit.tax_regime = regime or False
            is_rst = regime == "rst"
            existing = {}
            if cockpit.anchor_company_id and cockpit.period_code:
                records = Declaration.search(
                    [
                        ("company_id", "=", cockpit.anchor_company_id.id),
                        ("period_code", "=", cockpit.period_code),
                    ],
                    order="revision desc, id desc",
                )
                for rec in records:
                    existing.setdefault(rec.declaration_type, rec)
            for dtype, prefix in field_prefix.items():
                decl = existing.get(dtype)
                count = decl.row_count if decl else 0
                if is_rst and dtype in _RST_NOT_DUE_TYPES and (not decl or decl.state in ("draft", "ready")):
                    obligation = "not_due"
                elif decl:
                    obligation = decl.filing_obligation
                else:
                    obligation = "required"
                cockpit[f"{prefix}_declaration_id"] = decl.id if decl else False
                cockpit[f"{prefix}_state"] = decl.state if decl else "not_started"
                cockpit[f"{prefix}_filing_obligation"] = obligation
                cockpit[f"{prefix}_due_date"] = decl.due_date if decl else cockpit._due_date_for(dtype)
                cockpit[f"{prefix}_row_count"] = count
                if dtype in ("ir17", "it1"):
                    label = self.env._("1 box") if count == 1 else self.env._("%(count)s boxes", count=count)
                else:
                    label = self.env._("1 line") if count == 1 else self.env._("%(count)s lines", count=count)
                cockpit[f"{prefix}_count_label"] = label

    def _get_or_create_declaration(self, declaration_type):
        self.ensure_one()
        anchor = self.anchor_company_id or self.company_id
        Declaration = self.env["l10n_do_dgii_reports.declaration"].with_company(anchor)
        decl = Declaration.search(
            [
                ("company_id", "=", anchor.id),
                ("period_code", "=", self.period_code),
                ("declaration_type", "=", declaration_type),
            ],
            order="revision desc, id desc",
            limit=1,
        )
        if not decl:
            decl = Declaration.create(
                {
                    "company_id": anchor.id,
                    "period_year": self.period_year,
                    "period_month": self.period_month,
                    "declaration_type": declaration_type,
                }
            )
        return decl

    def _open_declaration(self, declaration_type):
        decl = self._get_or_create_declaration(declaration_type)
        return {
            "type": "ir.actions.act_window",
            "res_model": "l10n_do_dgii_reports.declaration",
            "res_id": decl.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_open_ir17(self):
        return self._open_declaration("ir17")

    def action_open_606(self):
        return self._open_declaration("606")

    def action_open_607(self):
        return self._open_declaration("607")

    def action_open_608(self):
        return self._open_declaration("608")

    def action_open_609(self):
        return self._open_declaration("609")

    def action_open_it1(self):
        return self._open_declaration("it1")

    def action_generate_all(self):
        """Create and generate all 6 monthly obligations in statutory order (Day 10 -> 15 -> 20)."""
        self.ensure_one()
        stream_cache = {}
        for dtype in OBLIGATION_ORDER:
            decl = self._get_or_create_declaration(dtype)
            if decl.state in ("draft", "ready"):
                decl.action_generate(stream_cache=stream_cache)
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("DGII Declarations (%s)", self.period_code),
            "res_model": "l10n_do_dgii_reports.declaration",
            "view_mode": "list,form",
            "domain": [
                ("company_id", "=", (self.anchor_company_id or self.company_id).id),
                ("period_code", "=", self.period_code),
            ],
            "target": "current",
        }
