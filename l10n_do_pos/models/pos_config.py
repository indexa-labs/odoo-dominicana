# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import RedirectWarning, UserError, ValidationError


class PosConfig(models.Model):
    _inherit = "pos.config"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal document family",
        copy=False,
    )
    l10n_do_pos_fiscal_route_available = fields.Boolean(compute="_compute_l10n_do_pos_fiscal_route_available")

    @api.model
    def default_get(self, fields):
        defaults = super().default_get(fields)
        # A default on the field itself would also fill registers that exist when the add-on installs.
        if "l10n_do_pos_fiscal_family" in fields and "l10n_do_pos_fiscal_family" not in defaults:
            defaults["l10n_do_pos_fiscal_family"] = self._l10n_do_pos_default_fiscal_family(self.env.company)
        return defaults

    @api.model
    def _l10n_do_pos_default_fiscal_family(self, company):
        return "b" if company.account_fiscal_country_id.code == "DO" else False

    @api.depends("company_id.account_fiscal_country_id")
    def _compute_l10n_do_pos_fiscal_route_available(self):
        for config in self:
            config.l10n_do_pos_fiscal_route_available = config.company_id.account_fiscal_country_id.code == "DO"

    @api.constrains("l10n_do_pos_fiscal_family", "set_tip_after_payment")
    def _check_l10n_do_pos_tip_timing(self):
        # The sale's invoice carries its fiscal number when it is paid, so a later tip would change it.
        if self.filtered(lambda config: config.l10n_do_pos_fiscal_family and config.set_tip_after_payment):
            raise ValidationError(self.env._("With a Dominican fiscal family, the tip is recorded before payment."))

    @api.model
    def _l10n_do_pos_use_fiscal_journal(self):
        """Point registers whose invoice journal cannot hold fiscal documents at the company's fiscal sales journal.

        In a database that already had sales, a register invoices into a journal with posted entries, where Odoo
        does not allow documents. The company's default sales journal is a fiscal one by then.
        """
        for company in self.env["res.company"].search([("account_fiscal_country_id.code", "=", "DO")]):
            fiscal = company._l10n_do_fiscal_default_sales_journal()
            if fiscal.l10n_latam_use_documents:
                self.with_context(active_test=False).search(
                    [
                        ("company_id", "=", company.id),
                        ("journal_id.l10n_latam_use_documents", "=", False),
                        # A register in a foreign currency keeps its journal.
                        ("journal_id.currency_id", "=", False),
                    ]
                ).write({"journal_id": fiscal.id})

    def _check_before_creating_new_session(self):
        result = super()._check_before_creating_new_session()
        self._l10n_do_pos_check_b_numbering()
        return result

    def open_session_if_not_opened(self):
        try:
            return super().open_session_if_not_opened()
        except RedirectWarning as warning:
            # The register's address and self-ordering open sessions too, and they show only an error's message.
            raise UserError(warning.args[0]) from warning

    def _l10n_do_pos_check_b_numbering(self):
        """Refuse a B-series session that could not number its first consumer sale."""
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family != "b":
            return
        today = fields.Date.context_today(self)
        consumer = self.env.ref("l10n_do_fiscal.b02_ncf")
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"]
        try:
            active = authorizations.sudo().search(
                [
                    ("company_id", "=", self.company_id.id),
                    ("issuer_rnc", "=", authorizations._validated_company_rnc(self.company_id)),
                    ("document_type_id", "=", consumer.id),
                    ("state", "=", "active"),
                    ("owner_database_uuid", "=", authorizations._current_database_uuid()),
                ]
            )
            # Every authorization the allocator could number from passes this filter, so the allocator below only
            # runs when it raises its warning, which opens the authorization to register.
            if not active.filtered(
                lambda auth: (
                    auth.next_number <= auth.sequence_end and (not auth.valid_through or auth.valid_through >= today)
                )
            ):
                authorizations._l10n_do_fiscal_reserve_next_number(self.company_id, consumer, today)
        except RedirectWarning as warning:
            if authorizations.has_access("create"):
                raise
            raise UserError(warning.args[0]) from warning

    def _get_forbidden_change_fields(self):
        return [*super()._get_forbidden_change_fields(), "l10n_do_pos_fiscal_family"]

    def _l10n_do_pos_unresolved_order_domain(self):
        """Return native POS states that still own an unresolved fiscal sale."""
        return [
            ("l10n_do_pos_fiscal_family", "!=", False),
            ("state", "in", ("draft", "paid", "done", "invoiced")),
            "|",
            ("config_id", "=", self.id),
            ("l10n_do_pos_origin_session_id.config_id", "=", self.id),
        ]

    def write(self, vals):
        if "l10n_do_pos_fiscal_family" in vals:
            self.check_access("write")
            for config in self.sorted("id"):
                if not config.try_lock_for_update():
                    raise UserError(
                        self.env._("Another POS configuration update is in progress. Retry after it finishes.")
                    )
                config.invalidate_recordset()
                new_family = vals["l10n_do_pos_fiscal_family"] or False
                if new_family == config.l10n_do_pos_fiscal_family:
                    continue
                unresolved_orders = self.env["pos.order"].sudo().search(config._l10n_do_pos_unresolved_order_domain())
                if unresolved_orders.filtered(lambda order: order._l10n_do_pos_fiscal_route_is_unresolved()):
                    raise UserError(
                        self.env._("Resolve pending fiscal outcomes before changing the fiscal document family.")
                    )
        return super().write(vals)

    def get_limited_partners_loading(self, offset=0):
        partner_ids = super().get_limited_partners_loading(offset)
        for config in self:
            family = config.current_session_id.l10n_do_pos_fiscal_family or config.l10n_do_pos_fiscal_family
            partner = config.company_id.l10n_do_final_consumer_partner_id
            if family and partner and (partner.id,) not in partner_ids:
                partner_ids.append((partner.id,))
        return partner_ids
