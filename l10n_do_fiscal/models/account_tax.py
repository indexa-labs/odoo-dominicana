from odoo import api, fields, models
from odoo.exceptions import ValidationError

DO_BASE_TAX_CLASSIFICATIONS = frozenset({"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"})
DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS = frozenset(
    {"itbis_withholding_professional", "isr_withholding_professional"}
)
DO_WITHHOLDING_CLASSIFICATIONS = frozenset({"itbis_withholding", "isr_withholding"}).union(
    DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS
)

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
    "ret_100_tax_person": "itbis_withholding",
    "ret_30_tax_moral": "itbis_withholding",
    "ret_30_tax_freelance": "itbis_withholding",
    "ret_75_tax_nonformal": "itbis_withholding",
    "ret_15_income_person": "isr_withholding",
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

    def _l10n_do_fiscal_professional_withholdings(self):
        """Return the professional-services withholdings among these taxes, which apply at payment."""
        return self.filtered(lambda tax: tax.l10n_do_tax_classification in DO_PROFESSIONAL_WITHHOLDING_CLASSIFICATIONS)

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
        for tax in self._l10n_do_fiscal_professional_withholdings():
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
                        "A professional-services withholding is withheld at payment: ITBIS at -18% of an 18% billed "
                        "ITBIS, or ISR at -15% with ISR withholding type 2, excluded from the price and without "
                        "affecting other taxes."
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
                lambda tax: bool(tax.flatten_taxes_hierarchy()._l10n_do_fiscal_professional_withholdings())
            )
            parents = used_taxes
            while parents:
                parents = self.search([("children_tax_ids", "in", parents.ids)]) - used_taxes
                used_taxes |= parents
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
