# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class L10nDoFiscalNcfNumber(models.Model):
    _inherit = "l10n_do_fiscal.ncf.number"

    _pos_origin_unique = models.UniqueIndex("(pos_order_id)")
    _origin_exactly_one = models.Constraint(
        "CHECK ((move_id IS NOT NULL) <> (pos_order_id IS NOT NULL))",
        "An NCF assignment must have exactly one invoice or POS order origin.",
    )

    move_id = fields.Many2one(required=False)
    pos_order_id = fields.Many2one(
        "pos.order",
        string="POS sale",
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
        index=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get("pos_order_id") for vals in vals_list):
            self.env["ir.module.module"]._l10n_do_fiscal_require_installed_modules(("l10n_do_fiscal", "l10n_do_pos"))
        return super().create(vals_list)

    @api.model
    def _l10n_do_fiscal_prepare_create_values(self, vals):
        if not vals.get("pos_order_id"):
            return super()._l10n_do_fiscal_prepare_create_values(vals)
        if vals.get("move_id"):
            raise ValidationError(self.env._("A B-series assignment cannot link both an invoice and a POS sale."))

        authorization = self.env["l10n_do_fiscal.ncf.authorization"].browse(vals.get("authorization_id"))
        order = self.env["pos.order"].browse(vals["pos_order_id"]).exists()
        sequence_number = vals.get("sequence_number")
        if (
            len(authorization) != 1
            or authorization.state not in ("active", "exhausted")
            or len(order) != 1
            or order.state not in ("paid", "done", "invoiced")
            or order.is_refund_or_negative()
            or order.l10n_do_pos_fiscal_family != "b"
            or order.l10n_do_pos_document_type_id != authorization.document_type_id
            or order.company_id != authorization.company_id
            or not isinstance(sequence_number, int)
            or isinstance(sequence_number, bool)
            or sequence_number < authorization.sequence_start
            or sequence_number > authorization.sequence_end
            or sequence_number + 1 != authorization.next_number
            or not authorization._current_database_uuid()
            or authorization.owner_database_uuid != authorization._current_database_uuid()
            or authorization.issuer_rnc != authorization._validated_company_rnc(authorization.company_id)
        ):
            raise ValidationError(self.env._("The assigned number does not match its authorization and paid POS sale."))

        fiscal_number = f"{authorization.document_type_id.doc_code_prefix}{sequence_number:08d}"
        payload, digest = order._l10n_do_fiscal_source_payload(fiscal_number)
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
