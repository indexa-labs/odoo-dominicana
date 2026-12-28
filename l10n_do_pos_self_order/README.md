# Dominican POS Kiosk

`l10n_do_pos_self_order` lets a Dominican business sell at Odoo's self-order
kiosk with the fiscal documents of its register. It installs by itself when
`l10n_do_pos` and `pos_self_order` are both installed, and it has no settings.

A kiosk sale is a Factura de Consumo: a B02 on a B-series register and an E32
on an E-series register. The kiosk does not ask for an RNC, so a customer who
needs a Factura de Crédito Fiscal buys at the register.

Once the kiosk's payment provider confirms the payment, Odoo invoices the sale
as it invoices a register sale, and the invoice takes its NCF. The kiosk's
ticket prints that NCF.

Before the customer pays, the kiosk refuses an order in two cases:

- The order reaches RD$ 250,000.00 or more before taxes on a B-series register
  (or total on an E-series register), where the DGII asks for the buyer's RNC,
  cédula, or passport.
- A B-series register cannot number a B02 today, because no authorization is
  left, or because the company issues only e-CF outside a declared contingency.

The kiosk then tells the customer to order and pay at the counter, where the
cashier can ask for the RNC, cédula, or passport.

Mobile self-ordering keeps its behavior: an order paid at the register follows
the register's rules. When a B-series register's session cannot open for one of
these reasons, the customer gets the same message.

Odoo Community 20.0 only.
