from odoo import api, models
from odoo.exceptions import UserError

from .account_tax import DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS

_AUTHORIZATION_MODEL = "l10n_do_fiscal.ncf.authorization"
_NUMBER_MODEL = "l10n_do_fiscal.ncf.number"


class IrModuleModule(models.Model):
    _inherit = "ir.module.module"

    @api.model
    def _l10n_do_fiscal_has_retained_history(self):
        authorizations = self.env[_AUTHORIZATION_MODEL].sudo()
        retained_authorizations = authorizations.search_count(
            [
                "|",
                ("state", "!=", "draft"),
                ("evidence_file", "!=", False),
            ],
            limit=1,
        )
        if retained_authorizations:
            return True
        if self.env[_NUMBER_MODEL].sudo().search_count([], limit=1):
            return True
        payment_withholding = [
            ("l10n_do_tax_classification", "in", sorted(DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS))
        ]
        if (
            self.env["account.move.line"]
            .sudo()
            .with_context(active_test=False)
            .search_count(
                [
                    ("move_id.posted_before", "=", True),
                    "|",
                    "|",
                    ("tax_ids", "any", payment_withholding),
                    ("tax_ids.children_tax_ids", "any", payment_withholding),
                    ("tax_line_id", "any", payment_withholding),
                ],
                limit=1,
            )
        ):
            return True
        return bool(
            self.env["ir.attachment"]
            .sudo()
            .search_count(
                [("res_model", "=", _AUTHORIZATION_MODEL), ("res_field", "in", (False, "evidence_file"))],
                limit=1,
            )
        )

    def _l10n_do_fiscal_assert_no_retained_history(self):
        if self._l10n_do_fiscal_has_retained_history():
            self._l10n_do_fiscal_raise_retention_error()

    def _l10n_do_fiscal_remove_evidence_free_drafts(self):
        self.env[_AUTHORIZATION_MODEL].sudo().search(
            [
                ("state", "=", "draft"),
                ("evidence_file", "=", False),
            ]
        ).unlink()

    def _l10n_do_fiscal_raise_retention_error(self):
        raise UserError(self.env._("Modules with retained fiscal or authority evidence cannot be uninstalled."))
