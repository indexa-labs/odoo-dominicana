# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models
from odoo.exceptions import UserError


class JournalReportCustomHandler(models.AbstractModel):
    _inherit = "account.journal.report.handler"

    def l10n_do_export_606_to_txt(self, options):
        """Delegate Enterprise 606 TXT export directly to the Community Tax-Unit serializer."""
        date_from = fields.Date.to_date(options["date"]["date_from"])
        date_to = fields.Date.to_date(options["date"]["date_to"])
        result = self.env["l10n_do_dgii_reports.serializer"].build_606(
            self.env.company,
            date_from,
            date_to,
            require_full_access=True,
        )
        blocking = [
            issue["message"]
            for issue in (result.get("issues") or {}).values()
            if isinstance(issue, dict) and issue.get("level") == "danger" and issue.get("message")
        ]
        if blocking:
            raise UserError("\n".join(blocking))
        return {
            "file_name": result["file_name"],
            "file_content": result["txt_bytes"],
            "file_type": "txt",
        }
