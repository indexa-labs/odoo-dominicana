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

DO_CLASSIFICATION_TO_INDICATOR = {
    "non_billable": "0",
    "itbis_18": "1",
    "itbis_16": "2",
    "zero_rated": "3",
    "exempt": "4",
}

DO_ADDITIONAL_TAX_CODES = [
    ("001", "001 - Legal Tip (10%)"),
    ("002", "002 - Telecom Contribution CDT (2%)"),
    ("003", "003 - ISC Insurance Services (16%)"),
    ("004", "004 - ISC Telecommunications (10%)"),
    ("005", "005 - First License Plate (17%)"),
    ("023", "023 - ISC Ad-Valorem Alcohol (10%)"),
    ("024", "024 - ISC Ad-Valorem Tobacco (20%)"),
    ("025", "025 - ISC Ad-Valorem Other"),
    ("036", "036 - ISC Ad-Valorem Hydrocarbons"),
    ("039", "039 - Other Additional Tax"),
]

DO_BASE_TAX_CLASSIFICATIONS = frozenset({"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"})
DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS = frozenset(
    {"itbis_withholding_professional", "isr_withholding_professional"}
)
DO_WITHHOLDING_CLASSIFICATIONS = frozenset({"itbis_withholding", "isr_withholding"}).union(
    DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS
)

# The classification that Dominican ITBIS rates suggest. A 0% tax is not suggested: exempt and zero-rated are
# different DGII treatments.
DO_SUGGESTED_CLASSIFICATIONS = {18.0: "itbis_18", 16.0: "itbis_16"}

DO_TAX_METADATA_PRESETS = {
    "tax_18_sale": "itbis_18",
    "tax_18_purch": "itbis_18",
    "tax_18_purch_serv": "itbis_18",
    "tax_16_sale": "itbis_16",
    "tax_16_purch": "itbis_16",
    "tax_0_sale": "exempt",
    "tax_0_purch": "exempt",
    "tax_0_sale_itbis": "zero_rated",
    "tax_tip_sale": "legal_tip",
    "ret_100_tax_security": "itbis_withholding",
    "ret_100_tax_nonprofit": "itbis_withholding",
    "ret_100_tax_person": "itbis_withholding_professional",
    "ret_30_tax_moral": "itbis_withholding",
    "ret_30_tax_freelance": "itbis_withholding",
    "ret_75_tax_nonformal": "itbis_withholding",
    "ret_100_tax_nonformal": "itbis_withholding",
    "ret_15_income_person": "isr_withholding_professional",
    "ret_15_income_rent": "isr_withholding",
    "ret_10_income_dividend": "isr_withholding",
    "ret_3_income_person": "isr_withholding",
    "ret_2_income_transfer": "isr_withholding",
    "ret_27_income_remittance": "isr_withholding",
    "ret_3_income_article_70": "isr_withholding",
    "ret_15_income_foreign_royalties_technology": "isr_withholding",
}


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_do_tax_classification = fields.Selection(
        [
            ("itbis_18", "ITBIS 18%"),
            ("itbis_16", "ITBIS 16%"),
            ("zero_rated", "Zero-Rated"),
            ("exempt", "Exempt"),
            ("non_billable", "Not Billable"),
            ("legal_tip", "Legal Tip"),
            ("special_regime_additional", "Additional Tax (Special Regimes)"),
            ("itbis_withholding", "ITBIS Withholding"),
            ("isr_withholding", "ISR Withholding"),
            ("itbis_withholding_professional", "ITBIS Withholding (Professional Services)"),
            ("isr_withholding_professional", "ISR Withholding (Professional Services)"),
        ],
        string="DGII Classification",
        help="How the DGII reports this tax. An ITBIS or ISR withholding applies on the bill, or at payment when "
        "Withhold is set. The professional-services withholdings apply at payment, at -18% of the billed ITBIS and "
        "-15% ISR.",
    )
    l10n_do_tax_classification_suggestion = fields.Selection(
        [("itbis_18", "ITBIS 18%"), ("itbis_16", "ITBIS 16%")],
        string="Suggested Classification",
        compute="_compute_l10n_do_tax_classification_suggestion",
        help="The DGII classification that this tax's rate usually has. Confirm it before using it.",
    )
    l10n_do_fiscal_withholding_itbis_tax_id = fields.Many2one(
        "account.tax",
        string="Billed ITBIS",
        compute="_compute_l10n_do_fiscal_withholding_itbis_tax_id",
        store=True,
        readonly=False,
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

    @api.depends("amount", "amount_type", "type_tax_use", "is_withholding_tax", "l10n_do_tax_classification")
    def _compute_l10n_do_tax_classification_suggestion(self):
        for tax in self:
            suggestion = False
            if (
                not tax.l10n_do_tax_classification
                and tax.amount_type == "percent"
                and tax.type_tax_use in ("sale", "purchase")
                and not tax.is_withholding_tax
            ):
                for rate, classification in DO_SUGGESTED_CLASSIFICATIONS.items():
                    if not float_compare(tax.amount, rate, precision_digits=4):
                        suggestion = classification
            tax.l10n_do_tax_classification_suggestion = suggestion

    def action_l10n_do_fiscal_accept_suggestion(self):
        for tax in self.filtered("l10n_do_tax_classification_suggestion"):
            tax.l10n_do_tax_classification = tax.l10n_do_tax_classification_suggestion

    @api.model
    def _l10n_do_fiscal_bank_transfer_tax(self, company, on_date=None):
        """Return the Ley 30-26 0.20% bank transfer tax on/after 2026-07-03, or the 0.15% tax before."""
        effective_date = fields.Date.to_date(on_date) if on_date else fields.Date.context_today(self)
        chart = self.env["account.chart.template"].with_company(company)
        xmlid = "l10n_do_fiscal_tax_020_bank" if effective_date >= DO_LEY3026_BANK_TAX_DATE else "tax_0015_bank"
        return chart.ref(xmlid, raise_if_not_found=False) or self.browse()

    def _l10n_do_fiscal_professional_classified(self):
        return self.filtered(lambda tax: tax.l10n_do_tax_classification in DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS)

    def _l10n_do_fiscal_professional_withholdings(self):
        """Return the professional-services withholdings among these taxes, which apply at payment.

        The treatment needs the ISR on the fees: Odoo's 100% ITBIS withholding on services from individuals also
        withholds on services with materials, which keep the ordinary withholding at payment.
        """
        withholdings = self._l10n_do_fiscal_professional_classified()
        if "isr_withholding_professional" not in withholdings.mapped("l10n_do_tax_classification"):
            return self.browse()
        return withholdings

    @api.onchange("l10n_do_tax_classification")
    def _onchange_l10n_do_tax_classification(self):
        if self.l10n_do_tax_classification in DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS:
            self.is_withholding_tax = True

    def _l10n_do_fiscal_preset_classification(self, values):
        """Classify a chart tax, leaving alone one that the company configured another way."""
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                self.write(values)
        except ValidationError:
            # For example, a professional-services tax whose rate was changed; it can still be classified by hand.
            return False
        return True

    @api.depends("l10n_do_tax_classification")
    def _compute_l10n_do_fiscal_withholding_itbis_tax_id(self):
        for tax in self:
            if tax.l10n_do_tax_classification != "itbis_withholding_professional":
                tax.l10n_do_fiscal_withholding_itbis_tax_id = False

    @api.constrains("l10n_do_tax_classification", "l10n_do_additional_tax_code")
    def _check_l10n_do_additional_tax_code(self):
        if any(
            tax.l10n_do_tax_classification == "special_regime_additional" and not tax.l10n_do_additional_tax_code
            for tax in self
        ):
            raise ValidationError(
                self.env._("An additional tax for Special Regimes requires a DGII additional tax code.")
            )

    @api.constrains(
        "l10n_do_tax_classification",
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
        if any(
            tax.is_withholding_tax
            and tax.l10n_do_tax_classification
            and tax.l10n_do_tax_classification not in DO_WITHHOLDING_CLASSIFICATIONS
            for tax in self
        ):
            raise ValidationError(self.env._("A tax withheld at payment needs a withholding DGII classification."))
        if any(
            tax.type_tax_use == "sale" and tax.l10n_do_tax_classification in DO_WITHHOLDING_CLASSIFICATIONS
            for tax in self
        ):
            raise ValidationError(
                self.env._("Withholding taxes on sales are not supported on the e-CF yet. Use a purchase tax.")
            )
        for tax in self._l10n_do_fiscal_professional_classified():
            itbis = tax.l10n_do_fiscal_withholding_itbis_tax_id
            if (
                not tax.is_withholding_tax
                or tax.type_tax_use != "purchase"
                or tax.amount_type != "percent"
                or tax.price_include_override != "tax_excluded"
                or tax.tax_exigibility != "on_invoice"
                or tax.include_base_amount
                or tax.is_base_affected
                or (
                    tax.l10n_do_tax_classification == "isr_withholding_professional"
                    and (tax.amount != -15 or tax.l10n_do_isr_type != "2" or itbis)
                )
                or (
                    tax.l10n_do_tax_classification == "itbis_withholding_professional"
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
        guarded = {"l10n_do_tax_classification", "l10n_do_fiscal_withholding_itbis_tax_id", "is_withholding_tax"}
        if guarded.union({"children_tax_ids"}).intersection(vals):
            changed = (
                self
                if "children_tax_ids" in vals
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
