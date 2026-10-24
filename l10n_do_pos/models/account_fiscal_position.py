# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.fields import Domain


class AccountFiscalPosition(models.Model):
    _inherit = "account.fiscal.position"

    @api.model
    def _load_pos_data_domain(self, data):
        """Also load the positions that the register's taxes list, so the register maps taxes as the server does.

        A fiscal position keeps a tax that lists it or lists no position, and removes the others. The register reads
        only the positions it loaded, so a tax listing none of them reads as listing no position and stays: the
        chart's legal tip, which lists only Regímenes Especiales, would stay on a takeaway order.
        """
        return Domain.OR(
            [super()._load_pos_data_domain(data), [("id", "in", data["account.tax"].fiscal_position_ids.ids)]]
        )

    @api.model
    def _load_pos_data_dependencies(self):
        return [*super()._load_pos_data_dependencies(), "account.tax"]
