# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.fields import Domain


class AccountMove(models.Model):
    _inherit = "account.move"

    def _l10n_do_pos_is_session_aggregate(self):
        self.ensure_one()
        return bool(self.pos_session_sales_id or self.pos_session_refunds_id or self.pos_session_correction_id)

    def _l10n_do_pos_is_accounting_only(self):
        """Session aggregates and their reversals only account for POS sales; the sales' invoices are fiscal."""
        self.ensure_one()
        return self._l10n_do_pos_is_session_aggregate() or bool(self.reversed_pos_order_id)

    @api.depends(
        "journal_id",
        "move_type",
        "pos_session_sales_id",
        "pos_session_refunds_id",
        "pos_session_correction_id",
        "reversed_pos_order_id",
    )
    def _compute_l10n_latam_use_documents(self):
        result = super()._compute_l10n_latam_use_documents()
        for move in self:
            if move._l10n_do_pos_is_accounting_only():
                move.l10n_latam_use_documents = False
        return result

    @api.model
    def _search_l10n_latam_use_documents(self, operator, value):
        if operator not in {"=", "!="}:
            return NotImplemented
        pos_accounting = Domain.OR(
            [
                Domain("pos_session_sales_id", "!=", False),
                Domain("pos_session_refunds_id", "!=", False),
                Domain("pos_session_correction_id", "!=", False),
                Domain("reversed_pos_order_id", "!=", False),
            ]
        )
        expected_value = bool(value) if operator == "=" else not bool(value)
        if expected_value:
            return Domain.AND(
                [
                    Domain("journal_id.l10n_latam_use_documents", "=", True),
                    Domain("move_type", "!=", "in_receipt"),
                    ~pos_accounting,
                ]
            )
        return Domain.OR(
            [
                Domain("journal_id.l10n_latam_use_documents", "=", False),
                Domain("move_type", "=", "in_receipt"),
                pos_accounting,
            ]
        )

    @api.depends(
        "l10n_latam_available_document_type_ids",
        "pos_session_sales_id",
        "pos_session_refunds_id",
        "pos_session_correction_id",
        "reversed_pos_order_id",
    )
    def _compute_l10n_latam_document_type(self):
        result = super()._compute_l10n_latam_document_type()
        for move in self:
            if move._l10n_do_pos_is_accounting_only():
                move.l10n_latam_document_type_id = False
        return result

    def _l10n_do_fiscal_numbered_on(self):
        orders = self.pos_order_ids
        if len(orders) == 1 and orders.l10n_do_pos_fiscal_family == "b":
            return orders._l10n_do_pos_sale_day()
        return super()._l10n_do_fiscal_numbered_on()

    def _l10n_do_get_ncf(self):
        if not self:
            return super()._l10n_do_get_ncf()
        self.ensure_one()
        if self._l10n_do_pos_is_session_aggregate():
            return ""
        return super()._l10n_do_get_ncf()
