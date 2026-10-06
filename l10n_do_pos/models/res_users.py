# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


class ResUsers(models.Model):
    _inherit = "res.users"

    @api.model
    def _load_pos_data_read(self, records, config):
        read_records = super()._load_pos_data_read(records, config)
        if read_records:
            # The register offers the taxpayer directory only to a user who can create the customer it adds.
            read_records[0]["_l10n_do_can_create_partner"] = self.env["res.partner"].has_access("create")
        return read_records
