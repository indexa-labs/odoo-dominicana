# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from freezegun import freeze_time
from odoo import Command, fields
from odoo.tests import tagged

from .common import BSeriesPosCommon

NOON = "2026-11-20 16:00:00"


@tagged("post_install", "-at_install")
class Pos607PaymentFormTests(BSeriesPosCommon):
    @freeze_time(NOON)
    def test_synced_pos_card_method_on_wire_journal_reports_card_in_607(self):
        company = self.main_pos_config.company_id
        outstanding_account = self.env["account.account"].create(
            {
                "name": "POS Card Outstanding",
                "code": "11019999",
                "account_type": "asset_current",
                "reconcile": True,
                "company_ids": [Command.set([company.id])],
            }
        )
        wire_journal = self.env["account.journal"].create(
            {
                "name": "Banco Transferencias POS",
                "code": "BNKP",
                "type": "bank",
                "company_id": company.id,
                "l10n_do_payment_form": "bank",
            }
        )
        card_method = self.env["pos.payment.method"].create(
            {
                "name": "Tarjeta POS sobre Banco",
                "company_id": company.id,
                "type": "bank",
                "journal_id": wire_journal.id,
                "outstanding_account_id": outstanding_account.id,
                "l10n_do_payment_form": "card",
            }
        )
        self.main_pos_config.write({"payment_method_ids": [Command.link(card_method.id)]})
        self.main_pos_config.open_ui()
        session = self.main_pos_config.current_session_id

        product = self.env["product.product"].search([("name", "=", "B-series good")], limit=1)
        now = fields.Datetime.to_string(fields.Datetime.now())
        uuid = "pos-607-card-over-wire"
        self.env["pos.order"].sync_from_ui(
            [
                {
                    "uuid": uuid,
                    "name": uuid,
                    "session_id": session.id,
                    "partner_id": self.rnc_customer.id,
                    "pricelist_id": self.main_pos_config.pricelist_id.id,
                    "user_id": self.env.uid,
                    "date_order": now,
                    "to_invoice": True,
                    "state": "paid",
                    "amount_paid": 118.0,
                    "amount_return": 0.0,
                    "amount_tax": 18.0,
                    "amount_total": 118.0,
                    "lines": [
                        [
                            0,
                            0,
                            {
                                "uuid": f"{uuid}-line",
                                "product_id": product.id,
                                "qty": 1,
                                "price_unit": 100.0,
                                "price_subtotal": 100.0,
                                "price_subtotal_incl": 118.0,
                                "tax_ids": [Command.set(product.taxes_id.ids)],
                            },
                        ]
                    ],
                    "payment_ids": [
                        [
                            0,
                            0,
                            {"amount": 118.0, "payment_method_id": card_method.id, "name": now},
                        ]
                    ],
                }
            ]
        )

        order = self.env["pos.order"].search([("uuid", "=", uuid)], limit=1)
        invoice = order.account_move
        self.assertEqual(invoice.state, "posted")
        ncf = invoice._l10n_do_get_ncf()
        self.assertTrue(ncf.startswith("B01"), ncf)

        payment = self.env["account.payment"].search(
            [("pos_session_id", "=", session.id), ("pos_payment_method_id", "=", card_method.id)]
        )
        self.assertEqual(len(payment), 1)
        self.assertEqual(payment.pos_payment_method_id, card_method)
        self.assertEqual(payment.l10n_do_payment_form, "card")

        wizard = (
            self.env["l10n_do_fiscal.dgii.report"]
            .with_company(company)
            .create(
                {
                    "company_id": company.id,
                    "report_type": "607",
                    "month": str(invoice.invoice_date.month),
                    "year": invoice.invoice_date.year,
                }
            )
        )
        wizard.action_download()
        rows = [
            line.split("|")
            for line in wizard.file_data.content.decode().split("\r\n")[1:]
            if line and line.split("|")[2] == ncf
        ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][18], "118.00")
        self.assertEqual(rows[0][17], "")
