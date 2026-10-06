import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PartnerList from "@point_of_sale/../tests/pos/tours/utils/partner_list_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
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
                trigger: ".payment-buttons .o_l10n_do_document:contains('Consumer · B02')",
            },
            {
                content: "open the fiscal document choices",
                trigger: ".payment-buttons .o_l10n_do_document",
                run: "click",
            },
            {
                content: "a B-series register offers B02 and B01 only",
                trigger: ".modal:not(:has(.selection-item:contains('E3'))) .selection-item:contains('Fiscal credit · B01')",
                run: "click",
            },
            PartnerList.searchCustomerValue("101850043"),
            PartnerList.clickPartner("Cliente Crédito Fiscal"),
            {
                content: "the customer with an RNC gets a B01",
                trigger: ".payment-buttons .o_l10n_do_document:contains('Fiscal credit · B01')",
            },
            PaymentScreen.clickPaymentMethod("Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
        ].flat(),
});
