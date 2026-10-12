# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class PosConfig(models.Model):
    _inherit = "pos.config"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal document family",
        copy=False,
    )
    l10n_do_pos_fiscal_route_available = fields.Boolean(compute="_compute_l10n_do_pos_fiscal_route_available")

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
