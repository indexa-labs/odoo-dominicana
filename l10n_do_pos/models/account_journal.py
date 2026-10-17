# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    @api.model
    def _ensure_company_account_journal(self):
        """A Dominican register invoices in the company's fiscal sales journal, not a separate POS journal."""
        company = self.env.company
        if company.account_fiscal_country_id.code == "DO":
            fiscal = company._l10n_do_fiscal_default_sales_journal()
            if fiscal.l10n_latam_use_documents:
                return fiscal
        return super()._ensure_company_account_journal()
