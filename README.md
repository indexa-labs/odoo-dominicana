English | [Leer en español](README.es.md)

# Odoo Dominicana

Standalone, vendor-neutral LGPL-3 localization add-ons for the Dominican Republic (DGII) on [Odoo 20](https://github.com/odoo/odoo).
Use this repository on its own with no external e-invoicing provider account for B-series NCFs, Dominican tax rules, RNC/cédula taxpayer lookup, and monthly DGII reports.

| Add-on | Purpose | Auto-install |
| --- | --- | --- |
| `l10n_do_fiscal` | Dominican tax classifications, RNC/cédula lookup, B-series NCF authorizations (`B01`, `B02`, `B04`), e-CF only date and contingency rules, default payment journals, and 607/608 TXT reports. | With `l10n_do` |
| `l10n_do_pos` | Selects the fiscal series per POS register, invoices every POS sale, and assigns B-series NCFs online at checkout and on returns. | With `l10n_do_fiscal` and `point_of_sale` |
| `l10n_do_pos_self_order` | Invoices Odoo self-order kiosk sales as Factura de Consumo and prints the NCF on the kiosk ticket. | With `l10n_do_pos` and `pos_self_order` |
| `l10n_do_fiscal_reports` | Extends Odoo Enterprise `l10n_do_reports` so the 606 export includes payment-time withholdings and payment forms. | With `l10n_do_fiscal` and `l10n_do_reports` |

## Requirements

- **Odoo 20.0.** Community runs `l10n_do_fiscal`, `l10n_do_pos`, and `l10n_do_pos_self_order`. Enterprise runs `l10n_do_fiscal_reports`.
- **Odoo.sh or a self-hosted server.** Odoo Online does not support third-party add-ons that contain Python code.
- **No extra Python packages** are required beyond standard Odoo 20.0 dependencies.

## Install

### On Odoo.sh

1. Add `https://github.com/indexa-labs/odoo-dominicana.git` (branch `20.0`) as a Git submodule in your Odoo.sh repository.
2. Push your branch so Odoo.sh builds with the new add-ons path.
3. Update the Apps list and install **DGII Taxes and NCF** (`l10n_do_fiscal`). Matching POS, kiosk, and Enterprise report bridges install automatically.

### On a self-hosted server

1. Clone branch `20.0` onto your server:

   ```sh
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-dominicana.git /mnt/extra-addons/odoo-dominicana
   ```

2. Add `/mnt/extra-addons/odoo-dominicana` to `addons_path` in `odoo.conf` and restart Odoo.
3. Turn on developer mode, click **Update Apps List**, and install **DGII Taxes and NCF** (`l10n_do_fiscal`).

### Docker image

The included `Dockerfile` builds an Odoo 20.0 Community image with `l10n_do_fiscal`, `l10n_do_pos`, and `l10n_do_pos_self_order` (excluding Enterprise-only `l10n_do_fiscal_reports`):

```sh
docker build -t odoo-dominicana:20.0 .
```

## Installing on an existing database

Odoo forbids fiscal documents on a journal that already has posted entries.
Installation keeps your existing accounting history without retroactive NCFs:

- If your default sales journal already has posted entries, installation creates **Facturas fiscales** (`FISC` or `FISC2`) with fiscal documents enabled and places it first.
- POS registers whose invoice journal has posted entries switch to **Facturas fiscales** (unless configured in a foreign currency).
- Installation stops while any Dominican POS register has an open session. Close open sessions first and install again.
- Unclassified sales taxes appear under **Invoicing > Configuration > Settings > Dominican Republic (DGII)** as **Sales Taxes to Classify**, with one-click suggestions for 18% and 16% ITBIS.

## What is included

- **B-series NCF authorizations:** Record DGII authorizations for Factura de Crédito Fiscal (`B01`, with expiry), Factura de Consumo (`B02`), and Nota de Crédito (`B04`), with optional PDF or reference evidence, pre-exhaustion alerts, and e-CF only date and DGII contingency controls.
- **Taxpayer lookup:** Queries Indexa's public directory (`https://api.indexa.do/v1/taxpayers`) by RNC, cédula, or name from company forms, contacts, and POS customer selection. Lookup is advisory only and configurable via `l10n_do_fiscal.taxpayer_directory_url`.
- **DGII monthly reports:** 607 (Sales) and 608 (Annulled documents) TXT exports in Community. Payment-time withholding and payment-form enhancements on 606 in Enterprise (`l10n_do_fiscal_reports`).

Read each add-on's own `README.md` for detailed rules and evidence boundaries.

## Support

This repository publishes tagged releases for Odoo 20.0.
If you find a bug or want to propose a fix, open an issue at <https://github.com/indexa-labs/odoo-dominicana/issues> or email [hello@indexa.do](mailto:hello@indexa.do).
Include your Odoo version, the add-on version, and steps to reproduce the issue.

## License

LGPL-3.0-or-later. See [LICENSE](LICENSE).
