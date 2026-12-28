# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    @api.model
    def _load_pos_data_fields(self, config):
        return [
            *super()._load_pos_data_fields(config),
            "l10n_do_buyer_identity",
            "l10n_do_default_document",
            "l10n_do_dgii_status",
            "l10n_do_document_prefixes",
            "l10n_do_government_entity_kind",
            "l10n_do_tax_id_valid",
            "l10n_do_consumer_id_valid",
        ]
