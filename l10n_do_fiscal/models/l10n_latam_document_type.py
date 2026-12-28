from odoo import api, models

_B_DOCUMENT_TYPE_XMLIDS = ("l10n_do_fiscal.b01_ncf", "l10n_do_fiscal.b02_ncf")
_B_SALE_DOCUMENT_TYPE_XMLIDS = (
    "l10n_do_fiscal.b01_ncf",
    "l10n_do_fiscal.b02_ncf",
    "l10n_do_fiscal.b14_ncf",
    "l10n_do_fiscal.b15_ncf",
    "l10n_do_fiscal.b16_ncf",
)
_B_PURCHASE_DOCUMENT_TYPE_XMLIDS = (
    "l10n_do_fiscal.b11_ncf",
    "l10n_do_fiscal.b13_ncf",
    "l10n_do_fiscal.b17_ncf",
)
_B_CREDIT_NOTE_XMLID = "l10n_do_fiscal.b04_ncf"


class L10nLatamDocumentType(models.Model):
    _inherit = "l10n_latam.document.type"
    _rec_names_search = ["name", "code", "doc_code_prefix"]

    @api.depends("doc_code_prefix", "country_id")
    def _compute_display_name(self):
        """Name a Dominican type by its DGII name before its prefix, so B01 and E31 can be told apart."""
        result = super()._compute_display_name()
        for document_type in self.filtered(lambda record: record.country_id.code == "DO" and record.doc_code_prefix):
            document_type.display_name = f"{document_type.name} ({document_type.doc_code_prefix})"
        return result

    @api.model
    def _l10n_do_fiscal_b_document_types(self, credit_note=False):
        """Return the core B-series invoice types, B01 and B02, and B04 when ``credit_note`` is set."""
        xmlids = (*_B_DOCUMENT_TYPE_XMLIDS, _B_CREDIT_NOTE_XMLID) if credit_note else _B_DOCUMENT_TYPE_XMLIDS
        return self.browse(
            self.env["ir.model.data"]._xmlid_to_res_id(xmlid, raise_if_not_found=True) for xmlid in xmlids
        )

    @api.model
    def _l10n_do_fiscal_b_sale_document_types(self, credit_note=False):
        """Return all B-series sale types (B01, B02, B14, B15, B16) and B04 when ``credit_note`` is set."""
        xmlids = (*_B_SALE_DOCUMENT_TYPE_XMLIDS, _B_CREDIT_NOTE_XMLID) if credit_note else _B_SALE_DOCUMENT_TYPE_XMLIDS
        return self.browse(
            res_id
            for xmlid in xmlids
            if (res_id := self.env["ir.model.data"]._xmlid_to_res_id(xmlid, raise_if_not_found=False))
        )

    @api.model
    def _l10n_do_fiscal_b_purchase_document_types(self):
        """Return the self-issued B-series purchase types (B11, B13, B17)."""
        return self.browse(
            res_id
            for xmlid in _B_PURCHASE_DOCUMENT_TYPE_XMLIDS
            if (res_id := self.env["ir.model.data"]._xmlid_to_res_id(xmlid, raise_if_not_found=False))
        )

    @api.model
    def _l10n_do_fiscal_b_credit_note_type(self):
        return self.browse(self.env["ir.model.data"]._xmlid_to_res_id(_B_CREDIT_NOTE_XMLID, raise_if_not_found=True))
