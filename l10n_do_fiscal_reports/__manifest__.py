{
    "name": "DGII 606 Withholdings",
    "summary": "Report on the Enterprise 606 the withholdings made at payment and the payment form of each bill",
    "version": "20.0.1.1.2",
    "category": "Accounting/Localizations/Reporting",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://indexa.do",
    "depends": ["l10n_do_fiscal", "l10n_do_reports"],
    "data": ["views/account_move_views.xml"],
    # A bridge to Enterprise. With `countries`, every new Dominican company would install it even without
    # `l10n_do_reports`, as Odoo's country installation skips a dependency missing from the addons path.
    "auto_install": ["l10n_do_fiscal", "l10n_do_reports"],
    "installable": True,
    "application": False,
}
