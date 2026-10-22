# Dominican B-series POS

This LGPL-3 add-on selects the fiscal family (B or E) of each POS configuration, session and order. Every sale at a register with a fiscal family is an ordinary Odoo invoice, as in the Argentinian and Peruvian registers. In a B-series session the invoice receives its B01 or B02 from the country extension's invoice allocator when it posts, and the receipt screen and the ticket show that NCF. A B01 ticket also shows the date its sequence is valid until. Native POS payments and session accounting remain the accounting owners.

## Installation

Install it on an Odoo Community 20.0 database that already has point of sale sales. The install is refused while a Dominican register has an open session, because a session keeps its fiscal series and invoice journal from when it opened; close the sessions and install again. Registers whose invoice journal has posted entries, where Odoo does not allow documents, move to the company's fiscal sales journal that `l10n_do_fiscal` creates, and a register with a journal in a foreign currency keeps its own. Sales already paid are not changed. There is no upgrade path from earlier builds of these add-ons.

Install `l10n_do_pos`. Its dependency closure includes native `point_of_sale`, `l10n_do`, and `l10n_do_fiscal`.

Record the company's B01, B02, and B04 authorizations and evidence in the country extension. A register that a Dominican company creates after the install starts with **B-series NCF** and invoices in the company's fiscal sales journal. Choose the family under **Dominican Republic (DGII)** in the point of sale settings, or in the register's configuration, before opening its session. A B-series session opens only when the company has an active B02 authorization with numbers left. Otherwise, a user who can register authorizations gets a link to register it, while cashiers, the register's address, and self-ordering show only the message. To clear the family from the keyboard, focus the selected family and press Backspace or Delete. The session and its orders retain that family. Change the configuration only after closing active sessions and resolving their fiscal outcomes.

A new Dominican register also starts with cash, bank transfer, and card payment methods linked to company-currency journals with the matching DGII payment form. Cash uses a journal not already assigned to another register, as required by native POS accounting. Existing registers and payment methods keep their configured journals and forms.

## Choosing the fiscal document

Every sale starts with the company's final consumer as a "Factura de Consumo · B02". The Invoice button is on and locked, because every sale is invoiced; an anonymous sale is invoiced to the final consumer.

Beside it, the payment screen shows the fiscal document. Tapping it offers B02 and B01. Choosing "Factura de Crédito Fiscal · B01" with the final consumer opens the customer list first; search by RNC, cédula, or name, and the B01 applies once a customer is chosen. A 9- or 11-digit search fills a new customer's tax ID, and the customer's details show their "Default Fiscal Document" for Dominican companies. Choosing a customer applies their default, or B01 when they have a Dominican RNC or cédula and B02 otherwise. The back-office invoice proposes the same document from the same rule.

The customer list also looks up the public taxpayer directory (`l10n_do_fiscal`'s taxpayer lookup) for cashiers who can create customers. A complete RNC or cédula is looked up as it is typed; a name is looked up when the cashier taps "Search the taxpayer directory" or presses Enter. Under "Taxpayer directory", the list shows the taxpayers that are not customers in the register yet. Tapping one adds the customer with the directory's name, tax ID, and DGII status, or loads the customer Odoo already has with that RNC or cédula, selects them, and applies their document. A 9- or 11-digit search that finds no customer offers the directory's match as one tap. If the customer cannot be added, its details open with the RNC to complete. A customer whose DGII status is not ACTIVO is flagged in the list and when selected. The lookup is advisory; offline or when the directory does not answer, the list works as before with a short note, and the invoice allocator still checks the buyer.

B01 requires a valid Dominican RNC or cédula. B02 requires one when the total, taxes included, reaches DOP 250,000, the basis the DGII sets for consumer invoices, and B02 sales in a foreign currency are not supported. The register explains what is missing and opens the customer's details before taking money; the invoice allocator refuses the same cases before assigning a number.

## From the e-CF only date

In **Invoicing › Configuration › Dominican Republic (DGII) › e-CF Only Date and Contingency**, set **e-CF only from** to the date from which the DGII requires the company to issue only e-CF; empty means no restriction. From that date, a B-series register opens and sells only during a contingency that the company declared to the DGII because it cannot issue e-CF. Outside one, opening the register and paying a sale are refused with a message that says why, and the register does not return an earlier B-series sale: issue its credit note from the sale's invoice in Invoicing instead. E-series registers are not affected. Recording this date and the contingency needs the Accounting Administrator role, so a cashier cannot change them.

When the company cannot issue e-CF, declare the contingency in the Oficina Virtual (**Facturación Electrónica › Contingencia FE › Declaración Entrada en Contingencia**). Then record, under **DGII contingency** in the same window, its start date and the reference that identifies it in the Oficina Virtual's **Histórico de Contingencias**; a contingency counts only with both. B-series registers then open and sell from the start date through its 15th calendar day, the most the DGII allows (Decreto 587-24, article 40), and a session still open after that day refuses the next sale. A partial contingency covers only the branches that cannot issue e-CF, so open standby registers only there. When the company can issue e-CF again, declare the exit in the Oficina Virtual (**Declaración Salida de Contingencia**), clear the start date and the reference, close the B-series sessions, and sell on the E-series registers. Within 30 calendar days of the exit, the DGII requires the e-CF that replace the B-series invoices issued during the contingency; this add-on does not send them.

### Preparing a standby B-series register

An E-series register cannot switch to B while any of its e-CF is unresolved, so the fallback is a separate register, prepared before it is needed:

1. Register active B01, B02, and B04 authorizations and their evidence in the country extension. A B-series session does not open without B02 numbers left, and a sale or return without numbers for its document stays unpaid.
2. Create a register for the same shop, set its fiscal series to **B-series NCF**, and add the payment methods its cashiers take, such as cash and the card terminal's.
3. Before the e-CF only date, open its session once to check that it opens, then close it without selling. Opening a session does not use an NCF.
4. Leave it closed. Cashiers open it only once the contingency is recorded.

## Returns and recovery

A return of a B-series sale is invoiced too: its native credit note reverses the sale's invoice and receives a B04 from the same allocator when it posts. The ticket shows the B04 and the modified NCF of the sale. A return is allowed once the sale's invoice is posted with its NCF, and partial returns each get their own B04.

A sale with a negative total that is not a return is refused, at the register and on the server: use Refund from the orders list. A tip is recorded before payment, because the invoice carries the NCF once the sale is paid.

When the session loads, the register learns which of B01, B02, and B04 the allocator cannot number. It stops such a sale at payment, or such a return before it is created, and tells the cashier not to complete the exchange and to ask an administrator to register the authorization. When the allocator still refuses an order at validation, for example because another register took the last number, the register returns to the payment screen and shows the allocator's message with a line saying the order was not recorded; the order has no invoice, credit note or recorded payment. The register keeps it as an unpaid order in its orders list, and the session cannot close until it is paid or deleted. Register the authorization, then validate the order again.

A repeated paid-order synchronization keeps its invoice and its NCF. Uninstalling the add-on is refused while a B session is active or a B sale is unpaid or awaiting its invoice.

Browser tours prove that a cashier invoices an RNC customer as B01 and that the invoice receives the next NCF, and that a cashier returns a B02 sale with a B04 credit note; server tests prove that partial returns get B04 credit notes modifying the B02, that the session then closes, and that a back-office credit note of a B01 gets a B04. Server tests also prove that a B-series register sells before the e-CF only date, and that from that date it does not open without a recorded contingency, sells through the contingency's 15th calendar day, refuses the next sale on the 16th, and does not return a B-series sale. They also prove that an accountant without Settings rights records the e-CF only date and the contingency, and that a cashier cannot. Local numbering and accounting checks do not establish DGII acceptance or readiness for offline issuance.
