# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..tools.countries_609 import SERVICE_DETAIL_TO_TYPE_609, SERVICE_DETAILS_609, SERVICE_TYPES_609


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_do_show_609_fields = fields.Boolean(
        string="Show Foreign Payment Fields",
        compute="_compute_l10n_do_show_609_fields",
    )
    l10n_do_609_is_related_party = fields.Boolean(
        string="Related Party",
        help="Mark foreign suppliers affiliated with your company for DGII Format 609.",
    )
    l10n_do_609_default_service_type = fields.Selection(
        SERVICE_TYPES_609,
        string="Default Service Type",
    )
    l10n_do_609_default_service_detail = fields.Selection(
        SERVICE_DETAILS_609,
        string="Default Service Detail",
    )

    @api.depends("country_id")
    @api.depends_context("company")
    def _compute_l10n_do_show_609_fields(self):
        is_do_company = self.env.company.account_fiscal_country_id.code == "DO"
        for partner in self:
            partner.l10n_do_show_609_fields = bool(
                is_do_company and partner.country_id and partner.country_id.code != "DO"
            )

    @api.onchange("l10n_do_609_default_service_detail")
    def _onchange_l10n_do_609_default_service_detail(self):
        for partner in self:
            if partner.l10n_do_609_default_service_detail:
                partner.l10n_do_609_default_service_type = SERVICE_DETAIL_TO_TYPE_609.get(
                    partner.l10n_do_609_default_service_detail, False
                )

    @api.onchange("l10n_do_609_default_service_type")
    def _onchange_l10n_do_609_default_service_type(self):
        for partner in self:
            detail = partner.l10n_do_609_default_service_detail
            if detail and SERVICE_DETAIL_TO_TYPE_609.get(detail) != partner.l10n_do_609_default_service_type:
                partner.l10n_do_609_default_service_detail = False

    @api.constrains("l10n_do_609_default_service_type", "l10n_do_609_default_service_detail")
    def _check_l10n_do_609_default_service_pair(self):
        for partner in self:
            detail = partner.l10n_do_609_default_service_detail
            service_type = partner.l10n_do_609_default_service_type
            if detail and service_type and SERVICE_DETAIL_TO_TYPE_609.get(detail) != service_type:
                raise ValidationError(
                    self.env._("The default 609 service detail does not match the selected service type.")
                )
