import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("l10n_do_fiscal_setup_register_b01_authorization", {
    steps: () => [
        {
            content: "open NCF authorization registration from Dominican setup",
            trigger: ".o_form_view button[name='action_register_authorization']",
            run: "click",
        },
        {
            content: "select the B01 document type",
            trigger: ".o_form_view .o_field_widget[name='document_type_id'] input",
            run: "edit Factura de Crédito Fiscal",
        },
        {
            content: "choose the B01 document type",
            trigger: ".o-autocomplete--dropdown-item:contains('Factura de Crédito Fiscal')",
            run: "click",
        },
        {
            content: "enter the DGII authorization date",
            trigger: ".o_form_view .o_field_widget[name='authorized_on'] input",
            run: "edit 10/01/2026",
        },
        {
            content: "enter the B01 expiry date",
            trigger: ".o_form_view .o_field_widget[name='valid_through'] input",
            run: "edit 12/31/2027",
        },
        {
            content: "enter the authorized range start",
            trigger: ".o_form_view .o_field_widget[name='sequence_start'] input",
            run: "edit 1",
        },
        {
            content: "enter the authorized range end",
            trigger: ".o_form_view .o_field_widget[name='sequence_end'] input",
            run: "edit 500",
        },
        {
            content: "enter the first unused number",
            trigger: ".o_form_view .o_field_widget[name='starting_number'] input",
            run: "edit 121",
        },
        {
            content: "commit the first unused number",
            trigger: ".o_form_view .o_field_widget[name='sequence_end'] input",
            run: "click",
        },
        {
            content: "preview the first NCF to issue",
            trigger: ".o_form_view .o_field_widget[name='next_ncf']:contains('B0100000121')",
        },
        {
            content: "activate the authorization",
            trigger: "button[name='action_activate']:visible",
            run: "click",
        },
        {
            content: "confirm activation",
            trigger: ".o_dialog:last .modal-footer button.btn-primary",
            run: "click",
        },
        {
            content: "wait for activation to finish",
            trigger: "body:not(:has(.o_dialog:last .modal-footer button.btn-primary))",
        },
    ],
});
