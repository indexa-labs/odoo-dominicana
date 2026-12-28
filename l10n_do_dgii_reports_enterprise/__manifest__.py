{
    "name": "DGII Reports Enterprise",
    "summary": "Connects Enterprise 606 purchases export to DGII Monthly Reports",
    "version": "20.0.1.0.0",
    "category": "Accounting/Localizations/Reporting",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://indexa.do",
    "depends": ["l10n_do_dgii_reports", "l10n_do_reports"],
    "data": ["views/account_move_views.xml"],
    # A bridge to Enterprise. With `countries`, every new Dominican company would install it even without
    # `l10n_do_reports`, as Odoo's country installation skips a dependency missing from the addons path.
    "auto_install": ["l10n_do_dgii_reports", "l10n_do_reports"],
    "installable": True,
    "application": False,
}
