# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models
from odoo.exceptions import UserError

_B_DOCUMENT_PREFIXES = {"B01", "B02"}
_DOMINICAN_TAX_IDENTIFIERS = ("DO_RNC", "DO_CEDULA")
_B02_UNTAXED_DOP_THRESHOLD = 250000


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_do_fiscal_tax_regime = fields.Selection(
        [("ordinary", "Ordinary regime"), ("rst", "Simplified Tax Regime (RST)"), ("other", "Other regime")],
        string="Dominican Tax Regime",
        help="Confirmed tax regime of this taxpayer. A fiscal position or RNC does not establish the regime.",
    )

    def _commercial_fields(self):
        return [*super()._commercial_fields(), "l10n_do_fiscal_tax_regime"]

    def _l10n_do_fiscal_check_buyer_policy(self, document_type, currency, amount_untaxed):
        """Apply the shared, explicit B01/B02 buyer-purpose and identity policy."""
        if len(self) > 1:
            raise UserError(self.env._("Select one customer before applying the B-series buyer policy."))
        prefix = document_type.doc_code_prefix
        if prefix not in _B_DOCUMENT_PREFIXES:
            raise UserError(self.env._("B-series buyer policy supports B01 and B02 documents only."))

        identifier_values = self._l10n_do_fiscal_buyer_identifiers(validation="error")
        has_valid_dominican_identity = bool(identifier_values)
        if prefix == "B01" and not has_valid_dominican_identity:
            raise UserError(
                self.env._("A B01 tax-credit invoice requires the customer's valid Dominican RNC or cédula.")
            )

        if prefix == "B02":
            if currency.name != "DOP":
                raise UserError(
                    self.env._(
                        "B02 consumer invoices in a foreign currency are not supported until the DGII threshold basis is qualified."
                    )
                )
            if currency.compare_amounts(amount_untaxed, _B02_UNTAXED_DOP_THRESHOLD) >= 0:
                if not has_valid_dominican_identity:
                    raise UserError(
                        self.env._(
                            "A B02 invoice at or above DOP 250,000 requires a valid Dominican RNC or cédula; foreign-identity cases are not supported."
                        )
                    )
        return identifier_values

    def _l10n_do_fiscal_buyer_identifiers(self, *, validation=False):
        """Resolve Dominican buyer identifiers through the native identifier validator."""
        if self:
            self.ensure_one()
        partner = self.commercial_partner_id if self else self
        identifiers = partner._get_all_identifiers() if partner else {}
        identifier_values = {}
        validator = self.env["res.partner"].with_context(no_vat_validation=False)
        for identifier_type in _DOMINICAN_TAX_IDENTIFIERS:
            identifier_value = identifiers.get(identifier_type)
            if identifier_value:
                result = validator._validate_identifier(identifier_type, identifier_value, validation=validation)
                if result["valid"]:
                    identifier_values[identifier_type] = result["value"]
        return identifier_values
