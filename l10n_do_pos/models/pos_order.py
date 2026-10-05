# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
import json
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_PROCESS_ORDER_CAPABILITY = object()
_PROCESS_ORDER_CAPABILITY_KEY = "_l10n_do_b_pos_process_order_capability"
_PROCESS_ORDER_SOURCE_SESSION_KEY = "_l10n_do_b_pos_source_session_id"
_PROCESS_ORDER_FRESH_CLOSED_SOURCE_KEY = "_l10n_do_b_pos_fresh_closed_source"
_FISCAL_STATE_CAPABILITY = object()
_FISCAL_STATE_CAPABILITY_KEY = "_l10n_do_b_pos_fiscal_state_capability"
_B_DOCUMENT_XMLIDS = ("l10n_do_fiscal.b01_ncf", "l10n_do_fiscal.b02_ncf")
_SOURCE_FIELDS = {
    "company_id",
    "partner_id",
    "config_id",
    "date_order",
    "currency_id",
    "amount_tax",
    "amount_total",
    "is_refund",
    "fiscal_position_id",
    "lines",
    "l10n_do_pos_document_type_id",
    "l10n_do_pos_fiscal_family",
    "l10n_do_fiscal_income_type",
}


class PosOrder(models.Model):
    _inherit = "pos.order"

    l10n_do_pos_document_type_id = fields.Many2one(
        "l10n_latam.document.type",
        string="B-series document type",
        readonly=True,
        copy=False,
        ondelete="restrict",
        index=True,
        help="The selected B01 or B02 document carries the buyer-purpose choice for this sale.",
    )
    l10n_do_pos_ncf_number_ids = fields.One2many(
        "l10n_do_fiscal.ncf.number",
        "pos_order_id",
        string="B-series NCF assignments",
        readonly=True,
        copy=False,
    )
    l10n_do_pos_fiscal_state = fields.Selection(
        [
            ("unissued", "Not issued"),
            ("assigned", "Assigned"),
            ("held", "Held"),
        ],
        string="B-series fiscal state",
        default="unissued",
        readonly=True,
        copy=False,
        index=True,
    )
    l10n_do_pos_fiscal_hold_reason = fields.Selection(
        [
            ("unsupported_refund", "Refund correction unsupported"),
            ("fresh_closed_session", "First received after session close"),
        ],
        readonly=True,
        copy=False,
    )
    l10n_do_pos_fiscal_number = fields.Char(
        string="B-series NCF",
        compute="_compute_l10n_do_pos_fiscal_number",
        compute_sudo=True,
    )
    l10n_do_pos_fiscal_status_message = fields.Char(
        compute="_compute_l10n_do_pos_fiscal_status_message",
    )

    @api.depends("l10n_do_pos_fiscal_state", "l10n_do_pos_fiscal_hold_reason")
    def _compute_l10n_do_pos_fiscal_status_message(self):
        for order in self:
            if order.l10n_do_pos_fiscal_state == "assigned":
                order.l10n_do_pos_fiscal_status_message = self.env._("B-series fiscal document assigned.")
            elif order.l10n_do_pos_fiscal_hold_reason == "unsupported_refund":
                order.l10n_do_pos_fiscal_status_message = self.env._(
                    "Odoo recorded this refund; B-series fiscal correction is not supported."
                )
            elif order.l10n_do_pos_fiscal_hold_reason == "fresh_closed_session":
                order.l10n_do_pos_fiscal_status_message = self.env._(
                    "This sale first reached Odoo after its source session closed; no B-series number was assigned."
                )
            elif order.l10n_do_pos_fiscal_state == "unissued":
                order.l10n_do_pos_fiscal_status_message = self.env._(
                    "No B-series number has been assigned. Confirm the fiscal status before treating this ticket as a tax document."
                )
            else:
                order.l10n_do_pos_fiscal_status_message = False

    @api.depends("l10n_do_pos_fiscal_state")
    def _compute_l10n_do_pos_fiscal_number(self):
        numbers = self.env["l10n_do_fiscal.ncf.number"].sudo().search([("pos_order_id", "in", self.ids)], order="id")
        by_order = {}
        for number in numbers:
            by_order.setdefault(number.pos_order_id.id, number.fiscal_number)
        for order in self:
            order.l10n_do_pos_fiscal_number = by_order.get(order.id, False)

    @api.model_create_multi
    def create(self, vals_list):
        trusted_process = self.env.context.get(_PROCESS_ORDER_CAPABILITY_KEY) is _PROCESS_ORDER_CAPABILITY
        prepared_values = []
        for vals in vals_list:
            values = dict(vals)
            if "l10n_do_pos_document_type_id" in values and not trusted_process:
                raise AccessError(self.env._("Select the B-series document type in the POS sale flow."))
            if {
                "l10n_do_pos_fiscal_state",
                "l10n_do_pos_fiscal_hold_reason",
            }.intersection(values):
                raise AccessError(self.env._("B-series fiscal status is set by the POS posting flow."))
            prepared_values.append(values)
        orders = super().create(prepared_values)
        for order in orders:
            document_type = order.l10n_do_pos_document_type_id
            if document_type and (
                not trusted_process
                or order.l10n_do_pos_fiscal_family != "b"
                or document_type.id not in order._l10n_do_pos_b_document_types().ids
            ):
                raise AccessError(self.env._("The selected B-series document does not match this POS route."))
        return orders

    def write(self, vals):
        trusted_process = self.env.context.get(_PROCESS_ORDER_CAPABILITY_KEY) is _PROCESS_ORDER_CAPABILITY
        trusted_fiscal_state = self.env.context.get(_FISCAL_STATE_CAPABILITY_KEY) is _FISCAL_STATE_CAPABILITY
        if vals.get("l10n_do_pos_fiscal_family") == "b" or (
            {"l10n_do_pos_fiscal_state", "l10n_do_pos_fiscal_hold_reason"}.intersection(vals)
            and any(order.l10n_do_pos_fiscal_family == "b" for order in self)
        ):
            self._l10n_do_pos_require_b_module_fence()
        if "l10n_do_pos_document_type_id" in vals and not trusted_process:
            raise AccessError(self.env._("Select the B-series document type in the POS sale flow."))
        if {
            "l10n_do_pos_fiscal_state",
            "l10n_do_pos_fiscal_hold_reason",
        }.intersection(vals) and not trusted_fiscal_state:
            raise AccessError(self.env._("B-series fiscal status is set by the POS posting flow."))

        assigned_order_ids = set(
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search([("pos_order_id", "in", self.ids)])
            .mapped("pos_order_id")
            .ids
        )
        assigned_orders = self.filtered(lambda order: order.id in assigned_order_ids)
        if assigned_orders:
            for order in assigned_orders:
                changed_fields = {
                    field_name
                    for field_name, value in vals.items()
                    if field_name in _SOURCE_FIELDS and not order._l10n_do_pos_source_value_matches(field_name, value)
                }
                if changed_fields:
                    raise UserError(
                        self.env._("A POS sale with an assigned B-series NCF cannot change its fiscal source facts.")
                    )

        orders = super().write(vals)
        for order in self:
            document_type = order.l10n_do_pos_document_type_id
            if document_type and (
                order.l10n_do_pos_fiscal_family != "b"
                or document_type.id not in order._l10n_do_pos_b_document_types().ids
            ):
                raise ValidationError(self.env._("A B-series document type requires the B-series POS route."))
        return orders

    @api.model
    def _l10n_do_pos_require_b_module_fence(self):
        return self.env["ir.module.module"]._l10n_do_fiscal_require_installed_modules(("l10n_do_fiscal", "l10n_do_pos"))

    def _l10n_do_pos_source_value_matches(self, field_name, value):
        self.ensure_one()
        if field_name == "lines":
            # Paid-order replay bypasses _process_order and updates lines through the native
            # process_saved_payments path. The line model checks source values and blocks
            # creation or deletion for an order with an assigned NCF.
            return True
        if field_name in ("amount_tax", "amount_total"):
            return self.currency_id.compare_amounts(self[field_name], value) == 0
        field = self._fields[field_name]
        if field.type == "many2one":
            if hasattr(value, "id"):
                value = value.id
            return self[field_name].id == (value or False)
        if field_name == "date_order":
            return fields.Datetime.to_datetime(self.date_order) == fields.Datetime.to_datetime(value)
        return self[field_name] == value

    @api.constrains(
        "l10n_do_pos_document_type_id",
        "l10n_do_pos_fiscal_family",
        "company_id",
    )
    def _check_l10n_do_pos_b_document_type(self):
        for order in self:
            document_type = order.l10n_do_pos_document_type_id
            if document_type and (
                order.l10n_do_pos_fiscal_family != "b"
                or document_type.id not in order._l10n_do_pos_b_document_types().ids
                or document_type.country_id.code != "DO"
                or document_type.internal_type != "invoice"
                or order.company_id.account_fiscal_country_id.code != "DO"
            ):
                raise ValidationError(self.env._("Only B01 and B02 Dominican POS documents are supported."))

    @api.model
    def _l10n_do_pos_b_document_types(self):
        return self.env["l10n_latam.document.type"].browse([self.env.ref(xmlid).id for xmlid in _B_DOCUMENT_XMLIDS])

    def _l10n_do_pos_fiscal_route_is_unresolved(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family == "b":
            if self.state == "draft":
                return True
            if self.state in {"paid", "done", "invoiced"}:
                return self.l10n_do_pos_fiscal_state != "assigned"
        return super()._l10n_do_pos_fiscal_route_is_unresolved()

    @api.model
    def _l10n_do_pos_validate_document_type(self, document_type_id):
        document_type = self.env["l10n_latam.document.type"].browse(document_type_id).exists()
        if (
            len(document_type) != 1
            or document_type.id not in self._l10n_do_pos_b_document_types().ids
            or document_type.country_id.code != "DO"
            or document_type.internal_type != "invoice"
        ):
            raise UserError(self.env._("Choose either a Dominican B01 or B02 document type."))
        document_type.check_access("read")
        return document_type

    @api.model
    def _process_order(self, order, existing_order):
        incoming = dict(order)
        for field_name in (
            "l10n_do_pos_fiscal_state",
            "l10n_do_pos_fiscal_hold_reason",
            "l10n_do_pos_fiscal_number",
            "l10n_do_pos_fiscal_status_message",
            "l10n_do_pos_ncf_number_ids",
        ):
            incoming.pop(field_name, None)

        submitted_session = self.env["pos.session"].browse(incoming.get("session_id")).exists()
        if len(submitted_session) != 1:
            raise UserError(self.env._("Select a valid POS session for the B-series sale."))
        submitted_session.check_access("read")
        source_session = submitted_session
        assigned_source = False
        if existing_order:
            existing_order.check_access("write")
            source_session = existing_order.l10n_do_pos_origin_session_id or existing_order.session_id
            if (
                source_session.config_id != submitted_session.config_id
                or source_session.company_id != submitted_session.company_id
            ):
                raise AccessError(
                    self.env._("A recovered B-series sale must use its original POS configuration and company.")
                )
            if existing_order.l10n_do_pos_fiscal_family == "b":
                assigned_source = existing_order._l10n_do_pos_find_assigned_ncf()

        document_type_id = incoming.get("l10n_do_pos_document_type_id")
        if hasattr(document_type_id, "id"):
            document_type_id = document_type_id.id
        incoming.pop("l10n_do_pos_document_type_id", None)
        family = source_session.l10n_do_pos_fiscal_family or False
        if family == "b":
            if document_type_id:
                document_type = self._l10n_do_pos_validate_document_type(document_type_id)
                if existing_order and existing_order.l10n_do_pos_document_type_id:
                    if existing_order.l10n_do_pos_document_type_id != document_type and existing_order.state != "draft":
                        raise UserError(self.env._("A paid POS sale keeps its selected B-series document type."))
                incoming["l10n_do_pos_document_type_id"] = document_type.id
            elif existing_order and existing_order.l10n_do_pos_document_type_id:
                incoming["l10n_do_pos_document_type_id"] = existing_order.l10n_do_pos_document_type_id.id
            elif incoming.get("state") in ("paid", "done", "invoiced") and not (
                incoming.get("is_refund") or incoming.get("amount_total", 0) < 0
            ):
                raise UserError(self.env._("Choose B01 or B02 before validating this B-series POS sale."))
        elif document_type_id:
            raise UserError(self.env._("A B-series document type requires a B-series POS session."))

        fresh_closed_source = bool(not existing_order and submitted_session.state in ("closing_control", "closed"))
        if assigned_source:
            # Native POS sync refreshes date_order for current_order_uuid replays. Keep the date
            # captured by the retained fiscal source rather than creating a changed origin.
            incoming["date_order"] = existing_order.date_order
        process_context = {
            _PROCESS_ORDER_CAPABILITY_KEY: _PROCESS_ORDER_CAPABILITY,
            _PROCESS_ORDER_SOURCE_SESSION_KEY: source_session.id,
            _PROCESS_ORDER_FRESH_CLOSED_SOURCE_KEY: fresh_closed_source,
            **({"current_order_uuid": False} if assigned_source else {}),
        }
        capability_order = self.with_context(**process_context)
        capability_existing_order = existing_order.with_context(**process_context) if existing_order else existing_order
        return super(PosOrder, capability_order)._process_order(incoming, capability_existing_order)

    @api.model
    def _l10n_do_fiscal_decimal(self, value):
        return format(Decimal(str(value or 0)), "f")

    def _l10n_do_fiscal_source_payload(self, fiscal_number):
        self.ensure_one()
        document_type = self.l10n_do_pos_document_type_id
        source_session = self.l10n_do_pos_origin_session_id or self.session_id
        issuer_rnc = self.env["l10n_do_fiscal.ncf.authorization"]._validated_company_rnc(self.company_id)
        account_move = self.env["account.move"]
        partner = self.partner_id.commercial_partner_id
        amount_untaxed = self.currency_id.round(sum(self.lines.mapped("price_subtotal")))
        payload = {
            "version": 1,
            "source_model": "pos.order",
            "source_id": self.id,
            "source_uuid": self.uuid,
            "fiscal_family": "b",
            "income_type": self.l10n_do_fiscal_income_type,
            "company_id": self.company_id.id,
            "issuer_rnc": issuer_rnc,
            "issuer": account_move._l10n_do_fiscal_partner_payload(self.company_id.partner_id.commercial_partner_id),
            "customer": account_move._l10n_do_fiscal_partner_payload(partner) if partner else None,
            "document_type": {
                "id": document_type.id,
                "code": document_type.code,
                "prefix": document_type.doc_code_prefix,
            },
            "fiscal_number": fiscal_number,
            "pos_reference": self.pos_reference or "",
            "original_session_id": source_session.id,
            "sale_date": fields.Date.to_string(self._l10n_do_pos_sale_date()),
            "currency": self.currency_id.name,
            "amount_untaxed": self._l10n_do_fiscal_decimal(amount_untaxed),
            "amount_tax": self._l10n_do_fiscal_decimal(self.amount_tax),
            "amount_total": self._l10n_do_fiscal_decimal(self.amount_total),
            "lines": [],
        }
        for line in self.lines.sorted("id"):
            taxes = sorted(line.tax_ids, key=lambda tax: tax.id)
            payload["lines"].append(
                {
                    "uuid": line.uuid,
                    "name": line.full_product_name or line.product_id.display_name,
                    "product_id": line.product_id.id,
                    "uom_id": line.product_uom_id.id,
                    "quantity": self._l10n_do_fiscal_decimal(line.qty),
                    "price_unit": self._l10n_do_fiscal_decimal(line.price_unit),
                    "discount": self._l10n_do_fiscal_decimal(line.discount),
                    "taxes": [
                        {
                            "id": tax.id,
                            "amount": self._l10n_do_fiscal_decimal(tax.amount),
                            "amount_type": tax.amount_type,
                            "price_include": tax.price_include,
                            "include_base_amount": tax.include_base_amount,
                        }
                        for tax in taxes
                    ],
                    "subtotal": self._l10n_do_fiscal_decimal(line.price_subtotal),
                    "total": self._l10n_do_fiscal_decimal(line.price_subtotal_incl),
                }
            )
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return serialized, hashlib.sha256(serialized.encode()).hexdigest()

    def _l10n_do_pos_sale_date(self):
        self.ensure_one()
        local_date_order = fields.Datetime.context_timestamp(self, self.date_order)
        return fields.Date.to_date(local_date_order)

    def _get_common_extra_data(self):
        self.ensure_one()
        extra_data = super()._get_common_extra_data()
        if self.l10n_do_pos_fiscal_family == "b":
            extra_data.update(
                {
                    "l10n_do_pos_fiscal_number": self.l10n_do_pos_fiscal_number or False,
                    "l10n_do_pos_fiscal_status_message": (self.l10n_do_pos_fiscal_status_message or False),
                }
            )
        return extra_data

    @api.model
    def _load_pos_data_read(self, records, config):
        # Native pos.order keeps _load_pos_data_fields empty to preserve the complete
        # order shape. Add only the fiscal values the receipt and later order reload need.
        result = super()._load_pos_data_read(records, config)
        if not result:
            return result
        extra_fields = (
            "l10n_do_pos_document_type_id",
            "l10n_do_pos_fiscal_family",
            "l10n_do_pos_fiscal_number",
            "l10n_do_pos_fiscal_state",
            "l10n_do_pos_fiscal_status_message",
        )
        extra_by_id = {values["id"]: values for values in records.read(list(extra_fields), load=False)}
        for values in result:
            values.update(extra_by_id.get(values["id"], {}))
        return result

    def _l10n_do_pos_find_assigned_ncf(self):
        self.ensure_one()
        numbers = self.env["l10n_do_fiscal.ncf.number"].sudo().search([("pos_order_id", "=", self.id)], limit=2)
        if len(numbers) > 1:
            raise ValidationError(
                self.env._("This POS sale has multiple B-series assignments. Ask a fiscal administrator to review it.")
            )
        if not numbers:
            return numbers

        number = numbers
        expected_payload, expected_digest = self._l10n_do_fiscal_source_payload(number.fiscal_number)
        if (
            hashlib.sha256(number.payload_json.encode()).hexdigest() != number.source_digest
            or number.source_digest != expected_digest
            or number.payload_json != expected_payload
            or number.pos_order_id != self
            or number.company_id != self.company_id
            or number.document_type_id != self.l10n_do_pos_document_type_id
            or number.authorization_id.company_id != self.company_id
            or number.authorization_id.document_type_id != number.document_type_id
            or number.authorization_id.issuer_rnc != number.issuer_rnc
            or number.issuer_rnc != number.authorization_id._validated_company_rnc(self.company_id)
            or number.state != "assigned"
            or number.fiscal_number != f"{number.document_type_id.doc_code_prefix}{number.sequence_number:08d}"
        ):
            raise ValidationError(self.env._("The saved B-series snapshot failed its POS source integrity check."))
        return number

    def _l10n_do_pos_check_issue_access(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and not self.env.user.has_group("point_of_sale.group_pos_user"):
            raise AccessError(self.env._("You cannot assign a B-series number to this POS sale."))
        if self.company_id.account_fiscal_country_id.code != "DO":
            raise UserError(self.env._("B-series POS issuance is available only for a Dominican company."))

    def _l10n_do_pos_set_fiscal_status(self, state, hold_reason=False):
        self._l10n_do_pos_require_b_module_fence()
        return self.with_context(**{_FISCAL_STATE_CAPABILITY_KEY: _FISCAL_STATE_CAPABILITY}).write(
            {
                "l10n_do_pos_fiscal_state": state,
                "l10n_do_pos_fiscal_hold_reason": hold_reason,
            }
        )

    def _l10n_do_pos_issue_b_number(self):
        self.ensure_one()
        self._l10n_do_pos_check_issue_access()
        self._l10n_do_pos_require_b_module_fence()
        if not self.try_lock_for_update():
            raise UserError(self.env._("Another POS fiscalization attempt is in progress. Retry after it finishes."))
        self.invalidate_recordset()
        existing = self._l10n_do_pos_find_assigned_ncf()
        if existing:
            self._l10n_do_pos_set_fiscal_status("assigned")
            return existing

        if self.l10n_do_pos_fiscal_state == "held":
            return self.env["l10n_do_fiscal.ncf.number"]
        if self.is_refund_or_negative():
            self._l10n_do_pos_set_fiscal_status("held", "unsupported_refund")
            return self.env["l10n_do_fiscal.ncf.number"]
        if self.env.context.get(_PROCESS_ORDER_CAPABILITY_KEY) is _PROCESS_ORDER_CAPABILITY and (
            self.env.context.get(_PROCESS_ORDER_FRESH_CLOSED_SOURCE_KEY)
        ):
            self._l10n_do_pos_set_fiscal_status("held", "fresh_closed_session")
            return self.env["l10n_do_fiscal.ncf.number"]
        if self.state not in ("paid", "done", "invoiced"):
            raise UserError(self.env._("A B-series number is assigned only after a POS sale is paid."))

        document_type = self._l10n_do_pos_validate_document_type(self.l10n_do_pos_document_type_id.id)
        self.partner_id._l10n_do_fiscal_check_buyer_policy(
            document_type,
            self.currency_id,
            self.currency_id.round(sum(self.lines.mapped("price_subtotal"))),
        )
        authorization_model = self.env["l10n_do_fiscal.ncf.authorization"]
        reservation = authorization_model._l10n_do_fiscal_reserve_next_number(
            self.company_id,
            document_type,
            self._l10n_do_pos_sale_date(),
        )
        number = (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .with_context(l10n_do_fiscal_internal_create=True)
            .create(
                {
                    "authorization_id": reservation["authorization_id"],
                    "pos_order_id": self.id,
                    "sequence_number": reservation["sequence_number"],
                }
            )
        )
        self._l10n_do_pos_set_fiscal_status("assigned")
        return number

    def _l10n_do_pos_issue_fiscal_document(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family == "b":
            self._l10n_do_pos_issue_b_number()
            return
        return super()._l10n_do_pos_issue_fiscal_document()

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        b_orders = self.filtered(lambda order: order.l10n_do_pos_fiscal_family == "b")
        if not b_orders:
            return vals
        if len(self) != 1 or len(b_orders) != 1:
            raise UserError(self.env._("Invoice B-series POS sales one at a time to preserve each original NCF."))
        number = b_orders._l10n_do_pos_find_assigned_ncf()
        if not number:
            raise UserError(self.env._("Assign the B-series document before creating a customer invoice."))
        vals.update(
            {
                "l10n_latam_document_type_id": number.document_type_id.id,
                "l10n_latam_document_number": f"{number.sequence_number:08d}",
                "invoice_date": b_orders._l10n_do_pos_sale_date(),
            }
        )
        return vals

    def _generate_pos_order_invoice(self):
        if any(order.l10n_do_pos_fiscal_family == "b" for order in self) and len(self) != 1:
            raise UserError(self.env._("Invoice B-series POS sales one at a time to preserve each original NCF."))
        return super()._generate_pos_order_invoice()
