# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


class L10nLatamDocumentType(models.Model):
    _name = "l10n_latam.document.type"
    _inherit = ["l10n_latam.document.type", "pos.load.mixin"]

    @api.model
    def _load_pos_data_domain(self, data):
        return [("id", "in", self._l10n_do_fiscal_b_document_types().ids)]

    @api.model
    def _load_pos_data_fields(self, config):
        return ["id", "doc_code_prefix"]
