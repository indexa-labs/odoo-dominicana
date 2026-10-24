import { patch } from "@web/core/utils/patch";
import { GeneratePrinterData } from "@point_of_sale/app/utils/printer/generate_printer_data";

// The self-order kiosk loads this file too, so it imports only what the kiosk's bundle has.
patch(GeneratePrinterData.prototype, {
    generateReceiptData() {
        const data = super.generateReceiptData(...arguments);
        if (this.order.l10n_do_pos_fiscal_family === "b" && this.order.finalized) {
            data.extra_data.l10n_do_pos_fiscal_number =
                this.order.l10n_do_pos_fiscal_number || false;
            // The server reads both from the invoice or the return's credit note.
            data.extra_data.l10n_do_pos_fiscal_status_message = this.order.l10n_do_pos_fiscal_status_message || false;
            data.extra_data.l10n_do_pos_modified_ncf = this.order.l10n_do_pos_modified_ncf || false;
            data.extra_data.l10n_do_pos_ncf_valid_through =
                this.order.l10n_do_pos_ncf_valid_through &&
                this.order.formatDateOrTime("l10n_do_pos_ncf_valid_through", "date");
        }
        return data;
    },
});
