import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { SelectionPopup } from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { GeneratePrinterData } from "@point_of_sale/app/utils/printer/generate_printer_data";

const B_DOCUMENT_LABELS = {
    B01: _t("Tax credit · B01"),
    B02: _t("Final consumer · B02"),
};

patch(OrderPaymentValidation.prototype, {
    async askBeforeValidation() {
        if (!(await super.askBeforeValidation(...arguments))) {
            return false;
        }

        const order = this.order;
        const route =
            order.l10n_do_pos_fiscal_family ||
            order.session_id?.l10n_do_pos_fiscal_family ||
            this.pos.session?.l10n_do_pos_fiscal_family;
        if (route !== "b" || order.isRefund || order.priceIncl < 0) {
            return true;
        }

        const documentModel = this.pos.models["l10n_latam.document.type"];
        const documentTypes = documentModel
            .getAll()
            .filter((documentType) => B_DOCUMENT_LABELS[documentType.doc_code_prefix]);
        if (!documentTypes.length) {
            this.pos.dialog.add(AlertDialog, {
                title: _t("B-series choices unavailable"),
                body: _t("Reload this POS or ask an administrator to restore the B-series choices."),
            });
            return false;
        }

        const selectedId = await makeAwaitable(this.pos.dialog, SelectionPopup, {
            title: _t("Choose the fiscal document"),
            list: documentTypes.map((documentType) => ({
                id: documentType.id,
                label: B_DOCUMENT_LABELS[documentType.doc_code_prefix],
                isSelected: documentType === order.l10n_do_pos_document_type_id,
                item: documentType.id,
            })),
        });
        if (!selectedId) {
            return false;
        }

        const selected = documentModel.get(selectedId);
        order.l10n_do_pos_document_type_id = selected;
        if (
            selected.doc_code_prefix === "B02" &&
            this.pos.currency.name !== "DOP"
        ) {
            this.pos.dialog.add(AlertDialog, {
                title: _t("B02 is unavailable in this currency"),
                body: _t(
                    "B02 sales in a foreign currency are not supported. Choose an approved DOP POS configuration."
                ),
            });
            return false;
        }
        return true;
    },

    shouldAskForPartner() {
        const documentType = this.order.l10n_do_pos_document_type_id;
        const requiresIdentity =
            documentType?.doc_code_prefix === "B01" ||
            (documentType?.doc_code_prefix === "B02" &&
                this.pos.currency.name === "DOP" &&
                this.pos.currency.round(this.order.priceExcl) >= 250000);
        return super.shouldAskForPartner(...arguments) || (requiresIdentity && !this.order.getPartner());
    },
});

patch(GeneratePrinterData.prototype, {
    generateReceiptData() {
        const data = super.generateReceiptData(...arguments);
        const refundOrigin = this.order.isRefund
            ? this.order.lines.find((line) => line.refunded_orderline_id)?.refunded_orderline_id
                  ?.order_id
            : false;
        const fiscalFamily =
            this.order.l10n_do_pos_fiscal_family ||
            this.order.session_id?.l10n_do_pos_fiscal_family ||
            refundOrigin?.l10n_do_pos_fiscal_family;
        if (fiscalFamily === "b" && this.order.finalized) {
            data.extra_data.l10n_do_pos_fiscal_number =
                this.order.l10n_do_pos_fiscal_number || false;
            data.extra_data.l10n_do_pos_fiscal_status_message =
                this.order.l10n_do_pos_fiscal_status_message ||
                _t(
                    "No B-series number has been assigned. Confirm the fiscal status before treating this ticket as a tax document."
                );
        }
        return data;
    },
});
