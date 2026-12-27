from odoo import fields, models


class NcfExpiryOverride(models.TransientModel):
    """Record a documented DGII expiry extension on an active B-series NCF authorization."""

    _name = "l10n_do_fiscal.ncf.expiry.override"
    _description = "Record DGII expiry override"

    authorization_id = fields.Many2one(
        "l10n_do_fiscal.ncf.authorization",
        required=True,
        readonly=True,
    )
    company_id = fields.Many2one(
        "res.company",
        related="authorization_id.company_id",
        readonly=True,
    )
    current_valid_through = fields.Date(
        string="Current Expiry",
        related="authorization_id.effective_valid_through",
        readonly=True,
    )
    new_valid_through = fields.Date(required=True)
    authority_reference = fields.Char(string="DGII Reference", required=True)
    evidence_file = fields.Binary(string="DGII Evidence", required=True)

    def action_apply(self):
        self.ensure_one()
        self.authorization_id._l10n_do_fiscal_apply_expiry_override(
            self.new_valid_through,
            self.authority_reference,
            self.evidence_file,
        )
        return {"type": "ir.actions.act_window_close"}
