import { registry } from "@web/core/registry";

/** Today in Santo Domingo, as an en_US user types a date. */
function dominicanToday() {
    return new Intl.DateTimeFormat("en-US", {
        timeZone: "America/Santo_Domingo",
        month: "2-digit",
        day: "2-digit",
        year: "numeric",
    }).format(new Date());
}

registry.category("web_tour.tours").add("l10n_do_fiscal_setup_record_ecf_only_date", {
    steps: () => [
        {
            content: "open the date and contingency from the setup page",
            trigger: "div[name='l10n_do_fiscal_setup_ecf_only'] button[name='action_l10n_do_fiscal_setup_ecf_contingency']",
            run: "click",
        },
        {
            content: "the window shows the DGII's general date while the company has none",
            trigger: ".modal .o_field_widget[name='general_ecf_only_from']:contains('11/15/2026')",
        },
        {
            content: "a Grande Local enters 1 November 2026",
            trigger: ".modal .o_field_widget[name='ecf_only_from'] input",
            run: "edit 11/01/2026 && press Enter",
        },
        {
            content: "the general date hides once the company has its own",
            trigger: ".modal:not(:has(.o_field_widget[name='general_ecf_only_from']))",
        },
        {
            content: "save the date",
            trigger: ".modal .modal-footer button[name='action_save']",
            run: "click",
        },
        {
            content: "the setup page says the company's own date",
            trigger: "body:not(:has(.modal)) div[name='l10n_do_fiscal_setup_ecf_only']:contains('November 1, 2026')",
        },
    ],
});

registry.category("web_tour.tours").add("l10n_do_fiscal_draft_alert_records_a_contingency", {
    steps: () => [
        {
            content: "the draft says why it cannot be numbered, before anyone confirms it",
            trigger:
                ".o_form_view .alert-danger div[name='l10n_do_fiscal_b_series_date']:contains('this company issues only electronic invoices')",
        },
        {
            content: "open the date and contingency from the alert",
            trigger: ".o_form_view div[name='l10n_do_fiscal_b_series_date'] a:contains('Review the date and contingency')",
            run: "click",
        },
        {
            content: "enter the day the contingency was declared",
            trigger: ".modal .o_field_widget[name='contingency_start'] input",
            run: `edit ${dominicanToday()}`,
        },
        {
            content: "enter its Oficina Virtual reference",
            trigger: ".modal .o_field_widget[name='contingency_reference'] input",
            run: "edit OFV contingencia total",
        },
        {
            content: "save the contingency",
            trigger: ".modal .modal-footer button[name='action_save']",
            run: "click",
        },
        {
            content: "the invoice reloads without the alert",
            trigger:
                ".o_form_view:not(:has(.modal)):not(:has(div[name='l10n_do_fiscal_b_series_date'])) button[name='action_post']",
            run: "click",
        },
        {
            content: "the invoice is posted",
            trigger: ".o_form_view .o_statusbar_status button.o_arrow_button_current:contains('Posted')",
        },
    ],
});
