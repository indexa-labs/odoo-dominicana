# DGII Monthly Reports

Community-first Dominican Republic monthly tax declarations and closing cockpit
for Odoo 20, built on `l10n_do_fiscal`.

## Obligations covered

- **Day 10 (IR-17 & R9C):** Monthly withholdings (versioned 34-box `<= 202606`
  and 37-box `>= 202607` schedules), mandatory 35-box R9C treaty schedule,
  IR-6 supporting CSV export, and IR-9 manual summary.
- **Day 15 (606, 607, 608, 609):**
  - **Format 606:** Purchases selected by `invoice_date`, including received
    e-CFs, domestic later-month withholding resends, and foreign `B17`/`E47`
    vouchers under the Tax Filing Unit RNC without ISR columns.
  - **Format 607 & OFV Consumer Summary:** B-series sales detail
    (`B02 >= RD$ 250,000.00` untaxed) plus the 13-field OFV Consumer Summary
    over all `B02` invoices with one-click copy fields.
  - **Format 608:** Voided B-series numbers by `annulled_on` date (up to 4,999
    rows per file).
  - **Format 609:** Foreign service payments using the pinned 246-row DGII
    country table, vendor foreign document number (`ref`), and actual Renta
    Presunta base.
- **Day 20 (Anexo A & IT-1):** 56-box Anexo A and 68-box IT-1 return boxes,
  Art. 338 30-day credit note tracking, automatic prior-month `Saldo a Favor`
  carry-forward, inline manual box adjustments, and Day-20 tax period locking.
- **Reglamento 139-98 Art. 77:** Supplier withholding certificates generated
  as *Constancia Provisional de Retención* before remittance and upgraded to
  *Carta de Retención* once payment to the DGII is recorded.

## Multi-company Tax Filing Units

Declarations are consolidated and stored on the Tax Filing Unit Anchor company
across all active and archived branches sharing its RNC. Branch-only managers
can inspect the Anchor's declarations and certificates but cannot mutate or
file them.

## License

LGPL-3.
