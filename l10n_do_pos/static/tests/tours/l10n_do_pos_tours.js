import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PartnerList from "@point_of_sale/../tests/pos/tours/utils/partner_list_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as TicketScreen from "@point_of_sale/../tests/pos/tours/utils/ticket_screen_util";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("l10n_do_pos_fiscal_credit_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            {
                content: "a new sale starts with the final consumer",
                trigger: ".product-screen .set-partner:contains('Consumidor final')",
            },
            ProductScreen.clickDisplayedProduct("B-series good"),
            ProductScreen.clickPayButton(),
            {
                content: "a consumer sale is a B02",
                trigger: ".payment-buttons .o_l10n_do_document:contains('Factura de Consumo · B02')",
            },
            {
                content: "open the fiscal document choices",
                trigger: ".payment-buttons .o_l10n_do_document",
                run: "click",
            },
            {
                content: "a B-series register offers B02 and B01 only",
                trigger: ".modal:not(:has(.selection-item:contains('E3'))) .selection-item:contains('Factura de Crédito Fiscal · B01')",
                run: "click",
            },
            PartnerList.searchCustomerValue("101850043"),
            PartnerList.clickPartner("Cliente Crédito Fiscal"),
            {
                content: "the customer with an RNC gets a B01",
                trigger: ".payment-buttons .o_l10n_do_document:contains('Factura de Crédito Fiscal · B01')",
            },
            PaymentScreen.clickPaymentMethod("Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
            {
                content: "the receipt screen shows the sale's fiscal document and NCF",
                trigger:
                    ".feedback-screen .o_l10n_do_fiscal_document:contains('Factura de Crédito Fiscal · B01'):contains('B0100000001')",
            },
        ].flat(),
});

// Record whether the Feedback screen ever reads as paid, even for a moment.
function watchForPaidFeedback() {
    return {
        content: "watch for a Feedback screen that reads as paid",
        trigger: ".payment-screen",
        run() {
            window.l10nDoPaidFeedbackShown = false;
            window.l10nDoPaidFeedbackObserver = new MutationObserver(() => {
                const paid = document.querySelector(".feedback-screen .amount-paid");
                if (paid && !paid.textContent.includes("Processing")) {
                    window.l10nDoPaidFeedbackShown = true;
                }
            });
            window.l10nDoPaidFeedbackObserver.observe(document.body, {
                childList: true,
                subtree: true,
                characterData: true,
            });
        },
    };
}

function sellOneGood() {
    return [ProductScreen.clickDisplayedProduct("B-series good"), ProductScreen.clickPayButton()].flat();
}

registry.category("web_tour.tours").add("l10n_do_pos_refused_sale_stays_unpaid", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            sellOneGood(),
            PaymentScreen.clickPaymentMethod("Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.clickNextOrder(),
            // The first sale took the last B02 number the register loaded.
            sellOneGood(),
            PaymentScreen.clickPaymentMethod("Cash"),
            watchForPaidFeedback(),
            PaymentScreen.clickValidate(),
            {
                content: "the refusal tells the cashier the sale was not recorded",
                trigger: ".modal-body:contains('The sale was not recorded. Do not hand over the goods')",
            },
            Dialog.confirm(),
            {
                content: "the refused sale stays on the payment screen and never reads as paid",
                trigger: ".payment-screen",
                run() {
                    window.l10nDoPaidFeedbackObserver.disconnect();
                    if (window.l10nDoPaidFeedbackShown) {
                        throw new Error("The register showed the refused sale as paid.");
                    }
                },
            },
        ].flat(),
});

registry.category("web_tour.tours").add("l10n_do_pos_sale_without_numbers_is_stopped", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("B-series good"),
            ProductScreen.clickPayButton(false),
            {
                content: "the register stops the sale before payment",
                trigger:
                    ".modal:contains('This sale cannot be recorded') .modal-body:contains('No NCF is left for the Factura de Consumo (B02).')",
            },
            Dialog.confirm(),
            ProductScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("l10n_do_pos_sale_after_the_last_b_series_day_is_stopped", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("B-series good"),
            ProductScreen.clickPayButton(false),
            {
                content: "the register stops the sale before payment",
                trigger:
                    ".modal:contains('This sale cannot be recorded') .modal-body:contains('This register could make B-series sales only through'):contains('Do not hand over the goods or take the payment.')",
            },
            Dialog.confirm(),
            ProductScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("l10n_do_pos_return_without_numbers_is_stopped", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            sellOneGood(),
            PaymentScreen.clickPaymentMethod("Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.clickNextOrder(),
            Chrome.clickOrders(),
            TicketScreen.selectFilter("Active"),
            TicketScreen.selectFilter("Paid"),
            TicketScreen.selectOrder("0001"),
            TicketScreen.confirmRefund(),
            {
                content: "the register stops the return before payment",
                trigger:
                    ".modal:contains('This return cannot be recorded') .modal-body:contains('No NCF is left for the Nota de Crédito (B04).')",
            },
            Dialog.confirm(),
            TicketScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("l10n_do_pos_return_a_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("B-series good"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.clickNextOrder(),
            Chrome.clickOrders(),
            TicketScreen.selectFilter("Active"),
            TicketScreen.selectFilter("Paid"),
            TicketScreen.selectOrder("0001"),
            TicketScreen.confirmRefund(),
            PaymentScreen.isShown(),
            PaymentScreen.clickPaymentMethod("Cash"),
            PaymentScreen.clickValidate(),
            {
                content: "the receipt screen shows the return's Nota de Crédito and its NCF",
                trigger:
                    ".feedback-screen .o_l10n_do_fiscal_document:contains('Nota de Crédito · B04'):contains('B0400000001')",
            },
        ].flat(),
});

// The Python test presses Tab and Backspace through the browser's own input pipeline once this flag is set.
function waitForTrustedKeyboard(familyLabel) {
    return [
        {
            content: "the configuration keeps its saved fiscal family",
            trigger: `.o_form_view [name='l10n_do_pos_fiscal_family'] .o_selection_badge.active:contains('${familyLabel}')`,
            run() {
                document.activeElement?.blur();
                window.l10nDoPosKeyboardReady = true;
            },
        },
        {
            content: "Tab reaches the saved family and Backspace clears it",
            trigger: ".o_form_view [name='l10n_do_pos_fiscal_family']:not(:has(.o_selection_badge.active))",
        },
        {
            content: "save the configuration",
            trigger: ".o_form_button_save",
            run: "click",
        },
    ];
}

const familyLabel = "B-series NCF";
const refusal = "Resolve pending fiscal documents before changing the fiscal series.";

registry.category("web_tour.tours").add("l10n_do_pos_clear_fiscal_family_with_keyboard", {
    steps: () => [
        ...waitForTrustedKeyboard(familyLabel),
        {
            content: "the configuration is saved without a fiscal family",
            trigger:
                ".o_form_view:not(:has(.o_form_button_save:visible)) [name='l10n_do_pos_fiscal_family']:not(:has(.o_selection_badge.active))",
        },
    ],
});

registry.category("web_tour.tours").add("l10n_do_pos_clear_fiscal_family_refused", {
    steps: () => [
        ...waitForTrustedKeyboard(familyLabel),
        {
            content: "a pending fiscal outcome refuses the change",
            trigger: `.modal-body:contains('${refusal}')`,
        },
        {
            content: "dismiss the refusal",
            trigger: ".modal .btn-primary",
            run: "click",
        },
        {
            content: "discard the change",
            trigger: ".o_form_button_cancel",
            run: "click",
        },
        {
            content: "the saved fiscal family is back",
            trigger: `.o_form_view [name='l10n_do_pos_fiscal_family'] .o_selection_badge.active:contains('${familyLabel}')`,
        },
    ],
});
