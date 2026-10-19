{
    "name": "DGII Taxes and NCF",
    "summary": "B-series NCF authorizations, NCF assignment to each invoice, and the 607 and 608 reports",
    "version": "20.0.3.9.0",
    "category": "Accounting/Localizations",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://indexa.do",
    "countries": ["do"],
    "depends": ["l10n_do", "l10n_account_withholding_tax", "mail"],
    "data": [
        "security/ir.access.csv",
        "data/l10n_latam_document_type_data.xml",
        "data/ncf_authorization_alert_data.xml",
        "views/account_journal_views.xml",
        "views/account_move_views.xml",
        "views/account_tax_views.xml",
        "views/ncf_authorization_views.xml",
        "views/report_invoice.xml",
        "views/res_company_views.xml",
        "views/res_config_settings_views.xml",
        "views/res_partner_views.xml",
        "wizards/account_payment_register_views.xml",
        "wizards/dgii_report_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "l10n_do_fiscal/static/src/taxpayer_lookup/*",
        ],
        # The point of sale edits customers in the same form, so it needs the same field.
        "point_of_sale._assets_pos": [
            "l10n_do_fiscal/static/src/taxpayer_lookup/*",
        ],
        "web.assets_tests": [
            "l10n_do_fiscal/static/tests/tours/*",
        ],
    },
    "uninstall_hook": "uninstall_hook",
    "pre_init_hook": "pre_init_hook",
    "post_init_hook": "post_init_hook",
    "installable": True,
    "auto_install": ["l10n_do"],
    "application": False,
}
