# odoo-dominicana: agent instructions

## Spanish copy

Every `msgstr`, `README.es.md` or `docs/` line, tour step, receipt, and error
that a person reads in Spanish follows Dominican Spanish conventions for Odoo:

1. English source strings in Python, XML, and JS are the `msgid`s of each
   module's `i18n/es.po`. A Spanish fix goes in the `msgstr`; changing the
   English source detaches its translation. A test or tour that asserts the
   Spanish text changes with the `msgstr`. After changing a translatable string,
   run `tools/export-translations.sh` and translate each new `msgid`; CI's
   `--check` fails while a catalog is stale or a `msgid` has no Spanish.
2. Use **empresa** for Odoo's company record (`res.company`).
3. Use **reembolso** for money back after a payment; **devolución** only for
   returned goods.
4. Odoo runs on a computer: **Haz clic en**, never "Pulsa", "Presiona", or "Da
   clic".
5. Use **tú** everywhere, never "usted" or a formal command such as "Consulte",
   "Descarte", or "Pulse".
6. Use **punto de venta**, never "TPV".
7. Format money as `RD$ 1,250.00`: a comma for thousands and a point for
   decimals.
8. Name DGII document types by the name the DGII writes, such as Factura de
   Crédito Fiscal and Factura de Consumo, never by code first.
