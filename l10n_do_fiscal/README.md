# DGII Taxes and NCF

This LGPL-3 add-on extends Odoo's `l10n_do` localization with the Dominican rules and settings, and assigns B-series NCFs.

It installs on an Odoo 20 Community database that already has data, such as customers, taxes, and posted invoices; see [Installing on a database with data](#installing-on-a-database-with-data). There is no migration from earlier builds of these add-ons.

## Default payment journals

The Dominican chart keeps Odoo's sales, purchase, and bank journals and adds missing cash and card-receipt journals. Each company uses its own journals and accounts; branches share their parent's accounting setup.

| Payment | Journal type | DGII payment form | Manual payment account |
| --- | --- | --- | --- |
| Cash | Cash | Cash | The journal's cash account |
| Transfer, cheque, or deposit | Bank | Cheque, transfer, or deposit | Odoo's outstanding receipts or outstanding payments account |
| Card receipt | Bank | Debit or credit card | Odoo's outstanding receipts or outstanding payments account |

Odoo creates the liquidity accounts, suspense account, manual payment methods, and outstanding accounts. Cash surplus and shortage use the Dominican chart's `42040300` and `61080100`. Setup reuses compatible company-currency journals, keeps archived journals archived, and fills blank manual payment accounts only on journals with no entries or payments. It preserves account choices and journal names already configured.

A card receipt stays in outstanding receipts until the bank deposit is reconciled. Record the actual settlement and any card fee in Odoo, using `61070500` for credit-card fees. No fee rate, settlement amount, bank account number, or automatic payout is configured. The bank and acquirer details still belong to the business.

## Dominican accounting setup

Accounting managers can open the native setup form from **Invoicing → Configuration → Dominican Republic (DGII) → Dominican Accounting Setup**, or from the Dominican Republic (DGII) settings block. It shows the company name and RNC, with actions to review payment journals and register NCF authorizations. Each action opens the relevant Odoo form. On a new sales journal, Odoo's own setup card also offers **Set Up NCF Invoicing**; an installed e-CF add-on retains its electronic-invoicing action.

When registering an NCF authorization, enter the range and dates granted by the DGII, plus the first number in that range that has not already been used. Odoo previews the next NCF. The PDF and DGII reference are optional; the B01 expiry date applies only to B01. Activating an authorization saves the sequence and does not create or post an invoice. This setup screen reports saved configuration; it does not certify DGII eligibility or by itself establish that live invoicing is ready.

## Installing on a database with data

Odoo does not allow documents in a journal with posted entries, so the install leaves the posted history as it is, without NCFs, and makes the next sales fiscal:

- When the sales journal that Odoo proposes on a new invoice already has posted entries, the install creates the sales journal "Facturas fiscales" (code `FISC`, or `FISC2` when that code is taken) with documents, and puts it first. It takes the income account of the journal it precedes, which stays as it was for reference. A draft left in the earlier journal posts without an e-CF; move it to "Facturas fiscales" first.
- Purchase journals with posted entries keep not using documents, so existing bills are recorded as before.
- Contacts with an 11-digit cédula are recomputed as people rather than companies, archived contacts included.
- Sales taxes without a DGII classification are listed in Invoicing › Configuration › Settings › Dominican Republic (DGII), under "Sales Taxes to Classify", because the DGII reports otherwise place one by its tax group. A 18% or 16% tax gets ITBIS 18% or ITBIS 16% as a suggestion, and "Use Suggestions" applies it to the selected taxes. A 0% tax has no suggestion, because exempt and zero-rated are different treatments. Withholdings on sales are not listed; the e-CF does not support them yet.
- An account that already has the code `11080399` becomes the withholding base account instead of a second account.
- Cash differences move from the cash discount accounts `42040400` and `61081000`, where Odoo's chart puts them, to `42040300` Ingresos por Sobrante en Caja and `61080100` Pérdidas por Faltante en Caja. This changes the company defaults and the cash, bank, and credit card journals only where they still use the discount accounts. New companies start with the surplus and shortage accounts.
- The ITBIS sales and purchase taxes get Spanish invoice labels, such as "18% ITBIS Ventas", in the installed Spanish languages. A label already translated stays as it is.
- Odoo's "15% Serv." tax group and "P. Física de Servicios (15%)" fiscal position become the professional-services withholding for a resident individual: the bill states the ITBIS, and its payment withholds the 100% ITBIS and the 15% ISR once it settles the bill, net of credit notes. A group that no entry has used yet bills the ITBIS of services, which the IT-1 reports in box III.23, instead of the ITBIS on goods (III.22). A withholding classified another way is left as it is.

The install is refused while a Dominican point of sale has an open session, because a session keeps its fiscal series and invoice journal from when it opened. Close the session and install again.

## Taxpayer lookup

For a Dominican company, the contact form looks up taxpayers in Indexa's public taxpayer directory, as Odoo's Partner Autocomplete does for companies elsewhere. Typing three or more characters of a name, or a complete 9-digit RNC or 11-digit cédula in the name or tax ID field, suggests matching taxpayers with their commercial name and RNC. Choosing one fills the contact:

- the name, from the registered name;
- the tax ID and the country, Dominican Republic; a cédula makes the contact a person;
- the DGII status, the payment regime the directory lists, and the date of the lookup.

The directory's payment regime is an observation. It never sets the confirmed "Dominican Tax Regime", which decides, for example, the professional-services withholding. When the two differ, the contact's Sales & Purchase tab says which regime the directory lists, and the user confirms the regime.

The DGII issued a few RNCs and cédulas that fail the check digit. The directory lists them as exceptions the DGII issued, and Odoo accepts them as the contact's tax ID, although its own check would refuse them. The exception belongs to that tax ID: another one that fails the check is still refused. Any other tax ID the check refuses fills only the name, and Odoo says so, so the contact can always be saved.

Typing an RNC or cédula without choosing a suggestion fills an empty name and the DGII status; a name the user typed stays. When the DGII lists the taxpayer as anything but ACTIVO, for example SUSPENDIDO, the contact shows a warning, which never blocks saving or invoicing. A new tax ID clears what was looked up for the previous one. If the new tax ID or country rules out the contact's "Default Fiscal Document", saving clears it and notes it on the contact.

### Your company

A new Dominican company sets itself up from its RNC in Settings › Companies, on the company's form. The name and RNC fields there work as on a contact: typing the RNC looks it up, and typing three or more characters of a name suggests taxpayers. The lookup fills:

- the company name, from the registered name, when the name is empty or is still a new database's "My Company"; choosing a suggestion always fills it, and a name the user typed otherwise stays;
- the RNC and the country, Dominican Republic, when a suggestion is chosen;
- on the company's contact, the DGII status, the payment regime the directory lists, and the date of the lookup.

A company still named "My Company" whose RNC was entered elsewhere is looked up when its form opens. When the DGII lists the company as anything but ACTIVO, the form shows a warning. The directory has no address, so the lookup never fills the street, city, phone, email, or logo; enter them on the form.

A contact abroad keeps Partner Autocomplete's suggestions when that add-on is installed; a Dominican contact, or one without a country, uses this lookup instead, so only one list of suggestions appears. Companies outside the Dominican Republic keep Partner Autocomplete.

### What is sent and when

Odoo calls `https://api.indexa.do/v1/taxpayers` from the server, without a credential, and sends only the RNC, cédula, or name the user typed. Emails, phone-like text, and incomplete numbers are never sent. The system parameter `l10n_do_fiscal.taxpayer_directory_url` changes that address.

Each request waits at most 2 seconds to connect and 3 seconds for the answer. Each Odoo worker keeps answers for 60 seconds and never keeps errors. When the directory asks Odoo to wait, every lookup waits until the time it gives; after three failures in a row, lookups pause for 30 seconds; and each user can make 30 directory requests a minute. The suggestions then say briefly why nothing was found, and the contact can still be saved as typed. A taxpayer the directory does not list may still be registered with the DGII.

The lookup is advisory. It is not a DGII certification and does not prove compliance. Only users who can create contacts can look up taxpayers.
