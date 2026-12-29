# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import SQL
from odoo.tools.partner_identifiers import is_identifier_void

from ..tools import taxpayer_directory
from .account_account import PURCHASE_TYPES

GOVERNMENT_ENTITY_KINDS = [
    ("central_government", "Central government"),
    ("decentralized_or_autonomous", "Decentralized or autonomous"),
    ("social_security", "Social security"),
    ("other_noncommercial_government", "Other noncommercial government entity"),
]

SPECIAL_REGIME_BASIS_KINDS = [
    ("special_law", "Special law"),
    ("ratified_contract", "Ratified contract"),
    ("ratified_agreement", "Ratified agreement"),
]

_B_DOCUMENT_PREFIXES = {"B01", "B02", "B11", "B13", "B14", "B15", "B16", "B17"}
# DGII asks for the buyer's identity on a B02 consumer invoice from DOP 250,000 untaxed (607 / CA3465),
# and on an E32 consumer invoice from DOP 250,000 total (RFCE).
CONSUMER_IDENTITY_THRESHOLD_DOP = 250000

TAXPAYER_DIRECTORY_URL_PARAMETER = "l10n_do_fiscal.taxpayer_directory_url"
_CEDULA = re.compile(r"\d{11}")
# The confirmed regime each payment regime the directory lists corresponds to.
_DIRECTORY_PAYMENT_REGIMES = {"NORMAL": "ordinary", "RST": "rst", "PST": "other"}
# What a lookup records on the contact, about the tax ID it was looked up for.
LOOKUP_FIELDS = (
    "l10n_do_dgii_status",
    "l10n_do_dgii_checked_on",
    "l10n_do_dgii_payment_regime",
    "l10n_do_dgii_issued_exception",
    "l10n_do_dgii_electronic_issuer",
)
# The directory's checksum status for a tax ID the DGII issued: one that passes the check digit, and one the DGII
# issued although it fails it.
_CHECKSUM_VALID = "checksum_valid"
_ISSUED_EXCEPTION = "issued_exception"
_compact_tax_id = taxpayer_directory.compact_tax_id


# Each default fiscal document and its prefix in the B and E series.
L10N_DO_DOCUMENTS = {
    "consumer": {"b": "B02", "e": "E32"},
    "fiscal_credit": {"b": "B01", "e": "E31"},
    "government": {"b": "B15", "e": "E45"},
    "special_regime": {"b": "B14", "e": "E44"},
    "export": {"b": "B16", "e": "E46"},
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
            ("consumer", "Factura de Consumo"),
            ("fiscal_credit", "Factura de Crédito Fiscal"),
            ("government", "Comprobante Gubernamental"),
            ("special_regime", "Comprobante para Regímenes Especiales"),
            ("export", "Comprobante para Exportaciones"),
        ],
        string="Default Fiscal Document",
        help=(
            "Proposed on this customer's invoices and point-of-sale invoices, where it can still be changed. "
            "When empty, a customer with an RNC or cédula gets a Factura de Crédito Fiscal, and anyone else gets a "
            "Factura de Consumo."
        ),
    )
    l10n_do_buyer_identity = fields.Selection(
        [
            ("automatic", "Automatic"),
            ("domestic", "Dominican"),
            ("foreign", "Foreign"),
            ("special_regime", "Dominican Taxpayer (Comprobante para Regímenes Especiales, E44)"),
            ("foreign_diplomat", "Foreign Diplomat (Comprobante para Regímenes Especiales, E44)"),
        ],
        string="Buyer Identity",
        default="automatic",
        required=True,
        copy=False,
        help=(
            "Automatic treats the tax ID as foreign when the contact's country is not the Dominican Republic. "
            "Choose Foreign for a customer abroad without a country. The special-regime identities also offer the "
            "Comprobante para Regímenes Especiales (E44): a Dominican taxpayer with an RNC or cédula, or a foreign "
            "diplomat with their identification."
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
    l10n_do_consumer_id_valid = fields.Boolean(
        string="Valid Consumer Identification",
        compute="_compute_l10n_do_document_prefixes",
    )
    l10n_do_is_foreign_buyer = fields.Boolean(
        string="Foreign Buyer",
        compute="_compute_l10n_do_is_foreign_buyer",
    )

    l10n_do_dgii_status = fields.Char(
        string="DGII Status",
        readonly=True,
        help=(
            "Status the DGII lists for this RNC or cédula in the public taxpayer directory, as of the last lookup. "
            "It is advisory and never blocks invoicing."
        ),
    )
    l10n_do_dgii_checked_on = fields.Date(
        string="Looked Up On", readonly=True, help="When Odoo last looked up this RNC or cédula in the directory."
    )
    l10n_do_dgii_payment_regime = fields.Char(
        string="Payment Regime (Directory)",
        readonly=True,
        help=(
            "Payment regime the public taxpayer directory lists for this RNC or cédula, as of the last lookup. "
            "It does not confirm the Dominican Tax Regime."
        ),
    )
    l10n_do_dgii_issued_exception = fields.Boolean(
        string="Issued Despite the Check Digit",
        readonly=True,
        help=(
            "The taxpayer directory lists this RNC or cédula as issued by the DGII although it fails the check "
            "digit, so Odoo accepts it."
        ),
    )
    l10n_do_dgii_electronic_issuer = fields.Boolean(
        string="Electronic Issuer (Directory)",
        readonly=True,
        help=(
            "The public taxpayer directory lists this RNC as authorized by the DGII to issue e-CF, as of the last "
            "lookup. A company that pays a company issuing e-CF does not apply the ITBIS withholdings of Norma "
            "General 02-05 to its e-CF (Norma General 02-2026)."
        ),
    )
    l10n_do_dgii_payment_regime_differs = fields.Boolean(
        string="Directory Lists Another Regime",
        compute="_compute_l10n_do_dgii_payment_regime_differs",
    )
    l10n_do_government_entity_kind = fields.Selection(
        GOVERNMENT_ENTITY_KINDS,
        string="Government Entity",
        help="Kind of government buyer for Comprobante Gubernamental sales.",
    )
    l10n_do_default_purchase_type = fields.Selection(
        PURCHASE_TYPES,
        string="Usual Purchase Category",
        help="Default Format 606 purchase category for vendor bills from this supplier.",
    )

    def _commercial_fields(self):
        return [
            *super()._commercial_fields(),
            "l10n_do_fiscal_tax_regime",
            "l10n_do_default_document",
            "l10n_do_government_entity_kind",
            "l10n_do_default_purchase_type",
            *LOOKUP_FIELDS,
        ]

    @api.depends(
        "commercial_partner_id.vat",
        "commercial_partner_id.additional_identifiers",
        "commercial_partner_id.country_id",
        "commercial_partner_id.l10n_do_buyer_identity",
        "commercial_partner_id.l10n_do_default_document",
        "commercial_partner_id.l10n_do_dgii_issued_exception",
    )
    def _compute_l10n_do_document_prefixes(self):
        for partner in self:
            partner.l10n_do_document_prefixes = {
                family: partner._l10n_do_document_prefixes(family) for family in ("b", "e")
            }
            valid_domestic = bool(partner._l10n_do_valid_domestic_tax_id())
            partner.l10n_do_tax_id_valid = valid_domestic
            partner.l10n_do_consumer_id_valid = valid_domestic or bool(partner._l10n_do_foreign_tax_id())

    @api.depends("country_id")
    def _compute_is_company(self):
        # A Dominican 11-digit tax ID is a cédula, which identifies a natural person rather than a company. As in
        # the buyer rule, a tax ID without a country is Dominican.
        people = self._l10n_do_fiscal_filter_cedula_holders()
        people.is_company = False
        return super(ResPartner, self - people)._compute_is_company()

    def _l10n_do_fiscal_filter_cedula_holders(self):
        return self.filtered(
            lambda partner: partner.country_code in (False, "DO") and _CEDULA.fullmatch(_compact_tax_id(partner.vat))
        )

    @api.model
    def _l10n_do_fiscal_recompute_company_flag(self):
        """Apply the cédula rule to the contacts that existed before this add-on, archived ones included."""
        holders = (
            self.with_context(active_test=False)
            .search_fetch([("vat", "!=", False), ("is_company", "=", True)], ["vat", "country_id"])
            ._l10n_do_fiscal_filter_cedula_holders()
        )
        self.env.add_to_compute(self._fields["is_company"], holders)
        holders.flush_recordset(["is_company"])

    @api.depends("l10n_do_dgii_payment_regime", "l10n_do_fiscal_tax_regime")
    def _compute_l10n_do_dgii_payment_regime_differs(self):
        for partner in self:
            observed = partner.l10n_do_dgii_payment_regime
            partner.l10n_do_dgii_payment_regime_differs = bool(observed) and (
                _DIRECTORY_PAYMENT_REGIMES.get(observed) != partner.l10n_do_fiscal_tax_regime
            )

    @api.model
    def _l10n_do_buyer_fact_fields(self):
        """Fields whose change can make a customer's default fiscal document inapplicable."""
        return {"vat", "additional_identifiers", "country_id", "l10n_do_buyer_identity"}

    @api.constrains("l10n_do_default_document")
    def _check_l10n_do_default_document(self):
        labels = dict(self._fields["l10n_do_default_document"]._description_selection(self.env))
        for partner in self.filtered("l10n_do_default_document"):
            if partner.l10n_do_default_document not in partner._l10n_do_eligible_documents():
                raise ValidationError(
                    self.env._(
                        "%(partner)s cannot have %(document)s as the default fiscal document. A Factura de Crédito "
                        "Fiscal and a Comprobante Gubernamental need an RNC or cédula, a Comprobante para Regímenes "
                        "Especiales needs a buyer under a special regime, and a Comprobante para Exportaciones needs "
                        "a customer abroad.",
                        partner=partner.display_name,
                        document=labels[partner.l10n_do_default_document],
                    )
                )

    def write(self, vals):
        if "vat" in vals:
            companies = self.env["res.company"].sudo().search([("partner_id", "in", self.ids)])
            if companies:
                companies._l10n_do_check_rnc_immutability(vals["vat"])
        if vals.get("vat") and self.env["res.company"].sudo().search_count(
            [("l10n_do_final_consumer_partner_id", "in", self.ids)], limit=1
        ):
            raise ValidationError(self.env._("The final consumer must have no RNC or other tax ID."))
        # A lookup describes the tax ID it was made for. Clear it in the same write, so that Odoo's tax ID check
        # never applies an issued exception to another tax ID.
        stale_lookup = self.browse()
        if "vat" in vals and not set(LOOKUP_FIELDS).intersection(vals):
            stale_lookup = self.filtered(
                lambda partner: (
                    any(partner[field] for field in LOOKUP_FIELDS)
                    and _compact_tax_id(partner.vat) != _compact_tax_id(vals["vat"])
                )
            )
        if stale_lookup:
            super(ResPartner, stale_lookup).write({**vals, **dict.fromkeys(LOOKUP_FIELDS, False)})
        result = super(ResPartner, self - stale_lookup).write(vals)
        if "l10n_do_default_document" not in vals and self._l10n_do_buyer_fact_fields().intersection(vals):
            self._l10n_do_clear_inapplicable_default_document()
        return result

    def _check_vat(self, validation="error"):
        # The DGII issued some RNCs and cédulas that fail the check digit. The directory lists them, and Odoo's check
        # must not reject them.
        issued = self.filtered(
            lambda partner: (
                partner.l10n_do_dgii_issued_exception and partner.commercial_partner_id.country_id.code in (False, "DO")
            )
        )
        return super(ResPartner, self - issued)._check_vat(validation)

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type="form", **options):
        # The contact form's lookup widget depends on the company's fiscal country.
        key = super()._get_view_cache_key(view_id, view_type, **options)
        return (*key, self.env.company.account_fiscal_country_id.code)

    def _get_view_postprocessed(self, view, arch, **options):
        # Partner Autocomplete sets its own widget on these fields in _get_view. Replacing it after every _get_view
        # override gives a Dominican company one lookup, whichever add-on loads last. The widget hands a foreign
        # contact back to Partner Autocomplete when it is installed.
        if arch.tag == "form" and self.env.company.account_fiscal_country_id.code == "DO":
            for node in arch.xpath("//field[@name='name' or @name='vat'][not(ancestor::field)]"):
                node.set("widget", "l10n_do_taxpayer_lookup")
        return super()._get_view_postprocessed(view, arch, **options)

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

    @api.depends("commercial_partner_id.country_id", "commercial_partner_id.l10n_do_buyer_identity")
    def _compute_l10n_do_is_foreign_buyer(self):
        for partner in self:
            partner.l10n_do_is_foreign_buyer = partner._l10n_do_is_foreign_buyer()

    def _l10n_do_is_foreign_buyer(self):
        """Whether the buyer's tax ID is foreign rather than a Dominican RNC or cédula."""
        self.ensure_one()
        partner = self.commercial_partner_id
        identity = partner.l10n_do_buyer_identity or "automatic"
        if identity == "automatic":
            return bool(partner.country_id) and partner.country_id.code != "DO"
        return identity in ("foreign", "foreign_diplomat")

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
        commercial = self.commercial_partner_id
        issued = commercial.l10n_do_dgii_issued_exception and compact == _compact_tax_id(commercial.vat)
        return compact if issued or Partner._check_vat_number("DO", compact) else ""

    def _l10n_do_government_eligibility(self):
        """Return the government entity kind and authority reference for this buyer."""
        self.ensure_one()
        rnc = self._l10n_do_valid_domestic_tax_id()
        return self.commercial_partner_id.l10n_do_government_entity_kind, rnc and f"DGII RNC {rnc}"

    def _l10n_do_foreign_tax_id(self):
        """Return the foreign buyer's non-empty passport or foreign identification, or an empty string."""
        self.ensure_one()
        partner = self.commercial_partner_id
        if not partner._l10n_do_is_foreign_buyer() or is_identifier_void(partner.vat):
            return ""
        return partner.vat.strip()

    def _l10n_do_eligible_documents(self):
        """Return the default fiscal documents this buyer can receive, the one its facts suggest first."""
        self.ensure_one()
        documents = ["fiscal_credit", "consumer", "government"] if self._l10n_do_domestic_tax_id() else ["consumer"]
        if self.commercial_partner_id.l10n_do_buyer_identity in ("special_regime", "foreign_diplomat"):
            documents.append("special_regime")
        if self._l10n_do_is_foreign_buyer():
            # Export is offered, never proposed: a customer abroad who buys here, such as a tourist, gets a
            # consumer invoice unless their default fiscal document says Export.
            documents.append("export")
        return documents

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

    def _l10n_do_fiscal_check_buyer_policy(self, document_type, currency, amount_untaxed):
        """Apply the shared B-series buyer/supplier identity policy across B01, B02, B11, B13, B14, B15, B16, B17.

        B02 buyer identity follows DGII Format 607 / CA3465: required from DOP 250,000 untaxed, accepting either a
        valid Dominican RNC/cédula or a foreign buyer's non-empty passport / foreign identification.
        """
        if len(self) > 1:
            raise UserError(self.env._("Select one contact before applying the B-series identity policy."))
        prefix = document_type.doc_code_prefix
        if prefix not in _B_DOCUMENT_PREFIXES:
            raise UserError(
                self.env._(
                    "The B-series identity policy does not support %(document)s.",
                    document=document_type.display_name,
                )
            )

        tax_id = self._l10n_do_valid_domestic_tax_id() if self else ""
        if prefix == "B01" and not tax_id:
            raise UserError(
                self.env._(
                    "A Factura de Crédito Fiscal (B01) requires the customer to have a valid Dominican RNC or cédula."
                )
            )
        if prefix == "B15" and not tax_id:
            raise UserError(
                self.env._(
                    "A Comprobante Gubernamental (B15) requires the customer to have a valid Dominican RNC or cédula."
                )
            )
        if prefix == "B11":
            if not tax_id:
                raise UserError(
                    self.env._(
                        "A Comprobante de Compras (B11) requires the supplier to have a valid Dominican RNC or cédula."
                    )
                )
            commercial = self.commercial_partner_id
            if commercial.l10n_do_dgii_electronic_issuer:
                raise UserError(
                    self.env._(
                        "Cannot issue a Comprobante de Compras (B11) to an electronic issuer. "
                        "Ask the supplier for their electronic invoice."
                    )
                )
            if (commercial.l10n_do_dgii_status or "").strip().upper() == "ACTIVO":
                raise UserError(
                    self.env._(
                        "Cannot issue a Comprobante de Compras (B11) to an active registered taxpayer. "
                        "Ask the supplier for an invoice with an NCF."
                    )
                )
        if prefix == "B14":
            identity = self.commercial_partner_id.l10n_do_buyer_identity if self else False
            if identity == "foreign_diplomat":
                foreign_id = self._l10n_do_foreign_tax_id()
                if not foreign_id:
                    raise UserError(
                        self.env._(
                            "A Comprobante para Regímenes Especiales (B14) for a foreign diplomat requires their foreign identification."
                        )
                    )
                return foreign_id
            if not tax_id:
                raise UserError(
                    self.env._(
                        "A Comprobante para Regímenes Especiales (B14) requires a valid Dominican RNC or cédula."
                    )
                )
        if prefix == "B16" and (not self or not self._l10n_do_is_foreign_buyer()):
            raise UserError(self.env._("A Comprobante para Exportaciones (B16) requires a foreign customer."))
        if prefix == "B17" and (not self or not self._l10n_do_is_foreign_buyer()):
            raise UserError(self.env._("A Comprobante para Pagos al Exterior (B17) requires a foreign supplier."))
        if prefix == "B02":
            if currency.name != "DOP":
                raise UserError(self.env._("A Factura de Consumo (B02) cannot be issued in a foreign currency yet."))
            if currency.compare_amounts(amount_untaxed, CONSUMER_IDENTITY_THRESHOLD_DOP) >= 0:
                if self and self._l10n_do_is_foreign_buyer():
                    foreign_id = self._l10n_do_foreign_tax_id()
                    if foreign_id:
                        return foreign_id
                    raise UserError(
                        self.env._(
                            "A Factura de Consumo (B02) of RD$ 250,000.00 or more before taxes requires the customer's passport or foreign identification."
                        )
                    )
                if not tax_id:
                    raise UserError(
                        self.env._(
                            "A Factura de Consumo (B02) of RD$ 250,000.00 or more before taxes requires a valid Dominican RNC or cédula, or a passport or foreign identification for a foreign customer."
                        )
                    )
        return tax_id

    @api.model
    def l10n_do_taxpayer_lookup(self, query):
        """Look up Dominican taxpayers in the public taxpayer directory.

        A 9-digit RNC or an 11-digit cédula, with or without dashes, returns that taxpayer with the partner
        ``values`` to apply. A name of 3 to 120 characters returns up to 10 names without values. Emails,
        phone-like text, and partial numbers are not sent. ``partner_id`` is the contact that already has the tax
        ID, archived or not (``partner_archived``). The lookup is advisory: no match, a rate limit, or an unavailable
        directory returns no taxpayers and a short reason, never an error. Users who cannot create contacts, and
        companies outside the Dominican Republic, get no taxpayers and no reason.

        :param str query: what the user typed in a name or tax ID field
        :return: ``{"taxpayers": [{"tax_id", "name", "commercial_name", "partner_id", ...}], "message": str}``
        """
        empty = {"taxpayers": [], "message": ""}
        if not self.browse().has_access("create") or self.env.company.account_fiscal_country_id.code != "DO":
            return empty
        kind, value = taxpayer_directory.classify(query)
        if not kind:
            return empty
        base_url = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(TAXPAYER_DIRECTORY_URL_PARAMETER, taxpayer_directory.DEFAULT_URL)
        )
        outcome, payload = taxpayer_directory.lookup(base_url, kind, value, (self.env.cr.dbname, self.env.uid))
        if outcome != "ok":
            messages = {
                "not_found": self.env._("Not found in the taxpayer directory.") if kind == "tax_id" else "",
                "rate_limited": self.env._("Too many lookups. Wait %(seconds)s seconds.", seconds=payload),
                "unavailable": self.env._("The taxpayer directory is unavailable. Try again."),
            }
            return {"taxpayers": [], "message": messages[outcome]}
        if kind == "tax_id":
            taxpayers = [self._l10n_do_taxpayer_details(row) for row in payload]
        else:
            taxpayers = [self._l10n_do_taxpayer_summary(row) for row in payload]
        self._l10n_do_taxpayer_match_partners(taxpayers)
        return {"taxpayers": taxpayers, "message": ""}

    @api.model
    def _l10n_do_taxpayer_match_partners(self, taxpayers):
        """Set each taxpayer's existing contact by the buyer rule: its RNC or cédula, dashed or not, in the tax
        ID or, for a person, in the cédula identifier."""
        tax_ids = {taxpayer["tax_id"] for taxpayer in taxpayers}
        if not tax_ids:
            return
        domain = Domain.OR(Domain("vat", "=ilike", "%".join(tax_id)) for tax_id in tax_ids)
        if cedulas := [tax_id for tax_id in tax_ids if len(tax_id) == 11]:
            # The ORM cannot search a Json field; search() below still applies the user's access rules.
            self.flush_model(["additional_identifiers"])
            rows = self.env.execute_query(
                SQL("SELECT id FROM res_partner WHERE additional_identifiers->>'DO_CEDULA' = ANY(%s)", cedulas)
            )
            domain |= Domain("id", "in", [row[0] for row in rows])
        matches = {}
        for partner in self.with_context(active_test=False).search(domain, order="active desc, id"):
            tax_id = _compact_tax_id(partner._l10n_do_domestic_tax_id())
            if tax_id in tax_ids:
                matches.setdefault(tax_id, partner.commercial_partner_id)
        for taxpayer in taxpayers:
            partner = matches.get(taxpayer["tax_id"], self.browse())
            taxpayer["partner_id"] = partner.id
            taxpayer["partner_archived"] = bool(partner) and not partner.active

    @api.model
    def _l10n_do_taxpayer_details(self, taxpayer):
        details = {
            **self._l10n_do_taxpayer_summary(taxpayer),
            "dgii_status": taxpayer.get("dgiiStatus") if isinstance(taxpayer.get("dgiiStatus"), str) else "",
            "values": self._l10n_do_taxpayer_values(taxpayer),
        }
        if "vat" not in details["values"]:
            details["notice"] = self.env._(
                "The taxpayer directory lists %(tax_id)s, which does not pass the RNC or cédula check, so only the "
                "name was filled.",
                tax_id=taxpayer["taxId"],
            )
        return details

    @api.model
    def _l10n_do_taxpayer_summary(self, taxpayer):
        return {
            "tax_id": taxpayer["taxId"],
            "name": taxpayer["registeredName"],
            "commercial_name": taxpayer["commercialName"],
        }

    @api.model
    def l10n_do_taxpayer_create(self, tax_id):
        """The contact for a directory taxpayer chosen on a customer or supplier field: the one that already has
        its tax ID, or a new one with what the directory knows about it.

        :return: ``{"id", "display_name"}``, as a many2one field takes it
        """
        result = self.l10n_do_taxpayer_lookup(tax_id)
        if not result["taxpayers"]:
            raise UserError(result["message"] or self.env._("The taxpayer directory has no taxpayer with that RNC."))
        taxpayer = result["taxpayers"][0]
        partner = self.browse(taxpayer["partner_id"]) if taxpayer.get("partner_id") else self.create(taxpayer["values"])
        return {"id": partner.id, "display_name": partner.display_name}

    @api.model
    def _l10n_do_taxpayer_values(self, taxpayer):
        """Return the partner values of a directory taxpayer, for the contact and company forms and the point of sale.

        The RNC or cédula becomes the tax ID of a Dominican contact when it passes the check digit, or when the
        directory lists it as an exception the DGII issued although it fails the check; otherwise only the name is
        given. The directory's payment regime is an observation and never sets the confirmed Dominican Tax Regime.
        """
        tax_id = taxpayer["taxId"]
        checksum = taxpayer.get("checksumStatus")
        issued_exception = checksum == _ISSUED_EXCEPTION
        if not issued_exception and (checksum != _CHECKSUM_VALID or not self._check_vat_number("DO", tax_id)):
            return {"name": taxpayer["registeredName"]}

        def text(key):
            value = taxpayer.get(key)
            return value.strip()[:64] if isinstance(value, str) and value.strip() else False

        return {
            "name": taxpayer["registeredName"],
            "vat": tax_id,
            "country_id": self.env.ref("base.do").id,
            "l10n_do_dgii_status": text("dgiiStatus"),
            "l10n_do_dgii_payment_regime": text("paymentRegime"),
            "l10n_do_dgii_checked_on": fields.Date.to_string(fields.Date.context_today(self)),
            "l10n_do_dgii_issued_exception": issued_exception,
            "l10n_do_dgii_electronic_issuer": taxpayer.get("isElectronicInvoicer") is True,
        }
