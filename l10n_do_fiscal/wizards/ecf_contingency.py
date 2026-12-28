from odoo import api, fields, models
from odoo.exceptions import AccessError


class EcfContingency(models.TransientModel):
    """Record a Tax-Unit Anchor's e-CF only date and its DGII contingency."""

    _name = "l10n_do_fiscal.ecf.contingency"
    _description = "e-CF only date and DGII contingency"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        domain="[('account_fiscal_country_id.code', '=', 'DO')]",
    )
    tax_unit_anchor_name = fields.Char(
        string="Tax Filing Unit",
        compute="_compute_tax_unit_context",
    )
    can_edit_policy = fields.Boolean(
        string="Can Edit Tax Unit Policy",
        compute="_compute_tax_unit_context",
    )
    active_contingency_id = fields.Many2one(
        "l10n_do_fiscal.contingency",
        compute="_compute_tax_unit_context",
    )
    ecf_only_from = fields.Date(
        string="e-CF only from",
        compute="_compute_recorded_values",
        store=True,
        readonly=False,
        help="From this date, B-series numbering is allowed only during a recorded DGII contingency.",
    )
    contingency_start = fields.Date(
        string="Contingency start",
        compute="_compute_recorded_values",
        store=True,
        readonly=False,
        help="Date declared in the Oficina Virtual.",
    )
    contingency_reference = fields.Char(
        string="Oficina Virtual reference",
        compute="_compute_recorded_values",
        store=True,
        readonly=False,
        help="Declaration reference from the Oficina Virtual.",
    )

    def _find_active_contingency(self, anchor_id, today):
        Contingency = self.env["l10n_do_fiscal.contingency"].sudo()
        current = Contingency.search(
            [
                ("company_id", "=", anchor_id),
                ("contingency_type", "=", "b_series_15d"),
                ("state", "=", "active"),
                ("date_start", "<=", today),
                ("date_end", ">=", today),
            ],
            order="date_start desc, id desc",
            limit=1,
        )
        if current:
            return current
        return Contingency.search(
            [
                ("company_id", "=", anchor_id),
                ("contingency_type", "=", "b_series_15d"),
                ("state", "=", "active"),
                ("date_start", ">", today),
            ],
            order="date_start asc, id asc",
            limit=1,
        )

    @api.depends("company_id")
    def _compute_tax_unit_context(self):
        is_manager = self.env.user.has_group("account.group_account_manager")
        allowed_ids = set(self.env.companies.ids)
        for wizard in self:
            company = wizard.company_id
            if not company:
                wizard.tax_unit_anchor_name = False
                wizard.can_edit_policy = False
                wizard.active_contingency_id = False
                continue
            anchor_id = company._l10n_do_tax_unit_anchor_id()
            today = company._l10n_do_fiscal_today()
            wizard.tax_unit_anchor_name = company._l10n_do_tax_unit_anchor_name()
            wizard.can_edit_policy = bool(is_manager and anchor_id in allowed_ids)
            wizard.active_contingency_id = wizard._find_active_contingency(anchor_id, today)

    @api.depends("company_id")
    def _compute_recorded_values(self):
        for wizard in self:
            company = wizard.company_id
            if not company:
                wizard.ecf_only_from = False
                wizard.contingency_start = False
                wizard.contingency_reference = False
                continue
            anchor_id = company._l10n_do_tax_unit_anchor_id()
            today = company._l10n_do_fiscal_today()
            wizard.ecf_only_from = company._l10n_do_fiscal_ecf_only_date()
            active = wizard._find_active_contingency(anchor_id, today)
            wizard.contingency_start = active.date_start if active else False
            wizard.contingency_reference = active.authority_reference if active else False

    def action_save(self):
        self.ensure_one()
        if not self.can_edit_policy:
            raise AccessError(
                self.env._(
                    "Only an Accounting Administrator with access to %(anchor)s can update this Tax Filing Unit's "
                    "e-CF cutoff or contingency.",
                    anchor=self.tax_unit_anchor_name,
                )
            )
        anchor_id = self.company_id._l10n_do_tax_unit_anchor_id()
        # The accountant who records these may lack Settings rights to write res.company directly.
        self.env["res.company"].sudo().browse(anchor_id).write({"l10n_do_fiscal_ecf_only_from": self.ecf_only_from})
        Contingency = self.env["l10n_do_fiscal.contingency"].sudo()
        today = self.company_id._l10n_do_fiscal_today()
        active = self.active_contingency_id.sudo()
        if active and (active.state != "active" or active.date_end < today):
            active = Contingency.browse()
        reference = (self.contingency_reference or "").strip()
        if self.contingency_start and reference:
            same_declaration = bool(
                active
                and (
                    self.contingency_start == active.date_start
                    or reference == (active.authority_reference or "").strip()
                )
            )
            if same_declaration:
                active.write({"date_start": self.contingency_start, "authority_reference": reference})
            else:
                Contingency.create(
                    {
                        "company_id": anchor_id,
                        "contingency_type": "b_series_15d",
                        "date_start": self.contingency_start,
                        "authority_reference": reference,
                    }
                )
        elif active:
            active.write({"state": "closed"})
        # A form button reloads its form when this window closes; an invoice's alert or refusal does not.
        if self.env.context.get("l10n_do_fiscal_reload_on_save"):
            return {"type": "ir.actions.client", "tag": "soft_reload"}
        return {"type": "ir.actions.act_window_close"}
