import { registry } from "@web/core/registry";

const title = "Set Up Your Company to Invoice";
// The tour's company records 31 December 2099 as its e-CF only date.
const readyLine = "Your company can invoice with B-series NCFs through 12/30/2099.";

/** A row badge of the setup page, once no window covers the page. */
function badge(field, label) {
    return `body:not(:has(.modal)) .o_field_widget[name='${field}']:contains('${label}')`;
}

registry.category("web_tour.tours").add("l10n_do_fiscal_setup_new_owner", {
    steps: () => [
        {
            content: "the customer field searches by the Dominican tax IDs",
            trigger: ".o_form_view .o_field_widget[name='partner_id'] input[placeholder='Search a name, RNC, or cédula...']",
        },
        {
            content: "a new invoice asks to finish setting up the company first",
            trigger: ".o_form_view div[name='l10n_do_fiscal_setup']:contains('Before your first invoice') a:contains('Set Up Your Company')",
            run: "click",
        },
        {
            content: "the company details are missing",
            trigger: badge("l10n_do_fiscal_setup_company_state", "Missing"),
        },
        {
            content: "the page has no record pager",
            trigger: ".o_l10n_do_fiscal_setup_page .o_control_panel .o_cp_pager:hidden",
        },
        {
            content: "go to the Invoicing dashboard",
            trigger: "body",
            run: "goToUrl /odoo/action-account.open_account_journal_dashboard_kanban",
            expectUnloadPage: true,
        },
        {
            content: "open the setup from the sales journal on the dashboard too",
            trigger: `.o_kanban_record a[name='action_activate_einvoicing']:contains('Set Up Your Company')`,
            run: "click",
        },
        {
            content: "the company details are still missing",
            trigger: badge("l10n_do_fiscal_setup_company_state", "Missing"),
        },
        {
            content: "they are the next step",
            trigger: "button.btn-primary[name='action_l10n_do_fiscal_setup_company']",
            run: "click",
        },
        {
            content: "open the tax regimes",
            trigger: ".modal .o_field_widget[name='l10n_do_fiscal_tax_regime'] .o_select_menu_toggler",
            run: "click",
        },
        {
            content: "choose the ordinary regime",
            trigger: ".o-dropdown--menu .o_select_menu_item:contains('Ordinary regime')",
            run: "click",
        },
        {
            content: "the tax regime is chosen",
            trigger: ".modal .o_field_widget[name='l10n_do_fiscal_tax_regime'] input:value(Ordinary regime)",
        },
        {
            content: "type the company's RNC",
            trigger: ".modal .o_field_widget[name='vat'] input",
            run: "edit 131793916",
        },
        {
            content: "leave the RNC for another field",
            trigger: ".modal .o_field_widget[name='email'] input",
            run: "click",
        },
        {
            content: "save the company details, which reloads the browser on the page's URL",
            trigger: ".modal button[name='action_save_onboarding_company_data']",
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "the reloaded page shows the company details as ready",
            trigger: badge("l10n_do_fiscal_setup_company_state", "Ready"),
        },
        {
            content: "reload it without the action the browser remembers, as a link to it does",
            trigger: badge("l10n_do_fiscal_setup_company_state", "Ready"),
            run() {
                if (!/\/dominican-setup\/\d+$/.test(location.pathname)) {
                    throw new Error(`The setup page is not on its own URL: ${location.pathname}`);
                }
                sessionStorage.removeItem("current_action");
                location.reload();
            },
            expectUnloadPage: true,
        },
        {
            content: "the reloaded page is the setup, with the company details ready",
            trigger: badge("l10n_do_fiscal_setup_company_state", "Ready"),
        },
        {
            content: "add the NCFs of the Factura de Consumo, the next step",
            trigger: "div[name='l10n_do_fiscal_setup_b02'] button.btn-primary[name='action_l10n_do_fiscal_setup_add_b02_ncfs']",
            run: "click",
        },
        {
            content: "enter the authorization date of the Factura de Consumo range",
            trigger: ".modal:has(.o_field_widget[name='valid_through']) .o_field_widget[name='authorized_on'] input",
            run: "edit 10/01/2026 && press Enter",
        },
        {
            content: "the authorization date keeps its year",
            trigger: ".modal .o_field_widget[name='authorized_on'] input:value(10/01/2026)",
        },
        {
            content: "enter the first authorized number",
            trigger: ".modal .o_field_widget[name='sequence_start'] input",
            run: "edit 1",
        },
        {
            content: "enter the last authorized number",
            trigger: ".modal .o_field_widget[name='sequence_end'] input",
            run: "edit 500",
        },
        {
            content: "the first NCF is a Factura de Consumo",
            trigger: ".modal .o_field_widget[name='next_ncf']:contains('B0200000001')",
        },
        {
            content: "use these NCFs",
            trigger: ".modal .modal-footer button:contains('Use These NCFs')",
            run: "click",
        },
        {
            content: "confirm that the range cannot change afterward",
            trigger: ".o_dialog:last:contains('The range and dates cannot be changed afterward') .modal-footer button.btn-primary",
            run: "click",
        },
        {
            content: "the page shows the Factura de Consumo as ready",
            trigger: badge("l10n_do_fiscal_setup_b02_state", "Ready"),
        },
        {
            content: "the Factura de Crédito Fiscal is optional for a business that sells to consumers",
            trigger: badge("l10n_do_fiscal_setup_b01_state", "Optional"),
        },
        {
            content: "and says when it is needed",
            trigger: "div[name='l10n_do_fiscal_setup_b01_hint']:contains('Add them if you sell to businesses with an RNC.')",
        },
        {
            content: "the company can invoice with B-series NCFs until the day before its e-CF only date",
            trigger: `div[name='l10n_do_fiscal_setup_ready']:contains('${readyLine}') button[name='action_l10n_do_fiscal_create_invoice']`,
            run: "click",
        },
        {
            content: "the new invoice opens, without asking for the setup",
            trigger: ".o_form_view:not(:has(div[name='l10n_do_fiscal_setup'])) .o_field_widget[name='partner_id'] input",
        },
        {
            content: "go back to the setup through the breadcrumb",
            trigger: `.o_breadcrumb .o_back_button a:contains('${title}')`,
            run: "click",
        },
        {
            content: "the setup page still says the company can invoice",
            trigger: `div[name='l10n_do_fiscal_setup_ready']:contains('${readyLine}')`,
        },
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_setup_register_b01_authorization", {
    steps: () => [
        {
            content: "the Factura de Crédito Fiscal has no NCFs yet",
            trigger: badge("l10n_do_fiscal_setup_b01_state", "Missing"),
        },
        {
            content: "add the NCFs of the Factura de Crédito Fiscal",
            trigger: "div[name='l10n_do_fiscal_setup_b01'] button[name='action_l10n_do_fiscal_setup_add_b01_ncfs']",
            run: "click",
        },
        {
            content: "enter the DGII authorization date",
            trigger: ".modal .o_field_widget[name='authorized_on'] input",
            run: "edit 10/01/2026",
        },
        {
            content: "enter the B01 expiry date",
            trigger: ".modal .o_field_widget[name='valid_through'] input",
            run: "edit 12/31/2027",
        },
        {
            content: "enter the authorized range start",
            trigger: ".modal .o_field_widget[name='sequence_start'] input",
            run: "edit 1",
        },
        {
            content: "enter the authorized range end",
            trigger: ".modal .o_field_widget[name='sequence_end'] input",
            run: "edit 500",
        },
        {
            content: "enter the first unused number",
            trigger: ".modal .o_field_widget[name='starting_number'] input",
            run: "edit 121",
        },
        {
            content: "commit the first unused number",
            trigger: ".modal .o_field_widget[name='sequence_end'] input",
            run: "click",
        },
        {
            content: "preview the first NCF to issue",
            trigger: ".modal .o_field_widget[name='next_ncf']:contains('B0100000121')",
        },
        {
            content: "use these NCFs",
            trigger: ".modal .modal-footer button:contains('Use These NCFs')",
            run: "click",
        },
        {
            content: "confirm",
            trigger: ".o_dialog:last .modal-footer button.btn-primary",
            run: "click",
        },
        {
            content: "the page shows the Factura de Crédito Fiscal as ready",
            trigger: badge("l10n_do_fiscal_setup_b01_state", "Ready"),
        },
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_refused_invoice_adds_ncfs", {
    steps: () => [
        {
            content: "confirm the invoice",
            trigger: ".o_form_view button[name='action_post']",
            run: "click",
        },
        {
            content: "Odoo has no NCFs to number it and offers to add them",
            trigger: ".modal:contains('No active B02 authorization') .modal-footer button:contains('Add NCFs')",
            run: "click",
        },
        {
            content: "enter the DGII authorization date",
            trigger: ".modal .o_field_widget[name='authorized_on'] input",
            run: "edit 10/01/2026 && press Enter",
        },
        {
            content: "enter a range the company already has, suspended",
            trigger: ".modal .o_field_widget[name='sequence_start'] input",
            run: "edit 1",
        },
        {
            content: "enter its last number",
            trigger: ".modal .o_field_widget[name='sequence_end'] input",
            run: "edit 50",
        },
        {
            content: "use these NCFs",
            trigger: ".modal .modal-footer button:contains('Use These NCFs')",
            run: "click",
        },
        {
            content: "confirm that the range cannot change afterward",
            trigger: ".o_dialog:last:contains('The range and dates cannot be changed afterward') .modal-footer button.btn-primary",
            run: "click",
        },
        {
            content: "Odoo refuses the overlapping range",
            trigger: ".o_dialog:last:contains('This range overlaps another authorization') .modal-footer button.btn-primary",
            run: "click",
        },
        {
            content: "the window keeps what was typed; start the range after the suspended one",
            trigger: ".modal .o_field_widget[name='sequence_start'] input:value(1)",
            run: "edit 51",
        },
        {
            content: "and end it later",
            trigger: ".modal .o_field_widget[name='sequence_end'] input",
            run: "edit 100",
        },
        {
            content: "the first NCF follows the new range",
            trigger: ".modal .o_field_widget[name='next_ncf']:contains('B0200000051')",
        },
        {
            content: "use these NCFs",
            trigger: ".modal .modal-footer button:contains('Use These NCFs')",
            run: "click",
        },
        {
            content: "confirm again",
            trigger: ".o_dialog:last:contains('The range and dates cannot be changed afterward') .modal-footer button.btn-primary",
            run: "click",
        },
        {
            content: "the window closes onto the invoice, which can be confirmed now",
            trigger: "body:not(:has(.modal)) .o_form_view button[name='action_post']",
            run: "click",
        },
        {
            content: "the invoice is posted",
            trigger: ".o_form_view .o_statusbar_status button.o_arrow_button_current:contains('Posted')",
        },
    ],
});
