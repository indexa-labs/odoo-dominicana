# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import models
from odoo.exceptions import RedirectWarning, UserError

_logger = logging.getLogger(__name__)


class PosOrder(models.Model):
    _inherit = "pos.order"

    def _load_pos_self_data_fields(self, config):
        # The kiosk prints its ticket in the browser, from the same fields as the register.
        return [
            *super()._load_pos_self_data_fields(config),
            "l10n_do_pos_fiscal_family",
            "l10n_do_pos_fiscal_number",
            "l10n_do_pos_fiscal_status_message",
            "l10n_do_pos_ncf_valid_through",
        ]

    def recompute_prices(self):
        result = super().recompute_prices()
        # The server has just priced the kiosk's order, and no payment has started yet.
        if self.source == "kiosk" and self.l10n_do_pos_fiscal_family:
            self._l10n_do_pos_check_kiosk_sale()
        return result

    def _l10n_do_pos_check_kiosk_sale(self):
        """Refuse a kiosk sale that could not be invoiced once paid; the register can still sell it."""
        self.ensure_one()
        threshold = self.config_id._l10n_do_consumer_identity_threshold()
        if (
            self.currency_id.compare_amounts(self.amount_total, threshold) >= 0
            and not self.partner_id._l10n_do_valid_domestic_tax_id()
        ):
            raise UserError(
                self.env._(
                    "For orders of RD$ 250,000.00 or more, we need your RNC or cédula. You can order and pay at the "
                    "counter."
                )
            )
        if self.l10n_do_pos_fiscal_family == "b":
            try:
                self.config_id._l10n_do_pos_check_b_numbering()
            except (RedirectWarning, UserError) as refusal:
                _logger.warning(
                    "Self-order kiosk %s refused an order: %s", self.config_id.display_name, refusal.args[0]
                )
                raise UserError(
                    self.env._("We cannot take orders at this kiosk right now. You can order and pay at the counter.")
                ) from refusal

    def _send_payment_result(self, payment_result):
        if (
            payment_result == "Success"
            and self.l10n_do_pos_fiscal_family
            and self.state == "paid"
            and not self.account_move
        ):
            # A kiosk payment marks the order paid without _process_saved_order, which delivers, costs, and then
            # invoices a register sale; the invoice carries its fiscal number.
            self._set_product_qty_available()
            self._compute_total_cost_in_real_time()
            self._generate_order_invoice()
        return super()._send_payment_result(payment_result)
