# DGII Reports Enterprise

Thin Enterprise bridge that connects `l10n_do_reports` to
`l10n_do_dgii_reports` (`auto_install: ["l10n_do_dgii_reports", "l10n_do_reports"]`).

When **Generate 606 DGII** is clicked from Enterprise's purchases journal
report, `l10n_do_export_606_to_txt` delegates directly to
`l10n_do_dgii_reports.serializer.build_606(...)` so Enterprise exports inherit:

- Multi-branch Tax Filing Unit consolidation across active and archived branches
- `invoice_date` bill selection and received e-CF support (`E31`..`E47`)
- Payment-date withholding resends and weighted per-bill attribution
- Foreign `B17`/`E47` reporting under the Tax Filing Unit RNC with blank ISR
  columns and partial credit-note resilience
- Payment form resolution from settled payments, credit notes, or open credit

## Upgrading from `l10n_do_fiscal_reports`

`l10n_do_dgii_reports_enterprise` replaces the retired `l10n_do_fiscal_reports`
add-on. On an existing Enterprise database that has `l10n_do_fiscal_reports`
installed:

1. Uninstall `l10n_do_fiscal_reports` from **Apps** (or via Odoo CLI) before
   removing it from your addons path or upgrading `l10n_do_fiscal`.
2. Upgrade `l10n_do_fiscal` to `20.0.4.1.0`+.
3. Update the Apps list and install `l10n_do_dgii_reports` (upgrading
   `l10n_do_fiscal` alone does not install it). Once `l10n_do_dgii_reports` is
   installed alongside `l10n_do_reports`, `l10n_do_dgii_reports_enterprise`
   installs automatically.

## License

LGPL-3. The Odoo Enterprise Edition License allows modules based on Odoo
Enterprise under a compatible license such as the LGPL. This add-on delegates
to `l10n_do_dgii_reports` and contains no Enterprise code; it runs only where
Odoo Enterprise is licensed.
