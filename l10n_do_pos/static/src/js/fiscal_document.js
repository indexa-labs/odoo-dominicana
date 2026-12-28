import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { deserializeDate, formatDate } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { RPCError } from "@web/core/network/rpc";
import { patch } from "@web/core/utils/patch";
import { SelectionPopup } from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { ResPartner } from "@point_of_sale/app/models/res_partner";
import { FeedbackScreen } from "@point_of_sale/app/screens/feedback_screen/feedback_screen";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { TicketScreen } from "@point_of_sale/app/screens/ticket_screen/ticket_screen";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { compactTaxId, isTaxId } from "@l10n_do_fiscal/taxpayer_lookup/taxpayer_directory";

// Every document of each series, in the order the cashier sees them.
const SERIES_DOCUMENTS = { b: ["B02", "B01"], e: ["E32", "E31", "E45", "E44", "E46"] };
// The names cashiers use for each fiscal document, by its DGII type.
const DOCUMENT_NAMES = {
    B01: _t("Factura de Crédito Fiscal"),
    B02: _t("Factura de Consumo"),
    B04: _t("Nota de Crédito"),
    B14: _t("Comprobante para Regímenes Especiales"),
    B15: _t("Comprobante Gubernamental"),
    B16: _t("Comprobante para Exportaciones"),
    E31: _t("Factura de Crédito Fiscal"),
    E32: _t("Factura de Consumo"),
    E44: _t("Comprobante para Regímenes Especiales"),
    E45: _t("Comprobante Gubernamental"),
    E46: _t("Comprobante para Exportaciones"),
};
export function fiscalDocumentLabel(prefix) {
    return DOCUMENT_NAMES[prefix] ? `${DOCUMENT_NAMES[prefix]} · ${prefix}` : prefix;
}

patch(PosStore.prototype, {
    getDefaultPartnerId() {
        const partnerId =
            this.session.l10n_do_pos_fiscal_family &&
            this.config.company_id.l10n_do_final_consumer_partner_id?.id;
        return partnerId || super.getDefaultPartnerId(...arguments);
    },
    editPartnerContext(partner) {
        const context = super.editPartnerContext(...arguments);
        const taxId = compactTaxId(this.partnerSearchContext);
        if (this.company.country_id?.code === "DO" && isTaxId(taxId)) {
            delete context.default_phone;
            context.default_vat = taxId;
            context.default_country_id = this.company.country_id.id;
            context.default_focus = "vat";
        }
        return context;
    },
    async pay() {
        const order = this.getOrder();
        if (order && !this.checkL10nDoSale(order)) {
            return;
        }
        return super.pay(...arguments);
    },
    /** Explain what keeps a Dominican sale from being invoiced, then open what fixes it. Return whether it can go on. */
    checkL10nDoSale(order) {
        if (
            order.l10n_do_pos_fiscal_family === "b" &&
            (!this.checkL10nDoBSeriesDate(order.isRefund) ||
                // The server credits every B-series return with a B04.
                !this.checkL10nDoNumbering(order.isRefund ? "B04" : order.getL10nDoDocumentPrefix()))
        ) {
            return false;
        }
        if (!order.isL10nDoSale()) {
            return true;
        }
        if (order.currency.round(order.priceIncl) < 0) {
            this.dialog.add(AlertDialog, {
                title: _t("Return a sale"),
                body: _t("Use Refund from the orders list to return a sale."),
            });
            return false;
        }
        const issue = order.getL10nDoBuyerIssue();
        if (!issue) {
            return true;
        }
        const finalConsumer = order.isL10nDoFinalConsumer();
        this.dialog.add(
            AlertDialog,
            {
                title: _t("Customer details needed"),
                body: issue,
                confirmLabel: finalConsumer ? _t("Choose customer") : _t("Edit customer"),
            },
            { onClose: () => (finalConsumer ? this.selectPartner(order) : this.editPartner(order.getPartner())) }
        );
        return false;
    },
    /** Stop a B-series sale or return before payment once the session outlives the company's last B-series day. */
    checkL10nDoBSeriesDate(isRefund) {
        const through = this.config._l10n_do_pos_b_series_through;
        // The company's days are Dominican days, whatever time zone the register's device uses; en-CA writes ISO dates.
        const today = new Intl.DateTimeFormat("en-CA", { timeZone: "America/Santo_Domingo" }).format(new Date());
        if (through && today <= through) {
            return true;
        }
        const date = through && formatDate(deserializeDate(through));
        this.dialog.add(
            AlertDialog,
            isRefund
                ? {
                      title: _t("This return cannot be recorded"),
                      body: date
                          ? _t(
                                "This register could return B-series sales only through %(date)s. Do not take back the goods or give back the money. Issue the credit note from the sale's invoice in Invoicing.",
                                { date }
                            )
                          : _t(
                                "This register cannot return B-series sales today. Do not take back the goods or give back the money. Issue the credit note from the sale's invoice in Invoicing."
                            ),
                  }
                : {
                      title: _t("This sale cannot be recorded"),
                      body: date
                          ? _t(
                                "This register could make B-series sales only through %(date)s. Do not hand over the goods or take the payment. Close the session. Opening it again says what the company needs.",
                                { date }
                            )
                          : _t(
                                "This register cannot make B-series sales today. Do not hand over the goods or take the payment. Close the session. Opening it again says what the company needs."
                            ),
                  }
        );
        return false;
    },
    /** Stop a B-series sale or return before payment when the register loaded no NCF for its document. */
    checkL10nDoNumbering(prefix) {
        if (!this.config._l10n_do_pos_unnumbered_documents?.includes(prefix)) {
            return true;
        }
        const document = `${DOCUMENT_NAMES[prefix]} (${prefix})`;
        this.dialog.add(
            AlertDialog,
            prefix === "B04"
                ? {
                      title: _t("This return cannot be recorded"),
                      body: _t(
                          "No NCF is left for the %(document)s. Do not take back the goods or give back the money. Ask an administrator to add the NCFs the DGII authorized.",
                          { document }
                      ),
                  }
                : {
                      title: _t("This sale cannot be recorded"),
                      body: _t(
                          "No NCF is left for the %(document)s. Do not hand over the goods or take the payment. Ask an administrator to add the NCFs the DGII authorized.",
                          { document }
                      ),
                  }
        );
        return false;
    },
});

patch(ResPartner.prototype, {
    exactMatch(searchWord) {
        const taxId = compactTaxId(searchWord);
        return (
            super.exactMatch(...arguments) ||
            (this.company?.country_id?.code === "DO" &&
                isTaxId(taxId) &&
                compactTaxId(this.vat) === taxId)
        );
    },
});

patch(PosOrder.prototype, {
    setup(vals) {
        super.setup(...arguments);
        const refundedFamilies = [
            ...new Set(
                (this.lines || [])
                    .map((line) => line.refunded_orderline_id?.order_id?.l10n_do_pos_fiscal_family)
                    .filter(Boolean)
            ),
        ];
        const hasSavedFamily = Object.prototype.hasOwnProperty.call(vals || {}, "l10n_do_pos_fiscal_family");
        const sessionFamily = this.session
            ? this.session.l10n_do_pos_fiscal_family
            : this.config.l10n_do_pos_fiscal_family;
        this.l10n_do_pos_fiscal_family = hasSavedFamily
            ? vals.l10n_do_pos_fiscal_family
            : this.isRefund && refundedFamilies.length === 1
              ? refundedFamilies[0]
              : sessionFamily || false;
        if (this.l10n_do_pos_fiscal_family && !this.finalized) {
            this.to_invoice = this.isL10nDoInvoiced();
            if (this.isL10nDoSale() && !this.getL10nDoDocumentPrefix()) {
                this.setL10nDoDocumentPrefix(this.getL10nDoDocumentChoices()[0]);
            }
        }
    },
    /** Every Dominican sale and return is invoiced; the invoice or credit note carries its NCF or e-NCF. */
    isL10nDoInvoiced() {
        return Boolean(this.l10n_do_pos_fiscal_family);
    },
    isL10nDoSale() {
        return Boolean(this.l10n_do_pos_fiscal_family) && !this.isRefund;
    },
    isL10nDoFinalConsumer() {
        const partner = this.getPartner();
        return !partner || partner.id === this.config.company_id.l10n_do_final_consumer_partner_id?.id;
    },
    hasL10nDoTaxId() {
        const partner = this.getPartner();
        return Boolean(partner?.vat || partner?.additional_identifiers?.DO_CEDULA);
    },
    /** The documents the cashier can choose: any of the series for the final consumer, else the customer's. */
    getL10nDoSelectableDocuments() {
        return this.isL10nDoFinalConsumer()
            ? SERIES_DOCUMENTS[this.l10n_do_pos_fiscal_family]
            : this.getL10nDoDocumentChoices();
    },
    getL10nDoConsumerPrefix() {
        return this.l10n_do_pos_fiscal_family === "e" ? "E32" : "B02";
    },
    /** The documents this customer can receive in the order's series, the proposed one first. */
    getL10nDoDocumentChoices() {
        const prefixes = this.getPartner()?.l10n_do_document_prefixes?.[this.l10n_do_pos_fiscal_family];
        return prefixes?.length ? prefixes : [this.getL10nDoConsumerPrefix()];
    },
    getL10nDoDocumentPrefix() {
        return this.l10n_do_pos_document_type_id?.doc_code_prefix || false;
    },
    setL10nDoDocumentPrefix(prefix) {
        this.l10n_do_pos_document_type_id =
            this.models["l10n_latam.document.type"].find((documentType) => documentType.doc_code_prefix === prefix) ||
            false;
    },
    setPartner(partner) {
        if (this.isL10nDoSale() && !partner) {
            partner = this.config.company_id.l10n_do_final_consumer_partner_id || partner;
        }
        super.setPartner(partner);
        if (this.isL10nDoSale()) {
            this.setL10nDoDocumentPrefix(this.getL10nDoDocumentChoices()[0]);
        }
    },
    /** Return what the customer's details lack for the chosen document, or false. */
    getL10nDoBuyerIssue() {
        const prefix = this.getL10nDoDocumentPrefix();
        const partner = this.getPartner();
        if ((prefix === "B01" || prefix === "E31") && !partner?.l10n_do_tax_id_valid) {
            return this.hasL10nDoTaxId()
                ? _t("The customer's RNC or cédula is not valid. Correct it to issue a Factura de Crédito Fiscal.")
                : _t("Add the customer's RNC or cédula to issue a Factura de Crédito Fiscal.");
        }
        if (
            prefix === "B02" &&
            !partner?.l10n_do_consumer_id_valid &&
            this.currency.round(this.priceExcl) >= this.config._l10n_do_consumer_identity_threshold
        ) {
            return _t("For sales of RD$ 250,000.00 or more before taxes, add the customer's RNC, cédula, or passport.");
        }
        return false;
    },
});

patch(PaymentScreen.prototype, {
    get isForcedToInvoice() {
        return super.isForcedToInvoice || this.currentOrder.isL10nDoInvoiced();
    },
    get l10nDoDocumentLabel() {
        const order = this.currentOrder;
        const prefix = order.isL10nDoSale() && order.getL10nDoDocumentPrefix();
        return prefix ? fiscalDocumentLabel(prefix) : "";
    },
    get l10nDoDocumentAccessibleName() {
        return _t("Fiscal document: %(document)s", { document: this.l10nDoDocumentLabel });
    },
    async changeL10nDoDocument() {
        const order = this.currentOrder;
        const current = order.getL10nDoDocumentPrefix();
        const prefix = await makeAwaitable(this.dialog, SelectionPopup, {
            title: _t("Fiscal document"),
            list: order.getL10nDoSelectableDocuments().map((choice) => ({
                id: choice,
                label: fiscalDocumentLabel(choice),
                isSelected: choice === current,
                item: choice,
            })),
        });
        if (!prefix) {
            return;
        }
        if (prefix !== order.getL10nDoConsumerPrefix() && order.isL10nDoFinalConsumer()) {
            // A document other than consumer names its buyer: choose the customer first.
            await this.pos.selectPartner(order);
            if (order.isL10nDoFinalConsumer()) {
                return;
            }
        }
        if (!order.getL10nDoDocumentChoices().includes(prefix)) {
            // The customer chosen afterwards cannot receive it: keep the customer's own document.
            const fallback = order.getL10nDoDocumentChoices()[0];
            order.setL10nDoDocumentPrefix(fallback);
            this.notification.add(
                _t("%(customer)s cannot receive %(document)s, so the sale uses %(fallback)s.", {
                    customer: order.getPartner().name,
                    document: fiscalDocumentLabel(prefix),
                    fallback: fiscalDocumentLabel(fallback),
                }),
                { type: "warning" }
            );
            return;
        }
        order.setL10nDoDocumentPrefix(prefix);
        await this.completeL10nDoDocument();
    },
    async addNewPaymentLine(paymentMethod, args = {}) {
        // Check the sale before an electronic payment can capture money.
        if (paymentMethod.payment_method_type !== "none" && !this.pos.checkL10nDoSale(this.currentOrder)) {
            return false;
        }
        return super.addNewPaymentLine(...arguments);
    },
    async sendPaymentRequest(line) {
        if (!this.pos.checkL10nDoSale(this.currentOrder)) {
            return;
        }
        return super.sendPaymentRequest(...arguments);
    },
    /** Ask for the sale details the chosen document needs; the E series adds its own. */
    async completeL10nDoDocument() {},
});

patch(OrderPaymentValidation.prototype, {
    shouldDownloadInvoice() {
        // The ticket carries the fiscal number, so the register does not download the invoice.
        return !this.order.l10n_do_pos_fiscal_family && super.shouldDownloadInvoice(...arguments);
    },
    checkL10nDoBuyer() {
        return this.pos.checkL10nDoSale(this.order);
    },
    async isOrderValid(isForceValidate) {
        const order = this.order;
        if (!this.checkL10nDoBuyer()) {
            return false;
        }
        if (order.isL10nDoSale() && order.getL10nDoDocumentPrefix() === "B02" && this.pos.currency.name !== "DOP") {
            this.pos.dialog.add(AlertDialog, {
                title: _t("The Factura de Consumo (B02) is unavailable in this currency"),
                body: _t("A Factura de Consumo (B02) cannot be issued in a foreign currency. Choose an approved POS configuration in Dominican pesos."),
            });
            return false;
        }
        return super.isOrderValid(...arguments);
    },
    handleValidationError(error) {
        // Odoo 20.0 shows only the server's refusal; odoo/odoo#280271 adds a similar line upstream.
        if (error instanceof RPCError && this.order.l10n_do_pos_fiscal_family) {
            const notRecorded = this.order.isRefund
                ? _t("The return was not recorded. Do not give back the money until you validate it again.")
                : _t("The sale was not recorded. Do not hand over the goods until you validate it again.");
            error.data.message = `${error.data.message}\n\n${notRecorded}`;
        }
        return super.handleValidationError(...arguments);
    },
});

patch(FeedbackScreen.prototype, {
    async _afterWaitFinished() {
        // Odoo refused the sale and put it back in draft: return to payment instead of showing it as paid.
        // odoo/odoo#280271 does the same upstream; remove this once it reaches 20.0.
        if (this.currentOrder?.state === "draft") {
            return this.pos.editPayment(this.currentOrder);
        }
        return super._afterWaitFinished(...arguments);
    },
    /** The fiscal document and NCF of a paid B-series sale, once its invoice is posted. */
    get l10nDoFiscalDocument() {
        const order = this.currentOrder;
        if (order?.l10n_do_pos_fiscal_family !== "b" || !order.l10n_do_pos_fiscal_number) {
            return false;
        }
        const number = order.l10n_do_pos_fiscal_number;
        // A B-series NCF starts with its document type, such as B04 for a return's credit note.
        return { label: fiscalDocumentLabel(number.slice(0, 3)), number };
    },
});

patch(TicketScreen.prototype, {
    async onDoRefund() {
        const sale = this.getSelectedOrder();
        if (sale?.l10n_do_pos_fiscal_family === "b" && !sale.l10n_do_pos_fiscal_number) {
            this.dialog.add(AlertDialog, {
                title: _t("Refund"),
                body: _t("This sale's invoice has no NCF yet. You can return it once its invoice is posted."),
            });
            return;
        }
        if (
            sale?.l10n_do_pos_fiscal_family === "b" &&
            (!this.pos.checkL10nDoBSeriesDate(true) || !this.pos.checkL10nDoNumbering("B04"))
        ) {
            return;
        }
        await super.onDoRefund(...arguments);
    },
});
