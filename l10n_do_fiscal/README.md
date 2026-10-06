# Dominican Republic Fiscal Extension

This LGPL-3 add-on extends Odoo's `l10n_do` localization with the Dominican rules and settings, and assigns B-series NCFs without Timbro.

It supports fresh Odoo 20 Community databases only; there is no migration from earlier versions. In particular, a Dominican contact whose tax ID is an 11-digit cédula is a person rather than a company, and an existing database does not recompute that for the contacts it already has.

## Taxpayer lookup

For a Dominican company, the contact form looks up taxpayers in Indexa's public taxpayer directory, as Odoo's Partner Autocomplete does for companies elsewhere. Typing three or more characters of a name, or a complete 9-digit RNC or 11-digit cédula in the name or tax ID field, suggests matching taxpayers with their commercial name and RNC. Choosing one fills the contact:

- the name, from the registered name;
- the tax ID and the country, Dominican Republic; a cédula makes the contact a person;
- the DGII status, the payment regime the directory lists, and the date of the lookup.

The directory's payment regime is an observation. It never sets the confirmed "Dominican Tax Regime", which decides, for example, the professional-services withholding. When the two differ, the contact's Sales & Purchase tab says which regime the directory lists, and the user confirms the regime.

When the directory's RNC or cédula does not pass the directory's or Odoo's check, only the name is filled, and Odoo says so, so the contact can always be saved.

Typing an RNC or cédula without choosing a suggestion fills an empty name and the DGII status; a name the user typed stays. When the DGII lists the taxpayer as anything but ACTIVO, for example SUSPENDIDO, the contact shows a warning, which never blocks saving or invoicing. A new tax ID clears what was looked up for the previous one. If the new tax ID or country rules out the contact's "Default Fiscal Document", saving clears it and notes it on the contact.

A contact abroad keeps Partner Autocomplete's suggestions when that add-on is installed; a Dominican contact, or one without a country, uses this lookup instead, so only one list of suggestions appears. Companies outside the Dominican Republic keep Partner Autocomplete.

### What is sent and when

Odoo calls `https://api.indexa.do/v1/taxpayers` from the server, without a credential, and sends only the RNC, cédula, or name the user typed. Emails, phone-like text, and incomplete numbers are never sent. The system parameter `l10n_do_fiscal.taxpayer_directory_url` changes that address.

Each request waits at most 2 seconds to connect and 3 seconds for the answer. Each Odoo worker keeps answers for 60 seconds and never keeps errors. When the directory asks Odoo to wait, every lookup waits until the time it gives; after three failures in a row, lookups pause for 30 seconds; and each user can make 30 directory requests a minute. The suggestions then say briefly why nothing was found, and the contact can still be saved as typed. A taxpayer the directory does not list may still be registered with the DGII.

The lookup is advisory. It is not a DGII certification and does not prove compliance; Timbro verifies the buyer again when it issues an e-CF. Only users who can create contacts can look up taxpayers.
