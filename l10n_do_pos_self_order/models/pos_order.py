# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import api, models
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
        is_b_series = self.l10n_do_pos_fiscal_family == "b"
        checked_amount = self.amount_total - self.amount_tax if is_b_series else self.amount_total
        if (
            self.currency_id.compare_amounts(checked_amount, threshold) >= 0
            and not self.partner_id.l10n_do_consumer_id_valid
        ):
            if is_b_series:
                raise UserError(
                    self.env._(
                        "For orders of RD$ 250,000.00 or more before taxes, we need your RNC, cédula, or passport. "
                        "You can order and pay at the counter."
                    )
                )
            raise UserError(
                self.env._(
                    "For orders of RD$ 250,000.00 or more, we need your RNC, cédula, or passport. "
                    "You can order and pay at the counter."
                )
            )
        if is_b_series:
            self._l10n_do_pos_check_self_order_numbering(self.config_id)

    @api.model
    def _check_pos_order(self, pos_config, order, device_type, table=None):
        # Odoo opens a closed register's session here and shows the customer its refusal as it stands.
        if pos_config.l10n_do_pos_fiscal_family == "b" and not pos_config.current_session_id:
            self._l10n_do_pos_check_self_order_numbering(pos_config)
        return super()._check_pos_order(pos_config, order, device_type, table)

    @api.model
    def _l10n_do_pos_check_self_order_numbering(self, config):
        """Refuse a self-order sale the register could not number, without showing the customer why."""
        try:
            config._l10n_do_pos_check_b_numbering()
        except (RedirectWarning, UserError) as refusal:
            _logger.warning("Self-order on %s refused an order: %s", config.display_name, refusal.args[0])
            raise UserError(
                self.env._("We cannot take orders here right now. You can order and pay at the counter.")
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
