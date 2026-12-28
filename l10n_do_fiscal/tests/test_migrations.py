import importlib.util
from datetime import date
from pathlib import Path

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


def _load_post_migrate():
    path = Path(__file__).resolve().parents[1] / "migrations" / "20.0.4.0.0" / "post-migrate.py"
    spec = importlib.util.spec_from_file_location("l10n_do_fiscal_post_migrate_20_0_4_0_0", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("post_install", "-at_install", "l10n_do_fiscal")
class Migration200400Tests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.post_migrate = _load_post_migrate()
        cls.anchor = cls.env["res.company"].create(
            {
                "name": "Migrating Anchor",
                "country_id": cls.env.ref("base.do").id,
                "vat": "131793916",
            }
        )
        cls.env["account.chart.template"].try_loading("do", company=cls.anchor, install_demo=False)
        cls.anchor.l10n_do_fiscal_ecf_only_from = False
        cls.anchor.partner_id.l10n_do_fiscal_tax_regime = False
        cls.branch = cls.env["res.company"].create(
            {
                "name": "Migrating Branch",
                "parent_id": cls.anchor.id,
                "country_id": cls.env.ref("base.do").id,
                "vat": "131793916",
            }
        )
        cls.env["account.chart.template"].try_loading("do", company=cls.branch, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.anchor.id, cls.branch.id]))
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.buyer = cls.env["res.partner"].create(
            {"name": "Local Buyer", "country_id": cls.env.ref("base.do").id, "vat": "101850043"}
        )

    def _create_raw_branch_auth(self, company, start, end):
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.anchor.id,
                "document_type_id": self.b01.id,
                "sequence_start": start,
                "sequence_end": end,
                "authorized_on": date(2026, 1, 1),
                "valid_through": date(2099, 12, 31),
            }
        )
        self.env.cr.execute(
            """
            UPDATE l10n_do_fiscal_ncf_authorization
               SET company_id = %s,
                   state = 'active',
                   owner_database_uuid = %s
             WHERE id = %s
            """,
            (company.id, auth._current_database_uuid(), auth.id),
        )
        self.env.invalidate_all()
        return auth

    def test_migrate_same_rnc_branch_range_and_earliest_cutoff_to_anchor(self):
        self.env.cr.execute(
            "UPDATE res_company SET l10n_do_fiscal_ecf_only_from = %s WHERE id = %s",
            (date(2026, 12, 31), self.branch.id),
        )
        self.env.invalidate_all()
        auth = self._create_raw_branch_auth(self.branch, 1, 20)

        self.post_migrate._migrate_same_rnc_branches(self.env)

        self.assertEqual(auth.company_id, self.anchor)
        self.assertEqual(self.anchor.l10n_do_fiscal_ecf_only_from, date(2026, 12, 31))
        self.assertFalse(self.branch.l10n_do_fiscal_ecf_only_from)

        inv_anchor = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 10),
                    "l10n_latam_document_type_id": self.b01.id,
                    "invoice_line_ids": [Command.create({"name": "Item A", "price_unit": 100.0})],
                }
            )
        )
        inv_branch = (
            self.env["account.move"]
            .with_company(self.branch)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.branch.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 10),
                    "l10n_latam_document_type_id": self.b01.id,
                    "invoice_line_ids": [Command.create({"name": "Item B", "price_unit": 100.0})],
                }
            )
        )
        inv_anchor.action_post()
        inv_branch.action_post()
        self.assertEqual(inv_anchor.l10n_do_fiscal_ncf_number_id.fiscal_number, "B0100000001")
        self.assertEqual(inv_branch.l10n_do_fiscal_ncf_number_id.fiscal_number, "B0100000002")

    def test_migrate_same_rnc_branch_refuses_conflicts_and_overlaps(self):
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        self.env.cr.execute(
            "UPDATE res_company SET l10n_do_fiscal_ecf_only_from = %s WHERE id = %s",
            (date(2026, 12, 31), self.branch.id),
        )
        self.env.invalidate_all()
        with self.assertRaisesRegex(UserError, "Migrating Branch"):
            self.post_migrate._migrate_same_rnc_branches(self.env)

        self.env.cr.execute(
            "UPDATE res_company SET l10n_do_fiscal_ecf_only_from = NULL WHERE id = %s",
            (self.branch.id,),
        )
        self.anchor.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.env.cr.execute(
            "UPDATE res_partner SET l10n_do_fiscal_tax_regime = 'rst' WHERE id = %s",
            (self.branch.partner_id.id,),
        )
        self.env.invalidate_all()
        with self.assertRaisesRegex(UserError, "Migrating Branch"):
            self.post_migrate._migrate_same_rnc_branches(self.env)

        self.env.cr.execute(
            "UPDATE res_partner SET l10n_do_fiscal_tax_regime = NULL WHERE id = %s",
            (self.branch.partner_id.id,),
        )
        self.env.invalidate_all()
        self._create_raw_branch_auth(self.branch, 10, 30)
        self._create_raw_branch_auth(self.anchor, 1, 20)
        with self.assertRaisesRegex(UserError, "Migrating Branch"):
            self.post_migrate._migrate_same_rnc_branches(self.env)

    def test_backfill_posted_payment_forms_survives_journal_change_in_607(self):
        card_journal = self.env["account.journal"].search(
            [("company_id", "=", self.anchor.id), ("type", "=", "bank")], limit=1
        )
        card_journal.l10n_do_payment_form = "card"
        b01_auth = self._create_raw_branch_auth(self.anchor, 1, 20)
        self.assertTrue(b01_auth)

        inv = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 10),
                    "l10n_latam_document_type_id": self.b01.id,
                    "invoice_line_ids": [Command.create({"name": "Card Sale", "price_unit": 100.0})],
                }
            )
        )
        inv.action_post()
        payment = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=inv.ids)
            .create({"journal_id": card_journal.id, "payment_date": date(2026, 10, 10)})
            ._create_payments()
        )
        self.env.cr.execute("UPDATE account_payment SET l10n_do_payment_form = NULL WHERE id = %s", (payment.id,))
        self.env.invalidate_all()

        self.post_migrate._backfill_posted_payment_forms(self.env)
        self.assertEqual(payment.l10n_do_payment_form, "card")

        card_journal.l10n_do_payment_form = "bank"
        report = self.env["l10n_do_fiscal.dgii.report"].create(
            {
                "company_id": self.anchor.id,
                "report_type": "607",
                "month": "10",
                "year": 2026,
            }
        )
        report.action_download()
        rows = [line.split("|") for line in report.file_data.content.decode().splitlines()[1:] if line]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][18])
        self.assertFalse(rows[0][17])

    def test_restore_stashed_contingencies_creates_active_anchor_row(self):
        self.env.cr.execute(
            """
            CREATE TABLE _l10n_do_fiscal_mig_contingency (
                company_id INTEGER,
                date_start DATE,
                authority_reference VARCHAR
            )
            """
        )
        self.env.cr.execute(
            "INSERT INTO _l10n_do_fiscal_mig_contingency VALUES (%s, %s, %s)",
            (self.branch.id, date(2026, 10, 5), "MIG-CONT-01"),
        )
        self.post_migrate._restore_stashed_contingencies(self.env)
        row = self.env["l10n_do_fiscal.contingency"].search(
            [("company_id", "=", self.anchor.id), ("authority_reference", "=", "MIG-CONT-01")],
            limit=1,
        )
        self.assertEqual(row.state, "active")
        self.assertEqual(row.date_end, date(2026, 10, 19))
