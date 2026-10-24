"""A self-order kiosk on a Dominican register, and the public route it orders through."""

import json
import uuid

from odoo import Command


class KioskCommon:
    """Mixed into a register test class whose `main_pos_config` sells in Dominican pesos."""

    @classmethod
    def _make_kiosk(cls, config):
        config.write(
            {
                "self_ordering_mode": "kiosk",
                "self_ordering_pay_after": "each",
                "self_ordering_service_mode": "counter",
                "self_ordering_default_user_id": cls.pos_user.id,
                "use_presets": False,
                "default_preset_id": False,
                "available_preset_ids": [Command.clear()],
            }
        )
        config.with_user(cls.pos_user).open_ui()
        config.current_session_id.set_opening_control(0, "")

    def kiosk_order(self, config, product, qty=1, **values):
        """Order `qty` of `product` at the kiosk, as its browser does; return the route's JSON-RPC response."""
        order = {
            "id": None,
            "uuid": str(uuid.uuid4()),
            "session_id": config.current_session_id.id,
            "state": "draft",
            "preset_id": False,
            "amount_total": 0,
            "amount_paid": 0,
            "amount_tax": 0,
            "amount_return": 0,
            "lines": [
                [
                    Command.CREATE,
                    0,
                    {
                        "uuid": str(uuid.uuid4()),
                        "product_id": product.id,
                        "qty": qty,
                        "price_unit": product.lst_price,
                        "price_extra": 0,
                        "price_subtotal": 0,
                        "price_subtotal_incl": 0,
                        "tax_ids": product.taxes_id.ids,
                        "attribute_value_ids": [],
                    },
                ]
            ],
            "payment_ids": [],
            **values,
        }
        response = self.url_open(
            "/pos-self-order/process-order/kiosk",
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "params": {"order": order, "access_token": config.access_token, "table_identifier": None},
                }
            ),
            headers={"Content-Type": "application/json"},
        )
        return response.json()

    def pay_at_kiosk(self, order, method):
        """Pay `order` as every kiosk payment provider does once its payment succeeds."""
        order.add_payment({"amount": order.amount_total, "payment_method_id": method.id, "pos_order_id": order.id})
        order.action_pos_order_paid()
        order._send_payment_result("Success")
