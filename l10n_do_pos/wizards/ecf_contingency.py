# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class EcfContingency(models.TransientModel):
    """Record the company's e-CF only date and its DGII contingency."""

    _name = "l10n_do_pos.ecf.contingency"
    _description = "e-CF only date and DGII contingency"

    ecf_only_from = fields.Date(
        string="e-CF only from",
        default=lambda self: self.env.company.l10n_do_pos_ecf_only_from,
        help="From this date, B-series registers sell only during a DGII contingency recorded here.",
    )
    contingency_start = fields.Date(
        string="Contingency start",
        default=lambda self: self.env.company.l10n_do_pos_contingency_start,
        help="The day the company declared, in the Oficina Virtual, that it cannot issue e-CF.",
    )
    contingency_reference = fields.Char(
        string="Oficina Virtual reference",
        default=lambda self: self.env.company.l10n_do_pos_contingency_reference,
        help="Identifies the declaration in the Oficina Virtual's contingency history.",
    )

    def action_save(self):
        self.ensure_one()
        # The accountant who records these may lack the right to write the company.
        self.env.company.sudo().write(
            {
                "l10n_do_pos_ecf_only_from": self.ecf_only_from,
                "l10n_do_pos_contingency_start": self.contingency_start,
                "l10n_do_pos_contingency_reference": self.contingency_reference,
            }
        )
