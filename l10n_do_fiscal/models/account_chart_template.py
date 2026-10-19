import logging

from odoo import Command, api, models
from odoo.addons.account.models.chart_template import template
from odoo.exceptions import ValidationError

from .account_tax import DO_TAX_METADATA_PRESETS, DO_WITHHOLDING_CLASSIFICATIONS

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

# Odoo's records for professional services from a resident individual, which carry the payment-stage withholding.
DO_PROFESSIONAL_SERVICES_POSITION = "position_person_services_15"
DO_PROFESSIONAL_SERVICES_GROUP = "tax_group_person_services_15"
DO_PROFESSIONAL_SERVICES_WITHHOLDINGS = {
    "ret_100_tax_person": ("itbis_withholding", "itbis_withholding_professional"),
    "ret_15_income_person": ("isr_withholding", "isr_withholding_professional"),
}
# The professional-services position and taxes that this add-on created before Odoo had its own, and Odoo's equivalent.
DO_FISCAL_PROFESSIONAL_DUPLICATES = {
    "l10n_do_fiscal_professional_tax_group": DO_PROFESSIONAL_SERVICES_GROUP,
    "l10n_do_fiscal_wh_professional_itbis": "ret_100_tax_person",
    "l10n_do_fiscal_wh_professional_isr": "ret_15_income_person",
}

# Odoo's Dominican template posts cash register differences to the cash discount accounts.
DO_CASH_DIFFERENCE_ACCOUNTS = (
    ("default_cash_difference_income_account_id", "profit_account_id", "l10n_do_42040400", "l10n_do_42040300"),
    ("default_cash_difference_expense_account_id", "loss_account_id", "l10n_do_61081000", "l10n_do_61080100"),
)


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
        """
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
            "ret_75_tax_nonformal_sale": {"active": False},
        }

    @template("do", "account.fiscal.position")
    def _get_do_fiscal_comprobante_de_compras_position(self):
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

    def _l10n_do_fiscal_new_records(self, data):
        """Keep the values of the records that the company's chart has not created yet.

        When an add-on is installed, Odoo writes its template data over the records every company with the chart
        already has. The install hook adjusts those instead: it leaves alone a journal with posted entries, which Odoo
        refuses to switch to fiscal documents, and a tax the company configured another way.
        """
        return {xmlid: values for xmlid, values in data.items() if not self.ref(xmlid, raise_if_not_found=False)}

    @template("do", "account.tax")
    def _get_do_fiscal_tax_classifications(self):
        # The professional-services ITBIS is classified after loading: its constraint needs the billed ITBIS, which
        # the loader links only once every tax exists.
        return self._l10n_do_fiscal_new_records(
            {
                xmlid: {"l10n_do_tax_classification": classification}
                for xmlid, classification in DO_TAX_METADATA_PRESETS.items()
                if classification != "itbis_withholding_professional"
            }
        )

    @template("do", "account.journal")
    def _get_do_fiscal_journals(self):
        return self._l10n_do_fiscal_new_records(
            {xmlid: {"l10n_latam_use_documents": True} for xmlid in ("sale", "purchase")}
        )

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
        return {xmlid: {"is_withholding_tax": True} for xmlid in purchases + sales}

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

    def _l10n_do_fiscal_load_missing_withholding_data(self, company):
        chart = self.with_company(company)
        chart._l10n_do_fiscal_adopt_existing_withholding_base_account(company)
        if not chart.ref("l10n_do_fiscal_withholding_base_account", raise_if_not_found=False):
            chart._load_data({"account.account": chart._get_do_fiscal_withholding_base_account()})
        if not company.withholding_tax_base_account_id:
            company.withholding_tax_base_account_id = chart.ref("l10n_do_fiscal_withholding_base_account")
        chart._l10n_do_fiscal_adopt_professional_services(company)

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
        """Give Odoo's professional-services group of a company whose chart predates this add-on version the
        payment-stage withholding, and return whether it has it.

        A group that no entry used yet bills the ITBIS of services, as a new chart's does; one already used keeps the
        ITBIS it has. A withholding that the company classified another way is left alone, and so is the group.
        """
        chart = self.with_company(company)
        group = chart.ref(DO_PROFESSIONAL_SERVICES_GROUP, raise_if_not_found=False)
        withholdings = {
            chart.ref(xmlid, raise_if_not_found=False): roles
            for xmlid, roles in DO_PROFESSIONAL_SERVICES_WITHHOLDINGS.items()
        }
        if (
            not group
            or not all(withholdings)
            or any(tax.l10n_do_tax_classification not in (False, *roles) for tax, roles in withholdings.items())
        ):
            return False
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
                for tax, (_ordinary, professional) in withholdings.items():
                    values = {
                        "is_withholding_tax": True,
                        "price_include_override": "tax_excluded",
                        "is_base_affected": False,
                        "l10n_do_tax_classification": professional,
                    }
                    if tax == itbis:
                        values["l10n_do_fiscal_withholding_itbis_tax_id"] = chart._l10n_do_fiscal_billed_itbis(
                            group, itbis | isr
                        ).id
                    tax.write(values)
        except ValidationError as error:
            _logger.info("%s keeps Odoo's professional-services taxes as they are: %s", company.name, error)
            return False
        return True

    def _l10n_do_fiscal_retire_professional_duplicates(self, company):
        """Archive the professional-services position and taxes that this add-on created before Odoo had its own, and
        point the contacts, products, and fiscal positions that used them at Odoo's.

        Posted entries keep the archived taxes. The archived group still computes the withholding of a bill being paid,
        so its ITBIS and ISR stay active while such a bill, a draft, or a purchase order still to be billed uses them.
        """
        chart = self.with_company(company)
        position = chart.ref("l10n_do_fiscal_professional_position", raise_if_not_found=False)
        replacements = {
            duplicate: chart.ref(xmlid)
            for duplicate_xmlid, xmlid in DO_FISCAL_PROFESSIONAL_DUPLICATES.items()
            if (duplicate := chart.ref(duplicate_xmlid, raise_if_not_found=False))
        }
        if not position and not replacements:
            return
        Tax = self.env["account.tax"].with_context(active_test=False)
        duplicates = Tax.union(replacements)
        group = chart.ref("l10n_do_fiscal_professional_tax_group", raise_if_not_found=False)
        core_position = chart.ref(DO_PROFESSIONAL_SERVICES_POSITION)
        if position:
            Partner = self.env["res.partner"].with_company(company).with_context(active_test=False)
            Partner.search(
                [("property_account_position_id", "=", position.id)]
            ).property_account_position_id = core_position
        if group:
            replacements[group].fiscal_position_ids = [
                Command.link(other.id) for other in group.fiscal_position_ids if other != position
            ]
        Product = self.env["product.template"].with_context(active_test=False)
        for duplicate, replacement in replacements.items():
            Product.search([("supplier_taxes_id", "in", duplicate.ids)]).supplier_taxes_id = [
                Command.unlink(duplicate.id),
                Command.link(replacement.id),
            ]
        if position:
            position.active = False
        if group:
            group.active = False
        open_moves = self.env["account.move"].search_count(
            [
                ("company_id", "=", company.id),
                ("move_type", "in", ("in_invoice", "in_refund")),
                ("line_ids.tax_ids", "in", duplicates.ids),
                "|",
                ("state", "=", "draft"),
                "&",
                ("state", "=", "posted"),
                ("payment_state", "in", ("not_paid", "partial")),
            ]
        )
        # Purchase is optional. A bill created from an order line takes the line's taxes.
        open_orders = "purchase.order.line" in self.env and self.env["purchase.order.line"].search_count(
            [
                ("company_id", "=", company.id),
                ("tax_ids", "in", duplicates.ids),
                ("order_id.state", "!=", "cancel"),
                ("order_id.invoice_status", "!=", "invoiced"),
            ]
        )
        if open_moves or open_orders:
            _logger.info(
                "%s: %s bills still to be paid or in draft, and %s purchase order lines still to be billed, keep the "
                "archived professional-services group; its ITBIS and ISR withholdings stay active until they are "
                "paid.",
                company.name,
                open_moves,
                open_orders,
            )
        else:
            duplicates.filtered(lambda tax: tax != group).active = False

    @api.model
    def _l10n_do_fiscal_update_existing_companies(self):
        """Give Dominican companies whose chart predates them the cash difference accounts and ITBIS labels.

        The install hook and the upgrade to 20.0.3.6.0 run it. It changes only accounts still on Odoo's defaults and
        untranslated labels.
        """
        companies = self.env["res.company"].search([("chart_template", "=", "do")])
        if not companies:
            return
        for company in companies:
            self._l10n_do_fiscal_use_cash_difference_accounts(company)
        self._load_translations(companies=companies)

    @api.model
    def _l10n_do_fiscal_use_core_professional_services(self):
        """Move each Dominican company from this add-on's professional-services position and taxes to Odoo's.

        The upgrade to 20.0.3.7.0 runs it. A company whose Odoo taxes cannot take the treatment keeps its own.
        """
        for company in self.env["res.company"].search([("chart_template", "=", "do")]):
            chart = self.with_company(company)
            if chart._l10n_do_fiscal_adopt_professional_services(company):
                chart._l10n_do_fiscal_retire_professional_duplicates(company)
            elif chart.ref("l10n_do_fiscal_professional_tax_group", raise_if_not_found=False):
                _logger.warning(
                    "%s keeps its own professional-services position and taxes: Odoo's are configured another way.",
                    company.name,
                )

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
            self.with_company(company or self.env.company)._l10n_do_fiscal_preset_withholding_roles()
            # Dominican businesses commonly price in US dollars.
            self.env.ref("base.USD").sudo().active = True
        return result
