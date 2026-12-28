import logging
from copy import deepcopy

from odoo import Command, api, models
from odoo.addons.account.models.chart_template import template
from odoo.exceptions import ValidationError
from odoo.tools import SQL

from .account_tax import (
    DO_ADDITIONAL_TAX_PRESETS,
    DO_FOREIGN_ISR_TAX_XMLIDS,
    DO_NG0226_EXEMPT_TAX_XMLIDS,
    DO_STATE_ECF_EXEMPT_TAX_XMLIDS,
    DO_TAX_INDICATOR_PRESETS,
    DO_WITHHOLDING_PURCHASE_XMLIDS,
)

# Concept-named base and tax tags applied strictly in-place via Command.set on repartition_line.tag_ids.
# Preserves all existing upstream tags (such as A.50 and tax.isr.purchase) on every tax.
DO_CONCEPT_TAG_MAP = {
    "tax_18_sale": (
        ("l10n_do_fiscal.tag_base_itbis_18_sale",),
        ("l10n_do_fiscal.tag_tax_itbis_18_sale",),
    ),
    "tax_18_of_10": (
        (),
        ("l10n_do_fiscal.tag_tax_itbis_18_sale",),
    ),
    "tax_16_sale": (
        ("l10n_do_fiscal.tag_base_itbis_16_sale",),
        ("l10n_do_fiscal.tag_tax_itbis_16_sale",),
    ),
    "l10n_do_fiscal_tax_9_sale": (
        ("l10n_do_fiscal.tag_base_itbis_9_sale",),
        ("l10n_do_fiscal.tag_tax_itbis_9_sale",),
    ),
    "l10n_do_fiscal_tax_8_sale": (
        ("l10n_do_fiscal.tag_base_itbis_8_sale",),
        ("l10n_do_fiscal.tag_tax_itbis_8_sale",),
    ),
    "tax_0_sale_itbis": (
        ("l10n_do_fiscal.tag_base_itbis_0_sale",),
        ("l10n_do_fiscal.tag_tax_itbis_0_sale",),
    ),
    "tax_0_sale": (
        ("l10n_do_fiscal.tag_base_itbis_exempt_sale",),
        (),
    ),
    "l10n_do_fiscal_tax_0_sale_takeout": (
        ("l10n_do_fiscal.tag_base_itbis_exempt_sale",),
        (),
    ),
    "tax_18_purch": (
        ("l10n_do_fiscal.tag_base_itbis_18_purchase_goods",),
        ("l10n_do_fiscal.tag_tax_itbis_purchase_goods",),
    ),
    "tax_16_purch": (
        ("l10n_do_fiscal.tag_base_itbis_18_purchase_goods",),
        ("l10n_do_fiscal.tag_tax_itbis_purchase_goods",),
    ),
    "tax_18_purch_serv": (
        ("l10n_do_fiscal.tag_base_itbis_18_purchase_services",),
        ("l10n_do_fiscal.tag_tax_itbis_purchase_services",),
    ),
    "tax_18_10_total_mount": (
        (),
        ("l10n_do_fiscal.tag_tax_itbis_purchase_services",),
    ),
    "tax_18_importation": (
        ("l10n_do_fiscal.tag_base_itbis_18_purchase_imports",),
        ("l10n_do_fiscal.tag_tax_itbis_purchase_imports",),
    ),
    "tax_18_property_cost": (
        (),
        ("l10n_do_fiscal.tag_tax_itbis_cost_purchase",),
    ),
    "tax_18_serv_cost": (
        (),
        ("l10n_do_fiscal.tag_tax_itbis_cost_purchase",),
    ),
    "tax_10_telco": ((), ("l10n_do_fiscal.tag_tax_isc_purchase",)),
    "tax_2_telco": (
        (),
        ("l10n_do_fiscal.tag_tax_cdt_purchase", "l10n_do_fiscal.tag_tax_other_purchase"),
    ),
    "l10n_do_fiscal_tax_cdt_purchase": (
        (),
        ("l10n_do_fiscal.tag_tax_cdt_purchase", "l10n_do_fiscal.tag_tax_other_purchase"),
    ),
    "tax_tip_purch": ((), ("l10n_do_fiscal.tag_tax_tip_purchase",)),
    "tax_tip_sale": ((), ("l10n_do_fiscal.tag_tax_tip_sale",)),
    "ret_100_tax_person": (
        ("l10n_do_fiscal.tag_base_wh_itbis_individual",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_individual",),
    ),
    "ret_100_tax_nonprofit": (
        ("l10n_do_fiscal.tag_base_wh_itbis_nonprofit",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_nonprofit",),
    ),
    "ret_100_tax_security": (
        ("l10n_do_fiscal.tag_base_wh_itbis_security",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_security", "A.50"),
    ),
    "ret_30_tax_moral": (
        ("l10n_do_fiscal.tag_base_wh_itbis_services_30",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_services_30",),
    ),
    "ret_30_tax_freelance": (
        ("l10n_do_fiscal.tag_base_wh_itbis_services_30",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_services_30",),
    ),
    "ret_75_tax_nonformal": (
        ("l10n_do_fiscal.tag_base_wh_itbis_informal",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_informal",),
    ),
    "ret_100_tax_nonformal": (
        ("l10n_do_fiscal.tag_base_wh_itbis_informal",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_informal",),
    ),
    "ret_15_income_person": (
        ("l10n_do_fiscal.tag_base_wh_isr_fees",),
        ("l10n_do_fiscal.tag_tax_wh_isr_fees",),
    ),
    "ret_15_income_rent": (
        ("l10n_do_fiscal.tag_base_wh_isr_rent",),
        ("l10n_do_fiscal.tag_tax_wh_isr_rent",),
    ),
    "ret_10_income_dividend": (
        ("l10n_do_fiscal.tag_base_wh_isr_dividend",),
        ("l10n_do_fiscal.tag_tax_wh_isr_dividend",),
    ),
    "ret_3_income_person": (
        ("l10n_do_fiscal.tag_base_wh_isr_other_services",),
        ("l10n_do_fiscal.tag_tax_wh_isr_other_services",),
    ),
    "ret_2_income_transfer": (
        ("l10n_do_fiscal.tag_base_wh_isr_other_services",),
        ("l10n_do_fiscal.tag_tax_wh_isr_other_services",),
    ),
    "ret_3_income_article_70": (
        ("l10n_do_fiscal.tag_base_wh_isr_other_services",),
        ("l10n_do_fiscal.tag_tax_wh_isr_other_services",),
    ),
    "l10n_do_fiscal_ret_1_income_bovine": (
        ("l10n_do_fiscal.tag_base_wh_isr_bovine",),
        ("l10n_do_fiscal.tag_tax_wh_isr_bovine", "l10n_do.tag_tax_isr_purchase"),
    ),
    "ret_27_income_remittance": (
        ("l10n_do_fiscal.tag_base_wh_isr_foreign_27",),
        ("l10n_do_fiscal.tag_tax_wh_isr_foreign_27",),
    ),
    "ret_15_income_foreign_royalties_technology": (
        ("l10n_do_fiscal.tag_base_wh_isr_foreign_royalties_15",),
        ("l10n_do_fiscal.tag_tax_wh_isr_foreign_royalties_15",),
    ),
    "l10n_do_fiscal_ret_15_income_foreign_tech": (
        ("l10n_do_fiscal.tag_base_wh_isr_foreign_tech_15",),
        ("l10n_do_fiscal.tag_tax_wh_isr_foreign_tech_15", "l10n_do.tag_tax_isr_purchase"),
    ),
    "l10n_do_fiscal_ret_30_income_foreign_1b": (
        ("l10n_do_fiscal.tag_base_wh_isr_foreign_30",),
        ("l10n_do_fiscal.tag_tax_wh_isr_foreign_30", "l10n_do.tag_tax_isr_purchase"),
    ),
    "ret_100_tax_person_sale": (
        ("l10n_do_fiscal.tag_base_wh_itbis_sale",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_sale",),
    ),
    "ret_30_tax_moral_sale": (
        ("l10n_do_fiscal.tag_base_wh_itbis_sale",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_sale",),
    ),
    "ret_30_tax_freelance_sale": (
        ("l10n_do_fiscal.tag_base_wh_itbis_sale",),
        ("l10n_do_fiscal.tag_tax_wh_itbis_sale",),
    ),
    "ret_10_income_person_sale": (
        ("l10n_do_fiscal.tag_base_wh_isr_sale",),
        ("l10n_do_fiscal.tag_tax_wh_isr_sale",),
    ),
    "ret_10_income_rent_sale": (
        ("l10n_do_fiscal.tag_base_wh_isr_sale",),
        ("l10n_do_fiscal.tag_tax_wh_isr_sale",),
    ),
    "ret_5_income_gov": (
        ("l10n_do_fiscal.tag_base_wh_isr_sale",),
        ("l10n_do_fiscal.tag_tax_wh_isr_sale",),
    ),
}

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
DO_PROFESSIONAL_SERVICES_WITHHOLDINGS = ("ret_100_tax_person", "ret_15_income_person")

# Odoo's Dominican template posts cash register differences to the cash discount accounts.
DO_CASH_DIFFERENCE_ACCOUNTS = (
    ("default_cash_difference_income_account_id", "profit_account_id", "l10n_do_42040400", "l10n_do_42040300"),
    ("default_cash_difference_expense_account_id", "loss_account_id", "l10n_do_61081000", "l10n_do_61080100"),
)


_DO_PURCHASE_TYPE_EXACT = {
    "61020600": "11",
    "61021100": "11",
    "61070700": "11",
    "61020800": "3",
    "21021200": "9",
    "11100200": "3",
    "11100300": "11",
    "11100500": "2",
}

_DO_PURCHASE_TYPE_PREFIXES = (
    (("1201", "1204", "1205"), "10"),
    (("1105", "1301", "5101", "5102"), "9"),
    (("6101",), "1"),
    (("6102", "6103"), "2"),
    (("6104", "6105"), "4"),
    (("6106",), "5"),
    (("6107",), "7"),
    (("6108",), "8"),
    (("7102",), "6"),
)


def _l10n_do_fiscal_default_account_purchase_type(code):
    """Map a Dominican chart account code to its default Format 606 purchase category ('1'..'11')."""
    code = (code or "").strip()
    if not code:
        return False
    if code in _DO_PURCHASE_TYPE_EXACT:
        return _DO_PURCHASE_TYPE_EXACT[code]
    for prefixes, purchase_type in _DO_PURCHASE_TYPE_PREFIXES:
        if code.startswith(prefixes):
            return purchase_type
    return False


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

    @template("do", "account.account")
    def _get_do_fiscal_account_purchase_types(self):
        """Seed default Format 606 purchase categories on Dominican chart accounts."""
        result = {}
        for xmlid, account in self._parse_csv("do", "account.account", module="l10n_do").items():
            purchase_type = _l10n_do_fiscal_default_account_purchase_type(account.get("code"))
            if purchase_type:
                result[xmlid] = {"l10n_do_purchase_type": purchase_type}
        return result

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
                "l10n_do_invoicing_indicator": "4",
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
        """Preset e-CF invoicing indicators and additional tax codes on chart taxes without overwriting company edits.

        The professional-services ITBIS is linked after loading: its constraint needs the billed ITBIS, which the
        loader links only once every tax exists. On an existing chart, the install hook configures both
        professional-services withholdings with the fields they need.
        """
        presets = {}
        template = self._l10n_do_fiscal_template_taxes()
        for xmlid, indicator in DO_TAX_INDICATOR_PRESETS.items():
            if xmlid not in template:
                continue
            tax = self.ref(xmlid, raise_if_not_found=False)
            if tax and (tax.l10n_do_invoicing_indicator or tax.l10n_do_additional_tax_code or tax.is_withholding_tax):
                continue
            presets[xmlid] = {"l10n_do_invoicing_indicator": indicator}
        for xmlid, code in DO_ADDITIONAL_TAX_PRESETS.items():
            if xmlid not in template:
                continue
            tax = self.ref(xmlid, raise_if_not_found=False)
            if tax and (tax.l10n_do_additional_tax_code or tax.l10n_do_invoicing_indicator or tax.is_withholding_tax):
                continue
            presets[xmlid] = {"l10n_do_additional_tax_code": code}
        return presets

    @template("do", "account.tax")
    def _get_do_fiscal_payment_time_withholdings(self):
        """Withhold ITBIS and ISR when the bill or invoice is paid, not when it is recorded.

        The ITBIS withholding norms trigger on payment ("cuando paguen", Norma General 02-05 Art. 1 and 3), and the
        606 reports a withholding only with its payment date. A Comprobante de Compras (E41) still states the amounts
        when it is issued, computed from these taxes.
        """
        sales = [
            "ret_100_tax_person_sale",
            "ret_10_income_person_sale",
            "ret_10_income_rent_sale",
            "ret_30_tax_freelance_sale",
            "ret_30_tax_moral_sale",
            "ret_5_income_gov",
        ]
        template = self._l10n_do_fiscal_template_taxes()
        return {
            xmlid: {"is_withholding_tax": True}
            for xmlid in (*DO_WITHHOLDING_PURCHASE_XMLIDS, *sales)
            if xmlid in template
        }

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

    def _l10n_do_fiscal_phase1_new_tax_defs(self):
        """Return template definitions for the 4 Phase 1 statutory taxes."""
        accounts = self._parse_csv("do", "account.account", module="l10n_do")
        tech_account = "l10n_do_21030310" if "l10n_do_21030310" in accounts else "l10n_do_21030307"
        return {
            "l10n_do_fiscal_tax_020_bank": {
                "name": "0.20% Trans.",
                "description": "0.20% Bank Transfer (Ley 30-26, from 2026-07-03)",
                "description@es": "0.20% Transferencia Bancaria (Ley 30-26, desde 03/07/2026)",
                "invoice_label": "0.20% Bank Transfer (Ley 30-26, from 2026-07-03)",
                "invoice_label@es": "0.20% Transferencia Bancaria (Ley 30-26, desde 03/07/2026)",
                "amount": 0.2,
                "amount_type": "percent",
                "type_tax_use": "none",
                "tax_group_id": "tax_group_other_tax",
                "price_include_override": "tax_included",
            },
            "l10n_do_fiscal_ret_1_income_bovine": {
                "name": "-1% ISR Bovino (N04-25)",
                "description": "Withholding 1% Income Tax Bovine Livestock (N04-25)",
                "description@es": "Retención 1% ISR Ganado Bovino (N04-25)",
                "invoice_label": "-1% ISR (N04-25)",
                "invoice_label@es": "-1% ISR (N04-25)",
                "amount": -1.0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "tax_group_id": "tax_group_isr",
                "is_withholding_tax": True,
                "l10n_do_isr_type": "9",
                "repartition_line_ids": [
                    Command.create({"repartition_type": "base", "document_type": "invoice"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "invoice",
                            "account_id": "l10n_do_21030309",
                        }
                    ),
                    Command.create({"repartition_type": "base", "document_type": "refund"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "refund",
                            "account_id": "l10n_do_21030309",
                        }
                    ),
                ],
            },
            "l10n_do_fiscal_ret_15_income_foreign_tech": {
                "name": "-15% ISR Tech Ext. (Art. 305-2)",
                "description": "Withholding 15% ISR Foreign Software, Online Ads & Data (Art. 305-2)",
                "description@es": "Retención 15% ISR Software, Publicidad en Línea y Datos al Exterior (Art. 305-2)",
                "invoice_label": "-15% ISR (Art. 305-2)",
                "invoice_label@es": "-15% ISR (Art. 305-2)",
                "amount": -15.0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "tax_group_id": "tax_group_isr",
                "is_withholding_tax": True,
                "l10n_do_isr_type": False,
                "repartition_line_ids": [
                    Command.create({"repartition_type": "base", "document_type": "invoice"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "invoice",
                            "account_id": tech_account,
                        }
                    ),
                    Command.create({"repartition_type": "base", "document_type": "refund"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "refund",
                            "account_id": tech_account,
                        }
                    ),
                ],
            },
            "l10n_do_fiscal_tax_group_gov_sale": {
                "name": "18% ITBIS + -5% ISR Gov.",
                "description": "18% ITBIS with 5% Government ISR Withholding",
                "description@es": "18% ITBIS con Retención 5% ISR Gubernamental",
                "amount": 18.0,
                "amount_type": "group",
                "type_tax_use": "sale",
                "tax_group_id": "tax_group_itbis_18",
                "children_tax_ids": "tax_18_sale,ret_5_income_gov",
                "fiscal_position_ids": "position_gov",
                "original_tax_ids": "tax_18_sale",
            },
        }

    def _l10n_do_fiscal_phase2_new_tax_defs(self):
        """Return template definitions for inactive Phase 2 statutory taxes (never altering existing active taxes)."""
        return {
            "l10n_do_fiscal_tax_9_sale": {
                "name": "9% ITBIS (Ley 690-16)",
                "description": "9% ITBIS Sales (Ley 690-16)",
                "description@es": "9% ITBIS Ventas (Ley 690-16)",
                "invoice_label": "9% ITBIS",
                "invoice_label@es": "9% ITBIS",
                "amount": 9.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": "tax_group_itbis_18",
                "active": False,
                "repartition_line_ids": [
                    Command.create({"repartition_type": "base", "document_type": "invoice"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "invoice",
                            "account_id": "l10n_do_21030102",
                        }
                    ),
                    Command.create({"repartition_type": "base", "document_type": "refund"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "refund",
                            "account_id": "l10n_do_21030102",
                        }
                    ),
                ],
            },
            "l10n_do_fiscal_tax_8_sale": {
                "name": "8% ITBIS (Ley 690-16)",
                "description": "8% ITBIS Sales (Ley 690-16)",
                "description@es": "8% ITBIS Ventas (Ley 690-16)",
                "invoice_label": "8% ITBIS",
                "invoice_label@es": "8% ITBIS",
                "amount": 8.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": "tax_group_itbis_18",
                "active": False,
                "repartition_line_ids": [
                    Command.create({"repartition_type": "base", "document_type": "invoice"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "invoice",
                            "account_id": "l10n_do_21030102",
                        }
                    ),
                    Command.create({"repartition_type": "base", "document_type": "refund"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "refund",
                            "account_id": "l10n_do_21030102",
                        }
                    ),
                ],
            },
            "l10n_do_fiscal_ret_30_income_foreign_1b": {
                "name": "-30% ISR Ext. >RD$1B (Ley 30-26)",
                "description": "Withholding 30% ISR Foreign Remittance >RD$1B (Ley 30-26)",
                "description@es": "Retención 30% ISR Remesas al Exterior >RD$1,000M (Ley 30-26)",
                "invoice_label": "-30% ISR (Ley 30-26)",
                "invoice_label@es": "-30% ISR (Ley 30-26)",
                "amount": -30.0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "tax_group_id": "tax_group_isr",
                "is_withholding_tax": True,
                "l10n_do_isr_type": False,
                "active": False,
                "repartition_line_ids": [
                    Command.create({"repartition_type": "base", "document_type": "invoice"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "invoice",
                            "account_id": "l10n_do_21030307",
                        }
                    ),
                    Command.create({"repartition_type": "base", "document_type": "refund"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "refund",
                            "account_id": "l10n_do_21030307",
                        }
                    ),
                ],
            },
            "l10n_do_fiscal_tax_cdt_purchase": {
                "name": "2% CDT Telecom",
                "description": "2% CDT Telecom Contribution",
                "description@es": "2% CDT Contribución Telecomunicaciones",
                "invoice_label": "2% CDT Telecom",
                "invoice_label@es": "2% CDT Telecom",
                "amount": 2.0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "tax_group_id": "tax_group_other_tax",
                "l10n_do_additional_tax_code": "002",
                "active": False,
                "repartition_line_ids": [
                    Command.create({"repartition_type": "base", "document_type": "invoice"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "invoice",
                            "account_id": "l10n_do_61020200",
                        }
                    ),
                    Command.create({"repartition_type": "base", "document_type": "refund"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "document_type": "refund",
                            "account_id": "l10n_do_61020200",
                        }
                    ),
                ],
            },
        }

    @template("do", "account.tax")
    def _get_do_fiscal_phase1_statutory_taxes(self):
        """Seed Ley 30-26 0.20% bank transfer tax, Norma 04-25 1% bovine ISR, Art. 305-2 15% foreign tech ISR,
        and a government sales tax group that keeps 18% ITBIS alongside -5% State ISR."""
        template = self._l10n_do_fiscal_template_taxes()
        new_taxes = self._l10n_do_fiscal_new_records(
            self._l10n_do_fiscal_phase1_new_tax_defs() | self._l10n_do_fiscal_phase2_new_tax_defs()
        )
        updates = {}
        if "ret_5_income_gov" in template:
            updates["ret_5_income_gov"] = {"l10n_do_exempt_state_ecf": True}
        if "tax_tip_sale" in template:
            updates["tax_tip_sale"] = {"l10n_do_additional_tax_code": "001"}
        if "tax_0015_bank" in template:
            updates["tax_0015_bank"] = {
                "description": "0.15% Bank Transfer (until 2026-07-02)",
                "description@es": "0.15% Transferencia Bancaria (hasta 02/07/2026)",
            }
        return new_taxes | updates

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
        """Link a new chart's professional-services ITBIS withholding to the ITBIS its group bills."""
        itbis = self.ref("ret_100_tax_person", raise_if_not_found=False)
        group = self.ref(DO_PROFESSIONAL_SERVICES_GROUP, raise_if_not_found=False)
        if not itbis or not group or itbis.l10n_do_fiscal_withholding_itbis_tax_id:
            return
        itbis._l10n_do_fiscal_preset_classification(
            {
                "l10n_do_fiscal_withholding_itbis_tax_id": self._l10n_do_fiscal_billed_itbis(group, itbis).id,
            }
        )

    def _l10n_do_fiscal_adopt_professional_services(self, company):
        """Give Odoo's professional-services group of a company whose chart predates the install the payment-stage
        withholding.

        A group that no entry used yet bills the ITBIS of services, as a new chart's does; one already used keeps the
        ITBIS it has. A withholding that the company configured another way is left alone, and so is the group.
        """
        self = self.with_context(tracking_disable=True)
        chart = self.with_company(company)
        group = chart.ref(DO_PROFESSIONAL_SERVICES_GROUP, raise_if_not_found=False)
        itbis = chart.ref("ret_100_tax_person", raise_if_not_found=False)
        isr = chart.ref("ret_15_income_person", raise_if_not_found=False)
        if (
            not group
            or not itbis
            or not isr
            or any(tax.l10n_do_invoicing_indicator or tax.l10n_do_additional_tax_code for tax in (itbis | isr))
        ):
            return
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
                for tax in itbis | isr:
                    values = {
                        "is_withholding_tax": True,
                        "price_include_override": "tax_excluded",
                        "is_base_affected": False,
                    }
                    if tax == itbis:
                        values["l10n_do_fiscal_withholding_itbis_tax_id"] = chart._l10n_do_fiscal_billed_itbis(
                            group, itbis | isr
                        ).id
                    tax.with_context(tracking_disable=True).write(values)
                chart._l10n_do_fiscal_sync_tax_tags(company)
        except ValidationError as error:
            _logger.info("%s keeps Odoo's professional-services taxes as they are: %s", company.name, error)

    def _l10n_do_fiscal_bulk_ref_map(self, companies, xmlids):
        """Resolve ``{company_id: {xmlid: res_id}}`` across ``companies`` with root fallback in one query."""
        xmlid_set = {x for x in xmlids if x and "." not in x}
        if not companies or not xmlid_set:
            return {}
        company_ids = {company.id for company in companies} | {company.root_id.id for company in companies}
        names = [f"{cid}_{xmlid}" for cid in company_ids for xmlid in xmlid_set]
        found = {}
        self.env.cr.execute(
            """
            SELECT name, res_id
              FROM ir_model_data
             WHERE module = 'account'
               AND name = ANY(%s)
            """,
            (names,),
        )
        for name, res_id in self.env.cr.fetchall():
            found[name] = res_id
        result = {}
        for company in companies:
            root_id = company.root_id.id
            company_map = {}
            for xmlid in xmlid_set:
                res_id = found.get(f"{company.id}_{xmlid}") or found.get(f"{root_id}_{xmlid}")
                if res_id:
                    company_map[xmlid] = res_id
            result[company.id] = company_map
        return result

    def _l10n_do_fiscal_create_missing_statutory_taxes(self, companies):
        """Batch-create missing Phase 1 and Phase 2 statutory taxes across ``companies``."""
        if not companies:
            return
        tax_defs = self._l10n_do_fiscal_phase1_new_tax_defs() | self._l10n_do_fiscal_phase2_new_tax_defs()
        branch_ids = [company.id for company in companies if company.parent_id]
        branches_with_taxes = set()
        if branch_ids:
            self.env.cr.execute(
                "SELECT DISTINCT company_id FROM account_tax WHERE company_id = ANY(%s)",
                (branch_ids,),
            )
            branches_with_taxes = {row[0] for row in self.env.cr.fetchall()}
        eligible = companies.filtered(lambda company: not company.parent_id or company.id in branches_with_taxes)
        if not eligible:
            return

        Tax = self.env["account.tax"]
        m2o_fields = {name for name, field in Tax._fields.items() if field.type == "many2one"}
        m2m_fields = {
            name
            for name, field in Tax._fields.items()
            if field.type in ("many2many", "one2many") and name != "repartition_line_ids"
        }
        needed_xmlids = set(tax_defs)
        for vals in tax_defs.values():
            for fname, value in vals.items():
                if not isinstance(value, str) or "@" in fname:
                    continue
                if fname in m2o_fields and value and "." not in value:
                    needed_xmlids.add(value)
                elif fname in m2m_fields and value:
                    needed_xmlids.update(part for part in value.split(",") if part and "." not in part)
            for cmd in vals.get("repartition_line_ids") or ():
                if len(cmd) >= 3 and isinstance(cmd[2], dict):
                    account_ref = cmd[2].get("account_id")
                    if isinstance(account_ref, str) and account_ref and "." not in account_ref:
                        needed_xmlids.add(account_ref)

        refs = self._l10n_do_fiscal_bulk_ref_map(eligible, needed_xmlids)
        ordered = eligible.sorted(key=lambda company: (bool(company.parent_id), company.id))
        created_for_company = set()
        records_to_load = []

        for company in ordered:
            company_refs = refs.get(company.id, {})
            root_id = company.root_id.id
            country_id = company.account_fiscal_country_id.id or company.country_id.id
            for xmlid, raw_vals in tax_defs.items():
                if company_refs.get(xmlid) or (root_id, xmlid) in created_for_company:
                    continue
                vals = {
                    key: value for key, value in raw_vals.items() if "@" not in key and key != "__translation_module__"
                }
                vals["company_id"] = company.id
                if country_id:
                    vals["country_id"] = country_id
                drop_keys = []
                for fname, value in list(vals.items()):
                    if fname in m2o_fields and isinstance(value, str):
                        if value in ("", "False", "None"):
                            vals[fname] = False
                        else:
                            target_id = company_refs.get(value)
                            if target_id:
                                vals[fname] = target_id
                            else:
                                _logger.warning(
                                    "Failed when trying to recover %s for field=%s on company=%s",
                                    value,
                                    fname,
                                    company.id,
                                )
                                drop_keys.append(fname)
                    elif fname in m2m_fields and isinstance(value, str):
                        ids = []
                        for part in value.split(","):
                            if not part:
                                continue
                            target_id = company_refs.get(part)
                            if target_id:
                                ids.append(target_id)
                            else:
                                _logger.warning(
                                    "Failed when trying to recover %s for field=%s on company=%s",
                                    part,
                                    fname,
                                    company.id,
                                )
                        vals[fname] = [Command.set(ids)] if ids else [Command.clear()]
                for fname in drop_keys:
                    del vals[fname]
                if "repartition_line_ids" in vals:
                    rep_commands = []
                    for cmd in vals["repartition_line_ids"]:
                        if len(cmd) >= 3 and isinstance(cmd[2], dict):
                            subvals = dict(cmd[2])
                            account_ref = subvals.get("account_id")
                            if isinstance(account_ref, str):
                                target_id = company_refs.get(account_ref)
                                if target_id:
                                    subvals["account_id"] = target_id
                                else:
                                    _logger.warning(
                                        "Failed when trying to recover %s for repartition account_id on company=%s",
                                        account_ref,
                                        company.id,
                                    )
                                    subvals.pop("account_id", None)
                            rep_commands.append(Command.create(subvals))
                        else:
                            rep_commands.append(cmd)
                    vals["repartition_line_ids"] = rep_commands
                records_to_load.append(
                    {
                        "xml_id": f"account.{company.id}_{xmlid}",
                        "values": vals,
                        "noupdate": True,
                    }
                )
                created_for_company.add((company.id, xmlid))

        if not records_to_load:
            return
        loader = (
            self.env["account.tax"]
            .sudo()
            .with_context(
                lang="en_US",
                tracking_disable=True,
                active_test=False,
                allowed_company_ids=ordered.ids,
            )
        )
        chunk_size = 400
        for start in range(0, len(records_to_load), chunk_size):
            loader._load_records(records_to_load[start : start + chunk_size])

    def _l10n_do_fiscal_sync_translations(self, companies):
        """Fill missing Spanish translations defined by l10n_do_fiscal across ``companies`` in bulk SQL."""
        if not companies:
            return
        es_langs = [
            code for code, _name in self.env["res.lang"].get_installed() if code == "es" or code.startswith("es_")
        ]
        if not es_langs:
            return

        tax_csv = self._parse_csv("do", "account.tax", module="l10n_do")
        translations = {
            "account.tax": {},
            "account.account": {
                "l10n_do_fiscal_withholding_base_account": {
                    "name": "Cuenta puente para bases de retención",
                },
            },
            "account.fiscal.position": {},
        }
        journal_bases = (
            ("l10n_do_fiscal_cash", "Cash", "Caja"),
            ("l10n_do_fiscal_card", "Card receipts", "Cobros con tarjeta"),
        )
        tax_translations = translations["account.tax"]
        for xmlid in DO_ITBIS_TAX_XMLIDS:
            if xmlid in tax_csv and tax_csv[xmlid].get("description@es"):
                tax_translations.setdefault(xmlid, {})["invoice_label"] = tax_csv[xmlid]["description@es"]
        if "tax_0_sale" in tax_csv and tax_csv["tax_0_sale"].get("description@es"):
            tax_translations[DO_TAKEAWAY_EXEMPT_TAX] = {
                "name": "Exento ITBIS (Para Llevar)",
                "invoice_label": tax_csv["tax_0_sale"]["description@es"],
            }
        if "ret_75_tax_nonformal" in tax_csv:
            tax_translations.setdefault("ret_75_tax_nonformal", {})["description"] = (
                "Retención 100% ITBIS en Comprobante de Compras (N05-19)"
            )
        if "tax_group_nonformal" in tax_csv:
            tax_translations.setdefault("tax_group_nonformal", {})["description"] = (
                "Retención en Comprobante de Compras (100%)"
            )
        if "tax_0015_bank" in tax_csv:
            tax_translations.setdefault("tax_0015_bank", {})["description"] = (
                "0.15% Transferencia Bancaria (hasta 02/07/2026)"
            )
        for xmlid, vals in (
            self._l10n_do_fiscal_phase1_new_tax_defs() | self._l10n_do_fiscal_phase2_new_tax_defs()
        ).items():
            for key, value in vals.items():
                if key.endswith("@es") and value:
                    tax_translations.setdefault(xmlid, {})[key[:-3]] = value
        if "position_nonformal" in self._parse_csv("do", "account.fiscal.position", module="l10n_do"):
            translations["account.fiscal.position"]["position_nonformal"] = {
                "name": "Proveedor no registrado (Comprobante de Compras)",
            }

        all_xmlids = {xmlid for model_data in translations.values() for xmlid in model_data} | {
            xmlid for xmlid, _en_base, _es_base in journal_bases
        }
        refs = self._l10n_do_fiscal_bulk_ref_map(companies, all_xmlids)
        for model_name, model_data in translations.items():
            if not model_data:
                continue
            model = self.env[model_name]
            table = SQL.identifier(model._table)
            by_field = {}
            for xmlid, field_map in model_data.items():
                seen_ids = set()
                for company in companies:
                    res_id = refs.get(company.id, {}).get(xmlid)
                    if not res_id or res_id in seen_ids:
                        continue
                    seen_ids.add(res_id)
                    for fname, value in field_map.items():
                        field = model._fields.get(fname)
                        if field and field.translate and value:
                            by_field.setdefault(fname, []).append((res_id, value))
            for fname, pairs in by_field.items():
                col = SQL.identifier(fname)
                res_ids = [pair[0] for pair in pairs]
                values = [pair[1] for pair in pairs]
                for lang in es_langs:
                    self.env.cr.execute(
                        SQL(
                            """
                            UPDATE %(table)s AS t
                               SET %(col)s = COALESCE(t.%(col)s, '{}'::jsonb) || jsonb_build_object(%(lang)s, v.val)
                              FROM UNNEST(%(ids)s::int[], %(vals)s::text[]) AS v(id, val)
                             WHERE t.id = v.id
                               AND COALESCE(t.%(col)s ->> %(lang)s, '') = ''
                            """,
                            table=table,
                            col=col,
                            lang=lang,
                            ids=res_ids,
                            vals=values,
                        )
                    )

        journal_ids = []
        journal_en_bases = []
        journal_es_bases = []
        seen_journal_ids = set()
        for xmlid, en_base, es_base in journal_bases:
            for company in companies:
                res_id = refs.get(company.id, {}).get(xmlid)
                if not res_id or res_id in seen_journal_ids:
                    continue
                seen_journal_ids.add(res_id)
                journal_ids.append(res_id)
                journal_en_bases.append(en_base)
                journal_es_bases.append(es_base)
        if journal_ids:
            for lang in es_langs:
                self.env.cr.execute(
                    SQL(
                        """
                        UPDATE account_journal AS j
                           SET name = COALESCE(j.name, '{}'::jsonb) || jsonb_build_object(
                               %(lang)s,
                               CASE
                                   WHEN starts_with(COALESCE(j.name ->> 'en_US', ''), v.en_base || ' (')
                                       THEN v.es_base || substring(j.name ->> 'en_US' FROM length(v.en_base) + 1)
                                   ELSE v.es_base
                               END
                           )
                          FROM UNNEST(%(ids)s::int[], %(en_bases)s::text[], %(es_bases)s::text[])
                               AS v(id, en_base, es_base)
                         WHERE j.id = v.id
                           AND COALESCE(j.name ->> %(lang)s, '') = ''
                        """,
                        lang=lang,
                        ids=journal_ids,
                        en_bases=journal_en_bases,
                        es_bases=journal_es_bases,
                    )
                )

    @api.model
    def _l10n_do_fiscal_update_existing_companies(self):
        """Give Dominican companies whose chart predates them the cash difference accounts, taxes, tags, and labels.

        The install hook and upgrade migration run it once across all Dominican companies in bulk SQL.
        """
        self = self.with_context(tracking_disable=True)
        companies = self.env["res.company"].search([("chart_template", "=", "do")])
        if not companies:
            return
        self.env.flush_all()
        self._l10n_do_fiscal_use_cash_difference_accounts(companies)
        self._l10n_do_fiscal_create_missing_statutory_taxes(companies)
        self.env.flush_all()
        self._l10n_do_fiscal_sync_tax_policy_flags(companies)
        self._l10n_do_fiscal_seed_account_purchase_types(companies)
        self._l10n_do_fiscal_sync_translations(companies)
        self.env.invalidate_all()

    def _l10n_do_fiscal_seed_account_purchase_types(self, companies):
        """Seed default Format 606 purchase categories on existing DO accounts where blank (preserving user edits)."""
        if not companies:
            return
        self.env.flush_all()
        company_field = self.env["account.account"]._fields["company_ids"]
        rel_table = SQL.identifier(company_field.relation)
        account_col = SQL.identifier(company_field.column1)
        company_col = SQL.identifier(company_field.column2)
        company_ids = companies.ids
        root_keys = [str(company.root_id.id) for company in companies]
        exact_codes = list(_DO_PURCHASE_TYPE_EXACT.keys())
        exact_types = list(_DO_PURCHASE_TYPE_EXACT.values())
        prefix_codes = [prefix for prefixes, _ in _DO_PURCHASE_TYPE_PREFIXES for prefix in prefixes]
        prefix_types = [ptype for prefixes, ptype in _DO_PURCHASE_TYPE_PREFIXES for _prefix in prefixes]
        self.env.cr.execute(
            SQL(
                """
                WITH company_roots AS (
                    SELECT company_id, root_key
                      FROM UNNEST(%(company_ids)s::int[], %(root_keys)s::text[]) AS t(company_id, root_key)
                ),
                account_codes AS (
                    SELECT DISTINCT ON (aa.id)
                           aa.id,
                           BTRIM(COALESCE(aa.code_store ->> cr.root_key, '')) AS code
                      FROM account_account aa
                      JOIN %(rel_table)s rel ON rel.%(account_col)s = aa.id
                      JOIN company_roots cr ON cr.company_id = rel.%(company_col)s
                     WHERE aa.l10n_do_purchase_type IS NULL
                     ORDER BY aa.id, cr.company_id
                ),
                matched AS (
                    SELECT ac.id,
                           COALESCE(ex.purchase_type, pr.purchase_type) AS purchase_type
                      FROM account_codes ac
                      LEFT JOIN UNNEST(%(exact_codes)s::text[], %(exact_types)s::text[])
                                AS ex(code, purchase_type)
                             ON ex.code = ac.code
                      LEFT JOIN LATERAL (
                          SELECT p.purchase_type
                            FROM UNNEST(%(prefix_codes)s::text[], %(prefix_types)s::text[])
                                 AS p(prefix, purchase_type)
                           WHERE ex.purchase_type IS NULL
                             AND starts_with(ac.code, p.prefix)
                           LIMIT 1
                      ) AS pr ON TRUE
                     WHERE ac.code <> ''
                       AND COALESCE(ex.purchase_type, pr.purchase_type) IS NOT NULL
                )
                UPDATE account_account aa
                   SET l10n_do_purchase_type = m.purchase_type
                  FROM matched m
                 WHERE aa.id = m.id
                """,
                rel_table=rel_table,
                account_col=account_col,
                company_col=company_col,
                company_ids=company_ids,
                root_keys=root_keys,
                exact_codes=exact_codes,
                exact_types=exact_types,
                prefix_codes=prefix_codes,
                prefix_types=prefix_types,
            )
        )
        self.env.invalidate_all()

    def _l10n_do_fiscal_sync_tax_policy_flags(self, companies):
        """Apply NG 02-2026 / State e-CF flags, invoicing indicators, additional codes, foreign ISR cleanup,
        and in-place concept tax tags across ``companies`` in bulk SQL."""
        if not companies:
            return
        self.env.flush_all()
        all_xmlids = (
            set(DO_NG0226_EXEMPT_TAX_XMLIDS)
            | set(DO_STATE_ECF_EXEMPT_TAX_XMLIDS)
            | {"position_gov", "ret_5_income_gov", "l10n_do_fiscal_tax_group_gov_sale"}
            | set(DO_FOREIGN_ISR_TAX_XMLIDS)
            | set(DO_ADDITIONAL_TAX_PRESETS)
            | set(DO_TAX_INDICATOR_PRESETS)
            | set(DO_CONCEPT_TAG_MAP)
        )
        refs = self._l10n_do_fiscal_bulk_ref_map(companies, all_xmlids)

        ng0226_ids = list(
            {
                refs[company.id][xmlid]
                for company in companies
                for xmlid in DO_NG0226_EXEMPT_TAX_XMLIDS
                if refs.get(company.id, {}).get(xmlid)
            }
        )
        if ng0226_ids:
            self.env.cr.execute(
                """
                UPDATE account_tax
                   SET l10n_do_exempt_ng0226 = TRUE
                 WHERE id = ANY(%s)
                   AND l10n_do_exempt_ng0226 IS NOT TRUE
                """,
                (ng0226_ids,),
            )

        state_ecf_ids = list(
            {
                refs[company.id][xmlid]
                for company in companies
                for xmlid in DO_STATE_ECF_EXEMPT_TAX_XMLIDS
                if refs.get(company.id, {}).get(xmlid)
            }
        )
        if state_ecf_ids:
            self.env.cr.execute(
                """
                UPDATE account_tax
                   SET l10n_do_exempt_state_ecf = TRUE
                 WHERE id = ANY(%s)
                   AND l10n_do_exempt_state_ecf IS NOT TRUE
                """,
                (state_ecf_ids,),
            )

        gov_unlink_pairs = set()
        for company in companies:
            cmap = refs.get(company.id, {})
            gov_pos_id = cmap.get("position_gov")
            gov_ret_id = cmap.get("ret_5_income_gov")
            gov_group_id = cmap.get("l10n_do_fiscal_tax_group_gov_sale")
            if gov_pos_id and gov_ret_id and gov_group_id:
                gov_unlink_pairs.add((gov_ret_id, gov_pos_id))
        if gov_unlink_pairs:
            fp_field = self.env["account.tax"]._fields["fiscal_position_ids"]
            fp_rel = SQL.identifier(fp_field.relation)
            tax_col = SQL.identifier(fp_field.column1)
            fp_col = SQL.identifier(fp_field.column2)
            pair_tax_ids = [pair[0] for pair in gov_unlink_pairs]
            pair_fp_ids = [pair[1] for pair in gov_unlink_pairs]
            self.env.cr.execute(
                SQL(
                    """
                    DELETE FROM %(fp_rel)s rel
                     USING UNNEST(%(tax_ids)s::int[], %(fp_ids)s::int[]) AS v(tax_id, fp_id)
                     WHERE rel.%(tax_col)s = v.tax_id
                       AND rel.%(fp_col)s = v.fp_id
                    RETURNING rel.%(tax_col)s AS tax_id
                    """,
                    fp_rel=fp_rel,
                    tax_col=tax_col,
                    fp_col=fp_col,
                    tax_ids=pair_tax_ids,
                    fp_ids=pair_fp_ids,
                )
            )
            unlinked_tax_ids = list({row[0] for row in self.env.cr.fetchall()})
            if unlinked_tax_ids:
                # Recompute in a separate statement so EXISTS sees the post-DELETE snapshot.
                self.env.cr.execute(
                    SQL(
                        """
                        UPDATE account_tax t
                           SET is_domestic = (
                               NOT EXISTS (
                                   SELECT 1
                                     FROM %(fp_rel)s rel
                                    WHERE rel.%(tax_col)s = t.id
                               )
                               OR EXISTS (
                                   SELECT 1
                                     FROM %(fp_rel)s rel
                                     JOIN res_company c ON c.id = t.company_id
                                    WHERE rel.%(tax_col)s = t.id
                                      AND rel.%(fp_col)s = c.domestic_fiscal_position_id
                               )
                           )
                         WHERE t.id = ANY(%(tax_ids)s)
                        """,
                        fp_rel=fp_rel,
                        tax_col=tax_col,
                        fp_col=fp_col,
                        tax_ids=unlinked_tax_ids,
                    )
                )

        foreign_isr_ids = list(
            {
                refs[company.id][xmlid]
                for company in companies
                for xmlid in DO_FOREIGN_ISR_TAX_XMLIDS
                if refs.get(company.id, {}).get(xmlid)
            }
        )
        if foreign_isr_ids:
            self.env.cr.execute(
                """
                UPDATE account_tax
                   SET l10n_do_isr_type = NULL
                 WHERE id = ANY(%s)
                   AND l10n_do_isr_type IS NOT NULL
                """,
                (foreign_isr_ids,),
            )

        add_pairs = {}
        for company in companies:
            cmap = refs.get(company.id, {})
            for xmlid, code in DO_ADDITIONAL_TAX_PRESETS.items():
                tax_id = cmap.get(xmlid)
                if tax_id:
                    add_pairs[tax_id] = code
        if add_pairs:
            self.env.cr.execute(
                """
                UPDATE account_tax t
                   SET l10n_do_additional_tax_code = v.code
                  FROM UNNEST(%s::int[], %s::text[]) AS v(tax_id, code)
                 WHERE t.id = v.tax_id
                   AND t.l10n_do_additional_tax_code IS NULL
                   AND t.l10n_do_invoicing_indicator IS NULL
                   AND t.is_withholding_tax IS NOT TRUE
                """,
                (list(add_pairs.keys()), list(add_pairs.values())),
            )

        ind_pairs = {}
        for company in companies:
            cmap = refs.get(company.id, {})
            for xmlid, indicator in DO_TAX_INDICATOR_PRESETS.items():
                tax_id = cmap.get(xmlid)
                if tax_id:
                    ind_pairs[tax_id] = indicator
        if ind_pairs:
            self.env.cr.execute(
                """
                UPDATE account_tax t
                   SET l10n_do_invoicing_indicator = v.indicator
                  FROM UNNEST(%s::int[], %s::text[]) AS v(tax_id, indicator)
                 WHERE t.id = v.tax_id
                   AND t.l10n_do_invoicing_indicator IS NULL
                   AND t.l10n_do_additional_tax_code IS NULL
                   AND t.is_withholding_tax IS NOT TRUE
                """,
                (list(ind_pairs.keys()), list(ind_pairs.values())),
            )

        self._l10n_do_fiscal_sync_tax_tags(companies, refs=refs)
        self.env.cr.cache.pop("retrieved_tax_map", None)
        self.env.invalidate_all()

    def _l10n_do_fiscal_resolve_tag(self, ref_or_name):
        if "." in ref_or_name and ref_or_name.split(".", 1)[0] in ("l10n_do_fiscal", "l10n_do"):
            return self.env.ref(ref_or_name, raise_if_not_found=False) or self.env["account.account.tag"]
        return self.env["account.account.tag"].search(
            [
                ("name", "=", ref_or_name),
                ("applicability", "=", "taxes"),
                ("country_id", "=", self.env.ref("base.do").id),
            ],
            limit=1,
        )

    def _l10n_do_fiscal_sync_tax_tags(self, companies, refs=None):
        """Attach concept-named base & tax grids strictly in-place via bulk SQL on existing repartition lines."""
        if not companies:
            return
        standalone = refs is None
        if standalone:
            self.env.flush_all()
            refs = self._l10n_do_fiscal_bulk_ref_map(companies, DO_CONCEPT_TAG_MAP.keys())

        resolved_tags = {}
        for base_refs, tax_refs in DO_CONCEPT_TAG_MAP.values():
            for ref_name in (*base_refs, *tax_refs):
                if ref_name not in resolved_tags:
                    resolved_tags[ref_name] = self._l10n_do_fiscal_resolve_tag(ref_name).id

        base_pairs = set()
        tax_pairs = set()
        for company in companies:
            cmap = refs.get(company.id, {})
            for xmlid, (base_refs, tax_refs) in DO_CONCEPT_TAG_MAP.items():
                tax_id = cmap.get(xmlid)
                if not tax_id:
                    continue
                for ref_name in base_refs:
                    tag_id = resolved_tags.get(ref_name)
                    if tag_id:
                        base_pairs.add((tax_id, tag_id))
                for ref_name in tax_refs:
                    tag_id = resolved_tags.get(ref_name)
                    if tag_id:
                        tax_pairs.add((tax_id, tag_id))

        tag_field = self.env["account.tax.repartition.line"]._fields["tag_ids"]
        rel_table = SQL.identifier(tag_field.relation)
        rep_col = SQL.identifier(tag_field.column1)
        tag_col = SQL.identifier(tag_field.column2)
        for rep_type, pairs in (("base", base_pairs), ("tax", tax_pairs)):
            if not pairs:
                continue
            pair_tax_ids = [pair[0] for pair in pairs]
            pair_tag_ids = [pair[1] for pair in pairs]
            self.env.cr.execute(
                SQL(
                    """
                    INSERT INTO %(rel_table)s (%(rep_col)s, %(tag_col)s)
                    SELECT rl.id, v.tag_id
                      FROM UNNEST(%(tax_ids)s::int[], %(tag_ids)s::int[]) AS v(tax_id, tag_id)
                      JOIN account_tax_repartition_line rl
                        ON rl.tax_id = v.tax_id
                       AND rl.repartition_type = %(rep_type)s
                    ON CONFLICT DO NOTHING
                    """,
                    rel_table=rel_table,
                    rep_col=rep_col,
                    tag_col=tag_col,
                    tax_ids=pair_tax_ids,
                    tag_ids=pair_tag_ids,
                    rep_type=rep_type,
                )
            )
        if standalone:
            self.env.invalidate_all()

    def _l10n_do_fiscal_use_cash_difference_accounts(self, companies):
        """Move company defaults and journals still on the cash discount accounts to surplus and shortage."""
        if not companies:
            return
        self.env.flush_all()
        xmlids = {
            xmlid
            for _company_field, _journal_field, discount_xmlid, cash_xmlid in DO_CASH_DIFFERENCE_ACCOUNTS
            for xmlid in (discount_xmlid, cash_xmlid)
        }
        refs = self._l10n_do_fiscal_bulk_ref_map(companies, xmlids)
        for company_field, journal_field, discount_xmlid, cash_xmlid in DO_CASH_DIFFERENCE_ACCOUNTS:
            c_ids = []
            discount_ids = []
            cash_ids = []
            for company in companies:
                cmap = refs.get(company.id, {})
                discount_id = cmap.get(discount_xmlid)
                cash_id = cmap.get(cash_xmlid)
                if discount_id and cash_id:
                    c_ids.append(company.id)
                    discount_ids.append(discount_id)
                    cash_ids.append(cash_id)
            if not c_ids:
                continue
            self.env.cr.execute(
                SQL(
                    """
                    UPDATE res_company c
                       SET %(company_col)s = v.cash_id
                      FROM UNNEST(%(c_ids)s::int[], %(discount_ids)s::int[], %(cash_ids)s::int[])
                           AS v(company_id, discount_id, cash_id)
                     WHERE c.id = v.company_id
                       AND c.%(company_col)s = v.discount_id
                    """,
                    company_col=SQL.identifier(company_field),
                    c_ids=c_ids,
                    discount_ids=discount_ids,
                    cash_ids=cash_ids,
                )
            )
            self.env.cr.execute(
                SQL(
                    """
                    UPDATE account_journal j
                       SET %(journal_col)s = v.cash_id
                      FROM UNNEST(%(c_ids)s::int[], %(discount_ids)s::int[], %(cash_ids)s::int[])
                           AS v(company_id, discount_id, cash_id)
                     WHERE j.company_id = v.company_id
                       AND j.type IN ('cash', 'bank', 'credit')
                       AND j.%(journal_col)s = v.discount_id
                    """,
                    journal_col=SQL.identifier(journal_field),
                    c_ids=c_ids,
                    discount_ids=discount_ids,
                    cash_ids=cash_ids,
                )
            )
        self.env.invalidate_all()

    def _post_load_data(self, template_code, company, template_data):
        result = super()._post_load_data(template_code, company, template_data)
        if template_code == "do":
            target_company = company or self.env.company
            chart = self.with_company(target_company)
            chart._l10n_do_fiscal_preset_withholding_roles()
            chart._l10n_do_fiscal_sync_tax_policy_flags(target_company)
            target_company._l10n_do_fiscal_setup_payment_journals()
        return result
