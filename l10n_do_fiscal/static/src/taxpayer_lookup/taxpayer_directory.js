import { deserializeDate } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";

// A 9-digit RNC or an 11-digit cédula.
const TAX_ID = /^(\d{9}|\d{11})$/;
// The directory searches names with at least 3 consecutive letters or digits.
const NAME_TEXT = /[\p{L}\p{N}]{3}/u;
// Emails, phone-like text, and partial numbers never leave Odoo.
const NOT_SENT = /[@+()]|\d{5,}/;

export function compactTaxId(value) {
    return (value || "").replace(/[\s-]/g, "");
}

/** Whether the text is a complete RNC or cédula, with or without dashes. */
export function isTaxId(value) {
    const query = (value || "").trim();
    return !/[@+()]/.test(query) && TAX_ID.test(compactTaxId(query));
}

/** Whether the text can be searched as a taxpayer's name; the server applies the same rule. */
export function isNameQuery(value) {
    const query = (value || "").trim();
    return query.length >= 3 && query.length <= 120 && NAME_TEXT.test(query) && !NOT_SENT.test(query);
}

/** "RNC 131793916" or "Cédula 00113918205". */
export function taxIdLabel(taxId) {
    const kind = taxId.length === 11 ? _t("Cédula") : _t("RNC");
    return `${kind} ${taxId}`;
}

export function directoryUnavailableMessage() {
    return _t("The taxpayer directory is unavailable. Try again.");
}

/** Whether a DGII status deserves a warning: anything but ACTIVO. */
export function isInactiveDgiiStatus(status) {
    return Boolean(status) && status !== "ACTIVO";
}

/**
 * Look up taxpayers in the public directory through the server. Never throws: a failed call returns no
 * taxpayers and a short reason, so the lookup cannot block typing or saving.
 *
 * @returns {Promise<{taxpayers: Object[], message: string}>}
 */
export async function lookupTaxpayers(orm, query) {
    try {
        return await orm.silent.call("res.partner", "l10n_do_taxpayer_lookup", [query]);
    } catch {
        return { taxpayers: [], message: directoryUnavailableMessage() };
    }
}

/** Apply a taxpayer's partner values, as the server returns them, to the fields a form record shows. */
export async function applyTaxpayerValues(record, values) {
    const changes = {};
    for (const [fieldName, value] of Object.entries(values)) {
        const type = record.fields[fieldName]?.type;
        if (!type) {
            continue;
        }
        if (value && type === "many2one") {
            changes[fieldName] = { id: value };
        } else if (value && type === "date") {
            changes[fieldName] = deserializeDate(value);
        } else {
            changes[fieldName] = value;
        }
    }
    if (Object.keys(changes).length) {
        await record.update(changes);
    }
}
