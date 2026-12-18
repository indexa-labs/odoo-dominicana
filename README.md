# Odoo Dominicana

LGPL-3 Dominican localization add-ons for Odoo 20.0 (Community, with optional Enterprise 606 withholding support).

| Add-on | Purpose | Auto-install |
| --- | --- | --- |
| `l10n_do_fiscal` | Extends core `l10n_do` with Dominican tax classifications, RNC/cédula taxpayer lookup, B-series NCF authorizations (`B01`, `B02`, `B04`), e-CF only date & contingency rules, default payment journals, and 607/608 TXT reports. | With `l10n_do` |
| `l10n_do_pos` | Selects the fiscal series per POS register, invoices every POS sale, and assigns B-series NCFs online at checkout and on returns. | With `l10n_do_fiscal` and `point_of_sale` |
| `l10n_do_pos_self_order` | Invoices Odoo self-order kiosk sales as Factura de Consumo and prints the NCF on the kiosk ticket. | With `l10n_do_pos` and `pos_self_order` |
| `l10n_do_fiscal_reports` | Extends Odoo Enterprise `l10n_do_reports` so the 606 export includes payment-time withholdings and payment forms. | With `l10n_do_fiscal` and `l10n_do_reports` |

## Requirements

- **Odoo 20.0** (Community for `l10n_do_fiscal`, `l10n_do_pos`, and `l10n_do_pos_self_order`; Odoo Enterprise 20.0 for `l10n_do_fiscal_reports`).
- Runs on **Odoo.sh** and **self-hosted servers**. **Odoo Online is not supported** because it does not run third-party add-ons that contain Python code.
- **No extra Python packages** are required beyond standard Odoo 20.0 dependencies.

## Install

### On Odoo.sh

1. Add this repository (`https://github.com/indexa-labs/odoo-dominicana.git`) as a Git submodule in your Odoo.sh repository on branch `20.0`.
2. Push your branch so Odoo.sh builds with the new add-ons path.
3. Update the Apps list and install **DGII Taxes and NCF** (`l10n_do_fiscal`). The POS, kiosk, and Enterprise report bridges auto-install when their matching Odoo apps are installed.

### On a self-hosted Odoo 20.0 server

1. Clone branch `20.0` onto your server:

   ```sh
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-dominicana.git /mnt/extra-addons/odoo-dominicana
   ```

2. Include `/mnt/extra-addons/odoo-dominicana` in `addons_path` in `odoo.conf` and restart Odoo.
3. Enable developer mode, click **Update Apps List**, and install **DGII Taxes and NCF** (`l10n_do_fiscal`).

### Installing on a database that already has data

Odoo does not allow fiscal documents on a journal that already has posted entries, so installation preserves your existing accounting history without retroactive NCFs:

- If your default sales journal already has posted entries, installation creates **Facturas fiscales** (`FISC` or `FISC2`) with documents enabled and places it first.
- POS registers whose invoice journal has posted entries switch to **Facturas fiscales** (unless configured in a foreign currency).
- Installation refuses to proceed while any Dominican POS register has an open session; close open sessions first and install again.
- Unclassified sales taxes appear under **Invoicing > Configuration > Settings > Dominican Republic (DGII)** ("Sales Taxes to Classify"), with one-click suggestions for 18% and 16% ITBIS.

## What is included

- **B-series NCF authorizations:** Record DGII authorizations for Factura de Crédito Fiscal (`B01`, with expiry), Factura de Consumo (`B02`), and Nota de Crédito (`B04`), with optional PDF/reference evidence, pre-exhaustion alerts, and `e-CF Only Date` + DGII contingency controls.
- **Taxpayer lookup:** Queries Indexa's public directory (`https://api.indexa.do/v1/taxpayers`) by RNC, cédula, or name from company forms, contacts, and POS customer selection (advisory only; configurable via `l10n_do_fiscal.taxpayer_directory_url`).
- **DGII monthly reports:** 607 (Sales) and 608 (Annulled documents) TXT exports in Community; payment-time withholding and payment-form enhancements on 606 in Enterprise (`l10n_do_fiscal_reports`).

See each module's own `README.md` for detailed rules and evidence boundaries.

## Docker image

The repository `Dockerfile` builds an Odoo 20.0 Community image containing `l10n_do_fiscal`, `l10n_do_pos`, and `l10n_do_pos_self_order`:

```sh
docker build -t odoo-dominicana:20.0 .
```

## Support

This repository publishes tagged releases for Odoo 20.0. If you hit a problem or
want to propose a fix, open an issue at
<https://github.com/indexa-labs/odoo-dominicana/issues> or write to
[hello@indexa.do](mailto:hello@indexa.do), and include your Odoo version, the
add-on version, and steps to reproduce.

## License

LGPL-3.0-or-later. See [LICENSE](LICENSE).
