import * as Notification from "@point_of_sale/../tests/generic_helpers/notification_util";
import * as Utils from "@pos_self_order/../tests/tours/utils/common";
import * as ProductPage from "@pos_self_order/../tests/tours/utils/product_page_util";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("l10n_do_pos_self_order_identity_threshold", {
    steps: () => [
        Utils.clickBtn("Order Now"),
        ProductPage.clickCategory("Kiosk test"),
        ProductPage.clickProduct("B-series premium"),
        Utils.clickBtn("Checkout"),
        Utils.clickBtn("Order"),
        Notification.has(
            "For orders of RD$ 250,000.00 or more before taxes, we need your RNC, cédula, or passport.",
            "danger",
        ),
    ],
});
