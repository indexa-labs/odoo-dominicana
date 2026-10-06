import { registry } from "@web/core/registry";

const nameInput = ".o_form_view .o_field_widget[name='name'] input";
const vatInput = ".o_form_view .o_field_widget[name='vat'] input";

function leaveTaxId() {
    return {
        content: "leave the tax ID for another field",
        trigger: ".o_form_view .o_field_widget[name='email'] input",
        run: "click",
    };
}

function save() {
    return [
        { content: "save the contact", trigger: ".o_form_view .o_form_button_save", run: "click" },
        { content: "the contact is saved", trigger: ".o_form_view .o_form_saved" },
    ];
}

registry.category("web_tour.tours").add("l10n_do_fiscal_taxpayer_lookup", {
    steps: () => [
        { content: "type part of the taxpayer's name", trigger: nameInput, run: "edit INDEXA" },
        {
            content: "the directory suggests the taxpayer with its commercial name and RNC",
            trigger: ".o-autocomplete--dropdown-item.o_l10n_do_taxpayer_option:contains('INDEXA SRL'):contains('RNC 131793916')",
            run: "click",
        },
        { content: "the suggestion fills the RNC", trigger: `${vatInput}:value(131793916)` },
        {
            content: "the DGII status warns without blocking",
            trigger: ".o_form_view div[name='l10n_do_dgii_status_warning']:contains('SUSPENDIDO')",
        },
        ...save(),
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_typed_tax_id", {
    steps: () => [
        { content: "type an RNC in the tax ID", trigger: vatInput, run: "edit 131793916" },
        {
            content: "the directory suggests its taxpayer",
            trigger: ".o-autocomplete--dropdown-item.o_l10n_do_taxpayer_option:contains('INDEXA SRL')",
        },
        leaveTaxId(),
        { content: "the empty name is filled from the RNC", trigger: `${nameInput}:value(INDEXA SRL)` },
        {
            content: "the DGII status warns",
            trigger: ".o_form_view div[name='l10n_do_dgii_status_warning']:contains('SUSPENDIDO')",
        },
        ...save(),
        { content: "add another contact", trigger: ".o_form_button_create", run: "click" },
        { content: "type the name first", trigger: nameInput, run: "edit Mi ferretería" },
        { content: "type its RNC", trigger: vatInput, run: "edit 131246796" },
        {
            content: "the directory suggests its taxpayer",
            trigger: ".o-autocomplete--dropdown-item.o_l10n_do_taxpayer_option:contains('FERRETERIA SRL')",
        },
        leaveTaxId(),
        {
            content: "the DGII status of the typed RNC warns",
            trigger: ".o_form_view div[name='l10n_do_dgii_status_warning']:contains('CESE TEMPORAL')",
        },
        { content: "the typed name stays", trigger: `${nameInput}:value(Mi ferretería)` },
        ...save(),
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_foreign_contact", {
    steps: () => [
        {
            content: "the contact is abroad",
            trigger: ".o_form_view .o_field_widget[name='country_id'] input",
            run: "edit United States",
        },
        {
            content: "choose the country",
            trigger: ".o-autocomplete--dropdown-item:contains('United States')",
            run: "click",
        },
        {
            content: "the name keeps Partner Autocomplete's suggestions",
            trigger: ".o_form_view .o_field_widget[name='name'] .o-autocomplete:not(.o_l10n_do_taxpayer_lookup)",
        },
        { content: "discard the contact", trigger: ".o_form_view .o_form_button_cancel", run: "click" },
        {
            content: "nothing is left to save",
            trigger: ".o_action_manager:not(:has(.o_form_dirty)):not(:has(.o_form_status_indicator_buttons:not(.invisible)))",
        },
    ],
});
