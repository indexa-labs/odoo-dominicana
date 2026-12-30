# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..tools.countries_609 import (
    R9C_CA_BOXES,
    R9C_ES_BOXES,
    SERVICE_DETAIL_TO_TYPE_609,
    SERVICE_DETAILS_609,
    SERVICE_TYPES_609,
)
from .event_streams import FOREIGN_VOUCHER_PREFIXES

R9C_ES_BOX_CODES = frozenset(code for code, _ in R9C_ES_BOXES)
R9C_CA_BOX_CODES = frozenset(code for code, _ in R9C_CA_BOXES)
R9C_TREATY_BOX_SELECTION = [
    *((code, f"Spain: {label}") for code, label in R9C_ES_BOXES),
    *((code, f"Canada: {label}") for code, label in R9C_CA_BOXES),
]


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_do_is_foreign_609 = fields.Boolean(
        string="Foreign Service Payment",
        compute="_compute_l10n_do_is_foreign_609",
        store=True,
    )
    l10n_do_609_service_type = fields.Selection(
        SERVICE_TYPES_609,
        string="Service Type",
        compute="_compute_l10n_do_609_defaults",
        store=True,
        readonly=False,
        copy=True,
    )
    l10n_do_609_service_detail = fields.Selection(
        SERVICE_DETAILS_609,
        string="Service Detail",
        compute="_compute_l10n_do_609_defaults",
        store=True,
        readonly=False,
        copy=True,
    )
    l10n_do_609_presumption_rate = fields.Float(
        string="Taxable Presumption",
        default=1.0,
        copy=True,
    )
    l10n_do_r9c_treaty = fields.Selection(
        [("es", "Spain"), ("ca", "Canada")],
        string="Tax Treaty",
        copy=True,
    )
    l10n_do_r9c_box = fields.Selection(
        R9C_TREATY_BOX_SELECTION,
        string="Treaty Annex Box",
        copy=True,
    )

    @api.depends(
        "company_id.account_fiscal_country_id",
        "move_type",
        "partner_id.country_id",
        "commercial_partner_id.country_id",
        "l10n_latam_document_type_id.doc_code_prefix",
    )
    def _compute_l10n_do_is_foreign_609(self):
        for move in self:
            is_do_company = move.company_id.account_fiscal_country_id.code == "DO"
            is_bill = move.move_type in ("in_invoice", "in_refund")
            country = move.partner_id.country_id or move.commercial_partner_id.country_id
            prefix = (move.l10n_latam_document_type_id.doc_code_prefix or "").upper()
            move.l10n_do_is_foreign_609 = bool(
                is_do_company and is_bill and ((country and country.code != "DO") or prefix in FOREIGN_VOUCHER_PREFIXES)
            )

    @api.depends(
        "partner_id.l10n_do_609_default_service_type",
        "partner_id.l10n_do_609_default_service_detail",
        "commercial_partner_id.l10n_do_609_default_service_type",
        "commercial_partner_id.l10n_do_609_default_service_detail",
    )
    def _compute_l10n_do_609_defaults(self):
        for move in self:
            if move.state != "draft" or move.posted_before:
                continue
            partner = move.partner_id.commercial_partner_id or move.partner_id
            if not move.l10n_do_609_service_type and partner.l10n_do_609_default_service_type:
                move.l10n_do_609_service_type = partner.l10n_do_609_default_service_type
            if not move.l10n_do_609_service_detail and partner.l10n_do_609_default_service_detail:
                move.l10n_do_609_service_detail = partner.l10n_do_609_default_service_detail

    @api.onchange("l10n_do_609_service_detail")
    def _onchange_l10n_do_609_service_detail(self):
        for move in self:
            if move.l10n_do_609_service_detail:
                move.l10n_do_609_service_type = SERVICE_DETAIL_TO_TYPE_609.get(move.l10n_do_609_service_detail, False)

    @api.onchange("l10n_do_609_service_type")
    def _onchange_l10n_do_609_service_type(self):
        for move in self:
            detail = move.l10n_do_609_service_detail
            if detail and SERVICE_DETAIL_TO_TYPE_609.get(detail) != move.l10n_do_609_service_type:
                move.l10n_do_609_service_detail = False

    @api.onchange("l10n_do_r9c_treaty")
    def _onchange_l10n_do_r9c_treaty(self):
        for move in self:
            box = move.l10n_do_r9c_box
            if not box:
                continue
            if move.l10n_do_r9c_treaty == "es" and box not in R9C_ES_BOX_CODES:
                move.l10n_do_r9c_box = False
            elif move.l10n_do_r9c_treaty == "ca" and box not in R9C_CA_BOX_CODES:
                move.l10n_do_r9c_box = False
            elif not move.l10n_do_r9c_treaty:
                move.l10n_do_r9c_box = False

    @api.onchange("l10n_do_r9c_box")
    def _onchange_l10n_do_r9c_box(self):
        for move in self:
            if move.l10n_do_r9c_box in R9C_ES_BOX_CODES:
                move.l10n_do_r9c_treaty = "es"
            elif move.l10n_do_r9c_box in R9C_CA_BOX_CODES:
                move.l10n_do_r9c_treaty = "ca"

    @api.constrains(
        "l10n_do_609_service_type",
        "l10n_do_609_service_detail",
        "l10n_do_609_presumption_rate",
        "l10n_do_r9c_treaty",
        "l10n_do_r9c_box",
    )
    def _check_l10n_do_609_and_r9c(self):
        for move in self:
            detail = move.l10n_do_609_service_detail
            service_type = move.l10n_do_609_service_type
            if detail and service_type and SERVICE_DETAIL_TO_TYPE_609.get(detail) != service_type:
                raise ValidationError(self.env._("The 609 service detail does not match the selected service type."))
            if not (0.0 <= move.l10n_do_609_presumption_rate <= 1.0):
                raise ValidationError(self.env._("The taxable presumption rate must be between 0% and 100%."))
            if bool(move.l10n_do_r9c_treaty) != bool(move.l10n_do_r9c_box):
                raise ValidationError(
                    self.env._("Select both the R9C tax treaty and its treaty box, or leave both empty.")
                )
            if move.l10n_do_r9c_box:
                if move.l10n_do_r9c_treaty == "es" and move.l10n_do_r9c_box not in R9C_ES_BOX_CODES:
                    raise ValidationError(self.env._("Select a Spain treaty box (1 to 16)."))
                if move.l10n_do_r9c_treaty == "ca" and move.l10n_do_r9c_box not in R9C_CA_BOX_CODES:
                    raise ValidationError(self.env._("Select a Canada treaty box (18 to 33)."))
