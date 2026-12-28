from odoo import api, models
from odoo.exceptions import UserError

from .account_tax import DO_PROFESSIONAL_ISR_TAG_XMLID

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
        fees_tag = self.env.ref(DO_PROFESSIONAL_ISR_TAG_XMLID, raise_if_not_found=False)
        payment_withholding = [("l10n_do_fiscal_withholding_itbis_tax_id", "!=", False)]
        if fees_tag:
            payment_withholding = [
                "|",
                ("l10n_do_fiscal_withholding_itbis_tax_id", "!=", False),
                "&",
                ("is_withholding_tax", "=", True),
                ("repartition_line_ids.tag_ids", "in", fees_tag.ids),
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
