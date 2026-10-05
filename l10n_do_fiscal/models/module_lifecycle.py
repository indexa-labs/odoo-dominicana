from odoo import api, models
from odoo.addons.base.models.ir_module import assert_log_admin_access
from odoo.exceptions import UserError
from psycopg2.errors import LockNotAvailable

_AUTHORIZATION_MODEL = "l10n_do_fiscal.ncf.authorization"
_NUMBER_MODEL = "l10n_do_fiscal.ncf.number"
_MODULE_LOCK_TIMEOUT = "5s"


class IrModuleModule(models.Model):
    _inherit = "ir.module.module"

    @assert_log_admin_access
    def button_uninstall(self):
        modules_to_remove = self | self.downstream_dependencies()
        if "l10n_do_fiscal" in modules_to_remove.mapped("name"):
            self._l10n_do_fiscal_assert_no_retained_history()
        return super().button_uninstall()

    @api.model
    def _l10n_do_fiscal_has_retained_history(self):
        authorizations = self.env[_AUTHORIZATION_MODEL].sudo()
        retained_authorizations = authorizations.search_count(
            [
                "|",
                ("state", "!=", "draft"),
                ("evidence_attachment_id", "!=", False),
            ],
            limit=1,
        )
        if retained_authorizations:
            return True
        if self.env[_NUMBER_MODEL].sudo().search_count([], limit=1):
            return True
        if (
            self.env["account.move.line"]
            .sudo()
            .search_count(
                [
                    ("move_id.posted_before", "=", True),
                    "|",
                    "|",
                    ("tax_ids.l10n_do_fiscal_withholding_role", "!=", False),
                    ("tax_ids.children_tax_ids.l10n_do_fiscal_withholding_role", "!=", False),
                    ("tax_line_id.l10n_do_fiscal_withholding_role", "!=", False),
                ],
                limit=1,
            )
        ):
            return True
        return bool(
            self.env["ir.attachment"]
            .sudo()
            .search_count(
                [("res_model", "=", _AUTHORIZATION_MODEL)],
                limit=1,
            )
        )

    def _l10n_do_fiscal_assert_no_retained_history(self):
        if self._l10n_do_fiscal_has_retained_history():
            self._l10n_do_fiscal_raise_retention_error()

    @api.model
    def _l10n_do_fiscal_require_installed_modules(self, module_names):
        """Fence fiscal writes against a native module removal or registry operation."""
        names = tuple(sorted(set(module_names)))
        if not names:
            return
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute("SELECT current_setting('lock_timeout')")
                previous_timeout = self.env.cr.fetchone()[0]
                self.env.cr.execute("SELECT set_config('lock_timeout', %s, true)", (_MODULE_LOCK_TIMEOUT,))
                self.env.cr.execute(
                    """
                    SELECT name, state
                      FROM ir_module_module
                     WHERE name = ANY(%s)
                     ORDER BY name
                       FOR SHARE NOWAIT
                    """,
                    (list(names),),
                )
                states = dict(self.env.cr.fetchall())
                self.env.cr.execute("SELECT set_config('lock_timeout', %s, true)", (previous_timeout,))
        except LockNotAvailable:
            raise UserError(self.env._("A module operation is in progress. Retry when it finishes.")) from None
        if any(states.get(name) == "to remove" for name in names):
            raise UserError(self.env._("Finish or cancel module removal before recording new fiscal facts."))
        if any(states.get(name) != "installed" for name in names):
            raise UserError(self.env._("The required fiscal module is not installed for new fiscal facts."))

    def _l10n_do_fiscal_remove_evidence_free_drafts(self):
        self.env[_AUTHORIZATION_MODEL].sudo().search(
            [
                ("state", "=", "draft"),
                ("evidence_attachment_id", "=", False),
            ]
        ).unlink()

    def _l10n_do_fiscal_raise_retention_error(self):
        raise UserError(self.env._("Modules with retained fiscal or authority evidence cannot be uninstalled."))
