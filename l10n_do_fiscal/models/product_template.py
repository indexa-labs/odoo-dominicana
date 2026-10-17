from odoo import models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    def _get_category_account(self, field_name, company_field=None):
        """A Dominican service without its own revenue account goes to Ventas de Servicios, not Ventas de Bienes."""
        account = super()._get_category_account(field_name, company_field)
        company = self.company_id or self.env.company
        if (
            field_name == "property_account_income_categ_id"
            and self.type == "service"
            and company.chart_template == "do"
            and account == company.income_account_id
        ):
            chart = self.env["account.chart.template"].with_company(company)
            return chart.ref("l10n_do_41020100", raise_if_not_found=False) or account
        return account
