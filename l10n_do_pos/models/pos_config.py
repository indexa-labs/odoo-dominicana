# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.res_partner import CONSUMER_IDENTITY_THRESHOLD_DOP
from odoo.exceptions import RedirectWarning, UserError, ValidationError


class PosConfig(models.Model):
    _inherit = "pos.config"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection=[("b", "B-series NCF")],
        string="Fiscal series",
        copy=False,
    )
    l10n_do_pos_fiscal_series_available = fields.Boolean(compute="_compute_l10n_do_pos_fiscal_series_available")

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

    @api.model
    def _create_cash_payment_method(self, cash_journal_vals=None):
        company = self.env.company
        if company.account_fiscal_country_id.code == "DO" and not cash_journal_vals:
            journal = self.env["account.journal"].search(
                [
                    ("company_id", "=", company.id),
                    ("type", "=", "cash"),
                    ("currency_id", "in", (False, company.currency_id.id)),
                    ("l10n_do_payment_form", "=", "cash"),
                    ("pos_payment_method_ids", "=", False),
                ],
                limit=1,
            )
            if journal:
                return self.env["pos.payment.method"].create(
                    {
                        "name": journal.name,
                        "type": "cash",
                        "journal_id": journal.id,
                        "company_id": company.id,
                        "sequence": 1,
                    }
                )
        return super()._create_cash_payment_method(cash_journal_vals)

    @api.model
    def _default_payment_methods(self):
        company_id = self.env.context.get("default_company_id")
        company = self.env["res.company"].browse(company_id).exists() if company_id else self.env.company
        if company and company != self.env.company:
            return self.with_company(company)._default_payment_methods()

        methods = super()._default_payment_methods()
        if not company or company.account_fiscal_country_id.code != "DO":
            return methods

        return methods | self._l10n_do_pos_payment_methods_for_company(
            company, ensure_cash=not methods.filtered(lambda method: method.type == "cash")
        )

    @api.model
    def _create_journal_and_payment_methods(self, cash_ref=None, cash_journal_vals=None):
        company = self.env.company
        payment_methods = self._l10n_do_pos_payment_methods_for_company(company, ensure_cash=False)
        journal, payment_method_ids = super()._create_journal_and_payment_methods(cash_ref, cash_journal_vals)
        return journal, list(dict.fromkeys([*payment_method_ids, *payment_methods.ids]))

    @api.model
    def _l10n_do_pos_payment_methods_for_company(self, company, ensure_cash=True):
        if not company or company.account_fiscal_country_id.code != "DO":
            return self.env["pos.payment.method"]

        Journal = self.env["account.journal"].with_company(company)
        PaymentMethod = self.env["pos.payment.method"].with_company(company)
        chart_template = (
            self.with_company(company)
            .with_context(allowed_company_ids=company.root_id.ids)
            .env["account.chart.template"]
        )
        outstanding_account = (
            chart_template.ref("account_journal_payment_debit_account_id", raise_if_not_found=False)
            or company.transfer_account_id
        )
        methods = self.env["pos.payment.method"]
        for form, sequence in (("bank", 2), ("card", 3)):
            journal = Journal.search(
                [
                    ("company_id", "=", company.id),
                    ("type", "=", "bank"),
                    ("currency_id", "in", (False, company.currency_id.id)),
                    ("l10n_do_payment_form", "=", form),
                ],
                order="sequence, id",
                limit=1,
            )
            if not journal:
                continue
            existing = PaymentMethod.search(
                [("company_id", "=", company.id), ("journal_id", "=", journal.id), ("type", "=", "bank")]
            )
            if existing:
                methods |= existing
            else:
                methods |= PaymentMethod.create(
                    {
                        "name": journal.name,
                        "type": "bank",
                        "journal_id": journal.id,
                        "company_id": company.id,
                        "sequence": sequence,
                        "outstanding_account_id": outstanding_account.id if outstanding_account else False,
                    }
                )
        if ensure_cash and not methods.filtered(lambda method: method.type == "cash"):
            methods |= self.with_company(company)._create_cash_payment_method()
        return methods

    def _l10n_do_consumer_identity_threshold(self):
        """The DGII's consumer identity threshold in the register's currency."""
        self.ensure_one()
        return self.env.ref("base.DOP")._convert(
            CONSUMER_IDENTITY_THRESHOLD_DOP, self.currency_id, self.company_id, fields.Date.context_today(self)
        )

    @api.model
    def _load_pos_data_read(self, records, config):
        result = super()._load_pos_data_read(records, config)
        if result and config.l10n_do_pos_fiscal_family:
            result[0]["_l10n_do_consumer_identity_threshold"] = config._l10n_do_consumer_identity_threshold()
            if config.l10n_do_pos_fiscal_family == "b":
                result[0]["_l10n_do_pos_unnumbered_documents"] = config._l10n_do_pos_unnumbered_documents()
        if result and config.company_id.account_fiscal_country_id.code == "DO":
            # The register stops a B-series sale or return before payment once the session outlives this Dominican
            # day. Any Dominican register, with or without a fiscal series, can return an earlier B-series sale.
            allowed_through = config.company_id._l10n_do_fiscal_b_series_allowed_through()
            result[0]["_l10n_do_pos_b_series_through"] = allowed_through and fields.Date.to_string(allowed_through)
        return result

    def _l10n_do_pos_unnumbered_documents(self):
        """The B-series documents without numbering capacity today, by DGII type; the e-CF only date is not checked."""
        self.ensure_one()
        # The sale's invoice is numbered on the Dominican day, whatever the cashier's time zone.
        today = self.company_id._l10n_do_fiscal_today()
        unnumbered = []
        for document_type in self.env["l10n_latam.document.type"]._l10n_do_fiscal_b_document_types(credit_note=True):
            try:
                self.env["l10n_do_fiscal.ncf.authorization"]._l10n_do_fiscal_check_numbering(
                    self.company_id, document_type, today
                )
            except (RedirectWarning, UserError):
                unnumbered.append(document_type.doc_code_prefix)
        return unnumbered

    @api.depends("company_id.account_fiscal_country_id")
    def _compute_l10n_do_pos_fiscal_series_available(self):
        for config in self:
            config.l10n_do_pos_fiscal_series_available = config.company_id.account_fiscal_country_id.code == "DO"

    @api.constrains("l10n_do_pos_fiscal_family", "set_tip_after_payment")
    def _check_l10n_do_pos_tip_timing(self):
        # The sale's invoice carries its fiscal number when it is paid, so a later tip would change it.
        if self.filtered(lambda config: config.l10n_do_pos_fiscal_family and config.set_tip_after_payment):
            raise ValidationError(self.env._("With fiscal series B or E, the tip is recorded before payment."))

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
        today = self.company_id._l10n_do_fiscal_today()
        refusal = self.company_id._l10n_do_pos_b_series_refusal()
        if refusal:
            raise UserError(refusal)
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"]
        try:
            authorizations._l10n_do_fiscal_check_numbering(
                self.company_id, self.env.ref("l10n_do_fiscal.b02_ncf"), today
            )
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
                        self.env._("Another POS configuration update is in progress. Try again when it finishes.")
                    )
                config.invalidate_recordset()
                new_family = vals["l10n_do_pos_fiscal_family"] or False
                if new_family == config.l10n_do_pos_fiscal_family:
                    continue
                unresolved_orders = (
                    self.env["pos.order"].sudo().search(config._l10n_do_pos_unresolved_order_domain(), order="id")
                )
                if unresolved_orders.filtered(lambda order: order._l10n_do_pos_fiscal_series_is_unresolved()):
                    raise UserError(self.env._("Resolve pending fiscal documents before changing the fiscal series."))
        return super().write(vals)

    def get_limited_partners_loading(self, offset=0):
        partner_ids = super().get_limited_partners_loading(offset)
        for config in self:
            family = config.current_session_id.l10n_do_pos_fiscal_family or config.l10n_do_pos_fiscal_family
            partner = config.company_id.l10n_do_final_consumer_partner_id
            if family and partner and (partner.id,) not in partner_ids:
                partner_ids.append((partner.id,))
        return partner_ids
