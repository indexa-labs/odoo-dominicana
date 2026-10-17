import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { Many2XAutocomplete } from "@web/views/fields/relational_utils";
import {
    compactTaxId,
    isNameQuery,
    isTaxId,
    lookupTaxpayers,
    taxIdLabel,
} from "@l10n_do_fiscal/taxpayer_lookup/taxpayer_directory";

/**
 * A field that picks a contact, such as a quotation's or an invoice's customer, also suggests Dominican
 * taxpayers from the public directory: an RNC, a cédula, or a name lists those without a contact yet, and
 * choosing one creates the contact. The server returns nothing outside the Dominican Republic.
 */
patch(Many2XAutocomplete.prototype, {
    get sources() {
        const sources = super.sources;
        if (this.props.resModel !== "res.partner" || this.props.isToMany || !this.activeActions.create) {
            return sources;
        }
        return [
            ...sources,
            {
                options: (request) => this.loadTaxpayerOptions(request),
                placeholder: _t("Searching the taxpayer directory..."),
            },
        ];
    },

    async loadTaxpayerOptions(request) {
        const query = request.trim();
        const taxIdQuery = isTaxId(query);
        if (!taxIdQuery && !isNameQuery(query)) {
            return [];
        }
        const { taxpayers } = await lookupTaxpayers(this.orm, taxIdQuery ? compactTaxId(query) : query);
        return taxpayers
            .filter((taxpayer) => !taxpayer.partner_id)
            .map((taxpayer) => ({
                cssClass: "o_l10n_do_taxpayer_option",
                label: `${taxpayer.name} · ${taxIdLabel(taxpayer.tax_id)}`,
                onSelect: async () => {
                    const partner = await this.orm.call("res.partner", "l10n_do_taxpayer_create", [taxpayer.tax_id]);
                    this.props.update([partner]);
                },
            }));
    },
});
