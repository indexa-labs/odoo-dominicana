# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class PosSession(models.Model):
    _inherit = "pos.session"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal series",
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
                raise AccessError(
                    self.env._("The fiscal series of the point of sale is selected in its configuration.")
                )
            config = self.env["pos.config"].browse(vals.get("config_id", default_config_id)).exists()
            if len(config) != 1:
                raise UserError(self.env._("Select a valid POS configuration before opening a session."))
            config.check_access("read")
            if not config.try_lock_for_update():
                raise UserError(self.env._("Another POS configuration update is in progress. Open the session again."))
            config.invalidate_recordset()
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
            raise UserError(self.env._("A POS session keeps the fiscal series selected when it was opened."))
        return super().write(vals)

    @api.model
    def _load_pos_data_fields(self, config):
        fields_to_load = super()._load_pos_data_fields(config)
        return [*fields_to_load, "l10n_do_pos_fiscal_family"]

    @api.model
    def _load_pos_data_models(self, config):
        models_to_load = super()._load_pos_data_models(config)
        return [*models_to_load, "l10n_latam.document.type"]

    def _prepare_session_move_vals(self, orders):
        values = super()._prepare_session_move_vals(orders)
        # The session's aggregate move only accounts for sales whose invoices carry the fiscal numbers.
        if orders and self.l10n_do_pos_fiscal_family:
            if orders[0].is_refund_or_negative():
                values["pos_session_refunds_id"] = self.id
            else:
                values["pos_session_sales_id"] = self.id
            values["l10n_latam_document_type_id"] = False
        return values
