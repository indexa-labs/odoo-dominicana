import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";

// Route /odoo/dominican-setup through a client action so URL loads open the company's
// setup page directly without Odoo 20's server-action confirmation dialog.
function openDominicanSetup(env, action) {
    const orm = useService("orm");
    const rawId = action.params?.resId ?? action.context?.active_id;
    const companyId = Number.isInteger(rawId) && rawId > 0 ? rawId : user.activeCompany?.id;
    if (!companyId) {
        return;
    }
    return orm.call("res.company", "action_open_l10n_do_fiscal_setup", [[companyId]]);
}

openDominicanSetup.path = "dominican-setup";
registry.category("actions").add("l10n_do_fiscal.open_setup", openDominicanSetup);
