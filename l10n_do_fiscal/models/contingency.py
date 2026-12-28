from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

CONTINGENCY_TYPES = [
    ("offline_ecf_72h", "72-Hour Offline e-CF"),
    ("b_series_15d", "15-Day B-Series Contingency"),
    ("dgii_outage", "DGII Service Outage"),
]
_B_SERIES_MAX_DAYS = 15
_REPLACEMENT_WINDOW_DAYS = 30


class L10nDoFiscalContingency(models.Model):
    """Durable Tax-Unit contingency log under Decreto 587-24."""

    _name = "l10n_do_fiscal.contingency"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _description = "DGII contingency log"
    _order = "date_start desc, id desc"
    _check_company_auto = True
    _check_company_domain = models.check_company_domain_parent_of

    company_id = fields.Many2one(
        "res.company",
        required=True,
        index=True,
        ondelete="restrict",
        default=lambda self: self.env.company._l10n_do_tax_unit_company(),
    )
    contingency_type = fields.Selection(
        CONTINGENCY_TYPES,
        required=True,
        default="b_series_15d",
        tracking=True,
    )
    date_start = fields.Date(
        string="Start Date",
        required=True,
        default=lambda self: self.env.company._l10n_do_fiscal_today(),
        tracking=True,
    )
    date_end = fields.Date(
        string="End Date",
        compute="_compute_date_end",
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        tracking=True,
    )
    replacement_deadline = fields.Date(
        string="e-CF Replacement Deadline",
        compute="_compute_replacement_deadline",
        store=True,
        precompute=True,
    )
    authority_reference = fields.Char(string="DGII Reference", required=True, tracking=True)
    evidence_file = fields.Binary(string="DGII Evidence", copy=False)
    state = fields.Selection(
        [("active", "Active"), ("closed", "Closed")],
        string="Status",
        required=True,
        default="active",
        tracking=True,
        index=True,
    )
    pending_replacement_count = fields.Integer(
        string="Pending e-CF Replacements",
        compute="_compute_pending_replacement_count",
    )
    tax_unit_access_incomplete = fields.Boolean(compute="_compute_tax_unit_access_incomplete")

    @api.depends("contingency_type", "date_start")
    def _compute_date_end(self):
        for record in self:
            if not record.date_start:
                record.date_end = False
            elif record.contingency_type == "b_series_15d":
                record.date_end = record.date_start + timedelta(days=_B_SERIES_MAX_DAYS - 1)
            elif record.contingency_type == "offline_ecf_72h":
                record.date_end = record.date_start + timedelta(days=2)
            else:
                record.date_end = record.date_start

    @api.depends("contingency_type", "date_end")
    def _compute_replacement_deadline(self):
        for record in self:
            if record.contingency_type == "b_series_15d" and record.date_end:
                record.replacement_deadline = record.date_end + timedelta(days=_REPLACEMENT_WINDOW_DAYS)
            else:
                record.replacement_deadline = False

    def _l10n_do_fiscal_contingency_moves_domain(self):
        self.ensure_one()
        unit_company_ids = self.company_id._l10n_do_tax_unit_company_ids()
        return [
            ("company_id", "in", unit_company_ids),
            ("state", "=", "posted"),
            ("move_type", "in", ("out_invoice", "out_refund")),
            ("invoice_date", ">=", self.date_start),
            ("invoice_date", "<=", self.date_end),
            ("l10n_do_fiscal_ncf_number_ids.state", "=", "assigned"),
        ]

    @api.depends_context("allowed_company_ids")
    def _compute_tax_unit_access_incomplete(self):
        allowed_ids = set(self.env.companies.ids)
        for record in self:
            unit_ids = set(record.company_id._l10n_do_tax_unit_company_ids(include_archived=False))
            record.tax_unit_access_incomplete = bool(unit_ids - allowed_ids)

    def _compute_pending_replacement_count(self):
        Move = self.env["account.move"]
        for record in self:
            if record.contingency_type == "b_series_15d" and record.date_start and record.date_end:
                record.pending_replacement_count = Move.search_count(record._l10n_do_fiscal_contingency_moves_domain())
            else:
                record.pending_replacement_count = 0

    @api.depends("contingency_type", "date_start", "authority_reference")
    def _compute_display_name(self):
        labels = dict(self._fields["contingency_type"]._description_selection(self.env))
        for record in self:
            label = labels.get(record.contingency_type, record.contingency_type)
            parts = [label, record.authority_reference or ""]
            record.display_name = " · ".join(part for part in parts if part)

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            company = self.env["res.company"].browse(vals.get("company_id") or self.env.company.id)
            anchor_id = company._l10n_do_tax_unit_anchor_id()
            if not self.env.su and anchor_id not in self.env.companies.ids:
                raise AccessError(self.env._("You do not have access to the tax-unit anchor company."))
            prepared.append({**vals, "company_id": anchor_id})
        return super().create(prepared)

    def write(self, vals):
        if "company_id" in vals and vals["company_id"]:
            anchor_id = self.env["res.company"].browse(vals["company_id"])._l10n_do_tax_unit_anchor_id()
            if not self.env.su and anchor_id not in self.env.companies.ids:
                raise AccessError(self.env._("You do not have access to the tax-unit anchor company."))
            vals = {**vals, "company_id": anchor_id}
        check_dates = "date_start" in vals or "date_end" in vals
        check_type = "contingency_type" in vals
        old_state = (
            {rec.id: (rec.contingency_type, rec.date_start, rec.date_end) for rec in self}
            if (check_dates or check_type)
            else {}
        )
        result = super().write(vals)
        if check_dates or check_type:
            NcfNumber = self.env["l10n_do_fiscal.ncf.number"].sudo()
            for record in self:
                old_type, old_start, old_end = old_state[record.id]
                if not old_start or not old_end:
                    continue
                unit_ids = record.company_id._l10n_do_tax_unit_company_ids()
                if (
                    old_type == "b_series_15d"
                    and record.contingency_type != "b_series_15d"
                    and NcfNumber.search_count(
                        [
                            ("company_id", "in", unit_ids),
                            ("state", "in", ("assigned", "annulled")),
                            ("move_id.invoice_date", ">=", old_start),
                            ("move_id.invoice_date", "<=", old_end),
                        ],
                        limit=1,
                    )
                ):
                    raise UserError(
                        self.env._(
                            "Cannot change this contingency's type because B-series fiscal numbers were issued "
                            "during its window."
                        )
                    )
                if (record.date_start, record.date_end) == (old_start, old_end):
                    continue
                if NcfNumber.search_count(
                    [
                        ("company_id", "in", unit_ids),
                        ("state", "in", ("assigned", "annulled")),
                        ("move_id.invoice_date", ">=", old_start),
                        ("move_id.invoice_date", "<=", old_end),
                        "|",
                        ("move_id.invoice_date", "<", record.date_start),
                        ("move_id.invoice_date", ">", record.date_end),
                    ],
                    limit=1,
                ):
                    raise UserError(
                        self.env._(
                            "Cannot change this contingency's dates because B-series fiscal numbers were issued "
                            "during the removed days."
                        )
                    )
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_with_issued_numbers(self):
        NcfNumber = self.env["l10n_do_fiscal.ncf.number"].sudo()
        for record in self:
            unit_ids = record.company_id._l10n_do_tax_unit_company_ids()
            if NcfNumber.search_count(
                [
                    ("company_id", "in", unit_ids),
                    ("move_id.invoice_date", ">=", record.date_start),
                    ("move_id.invoice_date", "<=", record.date_end),
                    ("state", "in", ("assigned", "annulled")),
                ],
                limit=1,
            ):
                raise UserError(
                    self.env._(
                        "Cannot delete a contingency after B-series fiscal numbers were issued during its window. "
                        "Close it instead."
                    )
                )

    @api.constrains("contingency_type", "date_start", "date_end", "authority_reference")
    def _check_contingency_bounds(self):
        for record in self:
            if not (record.authority_reference or "").strip():
                raise ValidationError(self.env._("Enter the DGII reference for this contingency."))
            if record.date_start and record.date_end and record.date_end < record.date_start:
                raise ValidationError(self.env._("The contingency end date cannot precede its start date."))
            if (
                record.contingency_type == "b_series_15d"
                and record.date_start
                and record.date_end
                and (record.date_end - record.date_start).days >= _B_SERIES_MAX_DAYS
            ):
                raise ValidationError(
                    self.env._("A B-series contingency cannot exceed 15 calendar days (Decreto 587-24).")
                )

    def action_close(self):
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can close a contingency."))
        self.write({"state": "closed"})
        return True

    def action_reopen(self):
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can reopen a contingency."))
        self.write({"state": "active"})
        return True

    def action_view_pending_replacements(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Contingency B-Series Invoices"),
            "res_model": "account.move",
            "view_mode": "list,form",
            "domain": self._l10n_do_fiscal_contingency_moves_domain(),
            "context": {"create": False},
        }
