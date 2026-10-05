from odoo import api, models
from odoo.exceptions import AccessError, UserError, ValidationError


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        prepared_vals_list = [dict(values) for values in vals_list]
        authorization_model = "l10n_do_fiscal.ncf.authorization"
        owner_ids = {
            values["res_id"]
            for values in prepared_vals_list
            if values.get("res_model") == authorization_model and values.get("res_id")
        }
        if owner_ids:
            self.env["ir.module.module"]._l10n_do_fiscal_require_installed_modules(("l10n_do_fiscal",))
            inaccessible_owners = self._inaccessible_comodel_records({authorization_model: owner_ids}, "write")
            if any(inaccessible_owners):
                raise AccessError(self.env._("Sorry, you are not allowed to access this document."))
            owners = self.env[authorization_model].browse(owner_ids)
            owner_companies = {owner.id: owner.company_id.id for owner in owners}
            for values in prepared_vals_list:
                owner_id = values.get("res_id")
                if values.get("res_model") != authorization_model or not owner_id:
                    continue
                owner_company_id = owner_companies[owner_id]
                if "company_id" in values:
                    supplied_company_id = getattr(values["company_id"], "id", values["company_id"])
                    if supplied_company_id != owner_company_id:
                        raise ValidationError(
                            self.env._("The attachment company must match the NCF authorization company.")
                        )
                else:
                    values["company_id"] = owner_company_id
        return super().create(prepared_vals_list)

    def _l10n_do_fiscal_lock_authorization_evidence(self):
        attachments = self.sorted(key=lambda attachment: attachment.id)
        locked_attachments = attachments.try_lock_for_update()
        if len(locked_attachments) != len(attachments):
            raise UserError(self.env._("The DGII evidence is being changed. Retry after the other operation finishes."))
        locked_attachments.invalidate_recordset()
        return locked_attachments

    def _l10n_do_fiscal_has_accepted_authorization(self):
        if not self:
            return False
        return bool(
            self.env["l10n_do_fiscal.ncf.authorization"]
            .sudo()
            .search_count(
                [
                    ("evidence_attachment_id", "in", self.ids),
                    ("state", "!=", "draft"),
                ]
            )
        )

    def write(self, vals):
        if not vals:
            return super().write(vals)
        self.check_access("write")
        authorization_attachments = self.filtered_domain([("res_model", "=", "l10n_do_fiscal.ncf.authorization")])
        creates_authorization_link = vals.get("res_model") == "l10n_do_fiscal.ncf.authorization"
        changes_authorization_link = "res_id" in vals and bool(authorization_attachments)
        if authorization_attachments or creates_authorization_link or changes_authorization_link:
            self.env["ir.module.module"]._l10n_do_fiscal_require_installed_modules(("l10n_do_fiscal",))
        if authorization_attachments:
            locked_attachments = authorization_attachments._l10n_do_fiscal_lock_authorization_evidence()
            if locked_attachments._l10n_do_fiscal_has_accepted_authorization():
                raise UserError(
                    self.env._("Evidence linked to an accepted NCF authorization is retained and cannot be changed.")
                )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_accepted_ncf_authorization_evidence(self):
        self.check_access("unlink")
        authorization_attachments = self.filtered_domain([("res_model", "=", "l10n_do_fiscal.ncf.authorization")])
        if not authorization_attachments:
            return
        self.env["ir.module.module"]._l10n_do_fiscal_require_installed_modules(("l10n_do_fiscal",))
        locked_attachments = authorization_attachments._l10n_do_fiscal_lock_authorization_evidence()
        if locked_attachments._l10n_do_fiscal_has_accepted_authorization():
            raise UserError(
                self.env._("Evidence linked to an accepted NCF authorization is retained and cannot be deleted.")
            )
