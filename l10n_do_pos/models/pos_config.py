# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import UserError


class PosConfig(models.Model):
    _inherit = "pos.config"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal document family",
        copy=False,
    )
    l10n_do_pos_fiscal_route_available = fields.Boolean(compute="_compute_l10n_do_pos_fiscal_route_available")

    @api.depends("company_id.account_fiscal_country_id")
    def _compute_l10n_do_pos_fiscal_route_available(self):
        for config in self:
            config.l10n_do_pos_fiscal_route_available = config.company_id.account_fiscal_country_id.code == "DO"

    def _get_forbidden_change_fields(self):
        return [*super()._get_forbidden_change_fields(), "l10n_do_pos_fiscal_family"]

    def _l10n_do_pos_check_fiscal_route_admission(self, family):
        """Let the selected family fence its native module lifecycle."""
        self.ensure_one()
        if family == "b":
            self.env["ir.module.module"]._l10n_do_fiscal_require_installed_modules(("l10n_do_fiscal", "l10n_do_pos"))

    def _l10n_do_pos_unresolved_order_domain(self):
        """Return native POS states that still own an unresolved fiscal sale."""
        return [
            ("l10n_do_pos_fiscal_family", "!=", False),
            ("state", "in", ("draft", "paid", "done", "invoiced")),
            "|",
            ("config_id", "=", self.id),
            ("l10n_do_pos_origin_session_id.config_id", "=", self.id),
        ]

    def write(self, vals):
        if "l10n_do_pos_fiscal_family" in vals:
            self.check_access("write")
            for config in self.sorted("id"):
                if not config.try_lock_for_update():
                    raise UserError(
                        self.env._("Another POS configuration update is in progress. Retry after it finishes.")
                    )
                config.invalidate_recordset()
                new_family = vals["l10n_do_pos_fiscal_family"] or False
                if new_family == config.l10n_do_pos_fiscal_family:
                    continue
                config._l10n_do_pos_check_fiscal_route_admission(new_family)
                unresolved_orders = self.env["pos.order"].sudo().search(config._l10n_do_pos_unresolved_order_domain())
                if unresolved_orders.filtered(lambda order: order._l10n_do_pos_fiscal_route_is_unresolved()):
                    raise UserError(
                        self.env._("Resolve pending fiscal outcomes before changing the fiscal document family.")
                    )
        return super().write(vals)
