from odoo import api, fields, models
from odoo.exceptions import ValidationError

DO_TAX_METADATA_PRESETS = {
    "tax_18_sale": {"l10n_do_fiscal_tax_treatment": "itbis_18"},
    "tax_18_purch": {"l10n_do_fiscal_tax_treatment": "itbis_18"},
    "tax_18_purch_serv": {"l10n_do_fiscal_tax_treatment": "itbis_18"},
    "tax_16_sale": {"l10n_do_fiscal_tax_treatment": "itbis_16"},
    "tax_16_purch": {"l10n_do_fiscal_tax_treatment": "itbis_16"},
    "tax_0_sale": {"l10n_do_fiscal_tax_treatment": "exempt"},
    "tax_0_purch": {"l10n_do_fiscal_tax_treatment": "exempt"},
    "tax_0_sale_itbis": {"l10n_do_fiscal_tax_treatment": "zero_rated"},
    "tax_tip_sale": {"l10n_do_fiscal_additional_tax": "legal_tip"},
}


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_do_fiscal_withholding_role = fields.Selection(
        [
            ("professional_itbis", "Professional services: ITBIS"),
            ("professional_isr", "Professional services: ISR"),
        ],
        string="Dominican withholding",
        copy=False,
    )
    l10n_do_fiscal_withholding_itbis_tax_id = fields.Many2one(
        "account.tax",
        string="Billed ITBIS",
        check_company=True,
        copy=False,
        domain="[('company_id', '=', company_id), ('type_tax_use', '=', 'purchase'), ('is_withholding_tax', '=', False)]",
    )

    @api.constrains(
        "l10n_do_fiscal_withholding_role",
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
        for tax in self.filtered("l10n_do_fiscal_withholding_role"):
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
                    tax.l10n_do_fiscal_withholding_role == "professional_isr"
                    and (tax.amount != -15 or tax.l10n_do_isr_type != "2" or itbis)
                )
                or (
                    tax.l10n_do_fiscal_withholding_role == "professional_itbis"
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
                        "Use payment-stage ITBIS 100% and ISR 15% taxes for this professional-service treatment."
                    )
                )

    def write(self, vals):
        if {
            "l10n_do_fiscal_withholding_role",
            "l10n_do_fiscal_withholding_itbis_tax_id",
            "is_withholding_tax",
            "children_tax_ids",
        }.intersection(vals):
            changed = (
                self
                if "children_tax_ids" in vals
                else self.filtered(
                    lambda tax: any(
                        (tax[name].id if name.endswith("_id") else tax[name]) != value
                        for name, value in vals.items()
                        if name
                        in {
                            "l10n_do_fiscal_withholding_role",
                            "l10n_do_fiscal_withholding_itbis_tax_id",
                            "is_withholding_tax",
                        }
                    )
                )
            )
            used_taxes = changed.filtered(
                lambda tax: bool(tax.flatten_taxes_hierarchy().filtered("l10n_do_fiscal_withholding_role"))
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

    l10n_do_fiscal_tax_treatment = fields.Selection(
        [
            ("itbis_18", "ITBIS 18%"),
            ("itbis_16", "ITBIS 16%"),
            ("zero_rated", "Zero-rated"),
            ("exempt", "Exempt"),
            ("non_billable", "Not billable"),
        ],
        string="DGII Tax Treatment",
        help="Dominican tax treatment used by accounting and fiscal document consumers.",
    )
    l10n_do_fiscal_additional_tax = fields.Selection(
        [("none", "Base tax"), ("legal_tip", "Legal tip")],
        string="Dominican Additional Tax",
        default="none",
        help="Identifies a Dominican additional tax separately from the line's base treatment.",
    )

    def _l10n_do_fiscal_is_unclassified(self):
        self.ensure_one()
        if self.l10n_do_fiscal_tax_treatment or self.l10n_do_fiscal_additional_tax != "none":
            return False
        return True

    @api.constrains("l10n_do_fiscal_tax_treatment", "l10n_do_fiscal_additional_tax")
    def _check_l10n_do_fiscal_tax_classification(self):
        if any(tax.l10n_do_fiscal_additional_tax != "none" and tax.l10n_do_fiscal_tax_treatment for tax in self):
            raise ValidationError(self.env._("An additional Dominican tax cannot also be a base tax treatment."))
