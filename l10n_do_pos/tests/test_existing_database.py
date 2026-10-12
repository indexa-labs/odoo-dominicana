# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import Command
from odoo.addons.l10n_do_fiscal.tools.install import refuse_open_pos_sessions
from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.exceptions import UserError
from odoo.tests.common import tagged


@tagged("post_install", "-at_install")
class ExistingDatabasePosTests(CommonPosTest):
    """What the install does to the registers of a database that already had point of sale sales."""

    def _make_dominican(self):
        do = self.env.ref("base.do")
        self.env.ref("base.DOP").active = True
        self.company.write({"country_id": do.id, "account_fiscal_country_id": do.id})

    def _open_session(self, config):
        config.open_ui()
        session = config.current_session_id
        session.set_opening_control(0, None)
        return session

    def test_the_install_is_refused_while_a_dominican_register_has_an_open_session(self):
        config = self.pos_config_usd
        session = self._open_session(config)
        # Outside the Dominican Republic the add-ons change nothing.
        refuse_open_pos_sessions(self.env)

        self._make_dominican()
        with self.assertRaisesRegex(UserError, f"Close the open point of sale sessions.*{config.name}"):
            refuse_open_pos_sessions(self.env)

        self.assertTrue(session.close_session_from_ui()["status"])
        self.assertEqual(session.state, "closed")
        refuse_open_pos_sessions(self.env)

    def test_registers_whose_journal_has_entries_move_to_the_fiscal_sales_journal(self):
        self._make_dominican()
        legacy = self.company_data["default_journal_sale"]
        legacy.l10n_latam_use_documents = False
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": legacy.id,
                "partner_id": self.partner_mobt.id,
                "invoice_line_ids": [Command.create({"name": "Venta", "quantity": 1, "price_unit": 100})],
            }
        )
        invoice.action_post()
        self.assertEqual(self.pos_config_usd.journal_id, legacy)
        self.company._l10n_do_fiscal_ensure_sales_journal()
        fiscal = self.company._l10n_do_fiscal_default_sales_journal()

        self.env["pos.config"]._l10n_do_pos_use_fiscal_journal()

        self.assertTrue(fiscal.l10n_latam_use_documents)
        self.assertNotEqual(fiscal, legacy)
        self.assertEqual(self.pos_config_usd.journal_id, fiscal)
        # The register in euros keeps its journal.
        self.assertEqual(self.pos_config_eur.journal_id.currency_id, self.env.ref("base.EUR"))
