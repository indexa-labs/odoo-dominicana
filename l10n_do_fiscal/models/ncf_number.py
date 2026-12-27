from collections import defaultdict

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
    issuer_rnc = fields.Char(string="Issuer RNC", required=True, readonly=True, copy=False)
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
    fiscal_number = fields.Char(string="Fiscal number", required=True, readonly=True, copy=False)
    move_id = fields.Many2one(
        "account.move",
        string="Invoice",
        required=True,
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
    )
    state = fields.Selection(
        [("assigned", "Assigned to a posted invoice")],
        string="Status",
        required=True,
        default="assigned",
        readonly=True,
        copy=False,
    )
    assigned_at = fields.Datetime(
        string="Assigned on", required=True, readonly=True, copy=False, default=fields.Datetime.now
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.su and self.env.context.get("l10n_do_fiscal_internal_create")):
            raise AccessError(self.env._("NCF assignments can only be created by the invoice posting workflow."))
        prepared_values = [self._l10n_do_fiscal_prepare_create_values(vals) for vals in vals_list]
        numbers_by_auth = defaultdict(list)
        for vals in prepared_values:
            numbers_by_auth[vals["authorization_id"]].append(vals["sequence_number"])
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"].browse(list(numbers_by_auth))
        for authorization in authorizations:
            nums = numbers_by_auth[authorization.id]
            sorted_nums = sorted(nums)
            expected = list(range(authorization.next_number - len(nums), authorization.next_number))
            if (
                len(set(nums)) != len(nums)
                or sorted_nums != expected
                or sorted_nums[0] < authorization.starting_number
                or sorted_nums[-1] > authorization.sequence_end
            ):
                raise ValidationError(
                    self.env._("The assigned number does not match its authorization and posted invoice.")
                )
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
            or move.move_type not in ("out_invoice", "out_refund")
            or not isinstance(sequence_number, int)
            or isinstance(sequence_number, bool)
            or sequence_number < authorization.starting_number
            or sequence_number > authorization.sequence_end
            or move.l10n_latam_document_number != f"{sequence_number:08d}"
            or authorization.issuer_rnc != authorization._validated_company_rnc(authorization.company_id)
        ):
            raise ValidationError(
                self.env._("The assigned number does not match its authorization and posted invoice.")
            )
        prefix = authorization.document_type_id.doc_code_prefix
        fiscal_number = f"{prefix}{sequence_number:08d}"
        return {
            **vals,
            "company_id": authorization.company_id.id,
            "issuer_rnc": authorization.issuer_rnc,
            "document_type_id": authorization.document_type_id.id,
            "fiscal_number": fiscal_number,
            "state": "assigned",
        }

    def write(self, vals):
        if vals:
            raise UserError(self.env._("An NCF assignment cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_unassigned(self):
        if self:
            raise UserError(self.env._("An assigned fiscal number cannot be deleted or made available again."))
