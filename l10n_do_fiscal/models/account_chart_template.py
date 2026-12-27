import logging
from copy import deepcopy

from odoo import Command, api, models
from odoo.addons.account.models.chart_template import template
from odoo.exceptions import ValidationError

from .account_tax import (
    DO_FOREIGN_ISR_TAX_XMLIDS,
    DO_NG0226_EXEMPT_TAX_XMLIDS,
    DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS,
    DO_TAX_METADATA_PRESETS,
    DO_WITHHOLDING_CLASSIFICATIONS,
)

_logger = logging.getLogger(__name__)

DO_ITBIS_TAX_XMLIDS = (
    "tax_18_sale",
    "tax_16_sale",
    "tax_0_sale_itbis",
    "tax_0_sale",
    "tax_18_of_10",
    "tax_18_purch",
    "tax_16_purch",
    "tax_0_purch",
    "tax_18_purch_serv",
    "tax_18_importation",
    "tax_18_property_cost",
    "tax_18_serv_cost",
    "tax_18_10_total_mount",
)

# The exempt sales tax under To Take Away, which leaves the legal tip off takeaway and delivery sales.
DO_TAKEAWAY_EXEMPT_TAX = "l10n_do_fiscal_tax_0_sale_takeout"

# Odoo's records for professional services from a resident individual, which carry the payment-stage withholding.
DO_PROFESSIONAL_SERVICES_GROUP = "tax_group_person_services_15"
DO_PROFESSIONAL_SERVICES_WITHHOLDINGS = {
    "ret_100_tax_person": "itbis_withholding_professional",
    "ret_15_income_person": "isr_withholding_professional",
}

# Odoo's Dominican template posts cash register differences to the cash discount accounts.
DO_CASH_DIFFERENCE_ACCOUNTS = (
    ("default_cash_difference_income_account_id", "profit_account_id", "l10n_do_42040400", "l10n_do_42040300"),
    ("default_cash_difference_expense_account_id", "loss_account_id", "l10n_do_61081000", "l10n_do_61080100"),
)


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    @template("do", "account.journal")
    def _get_do_fiscal_payment_journals(self):
        journals = {}
        for form, journal_type, name, spanish in (
            ("cash", "cash", "Cash", "Caja"),
            ("card", "bank", "Card receipts", "Cobros con tarjeta"),
        ):
            xmlid = f"l10n_do_fiscal_{form}"
            existing = (
                self.env["account.journal"]
                .with_context(active_test=False)
                .search(
                    [
                        ("company_id", "=", self.env.company.id),
                        ("type", "=", journal_type),
                        ("l10n_do_payment_form", "=", form),
                        ("currency_id", "in", (False, self.env.company.currency_id.id)),
                    ],
                    limit=1,
                )
            )
            current = self.ref(xmlid, raise_if_not_found=False)
            if current or not existing:
                if current and (suffix := current.with_context(lang="en_US").name.removeprefix(name)).startswith(" ("):
                    spanish += suffix
                if not current:
                    original_name, original_spanish = name, spanish
                    suffix = 2
                    # Core adopts journals by type and name on install, even across currencies or payment forms.
                    while (
                        self.env["account.journal"]
                        .with_context(active_test=False)
                        .search_count(
                            [
                                ("company_id", "=", self.env.company.id),
                                ("type", "=", journal_type),
                                ("name", "in", (name, spanish)),
                            ],
                            limit=1,
                        )
                    ):
                        name, spanish = f"{original_name} ({suffix})", f"{original_spanish} ({suffix})"
                        suffix += 1
                journals[xmlid] = {
                    "name": name,
                    "name@es": spanish,
                    "type": journal_type,
                    "l10n_do_payment_form": form,
                }
        return journals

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

    @template("do", "account.account")
    def _get_do_fiscal_account_types(self):
        """Classify the chart's current liabilities as current, and keep trade accounts for trade balances.

        Odoo's template marks everything under group 21 "Pasivo Corriente" except trade payables as non-current, and
        loans, payroll, social security, and balances with shareholders or employees as trade payables or
        receivables. The DGII's IR-2 balance sheet lists taxes payable, loans, and other payables among short-term
        creditors, apart from supplier payables, and NIIF para PYMES 4.7 makes a liability current when it is due
        within twelve months.
        """
        trade_payables = {"21010200", "21010300", "21010400"}
        trade_receivables = {"11030101", "11030201", "11030203", "11030210"}
        corrections = {}
        for xmlid, account in self._parse_csv("do", "account.account", module="l10n_do").items():
            code, account_type = account.get("code") or "", account.get("account_type")
            if len(code) != 8:
                continue
            if code.startswith("21") and code not in trade_payables and account_type != "liability_current":
                corrections[xmlid] = {"account_type": "liability_current"}
            elif account_type == "asset_receivable" and code not in trade_receivables:
                corrections[xmlid] = {"account_type": "asset_current"}
        return corrections

    @template("do", "account.tax")
    def _get_do_fiscal_comprobante_de_compras_taxes(self):
        """Withhold 100% of the ITBIS on a Comprobante de Compras, as Norma General 05-19 (Art. 7, Párrafo II) requires
        in all cases. It repealed the 75% of Norma General 08-10 that the template still carries.

        A business that issues its own NCF is never the unregistered supplier a buyer issues a Comprobante de Compras
        to, so the sales copy is archived.

        Odoo 20.0 withholds the 100% itself from odoo/odoo@89ffcfcac, under new XML IDs, and its template then has
        none of the 75% records this changes.
        """
        archived_sale = {"ret_75_tax_nonformal_sale": {"active": False}}
        if "ret_75_tax_nonformal" not in self._l10n_do_fiscal_template_taxes():
            return archived_sale
        description = "Withholding 100% ITBIS on a Comprobante de Compras (N05-19)"
        return {
            "ret_75_tax_nonformal": {
                "name": "-100% ITBIS (N05-19)",
                "description": description,
                "invoice_label": description,
                "description@es": "Retención 100% ITBIS en Comprobante de Compras (N05-19)",
                "amount": -18.0,
            },
            "tax_group_nonformal": {
                "name": "100% Compras",
                "description": "Withholding on a Comprobante de Compras (100%)",
                "invoice_label": "Withholding on a Comprobante de Compras (100%)",
                "description@es": "Retención en Comprobante de Compras (100%)",
            },
            **archived_sale,
        }

    @template("do", "account.fiscal.position")
    def _get_do_fiscal_comprobante_de_compras_position(self):
        if "position_nonformal" not in self._parse_csv("do", "account.fiscal.position", module="l10n_do"):
            return {}
        return {
            "position_nonformal": {
                "name": "Unregistered Supplier (Comprobante de Compras)",
                "name@es": "Proveedor no registrado (Comprobante de Compras)",
            }
        }

    @template("do", "account.tax")
    def _get_do_fiscal_itbis_labels(self):
        """Print the ITBIS on Spanish invoices and bills in Spanish.

        Odoo's template translates the description of these taxes but not the label that documents print, so the
        label takes the Spanish description.
        """
        taxes = self._parse_csv("do", "account.tax", module="l10n_do")
        return {xmlid: {"invoice_label@es": taxes[xmlid]["description@es"]} for xmlid in DO_ITBIS_TAX_XMLIDS}

    @template("do", "account.tax")
    def _get_do_fiscal_takeaway_exempt_tax(self):
        """Keep an exempt sale exempt under To Take Away, the position that leaves the legal tip off.

        A fiscal position removes a tax that lists only other positions. The template's exempt sales tax lists only
        Regímenes Especiales, where it replaces ITBIS 18%, so it cannot list To Take Away too: there it would replace
        ITBIS 18% as well. This copy replaces it under To Take Away instead.
        """
        exempt = deepcopy(self._parse_csv("do", "account.tax", module="l10n_do")["tax_0_sale"])
        taxes = {
            DO_TAKEAWAY_EXEMPT_TAX: {
                **exempt,
                "name": "ITBIS Exempt (To Take Away)",
                "name@es": "Exento ITBIS (Para Llevar)",
                "invoice_label@es": exempt["description@es"],
                "fiscal_position_ids": "position_restaurant_takeout",
                "original_tax_ids": "tax_0_sale",
                "l10n_do_tax_classification": "exempt",
            }
        }
        self._deref_account_tags("do", taxes)
        return taxes

    @template("do", "account.tax")
    def _get_do_fiscal_cost_itbis_taxes(self):
        """Post non-deductible ITBIS to the purchase line's own account rather than to cost of sales.

        ITBIS that cannot be advanced is part of what was bought: the inventory or fixed-asset cost (NIIF para PYMES
        13.6 and 17.10), or the expense. Without an account on the tax line, Odoo posts the tax to the account of the
        line it applies to.
        """
        taxes = {
            xmlid: {
                "repartition_line_ids": [
                    Command.create({"repartition_type": repartition_type, "document_type": document_type, **tags})
                    for document_type in ("invoice", "refund")
                    for repartition_type, tags in (("base", {}), ("tax", {"tag_ids": "tax.cost.purchase"}))
                ]
            }
            for xmlid in ("tax_18_property_cost", "tax_18_serv_cost")
        }
        self._deref_account_tags("do", taxes)
        return taxes

    def _l10n_do_fiscal_template_taxes(self):
        """The XML IDs of the taxes in Odoo's Dominican template.

        They change with the Odoo 20.0 revision, and data for an XML ID the template lacks creates a tax from that data
        alone, which defaults to a sales tax.
        """
        return self._parse_csv("do", "account.tax", module="l10n_do").keys()

    def _l10n_do_fiscal_new_records(self, data):
        """Keep the values of the records that the company's chart has not created yet.

        When an add-on is installed, Odoo writes its template data over the records every company with the chart
        already has. The install hook adjusts those instead, leaving alone what the company already uses.
        """
        return {xmlid: values for xmlid, values in data.items() if not self.ref(xmlid, raise_if_not_found=False)}

    @template("do", "account.tax")
    def _get_do_fiscal_tax_classifications(self):
        """Classify the chart's taxes, and an existing chart's unclassified taxes when the add-on is installed.

        The professional-services ITBIS is classified after loading: its constraint needs the billed ITBIS, which the
        loader links only once every tax exists. On an existing chart, the install hook classifies both
        professional-services withholdings with the fields they need, and a tax the company classified or turned into
        another kind of tax is left alone.
        """
        classifications = {}
        template = self._l10n_do_fiscal_template_taxes()
        for xmlid, classification in DO_TAX_METADATA_PRESETS.items():
            if classification == "itbis_withholding_professional" or xmlid not in template:
                continue
            tax = self.ref(xmlid, raise_if_not_found=False)
            if tax and (
                tax.l10n_do_tax_classification
                or classification in DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS
                or (
                    tax.type_tax_use == "sale"
                    if classification in DO_WITHHOLDING_CLASSIFICATIONS
                    else tax.is_withholding_tax
                )
            ):
                continue
            classifications[xmlid] = {"l10n_do_tax_classification": classification}
        return classifications

    @template("do", "account.tax")
    def _get_do_fiscal_payment_time_withholdings(self):
        """Withhold ITBIS and ISR when the bill or invoice is paid, not when it is recorded.

        The ITBIS withholding norms trigger on payment ("cuando paguen", Norma General 02-05 Art. 1 and 3), and the
        606 reports a withholding only with its payment date. A Comprobante de Compras (E41) still states the amounts
        when it is issued, computed from these taxes.
        """
        purchases = [xmlid for xmlid, kind in DO_TAX_METADATA_PRESETS.items() if kind in DO_WITHHOLDING_CLASSIFICATIONS]
        sales = [
            "ret_100_tax_person_sale",
            "ret_10_income_person_sale",
            "ret_10_income_rent_sale",
            "ret_30_tax_freelance_sale",
            "ret_30_tax_moral_sale",
            "ret_5_income_gov",
        ]
        template = self._l10n_do_fiscal_template_taxes()
        return {xmlid: {"is_withholding_tax": True} for xmlid in purchases + sales if xmlid in template}

    @template("do", "account.tax")
    def _get_do_fiscal_ng0226_exempt_taxes(self):
        """Preset NG 02-2026 e-CF exemption only on NG 02-05 (30% services) and NG 07-09 (100% security)."""
        template = self._l10n_do_fiscal_template_taxes()
        return {xmlid: {"l10n_do_exempt_ng0226": True} for xmlid in DO_NG0226_EXEMPT_TAX_XMLIDS if xmlid in template}

    @template("do", "account.tax")
    def _get_do_fiscal_foreign_isr_taxes(self):
        """Clear domestic 606 ISR types on foreign remittance taxes so B17/E47 never emit 606 Cols 17-18."""
        template = self._l10n_do_fiscal_template_taxes()
        return {xmlid: {"l10n_do_isr_type": False} for xmlid in DO_FOREIGN_ISR_TAX_XMLIDS if xmlid in template}

    @template("do", "res.company")
    def _get_do_res_company(self):
        values = super()._get_do_res_company()
        values[self.env.company.id].update(
            {company_field: cash_xmlid for company_field, *_, cash_xmlid in DO_CASH_DIFFERENCE_ACCOUNTS}
        )
        return values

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

    def _l10n_do_fiscal_existing_final_consumer(self):
        """Return the contact the company already sells to final consumers with, so the chart adds no second one.

        A business that invoiced on Odoo before this add-on often has its own «Consumidor final» contact.
        """
        company = self.env.company
        return company.l10n_do_final_consumer_partner_id or self.env["res.partner"].search(
            [
                ("name", "=ilike", "consumidor final"),
                ("vat", "in", (False, "")),
                ("parent_id", "=", False),
                ("company_id", "in", (False, company.id)),
            ],
            order="id",
            limit=1,
        )

    @template("do", "res.partner")
    def _get_do_fiscal_final_consumer(self):
        if self._l10n_do_fiscal_existing_final_consumer():
            return {}
        return {"l10n_do_fiscal_final_consumer": {"name": "Consumidor final", "company_id": self.env.company.id}}

    @template("do", "res.company")
    def _get_do_fiscal_final_consumer_company(self):
        # A branch loads only this section, so it takes its parent company's final consumer.
        company = self.env.company
        if company.l10n_do_final_consumer_partner_id:
            return {}
        consumer = self._l10n_do_fiscal_existing_final_consumer()
        return {company.id: {"l10n_do_final_consumer_partner_id": consumer.id or "l10n_do_fiscal_final_consumer"}}

    @template("do", "account.tax")
    def _get_do_fiscal_professional_services_taxes(self):
        """Withhold Odoo's professional-services ITBIS and ISR at payment, on the ITBIS of services.

        The group bills the ITBIS of services, which the IT-1 reports in box III.23 (ITBIS paid for deductible
        services), rather than the ITBIS on local purchases of goods (III.22). The withholdings apply to the price
        before taxes.
        """
        withholdings = {
            xmlid: {"price_include_override": "tax_excluded", "is_base_affected": False}
            for xmlid in DO_PROFESSIONAL_SERVICES_WITHHOLDINGS
        }
        group = self._l10n_do_fiscal_new_records(
            {
                DO_PROFESSIONAL_SERVICES_GROUP: {
                    "children_tax_ids": ",".join(("tax_18_purch_serv", *DO_PROFESSIONAL_SERVICES_WITHHOLDINGS))
                }
            }
        )
        return withholdings | group

    def _l10n_do_fiscal_billed_itbis(self, group, withholdings):
        """Return the 18% ITBIS that `group` bills besides its withholdings, preferring the ITBIS of services."""
        itbis = (group.children_tax_ids - withholdings).filtered(
            lambda tax: tax.amount_type == "percent" and tax.amount == 18 and not tax.is_withholding_tax
        )
        services = self.ref("tax_18_purch_serv", raise_if_not_found=False)
        return services if services and services in itbis else itbis[:1]

    def _l10n_do_fiscal_preset_withholding_roles(self):
        """Classify a new chart's professional-services ITBIS, with the ITBIS its group bills."""
        itbis = self.ref("ret_100_tax_person", raise_if_not_found=False)
        group = self.ref(DO_PROFESSIONAL_SERVICES_GROUP, raise_if_not_found=False)
        if not itbis or not group or itbis.l10n_do_tax_classification:
            return
        itbis._l10n_do_fiscal_preset_classification(
            {
                "l10n_do_tax_classification": "itbis_withholding_professional",
                "l10n_do_fiscal_withholding_itbis_tax_id": self._l10n_do_fiscal_billed_itbis(group, itbis).id,
            }
        )

    def _l10n_do_fiscal_adopt_professional_services(self, company):
        """Give Odoo's professional-services group of a company whose chart predates the install the payment-stage
        withholding.

        A group that no entry used yet bills the ITBIS of services, as a new chart's does; one already used keeps the
        ITBIS it has. A withholding that the company classified another way is left alone, and so is the group.
        """
        chart = self.with_company(company)
        group = chart.ref(DO_PROFESSIONAL_SERVICES_GROUP, raise_if_not_found=False)
        withholdings = {
            chart.ref(xmlid, raise_if_not_found=False): classification
            for xmlid, classification in DO_PROFESSIONAL_SERVICES_WITHHOLDINGS.items()
        }
        if (
            not group
            or not all(withholdings)
            or any(tax.l10n_do_tax_classification not in (False, value) for tax, value in withholdings.items())
        ):
            return
        itbis, isr = withholdings
        goods = chart.ref("tax_18_purch", raise_if_not_found=False)
        services = chart.ref("tax_18_purch_serv", raise_if_not_found=False)
        try:
            with self.env.cr.savepoint():
                if (
                    goods
                    and services
                    and goods in group.children_tax_ids
                    and not self.env["account.move.line"].search_count([("tax_ids", "in", group.ids)], limit=1)
                ):
                    group.children_tax_ids = [Command.unlink(goods.id), Command.link(services.id)]
                for tax, classification in withholdings.items():
                    values = {
                        "is_withholding_tax": True,
                        "price_include_override": "tax_excluded",
                        "is_base_affected": False,
                        "l10n_do_tax_classification": classification,
                    }
                    if tax == itbis:
                        values["l10n_do_fiscal_withholding_itbis_tax_id"] = chart._l10n_do_fiscal_billed_itbis(
                            group, itbis | isr
                        ).id
                    tax.write(values)
        except ValidationError as error:
            _logger.info("%s keeps Odoo's professional-services taxes as they are: %s", company.name, error)

    @api.model
    def _l10n_do_fiscal_update_existing_companies(self):
        """Give Dominican companies whose chart predates them the cash difference accounts and ITBIS labels.

        The install hook runs it. It changes only accounts still on Odoo's defaults and untranslated labels.
        """
        companies = self.env["res.company"].search([("chart_template", "=", "do")])
        if not companies:
            return
        for company in companies:
            self._l10n_do_fiscal_use_cash_difference_accounts(company)
            self._l10n_do_fiscal_sync_tax_policy_flags(company)
        self._load_translations(companies=companies)

    def _l10n_do_fiscal_sync_tax_policy_flags(self, company):
        """Apply NG 02-2026 exemption flags and clear domestic 606 ISR types on foreign remittance taxes."""
        chart = self.with_company(company)
        for xmlid in DO_NG0226_EXEMPT_TAX_XMLIDS:
            tax = chart.ref(xmlid, raise_if_not_found=False)
            if tax and not tax.l10n_do_exempt_ng0226:
                tax.l10n_do_exempt_ng0226 = True
        for xmlid in DO_FOREIGN_ISR_TAX_XMLIDS:
            tax = chart.ref(xmlid, raise_if_not_found=False)
            if tax and tax.l10n_do_isr_type:
                tax.l10n_do_isr_type = False

    def _l10n_do_fiscal_use_cash_difference_accounts(self, company):
        """Move the company defaults and journals still on the cash discount accounts to the surplus and shortage."""
        chart = self.with_company(company)
        Journal = self.env["account.journal"].with_context(active_test=False)
        for company_field, journal_field, discount_xmlid, cash_xmlid in DO_CASH_DIFFERENCE_ACCOUNTS:
            discount = chart.ref(discount_xmlid, raise_if_not_found=False)
            cash = chart.ref(cash_xmlid, raise_if_not_found=False)
            if not discount or not cash:
                continue
            if company[company_field] == discount:
                company[company_field] = cash
            Journal.search(
                [
                    *Journal._check_company_domain(company),
                    ("type", "in", ("cash", "bank", "credit")),
                    (journal_field, "=", discount.id),
                ]
            ).write({journal_field: cash.id})

    def _post_load_data(self, template_code, company, template_data):
        result = super()._post_load_data(template_code, company, template_data)
        if template_code == "do":
            target_company = company or self.env.company
            chart = self.with_company(target_company)
            chart._l10n_do_fiscal_preset_withholding_roles()
            chart._l10n_do_fiscal_sync_tax_policy_flags(target_company)
            target_company._l10n_do_fiscal_setup_payment_journals()
        return result
