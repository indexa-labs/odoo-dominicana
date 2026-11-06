# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


class ResCompany(models.Model):
    _inherit = "res.company"

    def _l10n_do_pos_b_series_refusal(self):
        """Return why a B-series register cannot number a sale today, or False when it can."""
        self.ensure_one()
        refusal = self._l10n_do_fiscal_b_series_refusal()
        # A company that issues e-CF sells on the E-series registers that its e-CF add-on provides.
        if refusal and self._l10n_do_fiscal_issues_ecf():
            return self.env._("%(refusal)s Sell on an E-series register.", refusal=refusal)
        return refusal

    @api.model
    def _load_pos_data_fields(self, config):
        return [*super()._load_pos_data_fields(config), "l10n_do_final_consumer_partner_id"]
