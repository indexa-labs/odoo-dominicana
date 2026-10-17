# DGII 606 with Payment Withholdings

Installs itself with `l10n_do_fiscal` and Odoo Enterprise's `l10n_do_reports`.
It adapts the Enterprise 606 export (**Generate 606 DGII** on the purchases
journal report) to the withholdings that `l10n_do_fiscal` takes at payment.

`l10n_do_fiscal` withholds ITBIS and ISR when the bill is paid, as Odoo's
payment withholding records it, so a bill carries no withholding line of its
own. The DGII asks for a bill to be reported in the month of its date without
the withholding, and to be sent again, as the same complete row, in the month
it was paid with the withholding and its payment date. The export follows that:

- The 606 of a month also lists the earlier bills whose payment in that month
  withheld from the supplier.
- ITBIS Retenido, Tipo de Retención en ISR, and Monto Retención Renta add the
  withholding of the payments made in the month, and Fecha Pago is the date of
  the latest of them. A payment for several bills withholds once for all of
  them, and each bill takes the share of the payment reconciled with it.
- Forma de Pago is taken from what settled the bill by the end of the month:
  the DGII payment form of each payment's journal (cash, bank, or card), a
  credit note, credit when nothing settled it, and mixed when there was more
  than one form. A Payment Type chosen on the bill is reported as is, so the
  field is now empty by default; bills that already state one keep it. Gift
  vouchers and other forms have no 606 code, and leave the field empty unless
  the bill states one.

Bills whose withholding was posted on the bill itself, such as imported ones,
are still reported in the month of the bill.

The Enterprise tests of `l10n_do_reports` assume the previous behavior: a fixed
Payment Type of 2 and withholdings on the bill. With this add-on, six of them
fail on the payment type and the withholding columns, as intended.

## License

LGPL-3. The Odoo Enterprise Edition License allows modules based on Odoo
Enterprise under a compatible license such as the LGPL. This add-on extends
the Enterprise 606 methods and reuses their tax-grid names; it contains no
Enterprise code, and it runs only where Odoo Enterprise is licensed.
