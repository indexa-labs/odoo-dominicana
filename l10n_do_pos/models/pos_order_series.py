# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.res_company import INCOME_TYPES
from odoo.exceptions import AccessError, UserError, ValidationError

_PROCESS_ORDER_CAPABILITY = object()
_PROCESS_ORDER_CAPABILITY_KEY = "_l10n_do_pos_process_order_capability"
_PROCESS_ORDER_SOURCE_SESSION_KEY = "_l10n_do_pos_process_order_source_session_id"
_SERIES_WRITE_CAPABILITY = object()
_SERIES_WRITE_CAPABILITY_KEY = "_l10n_do_pos_series_write_capability"


class PosOrder(models.Model):
    _inherit = "pos.order"

    l10n_do_fiscal_income_type = fields.Selection(
        INCOME_TYPES,
        string="Income type",
        compute="_compute_l10n_do_fiscal_income_type",
        store=True,
        readonly=False,
        copy=True,
    )

    @api.depends("company_id")
    def _compute_l10n_do_fiscal_income_type(self):
        for order in self:
            order.l10n_do_fiscal_income_type = order.company_id.l10n_do_fiscal_default_income_type

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        income_types = set(self.mapped("l10n_do_fiscal_income_type"))
        if len(income_types) > 1:
            raise UserError(self.env._("Invoice sales with different income types separately."))
        if income_types:
            vals["l10n_do_fiscal_income_type"] = income_types.pop()
        return vals

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal series",
        readonly=True,
        copy=False,
        index=True,
    )
    l10n_do_pos_origin_session_id = fields.Many2one(
        "pos.session",
        string="Original POS session",
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
        index=True,
        help="Kept only when Odoo's recovery moves an order to another POS session.",
    )

    def _l10n_do_pos_fiscal_series_is_unresolved(self):
        """Tell configuration routing whether this live POS order still needs a decision."""
        self.ensure_one()
        return bool(self.l10n_do_pos_fiscal_family and self.state in {"draft", "paid"})

    @api.model_create_multi
    def create(self, vals_list):
        capability = self.env.context.get(_PROCESS_ORDER_CAPABILITY_KEY)
        trusted_process = capability is _PROCESS_ORDER_CAPABILITY
        source_session_id = self.env.context.get(_PROCESS_ORDER_SOURCE_SESSION_KEY)
        prepared_values = []
        default_session_id = self.default_get(["session_id"]).get("session_id")
        for vals in vals_list:
            protected_fields = {
                "l10n_do_pos_fiscal_family",
                "l10n_do_pos_origin_session_id",
            }
            if protected_fields.intersection(vals) and not trusted_process:
                raise AccessError(self.env._("The fiscal series of the order is determined from its session."))
            values = {key: value for key, value in vals.items() if key not in protected_fields}
            session = self.env["pos.session"]
            session_id = values.get("session_id", default_session_id)
            if session_id:
                session = self._l10n_do_pos_checked_session(session_id)
                values["session_id"] = session.id
                if values.get("company_id") and values["company_id"] != session.company_id.id:
                    raise AccessError(self.env._("A POS order must belong to its session company."))
                values["company_id"] = session.company_id.id

            family = session.l10n_do_pos_fiscal_family or False
            origin_session = self.env["pos.session"]
            if trusted_process:
                source_session = self._l10n_do_pos_checked_session(source_session_id)
                if not session:
                    raise UserError(self.env._("A recovered POS order must have an active accounting session."))
                self._l10n_do_pos_check_same_series(source_session, session)
                family = source_session.l10n_do_pos_fiscal_family or False
                if source_session != session:
                    origin_session = source_session
            values["l10n_do_pos_fiscal_family"] = family
            values["l10n_do_pos_origin_session_id"] = origin_session.id or False
            prepared_values.append(values)
        orders = super().create(prepared_values)
        orders._l10n_do_pos_inherit_refund_series()
        return orders

    def _refund(self):
        refund_orders = super()._refund()
        refund_orders._l10n_do_pos_inherit_refund_series()
        return refund_orders

    def _l10n_do_pos_inherit_refund_series(self):
        for order in self:
            refund_sources = order.lines.mapped("refunded_orderline_id.order_id")
            fiscal_sources = refund_sources.filtered("l10n_do_pos_fiscal_family")
            if not fiscal_sources:
                continue
            if len(refund_sources) != 1:
                raise UserError(self.env._("You can only refund products from the same order."))
            order._l10n_do_pos_inherit_series_from(fiscal_sources)
        return True

    def write(self, vals):
        protected_fields = {
            "l10n_do_pos_fiscal_family",
            "l10n_do_pos_origin_session_id",
        }
        trusted_series_write = self.env.context.get(_SERIES_WRITE_CAPABILITY_KEY) is _SERIES_WRITE_CAPABILITY
        if (
            not trusted_series_write
            and "l10n_do_fiscal_income_type" in vals
            and any(
                order.state != "draft" and order.l10n_do_fiscal_income_type != vals["l10n_do_fiscal_income_type"]
                for order in self
            )
        ):
            raise UserError(self.env._("The income type of a paid POS sale cannot be changed."))
        if protected_fields.intersection(vals) and not trusted_series_write:
            raise UserError(self.env._("A POS order keeps its original fiscal series."))

        if "company_id" in vals and any(order.company_id.id != vals["company_id"] for order in self):
            raise AccessError(self.env._("A POS order must keep its original company."))

        if "session_id" in vals and vals["session_id"]:
            target_session = self._l10n_do_pos_checked_session(vals["session_id"])
            groups = {}
            for order in self:
                if order.company_id != target_session.company_id:
                    raise AccessError(self.env._("A POS order must belong to its session company."))
                source_session = order.l10n_do_pos_origin_session_id or order.session_id
                if source_session and source_session != target_session:
                    self._l10n_do_pos_check_same_series(source_session, target_session)
                origin_session_id = order.l10n_do_pos_origin_session_id.id or False
                if order.session_id != target_session and order.l10n_do_pos_fiscal_family and not origin_session_id:
                    origin_session_id = order.session_id.id
                groups.setdefault(origin_session_id, self.browse())
                groups[origin_session_id] |= order
            result = True
            for origin_session_id, orders in groups.items():
                group_vals = dict(vals)
                if origin_session_id:
                    group_vals["l10n_do_pos_origin_session_id"] = origin_session_id
                result = super(PosOrder, orders).write(group_vals)
            return result
        if "session_id" in vals and not vals["session_id"]:
            series_orders = self.filtered(lambda order: order.l10n_do_pos_fiscal_family and order.session_id)
            if series_orders:
                if series_orders.filtered(lambda order: order.state != "draft"):
                    raise UserError(self.env._("A paid POS sale cannot be detached from its accounting session."))
                result = True
                for order in series_orders:
                    origin_session_id = order.l10n_do_pos_origin_session_id.id or order.session_id.id
                    group_vals = {
                        **vals,
                        "l10n_do_pos_origin_session_id": origin_session_id,
                    }
                    result = super(PosOrder, order).write(group_vals)
                other_orders = self - series_orders
                if other_orders:
                    result = super(PosOrder, other_orders).write(vals)
                return result
        return super().write(vals)

    def _l10n_do_pos_inherit_series_from(self, source_order):
        """Keep a native refund on the fiscal series of its one refunded POS sale."""
        self.ensure_one()
        source_order.ensure_one()
        self.check_access("write")
        source_order.check_access("read")
        refund_sources = self.lines.mapped("refunded_orderline_id.order_id")
        if (
            not self.is_refund_or_negative()
            or source_order not in refund_sources
            or len(refund_sources) != 1
            or source_order.state not in ("paid", "done", "invoiced")
            or not source_order.l10n_do_pos_fiscal_family
        ):
            raise AccessError(self.env._("A POS return must keep the fiscal series of a single paid sale."))

        source_session = source_order.l10n_do_pos_origin_session_id or source_order.session_id
        target_session = self.session_id
        if (
            not source_session
            or not target_session
            or source_order.company_id != self.company_id
            or source_session.company_id != target_session.company_id
            or source_session.config_id != target_session.config_id
            or source_session.l10n_do_pos_fiscal_family != source_order.l10n_do_pos_fiscal_family
        ):
            raise AccessError(self.env._("A POS refund must stay within its original configuration and company."))

        values = {"l10n_do_pos_fiscal_family": source_order.l10n_do_pos_fiscal_family}
        values["l10n_do_fiscal_income_type"] = source_order.l10n_do_fiscal_income_type
        values["l10n_do_pos_origin_session_id"] = source_session.id if source_session != target_session else False
        self.with_context(**{_SERIES_WRITE_CAPABILITY_KEY: _SERIES_WRITE_CAPABILITY}).write(values)

    @api.constrains(
        "company_id",
        "session_id",
        "l10n_do_pos_fiscal_family",
        "l10n_do_pos_origin_session_id",
    )
    def _check_l10n_do_pos_fiscal_series_owner(self):
        for order in self:
            if order.session_id and order.company_id != order.session_id.company_id:
                raise AccessError(self.env._("A POS order must belong to its session company."))
            origin_session = order.l10n_do_pos_origin_session_id
            if not origin_session:
                continue
            if (
                origin_session.company_id != order.company_id
                or origin_session.l10n_do_pos_fiscal_family != order.l10n_do_pos_fiscal_family
            ):
                raise AccessError(self.env._("A POS order must keep its original fiscal series and company."))
            if order.session_id:
                self._l10n_do_pos_check_same_series(origin_session, order.session_id)

    @api.model
    def _l10n_do_pos_checked_session(self, session_id):
        session = self.env["pos.session"].browse(session_id).exists()
        if len(session) != 1:
            raise UserError(self.env._("Select a valid POS session for this order."))
        session.check_access("read")
        return session

    @api.model
    def _l10n_do_pos_check_same_series(self, original_session, recovery_session):
        if (
            not original_session
            or not recovery_session
            or original_session.config_id != recovery_session.config_id
            or original_session.company_id != recovery_session.company_id
        ):
            raise AccessError(
                self.env._("A POS order can only be recovered within its original configuration and company.")
            )

    @api.model
    def _process_order(self, order, existing_order):
        incoming = dict(order)
        incoming.pop("l10n_do_pos_fiscal_family", None)
        incoming.pop("l10n_do_pos_origin_session_id", None)
        submitted_session = self._l10n_do_pos_checked_session(incoming.get("session_id"))

        if incoming.get("company_id") and incoming["company_id"] != submitted_session.company_id.id:
            raise AccessError(self.env._("A POS order must belong to its session company."))
        if existing_order:
            existing_order.check_access("write")
            source_session = existing_order.l10n_do_pos_origin_session_id or existing_order.session_id
            self._l10n_do_pos_check_same_series(source_session, submitted_session)
        else:
            source_session = submitted_session

        family = source_session.l10n_do_pos_fiscal_family
        if family:
            self._l10n_do_pos_ensure_buyer(incoming, source_session.company_id)
            refund = bool(incoming.get("is_refund")) or any(
                len(line) > 2 and line[0] in (0, 1) and line[2].get("refunded_orderline_id")
                for line in incoming.get("lines", [])
            )
            incoming["to_invoice"] = self._l10n_do_pos_invoices(family, refund)
        capability = {
            _PROCESS_ORDER_CAPABILITY_KEY: _PROCESS_ORDER_CAPABILITY,
            _PROCESS_ORDER_SOURCE_SESSION_KEY: source_session.id,
        }
        # Odoo writes the submitted values to the existing order, so that record needs the capability too.
        return super(PosOrder, self.with_context(**capability))._process_order(
            incoming, existing_order and existing_order.with_context(**capability)
        )

    @api.model
    def _l10n_do_pos_invoices(self, family, refund):
        """Every Dominican POS sale and return is invoiced, so its invoice or credit note carries the fiscal number."""
        return bool(family)

    def _l10n_do_pos_is_return(self):
        self.ensure_one()
        return self.is_refund or bool(self.lines.refunded_orderline_id)

    @api.model
    def _l10n_do_pos_ensure_buyer(self, order, company):
        """A Dominican sale without an existing customer is the company's final consumer's."""
        partner = self.env["res.partner"].browse(order.get("partner_id") or 0).exists()
        if not partner:
            final_consumer = company.l10n_do_final_consumer_partner_id
            if not final_consumer:
                raise ValidationError(self.env._("Set up the company's final consumer before using this POS."))
            order["partner_id"] = final_consumer.id
        return order

    def update_order_partner(self, order):
        result = super().update_order_partner(order)
        session = self.env["pos.session"].browse(order.get("session_id") or 0).exists()
        if session.l10n_do_pos_fiscal_family:
            # Native code drops a deleted customer and the invoice with it; a Dominican sale keeps both.
            self._l10n_do_pos_ensure_buyer(order, session.company_id)
        return result

    def _process_saved_order(self, draft):
        self.ensure_one()
        if (
            not draft
            and self.l10n_do_pos_fiscal_family
            and not self._l10n_do_pos_is_return()
            and self.currency_id.compare_amounts(self.amount_total, 0) < 0
        ):
            raise UserError(self.env._("Use Refund from the orders list to return a sale."))
        return super()._process_saved_order(draft)

    def _generate_order_invoice(self):
        # Every path that pays an order, including a return made from the back office, invoices it here.
        if self.l10n_do_pos_fiscal_family:
            to_invoice = self._l10n_do_pos_invoices(self.l10n_do_pos_fiscal_family, self._l10n_do_pos_is_return())
            if self.to_invoice != to_invoice:
                self.to_invoice = to_invoice
        return super()._generate_order_invoice()
