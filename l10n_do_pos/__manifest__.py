{
    "name": "Point of Sale with B-series NCF",
    "summary": "Assigns B-series NCFs online to sales in Odoo's point of sale",
    "version": "20.0.2.2.3",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "countries": ["do"],
    "depends": ["point_of_sale", "l10n_do_fiscal"],
    "data": [
        "views/pos_config_views.xml",
        "views/pos_order_views.xml",
        "views/pos_receipt_templates.xml",
        "views/res_config_settings_views.xml",
        "views/res_partner_views.xml",
    ],
    "pre_init_hook": "pre_init_hook",
    "post_init_hook": "post_init_hook",
    "uninstall_hook": "uninstall_hook",
    "assets": {
        "point_of_sale._assets_pos": [
            "l10n_do_pos/static/src/js/fiscal_document.js",
            "l10n_do_pos/static/src/js/taxpayer_directory.js",
            "l10n_do_pos/static/src/xml/fiscal_document.xml",
            "l10n_do_pos/static/src/xml/taxpayer_directory.xml",
        ],
        "web.assets_tests": [
            "l10n_do_pos/static/tests/tours/**/*",
        ],
    },
    "installable": True,
    "application": False,
}
