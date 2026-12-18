{
    "name": "Dominican POS Kiosk",
    "summary": "Invoice self-order kiosk sales like register sales",
    "version": "20.0.1.1.1",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://indexa.do",
    "countries": ["do"],
    "depends": ["l10n_do_pos", "pos_self_order"],
    "assets": {
        "pos_self_order.assets": [
            "l10n_do_pos/static/src/js/receipt.js",
        ],
        "pos_self_order.assets_tests": [
            "l10n_do_pos_self_order/static/tests/tours/**/*",
        ],
    },
    "auto_install": True,
    "installable": True,
    "application": False,
}
