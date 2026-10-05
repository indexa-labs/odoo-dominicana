{
    "name": "Dominican B-series Point of Sale",
    "summary": "Assigns online B-series NCFs to native POS sales",
    "version": "20.0.1.0.0",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "depends": ["point_of_sale", "l10n_do_fiscal"],
    "data": ["views/pos_config_views.xml", "views/pos_order_views.xml", "views/pos_receipt_templates.xml"],
    "uninstall_hook": "uninstall_hook",
    "assets": {
        "point_of_sale._assets_pos": [
            "l10n_do_pos/static/src/js/pos_b_series.js",
        ],
    },
    "installable": True,
    "application": False,
}
