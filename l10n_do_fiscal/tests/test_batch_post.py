from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes

from .common import record_ecf_only_date

RNC = "131793916"
BUYER_RNC = "101850043"


@tagged("post_install", "-at_install")
class BatchPostBSeriesTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Ferretería Lote",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
                "vat": RNC,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        record_ecf_only_date(cls.company)
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.b02 = cls.env.ref("l10n_do_fiscal.b02_ncf")
        cls.buyer = cls.env["res.partner"].create({"name": "Cliente Empresarial", "vat": BUYER_RNC})
        cls.consumer = cls.env["res.partner"].create({"name": "Consumidor Final"})
        cls.service = cls.env["product.product"].create({"name": "Servicio", "type": "service"})

    def _authorization(
        self,
        document_type,
        start,
        end,
        *,
        starting_number=None,
        valid_through="2099-12-31",
        activate=True,
    ):
        vals = {
            "company_id": self.company.id,
            "document_type_id": document_type.id,
            "sequence_start": start,
            "sequence_end": end,
            "authorized_on": "2026-01-01",
            "valid_through": valid_through if document_type == self.b01 else False,
            "authority_reference": f"DGII-{document_type.code}-{start}-{end}",
        }
        if starting_number is not None:
            vals["starting_number"] = starting_number
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(vals)
        auth.evidence_file = BinaryBytes(b"%PDF-1.4", filename="dgii.pdf")
        if activate:
            auth.action_activate()
        return auth

    def _invoice(self, document_type=None, partner=None, price=1000, invoice_date="2026-10-17"):
        doc = document_type or self.b01
        default_partner = self.buyer if doc == self.b01 else self.consumer
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": (partner or default_partner).id,
                "invoice_date": invoice_date,
                "l10n_latam_document_type_id": doc.id,
                "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": price})],
            }
        )

    def test_batch_post_multiple_b01_on_single_authorization(self):
        auth = self._authorization(self.b01, 1, 10)
        moves = self._invoice() | self._invoice() | self._invoice()

        moves.action_post()

        self.assertEqual([m._l10n_do_get_ncf() for m in moves], ["B0100000001", "B0100000002", "B0100000003"])
        self.assertEqual((auth.next_number, auth.state), (4, "active"))
        assignments = self.env["l10n_do_fiscal.ncf.number"].search([("move_id", "in", moves.ids)], order="id")
        self.assertEqual(assignments.mapped("sequence_number"), [1, 2, 3])

    def test_batch_post_rollover_between_authorizations(self):
        auth1 = self._authorization(self.b01, 1, 2)
        auth2 = self._authorization(self.b01, 3, 10)
        moves = self._invoice() | self._invoice() | self._invoice()

        moves.action_post()

        self.assertEqual([m._l10n_do_get_ncf() for m in moves], ["B0100000001", "B0100000002", "B0100000003"])
        self.assertEqual((auth1.next_number, auth1.state), (3, "exhausted"))
        self.assertEqual((auth2.next_number, auth2.state), (4, "active"))

    def test_batch_post_mixed_b01_and_b02(self):
        auth_b01 = self._authorization(self.b01, 1, 10)
        auth_b02 = self._authorization(self.b02, 1, 10)
        inv_b01_1 = self._invoice(self.b01)
        inv_b02_1 = self._invoice(self.b02)
        inv_b01_2 = self._invoice(self.b01)
        inv_b02_2 = self._invoice(self.b02)
        moves = inv_b01_1 | inv_b02_1 | inv_b01_2 | inv_b02_2

        moves.action_post()

        self.assertEqual(inv_b01_1._l10n_do_get_ncf(), "B0100000001")
        self.assertEqual(inv_b01_2._l10n_do_get_ncf(), "B0100000002")
        self.assertEqual(inv_b02_1._l10n_do_get_ncf(), "B0200000001")
        self.assertEqual(inv_b02_2._l10n_do_get_ncf(), "B0200000002")
        self.assertEqual(auth_b01.next_number, 3)
        self.assertEqual(auth_b02.next_number, 3)

    def test_rejects_sequence_number_below_starting_number(self):
        auth = self._authorization(self.b01, 1, 20, starting_number=10)
        move = self._invoice()
        move.action_post()
        self.assertEqual(move._l10n_do_get_ncf(), "B0100000010")
        self.assertEqual(auth.next_number, 11)

        ncf_model = self.env["l10n_do_fiscal.ncf.number"].sudo().with_context(l10n_do_fiscal_internal_create=True)
        with self.assertRaises(ValidationError):
            ncf_model.create([{"authorization_id": auth.id, "move_id": move.id, "sequence_number": 9}])

    def test_rejects_gapped_stale_and_duplicate_ncf_number_creates(self):
        auth = self._authorization(self.b01, 1, 10)
        inv1 = self._invoice()
        inv2 = self._invoice()
        inv3 = self._invoice()
        (inv1 | inv2 | inv3).action_post()
        self.assertEqual(auth.next_number, 4)

        ncf_model = self.env["l10n_do_fiscal.ncf.number"].sudo().with_context(l10n_do_fiscal_internal_create=True)
        # Stale: number 1 is not the suffix ending at next_number (4).
        with self.assertRaises(ValidationError):
            ncf_model.create([{"authorization_id": auth.id, "move_id": inv1.id, "sequence_number": 1}])
        # Gapped: [1, 3] is not contiguous ending at 4.
        with self.assertRaises(ValidationError):
            ncf_model.create(
                [
                    {"authorization_id": auth.id, "move_id": inv1.id, "sequence_number": 1},
                    {"authorization_id": auth.id, "move_id": inv3.id, "sequence_number": 3},
                ]
            )
        # Duplicate: [3, 3] has duplicates.
        with self.assertRaises(ValidationError):
            ncf_model.create(
                [
                    {"authorization_id": auth.id, "move_id": inv3.id, "sequence_number": 3},
                    {"authorization_id": auth.id, "move_id": inv3.id, "sequence_number": 3},
                ]
            )

    def test_batch_post_rolls_back_when_later_move_fails(self):
        auth = self._authorization(self.b01, 1, 10)
        good_move = self._invoice()
        bad_move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.buyer.id,
                "invoice_date": "2026-10-17",
                "l10n_latam_document_type_id": self.b01.id,
            }
        )
        with self.assertRaises(UserError), self.env.cr.savepoint():
            (good_move | bad_move).action_post()

        self.assertEqual(good_move.state, "draft")
        self.assertEqual(bad_move.state, "draft")
        self.assertEqual(auth.next_number, 1)
        self.assertFalse(self.env["l10n_do_fiscal.ncf.number"].search([("authorization_id", "=", auth.id)]))
