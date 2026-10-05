# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class PosSession(models.Model):
    _inherit = "pos.session"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal document family",
        readonly=True,
        copy=False,
        index=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        prepared_values = []
        default_config_id = self.default_get(["config_id"]).get("config_id")
        for vals in vals_list:
            if "l10n_do_pos_fiscal_family" in vals:
                raise AccessError(self.env._("A POS fiscal route is selected from its configuration."))
            config = self.env["pos.config"].browse(vals.get("config_id", default_config_id)).exists()
            if len(config) != 1:
                raise UserError(self.env._("Select a valid POS configuration before opening a session."))
            config.check_access("read")
            if not config.try_lock_for_update():
                raise UserError(
                    self.env._("Another POS configuration update is in progress. Retry opening the session.")
                )
            config.invalidate_recordset()
            config._l10n_do_pos_check_fiscal_route_admission(config.l10n_do_pos_fiscal_family)
            prepared_values.append(
                {
                    **vals,
                    "config_id": config.id,
                    "l10n_do_pos_fiscal_family": config.l10n_do_pos_fiscal_family or False,
                }
            )
        return super().create(prepared_values)

    def write(self, vals):
        if "l10n_do_pos_fiscal_family" in vals:
            raise UserError(self.env._("A POS session keeps the fiscal route selected when it was opened."))
        return super().write(vals)

    @api.model
    def _load_pos_data_fields(self, config):
        fields_to_load = super()._load_pos_data_fields(config)
        return [*fields_to_load, "l10n_do_pos_fiscal_family"]

    @api.model
    def _load_pos_data_models(self, config):
        models_to_load = super()._load_pos_data_models(config)
        return [*models_to_load, "l10n_latam.document.type"]

    def _create_partial_reversal_move_from_session_closing(self, order):
        self.ensure_one()
        order.ensure_one()
        if not (order.l10n_do_pos_fiscal_family == "b" and order.l10n_do_pos_fiscal_state == "assigned"):
            return super()._create_partial_reversal_move_from_session_closing(order)

        if not self.env.su:
            order.check_access("read")
            order.check_access("write")
            self.check_access("read")
            if order.account_move:
                order.account_move.check_access("read")

        number = order._l10n_do_pos_find_assigned_ncf()
        invoice = order.account_move
        if not (
            number
            and order.session_id == self
            and self.state == "closed"
            and order.state in {"paid", "done", "invoiced"}
            and order.is_singly_invoiced
            and invoice
            and invoice.state == "posted"
            and invoice.move_type == "out_invoice"
            and invoice.company_id == order.company_id == self.company_id
            and invoice.pos_order_ids == order
            and invoice.l10n_do_fiscal_ncf_number_id == number
            and number.pos_order_id == order
            and number.company_id == order.company_id
            and number.document_type_id == order.l10n_do_pos_document_type_id
            and (self.env.su or order.company_id in self.env.companies)
        ):
            raise AccessError(
                self.env._("Session accounting can use only the posted invoice for this retained B-series sale.")
            )

        if self.env.su:
            return super()._create_partial_reversal_move_from_session_closing(order)

        # The native helper already creates the reversal with sudo. Elevate only its
        # session-move lookup after validating the ordinary POS user's source access.
        return super(PosSession, self.sudo())._create_partial_reversal_move_from_session_closing(order)
