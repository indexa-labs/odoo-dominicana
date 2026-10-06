import { signal, useOnChange } from "@odoo/owl";
import { AutoComplete } from "@web/core/autocomplete/autocomplete";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { KeepLast } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { CharField, charField } from "@web/views/fields/char/char_field";
import { useInputField } from "@web/views/fields/input_field_hook";
import {
    applyTaxpayerValues,
    compactTaxId,
    isNameQuery,
    isTaxId,
    lookupTaxpayers,
    taxIdLabel,
} from "@l10n_do_fiscal/taxpayer_lookup/taxpayer_directory";

// The fields a lookup records about the tax ID it was made for.
const LOOKUP_FIELDS = ["l10n_do_dgii_status", "l10n_do_dgii_checked_on", "l10n_do_dgii_payment_regime"];

/**
 * What each form record was looked up for, shared by its name and tax ID fields: the tax ID its lookup
 * fields describe, and the exact lookups already answered, so one RNC is looked up once.
 */
const recordLookups = new WeakMap();

function recordLookup(record) {
    if (!recordLookups.has(record)) {
        recordLookups.set(record, { taxId: undefined, results: new Map() });
    }
    return recordLookups.get(record);
}

function lookupTaxIdOnce(orm, record, taxId) {
    const { results } = recordLookup(record);
    if (!results.has(taxId)) {
        const result = lookupTaxpayers(orm, taxId);
        results.set(taxId, result);
        // Only answers are kept: a failed lookup can be tried again.
        result.then(({ taxpayers }) => taxpayers.length || results.delete(taxId));
    }
    return results.get(taxId);
}

/**
 * The name and tax ID of a Dominican company's contacts, with suggestions from the public taxpayer
 * directory, like Partner Autocomplete. Choosing a suggestion fills the contact. A typed RNC or cédula
 * fills an empty name and the DGII status; it never replaces a name the user typed.
 */
export class TaxpayerLookupField extends CharField {
    static template = "l10n_do_fiscal.TaxpayerLookupField";
    static components = { ...CharField.components, AutoComplete };

    setup() {
        super.setup();
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.lookupInput = signal.ref();
        useInputField({
            ref: this.lookupInput,
            getValue: () => this.props.record.data[this.props.name] || "",
            parse: (value) => this.parse(value),
        });
        this.keepLast = new KeepLast();
        if (this.props.name === "vat") {
            useOnChange(
                () => [this.props.record, this.props.record.data.vat],
                (record, vat) => this.onTaxIdChange(record, vat)
            );
        }
    }

    get isLookupEnabled() {
        const { country_id, country_code, parent_id } = this.props.record.data;
        return !parent_id && (!country_id || country_code === "DO");
    }

    /** A foreign contact keeps Partner Autocomplete's suggestions when that add-on is installed. */
    get delegatedField() {
        if (this.isLookupEnabled || !this.props.record.data.country_id) {
            return null;
        }
        return registry.category("fields").get("field_partner_autocomplete", null)?.component || null;
    }

    get sources() {
        return [
            {
                options: (request) => this.loadOptions(request),
                optionSlot: "taxpayerOption",
                placeholder: _t("Searching the taxpayer directory..."),
            },
        ];
    }

    taxIdLabel(taxId) {
        return taxIdLabel(taxId);
    }

    async loadOptions(request) {
        const query = request.trim();
        const taxIdQuery = isTaxId(query);
        if (!taxIdQuery && (this.props.name === "vat" || !isNameQuery(query))) {
            return [];
        }
        const { taxpayers, message } = await this.keepLast.add(
            taxIdQuery
                ? lookupTaxIdOnce(this.orm, this.props.record, compactTaxId(query))
                : lookupTaxpayers(this.orm, query)
        );
        if (!taxpayers.length) {
            return message ? [{ label: message, cssClass: "o_l10n_do_taxpayer_message" }] : [];
        }
        return taxpayers.map((taxpayer) => ({
            label: taxpayer.name,
            data: taxpayer,
            cssClass: "o_l10n_do_taxpayer_option",
            onSelect: () => this.selectTaxpayer(taxpayer),
        }));
    }

    async selectTaxpayer(taxpayer) {
        const record = this.props.record;
        let details = taxpayer;
        if (!details.values) {
            // A name search returns only names: read the chosen taxpayer's details.
            const { taxpayers, message } = await lookupTaxIdOnce(this.orm, record, taxpayer.tax_id);
            details = taxpayers[0];
            if (!details) {
                this.notification.add(message, { type: "warning" });
                return;
            }
        }
        if (details.values.vat) {
            recordLookup(record).taxId = compactTaxId(details.values.vat);
        }
        await applyTaxpayerValues(record, details.values);
        if (details.notice) {
            this.notification.add(details.notice, { type: "warning" });
        }
    }

    async onTaxIdChange(record, vat) {
        const taxId = compactTaxId(vat);
        const lookup = recordLookup(record);
        if (lookup.taxId === undefined) {
            // A contact just opened: its lookup fields describe its saved tax ID. Only a tax ID filled in
            // advance on a new contact without a name is looked up.
            lookup.taxId = record.isNew && !record.data.name ? null : taxId;
        }
        if (taxId === lookup.taxId) {
            return;
        }
        lookup.taxId = taxId;
        // A new tax ID: what was looked up for the previous one no longer applies. A failed lookup of the new
        // one leaves the fields empty; it never clears a status that still describes the tax ID.
        const changes = {};
        for (const fieldName of LOOKUP_FIELDS) {
            if (record.data[fieldName]) {
                changes[fieldName] = false;
            }
        }
        if (this.isLookupEnabled && isTaxId(taxId)) {
            const { taxpayers } = await lookupTaxIdOnce(this.orm, record, taxId);
            if (record !== this.props.record || lookup.taxId !== taxId) {
                return;
            }
            const values = taxpayers[0]?.values;
            if (values?.vat) {
                for (const fieldName of LOOKUP_FIELDS) {
                    changes[fieldName] = values[fieldName] || false;
                }
                if (!record.data.name) {
                    changes.name = values.name;
                }
            }
        }
        await applyTaxpayerValues(record, changes);
    }
}

export const taxpayerLookupField = {
    ...charField,
    component: TaxpayerLookupField,
};

registry.category("fields").add("l10n_do_taxpayer_lookup", taxpayerLookupField);
