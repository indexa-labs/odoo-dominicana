from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class L10nDoFiscalNcfNumber(models.Model):
    _name = "l10n_do_fiscal.ncf.number"
    _description = "B-series NCF assignment"
    _order = "id"
    _check_company_auto = True

    _namespace_number_unique = models.UniqueIndex("(issuer_rnc, document_type_id, sequence_number)")
    _origin_unique = models.UniqueIndex("(move_id)")

    authorization_id = fields.Many2one(
        "l10n_do_fiscal.ncf.authorization",
        required=True,
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
        index=True,
    )
    company_id = fields.Many2one("res.company", required=True, readonly=True, copy=False, index=True)
    issuer_rnc = fields.Char(string="Issuer RNC", required=True, readonly=True, copy=False, index=True)
    document_type_id = fields.Many2one(
        "l10n_latam.document.type",
        string="Document type",
        required=True,
        readonly=True,
        copy=False,
        ondelete="restrict",
        index=True,
    )
    sequence_number = fields.Integer(string="Sequence number", required=True, readonly=True, copy=False)
    fiscal_number = fields.Char(string="Fiscal number", required=True, readonly=True, copy=False, index=True)
    move_id = fields.Many2one(
        "account.move",
        string="Invoice",
        required=True,
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
        index=True,
    )
    state = fields.Selection(
        [("assigned", "Assigned to a posted invoice")],
        string="Disposition",
        required=True,
        default="assigned",
        readonly=True,
        copy=False,
    )
    assigned_at = fields.Datetime(
        string="Assigned on", required=True, readonly=True, copy=False, default=fields.Datetime.now
    )
    payload_json = fields.Text(string="Fiscal source payload", required=True, readonly=True, copy=False)
    source_digest = fields.Char(string="Source digest", required=True, readonly=True, copy=False, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        if vals_list:
            self.env["ir.module.module"]._l10n_do_fiscal_require_installed_modules(("l10n_do_fiscal",))
        if not (self.env.su and self.env.context.get("l10n_do_fiscal_internal_create")):
            raise AccessError(self.env._("NCF assignments can only be created by the invoice posting workflow."))
        prepared_values = [self._l10n_do_fiscal_prepare_create_values(vals) for vals in vals_list]
        return super().create(prepared_values)

    @api.model
    def _l10n_do_fiscal_prepare_create_values(self, vals):
        """Validate and retain an invoice-origin assignment before creating its row."""
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].browse(vals.get("authorization_id"))
        move = self.env["account.move"].browse(vals.get("move_id"))
        sequence_number = vals.get("sequence_number")
        if (
            not authorization.exists()
            or len(authorization) != 1
            or authorization.state not in ("active", "exhausted")
            or not move.exists()
            or len(move) != 1
            or move.state != "posted"
            or move.company_id != authorization.company_id
            or move.l10n_latam_document_type_id != authorization.document_type_id
            or move.move_type != "out_invoice"
            or not isinstance(sequence_number, int)
            or isinstance(sequence_number, bool)
            or sequence_number < authorization.sequence_start
            or sequence_number > authorization.sequence_end
            or sequence_number + 1 != authorization.next_number
            or move.l10n_latam_document_number != f"{sequence_number:08d}"
            or authorization.issuer_rnc != authorization._validated_company_rnc(authorization.company_id)
        ):
            raise ValidationError(
                self.env._("The assigned number does not match its authorization and posted invoice.")
            )
        prefix = authorization.document_type_id.doc_code_prefix
        fiscal_number = f"{prefix}{sequence_number:08d}"
        payload, digest = move._l10n_do_fiscal_source_payload(fiscal_number)
        return {
            **vals,
            "company_id": authorization.company_id.id,
            "issuer_rnc": authorization.issuer_rnc,
            "document_type_id": authorization.document_type_id.id,
            "fiscal_number": fiscal_number,
            "state": "assigned",
            "payload_json": payload,
            "source_digest": digest,
        }

    def write(self, vals):
        if vals:
            raise UserError(self.env._("The identity and fiscal content of an NCF assignment are immutable."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_unassigned(self):
        if self:
            raise UserError(
                self.env._("An assigned fiscal number cannot be deleted or returned to available capacity.")
            )
