# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


class IrModuleModule(models.Model):
    _inherit = "ir.module.module"

    @api.model
    def _l10n_do_pos_has_retained_history(self):
        if self.env["l10n_do_fiscal.ncf.number"].sudo().search_count([("pos_order_id", "!=", False)], limit=1):
            return True
        if (
            self.env["pos.session"]
            .sudo()
            .search_count(
                [
                    ("l10n_do_pos_fiscal_family", "=", "b"),
                    ("state", "in", ("opening_control", "opened", "closing_control")),
                ],
                limit=1,
            )
        ):
            return True
        return bool(
            self.env["pos.order"]
            .sudo()
            .search_count(
                [
                    ("l10n_do_pos_fiscal_family", "=", "b"),
                    "|",
                    ("state", "in", ("draft", "paid", "done", "invoiced")),
                    ("l10n_do_pos_fiscal_state", "!=", "unissued"),
                ],
                limit=1,
            )
        )

    def _l10n_do_pos_assert_no_retained_history(self):
        if self._l10n_do_pos_has_retained_history():
            self._l10n_do_fiscal_raise_retention_error()
