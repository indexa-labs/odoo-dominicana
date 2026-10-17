import { registry } from "@web/core/registry";

const nameInput = ".o_form_view .o_field_widget[name='name'] input";
const vatInput = ".o_form_view .o_field_widget[name='vat'] input";

/** Saving a company reloads the web client. */
function saveCompany(name) {
    return [
        {
            content: "save the company",
            trigger: ".o_form_view .o_form_button_save",
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "the company is saved",
            trigger: `.o_form_view .o_form_saved .o_field_widget[name='name'] input:value(${name})`,
        },
    ];
}

function leaveCompanyTaxId() {
    return {
        content: "leave the RNC for another field",
        trigger: ".o_form_view .o_field_widget[name='email'] input",
        run: "click",
    };
}

registry.category("web_tour.tours").add("l10n_do_fiscal_company_typed_rnc", {
    steps: () => [
        { content: "the company has the default name", trigger: `${nameInput}:value(My Company)` },
        { content: "type the company's RNC", trigger: vatInput, run: "edit 133662574" },
        leaveCompanyTaxId(),
        { content: "the default name becomes the legal name", trigger: `${nameInput}:value(SUN LABS SRL)` },
        ...saveCompany("SUN LABS SRL"),
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_company_name_search", {
    steps: () => [
        { content: "type the company's RNC", trigger: vatInput, run: "edit 133662574" },
        leaveCompanyTaxId(),
        {
            content: "the DGII status warns",
            trigger: ".o_form_view div[name='l10n_do_dgii_status_warning']:contains('SUSPENDIDO')",
        },
        { content: "the name the user typed stays", trigger: `${nameInput}:value(Colmado Mi Negocio)` },
        { content: "search the directory by name", trigger: nameInput, run: "edit sun labs" },
        {
            content: "the directory suggests the business with its RNC",
            trigger: ".o-autocomplete--dropdown-item.o_l10n_do_taxpayer_option:contains('SUN LABS SRL'):contains('RNC 133662574')",
            run: "click",
        },
        { content: "choosing it fills the legal name", trigger: `${nameInput}:value(SUN LABS SRL)` },
        ...saveCompany("SUN LABS SRL"),
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_customer_from_directory", {
    steps: () => [
        {
            content: "type the customer's RNC on the invoice",
            trigger: ".o_form_view .o_field_widget[name='partner_id'] input",
            run: "edit 131793916",
        },
        {
            content: "the directory's taxpayer comes before the create options",
            trigger: ".o-autocomplete--dropdown-item:first-child.o_l10n_do_taxpayer_option:contains('INDEXA SRL'):contains('RNC 131793916') a.ui-state-active",
        },
        {
            content: "Enter picks the taxpayer",
            trigger: ".o_form_view .o_field_widget[name='partner_id'] input",
            run: "press Enter",
        },
        {
            content: "the invoice has the new customer",
            trigger: ".o_form_view .o_field_widget[name='partner_id'] input:value(INDEXA SRL)",
        },
        { content: "discard the draft invoice", trigger: ".o_form_view .o_form_button_cancel", run: "click" },
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_customer_with_rnc", {
    steps: () => [
        {
            content: "type an existing customer's RNC on the invoice",
            trigger: ".o_form_view .o_field_widget[name='partner_id'] input",
            run: "edit 131793916",
        },
        {
            content: "the customer is listed first",
            trigger: ".o-autocomplete--dropdown-item:first-child:not(.o_l10n_do_taxpayer_option):contains('INDEXA SRL') a.ui-state-active",
        },
        { content: "discard the draft invoice", trigger: ".o_form_view .o_form_button_cancel", run: "click" },
    ],
});
