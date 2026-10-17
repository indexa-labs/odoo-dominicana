from odoo import Command, models
from odoo.addons.account.models.chart_template import template


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    @template("do", "account.account")
    def _get_do_fiscal_withholding_base_account(self):
        return {
            "l10n_do_fiscal_withholding_base_account": {
                "name": "Withholding tax base clearing",
                "name@es": "Cuenta puente para bases de retención",
                "code": "11080399",
                "account_type": "asset_current",
                "reconcile": True,
                "parent_id": "account_group_110803",
            }
        }

    @template("do", "res.company")
    def _get_do_fiscal_withholding_company(self):
        return (
            {
                self.env.company.id: {
                    "withholding_tax_base_account_id": "l10n_do_fiscal_withholding_base_account",
                }
            }
            if not self.env.company.withholding_tax_base_account_id
            else {}
        )

    @template("do", "account.fiscal.position")
    def _get_do_fiscal_professional_position(self):
        return {
            "l10n_do_fiscal_professional_position": {
                "name": "Professional services from a resident individual",
                "name@es": "Servicios profesionales de persona física residente",
                "country_id": "base.do",
                "auto_apply": False,
            }
        }

    @template("do", "account.tax")
    def _get_do_fiscal_professional_taxes(self):
        tags = self._get_tag_mapper(self.env.ref("base.do").id)
        taxes = {}
        for role, name, amount, group, account in (
            (
                "itbis",
                "ITBIS 100% on professional services at payment",
                -18,
                "tax_group_ret",
                "l10n_do_21030202",
            ),
            (
                "isr",
                "ISR 15% on professional services at payment",
                -15,
                "tax_group_isr",
                "l10n_do_21030301",
            ),
        ):
            taxes[f"l10n_do_fiscal_wh_professional_{role}"] = {
                "name": name,
                "name@es": (
                    "ITBIS 100% en servicios profesionales al pagar"
                    if role == "itbis"
                    else "ISR 15% en servicios profesionales al pagar"
                ),
                "amount": amount,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "tax_group_id": group,
                "is_withholding_tax": True,
                "price_include_override": "tax_excluded",
                "is_base_affected": False,
                "include_base_amount": False,
                "l10n_do_isr_type": "2" if role == "isr" else False,
                "l10n_do_fiscal_withholding_itbis_tax_id": "tax_18_purch_serv" if role == "itbis" else False,
                **{
                    f"{document}_repartition_line_ids": [
                        Command.create(
                            {
                                "repartition_type": "base",
                                "tag_ids": [Command.set(tags("A.39"))] if role == "itbis" else [],
                            }
                        ),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "account_id": account,
                                "tag_ids": [Command.set(tags("tax.isr.purchase" if role == "isr" else "A.50"))],
                            }
                        ),
                    ]
                    for document in ("invoice", "refund")
                },
            }
        taxes["l10n_do_fiscal_professional_tax_group"] = {
            "name": "Professional services: payment-stage withholding",
            "name@es": "Servicios profesionales: retención al pagar",
            "amount_type": "group",
            "type_tax_use": "purchase",
            "tax_group_id": "tax_group_ret",
            "children_tax_ids": [
                Command.set(
                    [
                        "tax_18_purch_serv",
                        "l10n_do_fiscal_wh_professional_itbis",
                        "l10n_do_fiscal_wh_professional_isr",
                    ]
                )
            ],
            "fiscal_position_ids": "l10n_do_fiscal_professional_position",
            "original_tax_ids": "tax_18_purch,tax_18_purch_serv",
        }
        return taxes

    def _l10n_do_fiscal_load_missing_withholding_data(self, company):
        chart = self.with_company(company)
        data = {
            "account.account": chart._get_do_fiscal_withholding_base_account(),
            "account.fiscal.position": chart._get_do_fiscal_professional_position(),
            "account.tax": chart._get_do_fiscal_professional_taxes(),
        }
        chart._l10n_do_fiscal_adopt_existing_withholding_base_account(company)
        missing = {
            model: {
                xmlid: values for xmlid, values in records.items() if not chart.ref(xmlid, raise_if_not_found=False)
            }
            for model, records in data.items()
        }
        chart._load_data(missing)
        chart._l10n_do_fiscal_preset_withholding_roles()
        if not company.withholding_tax_base_account_id:
            company.withholding_tax_base_account_id = chart.ref("l10n_do_fiscal_withholding_base_account")

    def _l10n_do_fiscal_adopt_existing_withholding_base_account(self, company):
        """Reuse the company's own account with the withholding base code instead of creating a second one.

        Accounting codes are unique in a company, so a company that already has an account with this code, for
        example one the accountant created, keeps it as it is.
        """
        xmlid = "l10n_do_fiscal_withholding_base_account"
        if self.ref(xmlid, raise_if_not_found=False):
            return
        code = self._get_do_fiscal_withholding_base_account()[xmlid]["code"]
        Account = self.env["account.account"].with_context(active_test=False)
        account = Account.search([*Account._check_company_domain(company), ("code", "=", code)], limit=1)
        if account:
            self.env["ir.model.data"]._update_xmlids(
                [{"xml_id": self.company_xmlid(xmlid, company), "record": account, "noupdate": True}]
            )

    def _l10n_do_fiscal_preset_withholding_roles(self):
        for role in ("itbis", "isr"):
            tax = self.ref(f"l10n_do_fiscal_wh_professional_{role}", raise_if_not_found=False)
            if not tax or tax.l10n_do_tax_classification:
                continue
            values = {"l10n_do_tax_classification": f"{role}_withholding_professional"}
            if role == "itbis" and not tax.l10n_do_fiscal_withholding_itbis_tax_id:
                values["l10n_do_fiscal_withholding_itbis_tax_id"] = self.ref("tax_18_purch_serv").id
            tax._l10n_do_fiscal_preset_classification(values)

    def _post_load_data(self, template_code, company, template_data):
        result = super()._post_load_data(template_code, company, template_data)
        (company or self.env.company)._l10n_do_fiscal_preset_tax_metadata()
        (company or self.env.company)._l10n_do_fiscal_ensure_final_consumer()
        if template_code == "do":
            self.with_company(company or self.env.company)._l10n_do_fiscal_preset_withholding_roles()
            # Dominican businesses commonly price in US dollars; the DGII rate keeps it current.
            self.env.ref("base.USD").sudo().active = True
        return result
