# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    pos_l10n_do_pos_fiscal_family = fields.Selection(related="pos_config_id.l10n_do_pos_fiscal_family", readonly=False)
