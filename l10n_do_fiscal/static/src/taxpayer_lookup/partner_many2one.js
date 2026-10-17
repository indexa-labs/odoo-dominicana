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
 *
 * A typed RNC or cédula that no contact matches lists its taxpayer first, before the create options, so Enter
 * picks the taxpayer instead of creating a contact named with the number. The options wait for the directory
 * only then: a contact that matches is listed at once, and the directory is not asked. A name lists taxpayers
 * last.
 */
patch(Many2XAutocomplete.prototype, {
    get suggestsTaxpayers() {
        return this.props.resModel === "res.partner" && !this.props.isToMany && this.activeActions.create;
    },

    get sources() {
        const sources = super.sources;
        if (!this.suggestsTaxpayers) {
            return sources;
        }
        return [
            ...sources,
            {
                options: (request) => (isTaxId(request) ? [] : this.loadTaxpayerOptions(request)),
                placeholder: _t("Searching the taxpayer directory..."),
            },
        ];
    },

    async suggest(request, lock) {
        if (!this.suggestsTaxpayers || !isTaxId(request)) {
            return super.suggest(request, lock);
        }
        const suggestions = await super.suggest(request, lock);
        if (suggestions.some((suggestion) => suggestion.data?.slotName === "autoCompleteItem")) {
            return suggestions;
        }
        suggestions.unshift(...(await lock(this.loadTaxpayerOptions(request))));
        return suggestions;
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
