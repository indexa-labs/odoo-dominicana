from odoo import api, models

_B_DOCUMENT_TYPE_XMLIDS = ("l10n_do_fiscal.b01_ncf", "l10n_do_fiscal.b02_ncf")
_B_CREDIT_NOTE_XMLID = "l10n_do_fiscal.b04_ncf"


class L10nLatamDocumentType(models.Model):
    _inherit = "l10n_latam.document.type"
    _rec_names_search = ["name", "code", "doc_code_prefix"]

    @api.depends("doc_code_prefix", "country_id")
    def _compute_display_name(self):
        """Name a Dominican type by its series prefix, so B01 and E31 can be told apart."""
        result = super()._compute_display_name()
        for document_type in self.filtered(lambda record: record.country_id.code == "DO" and record.doc_code_prefix):
            document_type.display_name = f"({document_type.doc_code_prefix}) {document_type.name}"
        return result

    @api.model
    def _l10n_do_fiscal_b_document_types(self, credit_note=False):
        """Return the B-series invoice types, B01 and B02, and the B04 credit note too when `credit_note` is set."""
        xmlids = (*_B_DOCUMENT_TYPE_XMLIDS, _B_CREDIT_NOTE_XMLID) if credit_note else _B_DOCUMENT_TYPE_XMLIDS
        return self.browse(
            self.env["ir.model.data"]._xmlid_to_res_id(xmlid, raise_if_not_found=True) for xmlid in xmlids
        )

    @api.model
    def _l10n_do_fiscal_b_credit_note_type(self):
        return self.browse(self.env["ir.model.data"]._xmlid_to_res_id(_B_CREDIT_NOTE_XMLID, raise_if_not_found=True))
