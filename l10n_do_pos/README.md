# Dominican B-series POS

This LGPL-3 add-on selects the fiscal family (B or E) of each POS configuration, session and order, and assigns B01/B02 NCFs to paid native Odoo 20 POS orders through the country extension's existing allocator. It retains the order as the fiscal origin, includes the assigned NCF on its receipt, and links a later invoice to that same assignment. Native POS payments and session accounting remain the accounting owners.

## Installation

Install `l10n_do_pos`. Its dependency closure includes native `point_of_sale`, `l10n_do` and `l10n_do_fiscal`; it does not require a Timbro connection or Checkout credentials.

Record the company's B01/B02 authorizations and evidence in the country extension. Select **B-series NCF** on the POS configuration before opening its session. The session and its orders retain that family. Change the configuration only after closing active sessions and resolving their fiscal outcomes.

## Supported behavior and recovery

The current slice supports online B01/B02 sales in Dominican pesos. B01 requires a valid Dominican buyer identifier. The implemented B02 policy requires one at or above DOP 250,000 before tax; unsupported currency or identifier cases refuse validation before allocating a number.

A repeated paid-order synchronization retains its original NCF. A later individual invoice uses the POS assignment rather than reserving another number. An order first received after its source session was closed is held for review. Refunds retain their original family but remain held until B correction support is implemented; they do not allocate a replacement sale NCF.

Assigned and held outcomes retain their source records. Uninstalling the add-on or a parent dependency is refused when fiscal history or an active B session would be erased. An empty, closed B session can be removed through native module removal.

Local numbering and accounting checks do not establish DGII acceptance or readiness for offline issuance.
