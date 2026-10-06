import { proxy, useOnChange } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { KeepLast } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { PartnerList } from "@point_of_sale/app/screens/partner_list/partner_list";
import {
    compactTaxId,
    directoryUnavailableMessage,
    isInactiveDgiiStatus,
    isNameQuery,
    isTaxId,
    lookupTaxpayers,
    taxIdLabel,
} from "@l10n_do_fiscal/taxpayer_lookup/taxpayer_directory";

function partnerTaxIds(partner) {
    return [compactTaxId(partner.vat), partner.additional_identifiers?.DO_CEDULA].filter(Boolean);
}

export function dgiiStatusWarning(status) {
    return _t("The DGII lists this taxpayer as %s.", status);
}

patch(PartnerList.prototype, {
    setup() {
        super.setup(...arguments);
        this.l10nDoOrm = useService("orm");
        this.l10nDoDirectory = proxy({
            query: "",
            taxpayers: [],
            message: "",
            loading: false,
            searched: false,
            adding: false,
        });
        this.l10nDoKeepLast = new KeepLast();
        if (this.isL10nDoDirectoryEnabled) {
            // The customers the register holds, by RNC or cédula, once per opening of the list.
            this.l10nDoKnownTaxIds = new Set(this.pos.models["res.partner"].getAll().flatMap(partnerTaxIds));
            useOnChange(
                () => [this.state.query],
                (query) => this.onL10nDoQuery(query)
            );
        }
    },
    /** Only a Dominican register, run by a user who can create customers, looks up the directory. */
    get isL10nDoDirectoryEnabled() {
        return (
            this.pos.company.account_fiscal_country_id?.code === "DO" &&
            Boolean(this.pos.user?._l10n_do_can_create_partner)
        );
    },
    /** A complete RNC or cédula is looked up as it is typed; a name waits for the cashier to ask. */
    onL10nDoQuery(query) {
        query = (query || "").trim();
        const directory = this.l10nDoDirectory;
        if (query === directory.query) {
            return;
        }
        Object.assign(directory, { query, taxpayers: [], message: "", loading: false, searched: false });
        if (isTaxId(query)) {
            this.searchL10nDoDirectory();
        } else {
            // Drop the answer to an earlier query still on its way.
            this.l10nDoKeepLast.add(Promise.resolve());
        }
    },
    get canSearchL10nDoDirectoryByName() {
        const directory = this.l10nDoDirectory;
        return (
            this.isL10nDoDirectoryEnabled &&
            !directory.searched &&
            !isTaxId(directory.query) &&
            isNameQuery(directory.query)
        );
    },
    async searchL10nDoDirectory() {
        const directory = this.l10nDoDirectory;
        const query = directory.query;
        Object.assign(directory, { taxpayers: [], message: "", searched: true });
        if (this.pos.data.network.offline) {
            this.l10nDoKeepLast.add(Promise.resolve());
            Object.assign(directory, { loading: false, message: directoryUnavailableMessage() });
            return;
        }
        directory.loading = true;
        const result = await this.l10nDoKeepLast.add(lookupTaxpayers(this.l10nDoOrm, query));
        Object.assign(directory, {
            taxpayers: result.taxpayers,
            message:
                result.message ||
                (result.taxpayers.length ? "" : _t("No match in the taxpayer directory.")),
            loading: false,
        });
    },
    async onEnter() {
        await super.onEnter(...arguments);
        if (this.canSearchL10nDoDirectoryByName) {
            await this.searchL10nDoDirectory();
        }
    },
    /** Directory matches that are not customers loaded in the register already. */
    get l10nDoDirectoryTaxpayers() {
        const taxpayers = this.l10nDoDirectory.taxpayers;
        if (!taxpayers.length) {
            return [];
        }
        const loaded = new Set(this.state.loadedPartners.flatMap(partnerTaxIds));
        return taxpayers.filter(
            (taxpayer) => !this.l10nDoKnownTaxIds.has(taxpayer.tax_id) && !loaded.has(taxpayer.tax_id)
        );
    },
    get isL10nDoTaxIdSearch() {
        return isTaxId(this.l10nDoDirectory.query);
    },
    l10nDoTaxIdLabel(taxId) {
        return taxIdLabel(taxId);
    },
    isL10nDoInactive(status) {
        return isInactiveDgiiStatus(status);
    },
    clickPartner(partner) {
        super.clickPartner(...arguments);
        if (isInactiveDgiiStatus(partner?.l10n_do_dgii_status)) {
            this.notification.add(dgiiStatusWarning(partner.l10n_do_dgii_status), { type: "warning" });
        }
    },
    /** Select the directory taxpayer: load its existing customer, or add it from the directory. */
    async addL10nDoTaxpayer(taxpayer) {
        const directory = this.l10nDoDirectory;
        if (directory.adding) {
            return;
        }
        directory.adding = true;
        try {
            let details = taxpayer;
            if (!details.partner_id && !details.values) {
                // A name search returns only names: read the chosen taxpayer's details.
                const { taxpayers, message } = await lookupTaxpayers(this.l10nDoOrm, taxpayer.tax_id);
                if (!taxpayers.length) {
                    this.notification.add(message || directoryUnavailableMessage(), { type: "warning" });
                    return;
                }
                details = taxpayers[0];
            }
            if (details.partner_archived) {
                this.notification.add(
                    _t("%s is an archived customer. Ask a manager to restore it.", details.name),
                    { type: "warning" }
                );
                return;
            }
            let partnerId = details.partner_id;
            if (!partnerId && !details.values.vat) {
                // The directory's tax ID did not pass the check: start the customer from the name.
                this.notification.add(details.notice, { type: "warning" });
                return this.editL10nDoCustomer(details.name);
            }
            if (!partnerId) {
                try {
                    [partnerId] = await this.l10nDoOrm.create("res.partner", [details.values]);
                } catch {
                    // Let the cashier complete the customer in its details instead.
                    return this.editL10nDoCustomer(details.tax_id);
                }
            }
            const [partner] = await this.pos.data.read("res.partner", [partnerId]);
            if (partner) {
                this.clickPartner(partner);
            }
        } finally {
            directory.adding = false;
        }
    },
    async editL10nDoCustomer(searchText) {
        this.pos.partnerSearchContext = searchText;
        try {
            const partner = await this.pos.editPartner();
            if (partner) {
                this.clickPartner(partner);
            }
        } finally {
            delete this.pos.partnerSearchContext;
        }
    },
});
