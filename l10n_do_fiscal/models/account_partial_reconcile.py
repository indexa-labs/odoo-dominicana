# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import UserError


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    @api.ondelete(at_uninstall=False)
    def _unlink_forbid_voided_ncf_reversal(self):
        moves = self.debit_move_id.move_id | self.credit_move_id.move_id
        if moves._l10n_do_fiscal_is_void_reversal():
            raise UserError(
                self.env._(
                    "Cannot unreconcile the offsetting entry of a voided fiscal number. "
                    "Its fiscal number is voided in Format 608 and cannot be reopened."
                )
            )
        if (
            not (self.env.su and self.env.context.get("l10n_do_fiscal_contingency_offset_internal"))
            and moves._l10n_do_fiscal_is_contingency_offset()
        ):
            raise UserError(
                self.env._("Cannot unreconcile the offsetting entry of a contingency replacement e-CF.")
            )
