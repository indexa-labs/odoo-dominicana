# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import timedelta

from odoo import api, fields, models
from odoo.tools import format_date

# A contingency without e-CF lasts at most 15 calendar days (Decreto 587-24, art. 40); its start day is the first.
CONTINGENCY_CALENDAR_DAYS = 15


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_do_pos_ecf_only_from = fields.Date(string="e-CF only from")
    l10n_do_pos_contingency_start = fields.Date(
        string="Contingency start",
        help="The day the company declared, in the Oficina Virtual, that it cannot issue e-CF.",
    )
    l10n_do_pos_contingency_reference = fields.Char(
        string="Oficina Virtual reference",
        help="Identifies the declaration in the Oficina Virtual's contingency history.",
    )

    def _l10n_do_pos_b_series_refusal(self, day):
        """Return why a B-series register cannot number a sale on `day`, or False when it can."""
        self.ensure_one()
        ecf_only_from = self.l10n_do_pos_ecf_only_from
        if not ecf_only_from or day < ecf_only_from:
            return False
        # A contingency counts only with the reference that identifies its declaration.
        start = (self.l10n_do_pos_contingency_reference or "").strip() and self.l10n_do_pos_contingency_start
        end = start and start + timedelta(days=CONTINGENCY_CALENDAR_DAYS - 1)
        if start and start <= day <= end:
            return False
        if start and day > end:
            return self.env._(
                "The DGII contingency declared on %(start)s covered sales through %(end)s, the 15 calendar days the "
                "DGII allows. Sell on an E-series register.",
                start=format_date(self.env, start),
                end=format_date(self.env, end),
            )
        return self.env._(
            "From %(date)s this company issues only electronic invoices, so a B-series register sells only during a "
            "DGII contingency recorded in Invoicing. Sell on an E-series register.",
            date=format_date(self.env, ecf_only_from),
        )

    @api.model
    def _load_pos_data_fields(self, config):
        return [*super()._load_pos_data_fields(config), "l10n_do_final_consumer_partner_id"]
