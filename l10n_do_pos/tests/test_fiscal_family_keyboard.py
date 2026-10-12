"""Browser tours for clearing a POS configuration's fiscal family from the keyboard on Odoo 20.

The tours wait for the Tab and Backspace presses sent here through the Chrome DevTools
Protocol input pipeline, so focus traversal and the key handler run on trusted events.
"""

import threading
import time
from unittest.mock import patch

from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.tests import tagged
from odoo.tests.common import ChromeBrowser

FAMILY_FIELD = "[name='l10n_do_pos_fiscal_family']"
MAX_TABS = 80


@tagged("post_install", "-at_install")
class FiscalFamilyKeyboardTourTests(TestPointOfSaleHttpCommon):
    browser_size = "375x812"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        do = cls.env.ref("base.do")
        cls.main_pos_config.company_id.write({"country_id": do.id, "account_fiscal_country_id": do.id})
        cls.main_pos_config.l10n_do_pos_fiscal_family = "b"
        cls.pos_user.group_ids += cls.env.ref("point_of_sale.group_pos_manager")
        cls.env["res.lang"]._activate_lang("es_ES")
        cls.env["ir.module.module"].search([("name", "=", "l10n_do_pos")])._update_translations(filter_lang="es_ES")

    def _evaluate(self, browser, expression):
        result = browser._websocket_request(
            "Runtime.evaluate", params={"expression": expression, "returnByValue": True}
        )
        return result["result"].get("value")

    def _press(self, browser, key, virtual_key):
        event = {"key": key, "code": key, "windowsVirtualKeyCode": virtual_key}
        browser._websocket_request("Input.dispatchKeyEvent", params={"type": "rawKeyDown", **event})
        browser._websocket_request("Input.dispatchKeyEvent", params={"type": "keyUp", **event})

    def _tab_to_the_saved_family_and_clear_it(self, browser):
        """Press real Tab keys from the top of the page until the saved family has focus, then Backspace."""
        for _attempt in range(300):
            if self._evaluate(browser, "window.l10nDoPosKeyboardReady === true"):
                break
            time.sleep(0.1)
        else:
            return "the configuration never became ready for keyboard input"
        on_saved_family = (
            f'!!document.activeElement?.closest("{FAMILY_FIELD}") && '
            "document.activeElement.classList.contains('active')"
        )
        for _tab in range(MAX_TABS):
            self._press(browser, "Tab", 9)
            if self._evaluate(browser, on_saved_family):
                self._press(browser, "Backspace", 8)
                return None
        return f"Tab did not reach the saved fiscal family within {MAX_TABS} presses"

    def _start_configuration_tour(self, tour_name):
        failures = []
        original = ChromeBrowser._wait_code_ok

        def drive_keyboard(browser):
            failure = self._tab_to_the_saved_family_and_clear_it(browser)
            if failure:
                failures.append(failure)
                browser._websocket_request("Runtime.evaluate", params={"expression": f"console.error({failure!r})"})

        def wait_with_keyboard(browser, *args, **kwargs):
            driver = threading.Thread(target=drive_keyboard, args=(browser,), daemon=True)
            driver.start()
            try:
                return original(browser, *args, **kwargs)
            finally:
                driver.join(timeout=10)

        url = f"/odoo/action-point_of_sale.action_pos_config_tree/{self.main_pos_config.id}"
        with patch.object(ChromeBrowser, "_wait_code_ok", wait_with_keyboard):
            self.start_tour(url, tour_name, login="pos_user")
        self.assertFalse(failures)

    def _create_pending_order(self):
        session = self.env["pos.session"].create({"config_id": self.main_pos_config.id, "user_id": self.env.uid})
        order = self.env["pos.order"].create(
            {
                "session_id": session.id,
                "company_id": session.company_id.id,
                "pricelist_id": self.main_pos_config.pricelist_id.id,
                "amount_tax": 0,
                "amount_total": 0,
                "amount_paid": 0,
                "amount_return": 0,
            }
        )
        session.write({"state": "closed"})
        return order

    def _assert_refusal_kept_the_family(self, order):
        self.assertEqual(self.main_pos_config.l10n_do_pos_fiscal_family, "b")
        self.assertEqual((order.state, order.l10n_do_pos_fiscal_family), ("draft", "b"))

    def test_a_manager_clears_the_fiscal_family_with_the_keyboard(self):
        self._start_configuration_tour("l10n_do_pos_clear_fiscal_family_with_keyboard")
        self.assertFalse(self.main_pos_config.l10n_do_pos_fiscal_family)

    def test_a_pending_sale_refuses_the_change_and_keeps_the_family(self):
        order = self._create_pending_order()
        self._start_configuration_tour("l10n_do_pos_clear_fiscal_family_refused")
        self._assert_refusal_kept_the_family(order)

    def test_a_pending_sale_refuses_the_change_in_spanish(self):
        self.pos_user.lang = "es_ES"
        order = self._create_pending_order()
        self._start_configuration_tour("l10n_do_pos_clear_fiscal_family_refused_es")
        self._assert_refusal_kept_the_family(order)
