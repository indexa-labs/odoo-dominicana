# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

# DGII Format 606 Tipo de Bienes y Servicios Comprados (Norma General 07-2018), matching upstream l10n_do keys.
PURCHASE_TYPES = [
    ("1", "01 - Personnel expenses"),
    ("2", "02 - Expenses for works, supplies, and services"),
    ("3", "03 - Leases"),
    ("4", "04 - Fixed asset expenses"),
    ("5", "05 - Representation expenses"),
    ("6", "06 - Other admitted deductions"),
    ("7", "07 - Financial expenses"),
    ("8", "08 - Extraordinary expenses"),
    ("9", "09 - Purchases and expenses forming part of cost of sales"),
    ("10", "10 - Acquisitions of assets"),
    ("11", "11 - Insurance expenses"),
]


class AccountAccount(models.Model):
    _inherit = "account.account"

    l10n_do_purchase_type = fields.Selection(
        PURCHASE_TYPES,
        string="DGII Purchase Category",
        help="Default Format 606 purchase category for expenses booked to this account.",
    )

    def _l10n_do_effective_purchase_type(self):
        """Return this account's purchase category, inheriting from the nearest prefixed parent account."""
        self.ensure_one()
        if self.l10n_do_purchase_type:
            return self.l10n_do_purchase_type
        code = self.code or ""
        if len(code) <= 2:
            return False
        candidates = self.search(
            [
                ("id", "!=", self.id),
                ("l10n_do_purchase_type", "!=", False),
                ("company_ids", "in", self.company_ids.ids),
            ]
        )
        best = False
        best_len = 0
        for candidate in candidates:
            prefix = (candidate.code or "").rstrip("0")
            if prefix and code.startswith(prefix) and len(prefix) > best_len:
                best = candidate.l10n_do_purchase_type
                best_len = len(prefix)
        return best
