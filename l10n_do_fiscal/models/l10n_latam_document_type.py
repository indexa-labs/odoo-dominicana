from odoo import api, models
from odoo.fields import Domain


class L10nLatamDocumentType(models.Model):
    _inherit = "l10n_latam.document.type"

    @api.depends("doc_code_prefix", "country_id")
    def _compute_display_name(self):
        """Name a Dominican type by its series prefix, so B01 and E31 can be told apart."""
        result = super()._compute_display_name()
        for document_type in self.filtered(lambda record: record.country_id.code == "DO" and record.doc_code_prefix):
            document_type.display_name = f"({document_type.doc_code_prefix}) {document_type.name}"
        return result

    @api.model
    def _search_display_name(self, operator, value):
        domain = super()._search_display_name(operator, value)
        if operator in Domain.NEGATIVE_OPERATORS:
            return domain
        return domain | (Domain("country_id.code", "=", "DO") & Domain("doc_code_prefix", operator, value))
