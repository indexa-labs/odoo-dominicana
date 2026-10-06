# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.partner_identifiers import is_identifier_void

_B_DOCUMENT_PREFIXES = {"B01", "B02"}
# DGII asks for the buyer's identity on a consumer invoice whose total reaches DOP 250,000.
_CONSUMER_IDENTITY_DOP_THRESHOLD = 250000

# Each default fiscal document and its prefix in the B and E series. The B series supports B01 and B02 only.
L10N_DO_DOCUMENTS = {
    "consumer": {"b": "B02", "e": "E32"},
    "fiscal_credit": {"b": "B01", "e": "E31"},
    "government": {"e": "E45"},
    "special_regime": {"e": "E44"},
    "export": {"e": "E46"},
}


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_do_fiscal_tax_regime = fields.Selection(
        [("ordinary", "Ordinary regime"), ("rst", "Simplified Tax Regime (RST)"), ("other", "Other regime")],
        string="Dominican Tax Regime",
        help="Confirmed tax regime of this taxpayer. A fiscal position or RNC does not establish the regime.",
    )
    l10n_do_default_document = fields.Selection(
        [
            ("consumer", "Consumer"),
            ("fiscal_credit", "Fiscal Credit"),
            ("government", "Government"),
            ("special_regime", "Special Regimes"),
            ("export", "Export"),
        ],
        string="Default Fiscal Document",
        help=(
            "Proposed on this customer's invoices and point-of-sale invoices, where it can still be changed. "
            "When empty, a customer with an RNC or cédula gets Fiscal Credit, and anyone else gets Consumer."
        ),
    )
    l10n_do_document_prefixes = fields.Json(
        string="Eligible Fiscal Documents",
        compute="_compute_l10n_do_document_prefixes",
        help="Document prefixes this buyer can receive in each series, the proposed one first.",
    )
    l10n_do_tax_id_valid = fields.Boolean(
        string="Valid RNC or Cédula",
        compute="_compute_l10n_do_document_prefixes",
    )

    def _commercial_fields(self):
        return [*super()._commercial_fields(), "l10n_do_fiscal_tax_regime", "l10n_do_default_document"]

    @api.depends(
        "commercial_partner_id.vat",
        "commercial_partner_id.additional_identifiers",
        "commercial_partner_id.country_id",
        "commercial_partner_id.l10n_do_default_document",
    )
    def _compute_l10n_do_document_prefixes(self):
        for partner in self:
            partner.l10n_do_document_prefixes = {
                family: partner._l10n_do_document_prefixes(family) for family in ("b", "e")
            }
            partner.l10n_do_tax_id_valid = bool(partner._l10n_do_valid_domestic_tax_id())

    @api.model
    def _l10n_do_buyer_fact_fields(self):
        """Fields whose change can make a customer's default fiscal document inapplicable."""
        return {"vat", "additional_identifiers", "country_id"}

    @api.constrains("l10n_do_default_document")
    def _check_l10n_do_default_document(self):
        labels = dict(self._fields["l10n_do_default_document"]._description_selection(self.env))
        for partner in self.filtered("l10n_do_default_document"):
            if partner.l10n_do_default_document not in partner._l10n_do_eligible_documents():
                raise ValidationError(
                    self.env._(
                        "%(partner)s cannot have %(document)s as the default fiscal document. Fiscal Credit and "
                        "Government need an RNC or cédula, Special Regimes needs a special-regime buyer identity, "
                        "and Export needs a customer abroad.",
                        partner=partner.display_name,
                        document=labels[partner.l10n_do_default_document],
                    )
                )

    def write(self, vals):
        if vals.get("vat") and self.env["res.company"].sudo().search_count(
            [("l10n_do_final_consumer_partner_id", "in", self.ids)], limit=1
        ):
            raise ValidationError(self.env._("The final consumer must have no RNC or other tax ID."))
        result = super().write(vals)
        if "l10n_do_default_document" not in vals and self._l10n_do_buyer_fact_fields().intersection(vals):
            self._l10n_do_clear_inapplicable_default_document()
        return result

    def _l10n_do_clear_inapplicable_default_document(self):
        """Clear a default fiscal document that the customer's new facts no longer support, and say so.

        The default only proposes a document, so a changed tax ID, country, or identity must not block the change.
        """
        labels = dict(self._fields["l10n_do_default_document"]._description_selection(self.env))
        for partner in self.filtered(lambda record: record.l10n_do_default_document and not record.parent_id):
            document = partner.l10n_do_default_document
            if document in partner._l10n_do_eligible_documents():
                continue
            partner.l10n_do_default_document = False
            partner.message_post(
                body=self.env._(
                    "The default fiscal document %(document)s no longer applies to this customer and was cleared.",
                    document=labels[document],
                )
            )

    def _l10n_do_is_foreign_buyer(self):
        """Whether the buyer's tax ID is foreign rather than a Dominican RNC or cédula."""
        self.ensure_one()
        country = self.commercial_partner_id.country_id
        return bool(country) and country.code != "DO"

    def _l10n_do_domestic_tax_id(self):
        """Return the buyer's Dominican RNC or cédula as recorded, or an empty string.

        A tax ID without a country counts as Dominican. A natural person's RNC is their cédula, so the
        cédula identifier qualifies when the tax ID is empty.
        """
        self.ensure_one()
        partner = self.commercial_partner_id
        if partner._l10n_do_is_foreign_buyer():
            return ""
        if not is_identifier_void(partner.vat):
            return partner.vat
        return (partner.additional_identifiers or {}).get("DO_CEDULA") or ""

    def _l10n_do_valid_domestic_tax_id(self):
        """Return the buyer's RNC or cédula in digits when DGII's check accepts it, or an empty string."""
        tax_id = self._l10n_do_domestic_tax_id()
        if not tax_id:
            return ""
        # Odoo's Dominican tax ID check accepts a 9-digit RNC or an 11-digit cédula. Call it directly: the
        # identifier validator searches the country and logs every invalid value, once per partner loaded.
        Partner = self.env["res.partner"]
        compact = Partner._format_vat_number("DO", tax_id.strip())
        return compact if Partner._check_vat_number("DO", compact) else ""

    def _l10n_do_has_rnc(self):
        # Odoo files the tax ID under DO_RNC only for a Dominican address. Apply the buyer rule instead, so
        # that the invoice and the point of sale offer the same documents to a contact without a country.
        return bool(self._l10n_do_domestic_tax_id())

    def _l10n_do_eligible_documents(self):
        """Return the default fiscal documents this buyer can receive, the one its facts suggest first."""
        self.ensure_one()
        if self._l10n_do_domestic_tax_id():
            return ["fiscal_credit", "consumer", "government"]
        return ["consumer"]

    def _l10n_do_document_prefixes(self, family):
        """Return the document prefixes this buyer can receive in the B or E series, the proposed one first."""
        documents = [
            document for document in self._l10n_do_eligible_documents() if family in L10N_DO_DOCUMENTS[document]
        ]
        default = self.commercial_partner_id.l10n_do_default_document
        if default in documents:
            documents.remove(default)
            documents.insert(0, default)
        return [L10N_DO_DOCUMENTS[document][family] for document in documents]

    def _l10n_do_fiscal_check_buyer_policy(self, document_type, currency, amount_total):
        """Apply the shared, explicit B01/B02 buyer-purpose and identity policy."""
        if len(self) > 1:
            raise UserError(self.env._("Select one customer before applying the B-series buyer policy."))
        prefix = document_type.doc_code_prefix
        if prefix not in _B_DOCUMENT_PREFIXES:
            raise UserError(self.env._("B-series buyer policy supports B01 and B02 documents only."))

        tax_id = self._l10n_do_valid_domestic_tax_id() if self else ""
        if prefix == "B01" and not tax_id:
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
            if currency.compare_amounts(amount_total, _CONSUMER_IDENTITY_DOP_THRESHOLD) >= 0 and not tax_id:
                raise UserError(
                    self.env._(
                        "A B02 invoice at or above DOP 250,000 requires a valid Dominican RNC or cédula; foreign-identity cases are not supported."
                    )
                )
        return tax_id
