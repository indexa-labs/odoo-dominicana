from datetime import date

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare

DO_LEY3026_EFFECTIVE_DATE = date(2026, 7, 1)
DO_LEY3026_BANK_TAX_DATE = date(2026, 7, 3)
DO_NG0226_EFFECTIVE_DATE = date(2026, 9, 16)
DO_NG0226_EXEMPT_TAX_XMLIDS = ("ret_30_tax_moral", "ret_100_tax_security")
DO_STATE_ECF_EXEMPT_TAX_XMLIDS = ("ret_5_income_gov",)
DO_FOREIGN_ISR_TAX_XMLIDS = (
    "ret_27_income_remittance",
    "ret_15_income_foreign_royalties_technology",
    "l10n_do_fiscal_ret_15_income_foreign_tech",
)

DO_INVOICING_INDICATORS = [
    ("0", "Not Billable"),
    ("1", "ITBIS 18%"),
    ("2", "ITBIS 16%"),
    ("3", "ITBIS 0%"),
    ("4", "Exempt"),
]

DO_INDICATOR_TO_TREATMENT = {
    "0": "non_billable",
    "1": "itbis_18",
    "2": "itbis_16",
    "3": "zero_rated",
    "4": "exempt",
}
DO_BASE_INVOICING_INDICATORS = frozenset(DO_INDICATOR_TO_TREATMENT)

DO_ADDITIONAL_TAX_CODES = [
    ("001", "001 - Legal Tip (10%)"),
    ("002", "002 - Telecom Contribution CDT (2%)"),
    ("003", "003 - ISC Insurance Services (16%)"),
    ("004", "004 - ISC Telecommunications (10%)"),
    ("005", "005 - First Vehicle Registration Tax (17%)"),
    ("023", "023 - ISC Ad-Valorem Alcohol (10%)"),
    ("024", "024 - ISC Ad-Valorem Grape Wine (10%)"),
    ("025", "025 - ISC Ad-Valorem Vermouth and Fresh Grape Wines (10%)"),
    ("036", "036 - ISC Ad-Valorem Cigarettes, Pack of 20 (20%)"),
    ("039", "039 - ISC Ad-Valorem Other Cigarettes, Pack of 10 (20%)"),
]

# DGII e-CF Format V1.0 Table I codes reported in the ISC column (005 is First Vehicle Registration Tax, not ISC).
DO_ISC_ADDITIONAL_TAX_CODES = frozenset({"003", "004", "023", "024", "025", "036", "039"})

# The e-CF invoicing indicator that Dominican ITBIS rates suggest. A 0% tax is not suggested: exempt and zero-rated
# are different DGII treatments.
DO_SUGGESTED_INDICATORS = {18.0: "1", 16.0: "2"}

DO_TAX_INDICATOR_PRESETS = {
    "tax_18_sale": "1",
    "tax_18_purch": "1",
    "tax_18_purch_serv": "1",
    "tax_16_sale": "2",
    "tax_16_purch": "2",
    "tax_0_sale": "4",
    "tax_0_purch": "4",
    "tax_0_sale_itbis": "3",
    "l10n_do_fiscal_tax_0_sale_takeout": "4",
    "tax_18_importation": "1",
    "tax_18_property_cost": "1",
    "tax_18_serv_cost": "1",
    "tax_18_of_10": "1",
    "tax_18_10_total_mount": "1",
}

DO_ADDITIONAL_TAX_PRESETS = {
    "tax_tip_sale": "001",
    "l10n_do_fiscal_tax_cdt_purchase": "002",
}

DO_WITHHOLDING_PURCHASE_XMLIDS = (
    "ret_100_tax_security",
    "ret_100_tax_nonprofit",
    "ret_100_tax_person",
    "ret_30_tax_moral",
    "ret_30_tax_freelance",
    "ret_75_tax_nonformal",
    "ret_100_tax_nonformal",
    "ret_15_income_person",
    "ret_15_income_rent",
    "ret_10_income_dividend",
    "ret_3_income_person",
    "ret_2_income_transfer",
    "ret_27_income_remittance",
    "ret_3_income_article_70",
    "ret_15_income_foreign_royalties_technology",
)

DO_WITHHOLDING_GROUP_KIND_XMLIDS = {
    "tax_group_ret": "itbis_withholding",
    "tax_group_itbis_retencion_30": "itbis_withholding",
    "tax_group_itbis_retencion_100": "itbis_withholding",
    "tax_group_isr": "isr_withholding",
    "tax_group_isr_retencion_2": "isr_withholding",
    "tax_group_isr_retencion_10": "isr_withholding",
    "tax_group_isr_retencion_27": "isr_withholding",
}

DO_PROFESSIONAL_ISR_TAG_XMLID = "l10n_do_fiscal.tag_tax_wh_isr_fees"


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_do_invoicing_indicator_suggestion = fields.Selection(
        [("1", "ITBIS 18%"), ("2", "ITBIS 16%")],
        string="Suggested Indicator",
        compute="_compute_l10n_do_invoicing_indicator_suggestion",
        help="The e-CF invoicing indicator that this tax's rate usually has. Confirm it before using it.",
    )
    l10n_do_fiscal_withholding_itbis_tax_id = fields.Many2one(
        "account.tax",
        string="Billed ITBIS",
        store=True,
        check_company=True,
        copy=True,
        domain="[('company_id', '=', company_id), ('type_tax_use', '=', 'purchase'), ('is_withholding_tax', '=', False)]",
        help="The 18% ITBIS on the bill that this withholding retains at payment.",
    )
    l10n_do_exempt_ng0226 = fields.Boolean(
        string="Exempt on e-CF Payments",
        help="Skip this withholding on e-CF payments to corporate suppliers from September 16, 2026 (Norma General 02-2026).",
    )
    l10n_do_exempt_state_ecf = fields.Boolean(
        string="Exempt on State e-CF Sales",
        help="Skip this 5% State ISR withholding on electronic invoices to government entities (Ley 32-23 Art. 34).",
    )
    l10n_do_invoicing_indicator = fields.Selection(
        DO_INVOICING_INDICATORS,
        string="e-CF Invoicing Indicator",
        help="DGII e-CF billing indicator (0 to 4) for this tax.",
    )
    l10n_do_additional_tax_code = fields.Selection(
        DO_ADDITIONAL_TAX_CODES,
        string="Additional Tax Code",
        help="DGII code for additional taxes such as legal tip (001), CDT (002), or ISC.",
    )

    @api.depends(
        "amount",
        "amount_type",
        "type_tax_use",
        "is_withholding_tax",
        "l10n_do_invoicing_indicator",
        "l10n_do_additional_tax_code",
    )
    def _compute_l10n_do_invoicing_indicator_suggestion(self):
        for tax in self:
            suggestion = False
            if (
                not tax.l10n_do_invoicing_indicator
                and not tax.l10n_do_additional_tax_code
                and tax.amount_type == "percent"
                and tax.type_tax_use in ("sale", "purchase")
                and not tax.is_withholding_tax
            ):
                for rate, indicator in DO_SUGGESTED_INDICATORS.items():
                    if not float_compare(tax.amount, rate, precision_digits=4):
                        suggestion = indicator
            tax.l10n_do_invoicing_indicator_suggestion = suggestion

    def action_l10n_do_fiscal_accept_suggestion(self):
        for tax in self.filtered("l10n_do_invoicing_indicator_suggestion"):
            tax.l10n_do_invoicing_indicator = tax.l10n_do_invoicing_indicator_suggestion

    @api.model
    def _l10n_do_fiscal_bank_transfer_tax(self, company, on_date=None):
        """Return the Ley 30-26 0.20% bank transfer tax on/after 2026-07-03, or the 0.15% tax before."""
        effective_date = fields.Date.to_date(on_date) if on_date else fields.Date.context_today(self)
        chart = self.env["account.chart.template"].with_company(company)
        xmlid = "l10n_do_fiscal_tax_020_bank" if effective_date >= DO_LEY3026_BANK_TAX_DATE else "tax_0015_bank"
        return chart.ref(xmlid, raise_if_not_found=False) or self.browse()

    def _l10n_do_fiscal_withholding_kind(self):
        """Return 'itbis_withholding', 'isr_withholding', or False using concept tags with group/ISR fallback."""
        self.ensure_one()
        tags = self.repartition_line_ids.tag_ids
        if tags:
            ext_ids = tags.get_external_id()
            for tag in tags:
                xmlid = ext_ids.get(tag.id) or ""
                name = tag.name or ""
                if (
                    xmlid.startswith("l10n_do_fiscal.tag_tax_wh_itbis_")
                    or name.startswith("tax.wh.itbis.")
                    or name == "A.50"
                ):
                    return "itbis_withholding"
                if (
                    xmlid.startswith("l10n_do_fiscal.tag_tax_wh_isr_")
                    or name.startswith("tax.wh.isr.")
                    or xmlid == "l10n_do.tag_tax_isr_purchase"
                    or name == "tax.isr.purchase"
                ):
                    return "isr_withholding"
        if self.is_withholding_tax or self.amount < 0:
            if self.l10n_do_isr_type:
                return "isr_withholding"
            if self.tax_group_id and self.company_id:
                group_ext = self.tax_group_id.get_external_id().get(self.tax_group_id.id) or ""
                suffix = group_ext.split(".")[-1]
                for group_xmlid, kind in DO_WITHHOLDING_GROUP_KIND_XMLIDS.items():
                    if suffix == group_xmlid or suffix.endswith(f"_{group_xmlid}"):
                        return kind
        return False

    def _l10n_do_fiscal_is_professional_itbis_withholding(self):
        self.ensure_one()
        return bool(self.is_withholding_tax and self.l10n_do_fiscal_withholding_itbis_tax_id)

    def _l10n_do_fiscal_is_professional_isr_withholding(self):
        self.ensure_one()
        if not (
            self.is_withholding_tax
            and self.type_tax_use == "purchase"
            and self.amount_type == "percent"
            and self.amount == -15
            and self.l10n_do_isr_type == "2"
        ):
            return False
        fees_tag = self.env.ref(DO_PROFESSIONAL_ISR_TAG_XMLID, raise_if_not_found=False)
        return bool(fees_tag and fees_tag in self.repartition_line_ids.tag_ids)

    def _l10n_do_fiscal_professional_classified(self):
        return self.filtered(
            lambda tax: (
                tax._l10n_do_fiscal_is_professional_itbis_withholding()
                or tax._l10n_do_fiscal_is_professional_isr_withholding()
            )
        )

    def _l10n_do_fiscal_professional_withholdings(self):
        """Return the professional-services withholdings among these taxes, which apply at payment.

        The treatment needs the ISR on the fees: Odoo's 100% ITBIS withholding on services from individuals also
        withholds on services with materials, which keep the ordinary withholding at payment.
        """
        withholdings = self._l10n_do_fiscal_professional_classified()
        if not withholdings.filtered(lambda tax: tax._l10n_do_fiscal_is_professional_isr_withholding()):
            return self.browse()
        return withholdings

    def _l10n_do_fiscal_preset_classification(self, values):
        """Configure a chart tax, leaving alone one that the company configured another way."""
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                self.write(values)
        except ValidationError:
            # For example, a professional-services tax whose rate was changed; it can still be configured by hand.
            return False
        return True

    @api.constrains("l10n_do_invoicing_indicator", "l10n_do_additional_tax_code", "is_withholding_tax")
    def _check_l10n_do_tax_indicator_and_additional_code(self):
        for tax in self:
            if tax.l10n_do_invoicing_indicator and tax.l10n_do_additional_tax_code:
                raise ValidationError(
                    self.env._("A tax cannot have both an e-CF invoicing indicator and an additional tax code.")
                )
            if tax.is_withholding_tax and (tax.l10n_do_invoicing_indicator or tax.l10n_do_additional_tax_code):
                raise ValidationError(
                    self.env._("A withholding tax cannot have an e-CF invoicing indicator or an additional tax code.")
                )

    @api.constrains(
        "l10n_do_fiscal_withholding_itbis_tax_id",
        "is_withholding_tax",
        "amount",
        "amount_type",
        "type_tax_use",
        "price_include_override",
        "l10n_do_isr_type",
        "tax_exigibility",
        "include_base_amount",
        "is_base_affected",
    )
    def _check_l10n_do_fiscal_withholding_tax(self):
        for tax in self.filtered(
            lambda record: (
                record.l10n_do_fiscal_withholding_itbis_tax_id
                or record._l10n_do_fiscal_is_professional_isr_withholding()
            )
        ):
            itbis = tax.l10n_do_fiscal_withholding_itbis_tax_id
            is_prof_isr = tax._l10n_do_fiscal_is_professional_isr_withholding()
            if (
                not tax.is_withholding_tax
                or tax.type_tax_use != "purchase"
                or tax.amount_type != "percent"
                or tax.price_include_override != "tax_excluded"
                or tax.tax_exigibility != "on_invoice"
                or tax.include_base_amount
                or tax.is_base_affected
                or (is_prof_isr and itbis)
                or (
                    not is_prof_isr
                    and (
                        tax.amount != -18
                        or not itbis
                        or itbis.is_withholding_tax
                        or itbis.amount != 18
                        or itbis.amount_type != "percent"
                        or itbis.type_tax_use != "purchase"
                        or itbis.company_id != tax.company_id
                    )
                )
            ):
                raise ValidationError(
                    self.env._(
                        "A professional-services withholding applies at payment and must be ITBIS at -18% of an 18% "
                        "billed ITBIS, or ISR at -15% with ISR withholding type 2, not included in the price and "
                        "without affecting other taxes."
                    )
                )

    def write(self, vals):
        guarded = {
            "l10n_do_fiscal_withholding_itbis_tax_id",
            "is_withholding_tax",
            "amount",
            "l10n_do_isr_type",
            "repartition_line_ids",
            "children_tax_ids",
        }
        if guarded.intersection(vals):
            always_changed = {"repartition_line_ids", "children_tax_ids"}.intersection(vals)
            changed = (
                self
                if always_changed
                else self.filtered(
                    lambda tax: any(
                        (tax[name].id if name.endswith("_id") else tax[name]) != value
                        for name, value in vals.items()
                        if name in guarded
                    )
                )
            )
            used_taxes = changed.filtered(
                lambda tax: bool(tax.flatten_taxes_hierarchy()._l10n_do_fiscal_professional_classified())
            )
            used_taxes |= self.search([("children_tax_ids", "in", used_taxes.ids)])
            if used_taxes and self.env["account.move.line"].search_count(
                [
                    ("tax_ids", "in", used_taxes.ids),
                    ("move_id.posted_before", "=", True),
                ],
                limit=1,
            ):
                raise ValidationError(
                    self.env._(
                        "This withholding treatment has been used on a posted bill. Create a new tax for a different treatment."
                    )
                )
        return super().write(vals)
