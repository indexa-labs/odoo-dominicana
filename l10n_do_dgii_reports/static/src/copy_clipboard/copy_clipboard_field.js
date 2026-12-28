import { browser } from "@web/core/browser/browser";
import { _t } from "@web/core/l10n/translation";
import { usePopover } from "@web/core/popover/popover_hook";
import { registry } from "@web/core/registry";
import { Tooltip } from "@web/core/tooltip/tooltip";
import { omit } from "@web/core/utils/objects";
import {
    CopyClipboardCharField,
    copyClipboardCharField,
    copyClipboardFieldProps,
} from "@web/views/fields/copy_clipboard/copy_clipboard_field";
import { signal, t, useProps } from "@odoo/owl";

export const dgiiCopyClipboardProps = {
    ...copyClipboardFieldProps,
    labelField: t.string().optional(),
};

export class DgiiCopyClipboardCharField extends CopyClipboardCharField {
    static template = "l10n_do_dgii_reports.CopyClipboardChar";
    props = useProps(dgiiCopyClipboardProps);
    buttonRef = signal.ref();

    setup() {
        super.setup();
        this.popover = usePopover(Tooltip);
    }

    get fieldProps() {
        return omit(this.props, "string", "disabledExpr", "labelField");
    }

    get copyAriaLabel() {
        const labelField = this.props.labelField;
        const dynamicLabel = labelField ? this.props.record.data[labelField] : "";
        const fieldLabel = this.props.string || this.props.record.fields[this.props.name]?.string || "";
        const target = dynamicLabel || fieldLabel;
        return target ? _t("Copy %(label)s", { label: target }) : _t("Copy value");
    }

    async onCopyClick() {
        const content = this.props.record.data[this.props.name];
        if (!content) {
            return;
        }
        try {
            await browser.navigator.clipboard.writeText(String(content));
        } catch (error) {
            return browser.console.warn(error);
        }
        this.popover.open(this.buttonRef(), { tooltip: this.successText });
        browser.setTimeout(this.popover.close, 800);
    }
}

export const dgiiCopyClipboardChar = {
    ...copyClipboardCharField,
    component: DgiiCopyClipboardCharField,
    extractProps: (fieldInfo) => ({
        ...copyClipboardCharField.extractProps(fieldInfo),
        labelField: fieldInfo.options?.label_field,
    }),
};

registry.category("fields").add("dgii_copy_clipboard", dgiiCopyClipboardChar);
