import importlib.util
from datetime import date
from pathlib import Path

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


def _load_migration_script(version, filename):
    path = Path(__file__).resolve().parents[1] / "migrations" / version / filename
    spec = importlib.util.spec_from_file_location(
        f"l10n_do_fiscal_{filename.replace('-', '_').replace('.', '_')}_{version.replace('.', '_')}",
        path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_post_migrate():
    return _load_migration_script("20.0.4.0.0", "post-migrate.py")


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


@tagged("post_install", "-at_install", "l10n_do_fiscal")
class Migration200500Tests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pre_migrate = _load_migration_script("20.0.5.0.0", "pre-migrate.py")
        cls.post_migrate = _load_migration_script("20.0.5.0.0", "post-migrate.py")
        cls.company = cls.env["res.company"].create(
            {
                "name": "Migrating Tax Company",
                "country_id": cls.env.ref("base.do").id,
                "vat": "131793916",
            }
        )
        cls.env["account.chart.template"].try_loading("do", company=cls.company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.company.id]))

    def test_pre_migrate_20_0_5_0_0_noop_without_legacy_column(self):
        self.assertFalse(self.pre_migrate._column_exists(self.env.cr, "account_tax", "l10n_do_tax_classification"))
        self.pre_migrate.migrate(self.env.cr, "20.0.4.1.0")

    def test_pre_migrate_20_0_5_0_0_copies_custom_tax_classifications_without_clobbering(self):
        Tax = self.env["account.tax"].with_company(self.company)
        tax_non_billable = Tax.create({"name": "Custom Non Billable", "amount": 0.0, "type_tax_use": "sale"})
        tax_18 = Tax.create({"name": "Custom ITBIS 18", "amount": 18.0, "type_tax_use": "sale"})
        tax_16 = Tax.create({"name": "Custom ITBIS 16", "amount": 16.0, "type_tax_use": "purchase"})
        tax_zero = Tax.create({"name": "Custom Zero", "amount": 0.0, "type_tax_use": "sale"})
        tax_exempt = Tax.create({"name": "Custom Exempt", "amount": 0.0, "type_tax_use": "purchase"})
        tax_tip = Tax.create({"name": "Custom Tip", "amount": 10.0, "type_tax_use": "sale"})
        tax_preset = Tax.create(
            {
                "name": "Custom Preset Indicator",
                "amount": 16.0,
                "type_tax_use": "sale",
                "l10n_do_invoicing_indicator": "2",
            }
        )
        tax_tip_with_ind = Tax.create(
            {
                "name": "Custom Tip With Indicator",
                "amount": 10.0,
                "type_tax_use": "sale",
                "l10n_do_invoicing_indicator": "4",
            }
        )
        tax_wh = Tax.create(
            {
                "name": "Custom Withholding",
                "amount": -10.0,
                "type_tax_use": "purchase",
                "is_withholding_tax": True,
            }
        )

        self.env.cr.execute("ALTER TABLE account_tax ADD COLUMN l10n_do_tax_classification VARCHAR")
        try:
            mappings = (
                (tax_non_billable.id, "non_billable"),
                (tax_18.id, "itbis_18"),
                (tax_16.id, "itbis_16"),
                (tax_zero.id, "zero_rated"),
                (tax_exempt.id, "exempt"),
                (tax_tip.id, "legal_tip"),
                (tax_preset.id, "itbis_18"),
                (tax_tip_with_ind.id, "legal_tip"),
                (tax_wh.id, "itbis_18"),
            )
            for tax_id, legacy_val in mappings:
                self.env.cr.execute(
                    "UPDATE account_tax SET l10n_do_tax_classification = %s WHERE id = %s",
                    (legacy_val, tax_id),
                )

            self.pre_migrate.migrate(self.env.cr, "20.0.4.1.0")
            self.env.invalidate_all()

            self.assertEqual(tax_non_billable.l10n_do_invoicing_indicator, "0")
            self.assertEqual(tax_18.l10n_do_invoicing_indicator, "1")
            self.assertEqual(tax_16.l10n_do_invoicing_indicator, "2")
            self.assertEqual(tax_zero.l10n_do_invoicing_indicator, "3")
            self.assertEqual(tax_exempt.l10n_do_invoicing_indicator, "4")
            self.assertEqual(tax_tip.l10n_do_additional_tax_code, "001")
            self.assertFalse(tax_tip.l10n_do_invoicing_indicator)
            self.assertEqual(tax_preset.l10n_do_invoicing_indicator, "2")
            self.assertEqual(tax_tip_with_ind.l10n_do_invoicing_indicator, "4")
            self.assertFalse(tax_tip_with_ind.l10n_do_additional_tax_code)
            self.assertFalse(tax_wh.l10n_do_invoicing_indicator)
            self.assertFalse(tax_wh.l10n_do_additional_tax_code)
        finally:
            self.env.cr.execute("DROP TABLE IF EXISTS _l10n_do_fiscal_migr_wh_classification")
            self.env.cr.execute("ALTER TABLE account_tax DROP COLUMN IF EXISTS l10n_do_tax_classification")

    def test_pre_migrate_20_0_5_0_0_adds_missing_columns_and_stashes_withholdings(self):
        Tax = self.env["account.tax"].with_company(self.company)
        tax_zero = Tax.create({"name": "Legacy Zero", "amount": 0.0, "type_tax_use": "sale"})
        tax_tip = Tax.create({"name": "Legacy Tip", "amount": 10.0, "type_tax_use": "sale"})
        tax_wh_itbis = Tax.create(
            {"name": "Legacy ITBIS WH", "amount": -18.0, "type_tax_use": "purchase", "is_withholding_tax": True}
        )
        tax_wh_isr = Tax.create(
            {"name": "Legacy ISR WH", "amount": -10.0, "type_tax_use": "purchase", "is_withholding_tax": False}
        )
        self.env.flush_all()

        self.env.cr.execute("SAVEPOINT p3b_drop_cols")
        try:
            self.env.cr.execute("ALTER TABLE account_tax DROP COLUMN l10n_do_invoicing_indicator")
            self.env.cr.execute("ALTER TABLE account_tax DROP COLUMN l10n_do_additional_tax_code")
            self.env.cr.execute("ALTER TABLE account_tax ADD COLUMN l10n_do_tax_classification VARCHAR")
            for tax_id, legacy_val in (
                (tax_zero.id, "zero_rated"),
                (tax_tip.id, "legal_tip"),
                (tax_wh_itbis.id, "itbis_withholding"),
                (tax_wh_isr.id, "isr_withholding"),
            ):
                self.env.cr.execute(
                    "UPDATE account_tax SET l10n_do_tax_classification = %s WHERE id = %s",
                    (legacy_val, tax_id),
                )

            self.pre_migrate.migrate(self.env.cr, "20.0.3.17.5")

            self.assertTrue(self.pre_migrate._column_exists(self.env.cr, "account_tax", "l10n_do_invoicing_indicator"))
            self.assertTrue(self.pre_migrate._column_exists(self.env.cr, "account_tax", "l10n_do_additional_tax_code"))
            self.env.cr.execute(
                "SELECT l10n_do_invoicing_indicator, l10n_do_additional_tax_code FROM account_tax WHERE id = %s",
                (tax_zero.id,),
            )
            self.assertEqual(self.env.cr.fetchone(), ("3", None))
            self.env.cr.execute(
                "SELECT l10n_do_invoicing_indicator, l10n_do_additional_tax_code FROM account_tax WHERE id = %s",
                (tax_tip.id,),
            )
            self.assertEqual(self.env.cr.fetchone(), (None, "001"))
            self.env.cr.execute("SELECT tax_id, classification FROM _l10n_do_fiscal_migr_wh_classification")
            stashed = dict(self.env.cr.fetchall())
            self.assertEqual(stashed.get(tax_wh_itbis.id), "itbis_withholding")
            self.assertEqual(stashed.get(tax_wh_isr.id), "isr_withholding")
        finally:
            self.env.cr.execute("ROLLBACK TO SAVEPOINT p3b_drop_cols")
            self.env.cr.execute("RELEASE SAVEPOINT p3b_drop_cols")
            self.env.invalidate_all()

    def test_post_migrate_20_0_5_0_0_restores_stashed_withholding_tags(self):
        neutral_group = self.env["account.tax.group"].create(
            {"name": "Untagged Custom Group", "company_id": self.company.id}
        )
        Tax = self.env["account.tax"].with_company(self.company)
        wh_itbis_pay = Tax.create(
            {
                "name": "Untagged ITBIS WH Pay",
                "amount": -18.0,
                "type_tax_use": "purchase",
                "is_withholding_tax": True,
                "tax_group_id": neutral_group.id,
                "l10n_do_isr_type": False,
            }
        )
        wh_itbis_bill = Tax.create(
            {
                "name": "Untagged ITBIS WH Bill",
                "amount": -5.4,
                "type_tax_use": "purchase",
                "is_withholding_tax": False,
                "tax_group_id": neutral_group.id,
                "l10n_do_isr_type": False,
            }
        )
        wh_isr_pay = Tax.create(
            {
                "name": "Untagged ISR WH Pay",
                "amount": -10.0,
                "type_tax_use": "purchase",
                "is_withholding_tax": True,
                "tax_group_id": neutral_group.id,
                "l10n_do_isr_type": False,
            }
        )
        wh_isr_bill = Tax.create(
            {
                "name": "Untagged ISR WH Bill",
                "amount": -10.0,
                "type_tax_use": "purchase",
                "is_withholding_tax": False,
                "tax_group_id": neutral_group.id,
                "l10n_do_isr_type": False,
            }
        )
        for tax in (wh_itbis_pay, wh_itbis_bill, wh_isr_pay, wh_isr_bill):
            self.assertFalse(tax._l10n_do_fiscal_withholding_kind())

        self.env.cr.execute(
            """
            CREATE TABLE IF NOT EXISTS _l10n_do_fiscal_migr_wh_classification (
                tax_id INTEGER,
                classification VARCHAR
            )
            """
        )
        self.env.cr.execute("DELETE FROM _l10n_do_fiscal_migr_wh_classification")
        for tax_id, cls_name in (
            (wh_itbis_pay.id, "itbis_withholding"),
            (wh_itbis_bill.id, "itbis_withholding"),
            (wh_isr_pay.id, "isr_withholding"),
            (wh_isr_bill.id, "isr_withholding"),
        ):
            self.env.cr.execute(
                "INSERT INTO _l10n_do_fiscal_migr_wh_classification (tax_id, classification) VALUES (%s, %s)",
                (tax_id, cls_name),
            )
        self.env.flush_all()

        self.post_migrate.migrate(self.env.cr, "20.0.3.17.5")
        self.env.invalidate_all()

        self.assertEqual(wh_itbis_pay._l10n_do_fiscal_withholding_kind(), "itbis_withholding")
        self.assertEqual(wh_itbis_bill._l10n_do_fiscal_withholding_kind(), "itbis_withholding")
        self.assertEqual(wh_isr_pay._l10n_do_fiscal_withholding_kind(), "isr_withholding")
        self.assertEqual(wh_isr_bill._l10n_do_fiscal_withholding_kind(), "isr_withholding")

    def test_post_migrate_20_0_5_0_0_tags_grouped_custom_withholdings_backfills_lines_and_keeps_ret15_ordinary(self):
        chart = self.env["account.chart.template"].with_company(self.company)
        wh_itbis_group = chart.ref("tax_group_ret")
        wh_isr_group = chart.ref("tax_group_isr")
        ret_15 = chart.ref("ret_15_income_person")
        Tax = self.env["account.tax"].with_company(self.company)

        grouped_54 = Tax.create(
            {
                "name": "Grouped Custom 5.4 ITBIS WH",
                "amount": -5.4,
                "type_tax_use": "purchase",
                "is_withholding_tax": False,
                "tax_group_id": wh_itbis_group.id,
                "l10n_do_isr_type": False,
            }
        )
        grouped_10_isr = Tax.create(
            {
                "name": "Grouped Custom 10 ISR WH",
                "amount": -10.0,
                "type_tax_use": "purchase",
                "is_withholding_tax": False,
                "tax_group_id": wh_isr_group.id,
                "l10n_do_isr_type": "2",
            }
        )
        self.assertEqual(grouped_54._l10n_do_fiscal_withholding_kind(), "itbis_withholding")
        self.assertEqual(grouped_10_isr._l10n_do_fiscal_withholding_kind(), "isr_withholding")
        self.assertFalse(grouped_54.repartition_line_ids.tag_ids)
        self.assertFalse(grouped_10_isr.repartition_line_ids.tag_ids)

        vendor = self.env["res.partner"].create(
            {"name": "Legacy Bill Vendor", "country_id": self.env.ref("base.do").id, "vat": "101850043"}
        )
        purch_journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        expense_acc = self.env["account.account"].search(
            [("company_ids", "in", self.company.id), ("account_type", "=", "expense")], limit=1
        )
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "company_id": self.company.id,
                "journal_id": purch_journal.id,
                "partner_id": vendor.id,
                "invoice_date": "2026-03-10",
                "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                "l10n_latam_document_number": "B0100000999",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Legacy Service",
                            "account_id": expense_acc.id,
                            "price_unit": 1000.0,
                            "tax_ids": [Command.set([grouped_54.id, grouped_10_isr.id])],
                        }
                    )
                ],
            }
        )
        bill.action_post()

        self.env.cr.execute(
            """
            CREATE TABLE IF NOT EXISTS _l10n_do_fiscal_migr_wh_classification (
                tax_id INTEGER,
                classification VARCHAR
            )
            """
        )
        self.env.cr.execute("DELETE FROM _l10n_do_fiscal_migr_wh_classification")
        for tax_id, cls_name in (
            (grouped_54.id, "itbis_withholding"),
            (grouped_10_isr.id, "isr_withholding"),
            (ret_15.id, "isr_withholding"),
        ):
            self.env.cr.execute(
                "INSERT INTO _l10n_do_fiscal_migr_wh_classification (tax_id, classification) VALUES (%s, %s)",
                (tax_id, cls_name),
            )
        self.env.flush_all()

        self.post_migrate.migrate(self.env.cr, "20.0.3.17.5")
        self.env.invalidate_all()

        tag_wh_itbis_30 = self.env.ref("l10n_do_fiscal.tag_tax_wh_itbis_services_30")
        tag_isr_purch = self.env.ref("l10n_do.tag_tax_isr_purchase")
        tag_wh_isr_fees = self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_fees")

        self.assertIn(tag_wh_itbis_30, grouped_54.repartition_line_ids.tag_ids)
        self.assertIn(tag_isr_purch, grouped_10_isr.repartition_line_ids.tag_ids)
        self.assertNotIn(tag_wh_isr_fees, ret_15.repartition_line_ids.tag_ids)
        self.assertIn(tag_isr_purch, ret_15.repartition_line_ids.tag_ids)
        self.assertFalse(ret_15._l10n_do_fiscal_is_professional_isr_withholding())

        line_54 = bill.line_ids.filtered(lambda line: line.tax_line_id == grouped_54)
        line_10 = bill.line_ids.filtered(lambda line: line.tax_line_id == grouped_10_isr)
        self.assertIn(tag_wh_itbis_30, line_54.tax_tag_ids)
        self.assertIn(tag_isr_purch, line_10.tax_tag_ids)

    def test_bulk_update_existing_companies_and_post_migrate_multi_company(self):
        if not self.env["res.lang"]._lang_get("es_DO"):
            self.env["res.lang"]._activate_lang("es_DO")
        other = self.env["res.company"].create(
            {
                "name": "Second Migrating Company",
                "country_id": self.env.ref("base.do").id,
                "vat": "101850043",
            }
        )
        self.env["account.chart.template"].try_loading("do", company=other, install_demo=False)
        self.env = self.env(context=dict(self.env.context, allowed_company_ids=[self.company.id, other.id]))

        chart_a = self.env["account.chart.template"].with_company(self.company)
        chart_b = self.env["account.chart.template"].with_company(other)
        gov_pos_b = chart_b.ref("position_gov")
        gov_ret_b = chart_b.ref("ret_5_income_gov")
        gov_group_b = chart_b.ref("l10n_do_fiscal_tax_group_gov_sale")
        self.env["ir.model.data"].search([("model", "=", "account.tax"), ("res_id", "=", gov_group_b.id)]).unlink()
        gov_group_b.unlink()
        gov_ret_b.write({"fiscal_position_ids": [Command.link(gov_pos_b.id)]})
        self.assertFalse(gov_ret_b.is_domestic)

        # Remove a Phase 2 tax on company A and strip Spanish label on a kept tax to verify overwrite=False.
        cdt_a = chart_a.ref("l10n_do_fiscal_tax_cdt_purchase")
        self.env["ir.model.data"].search([("model", "=", "account.tax"), ("res_id", "=", cdt_a.id)]).unlink()
        cdt_a.unlink()
        tax_18_a = chart_a.ref("tax_18_sale")
        tax_18_b = chart_b.ref("tax_18_sale")
        tax_18_b.with_context(lang="es_DO").invoice_label = "Mi Etiqueta 18%"
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE account_tax SET invoice_label = jsonb_build_object('en_US', invoice_label->>'en_US') WHERE id = %s",
            (tax_18_a.id,),
        )
        card_journal = chart_b.ref("l10n_do_fiscal_card")
        self.env.cr.execute(
            "UPDATE account_journal SET name = jsonb_build_object('en_US', 'Card receipts (2)') WHERE id = %s",
            (card_journal.id,),
        )

        # Blank some purchase types while keeping one custom override per company.
        rent_a = chart_a.ref("l10n_do_61020800")
        rent_b = chart_b.ref("l10n_do_61020800")
        custom_a = chart_a.ref("l10n_do_61010100")
        (rent_a | rent_b).l10n_do_purchase_type = False
        custom_a.l10n_do_purchase_type = "6"

        # Stash an unlinked professional-services ITBIS withholding and a professional ISR withholding.
        neutral_group = self.env["account.tax.group"].create({"name": "Prof Custom Group", "company_id": other.id})
        TaxB = self.env["account.tax"].with_company(other)
        prof_itbis = TaxB.create(
            {
                "name": "Prof ITBIS WH Custom",
                "amount": -18.0,
                "type_tax_use": "purchase",
                "is_withholding_tax": True,
                "price_include_override": "tax_excluded",
                "is_base_affected": False,
                "tax_group_id": neutral_group.id,
                "l10n_do_isr_type": False,
            }
        )
        prof_isr = TaxB.create(
            {
                "name": "Prof ISR WH Custom",
                "amount": -15.0,
                "type_tax_use": "purchase",
                "is_withholding_tax": True,
                "tax_group_id": neutral_group.id,
                "l10n_do_isr_type": "2",
            }
        )
        self.env.cr.execute(
            """
            CREATE TABLE IF NOT EXISTS _l10n_do_fiscal_migr_wh_classification (
                tax_id INTEGER,
                classification VARCHAR
            )
            """
        )
        self.env.cr.execute("DELETE FROM _l10n_do_fiscal_migr_wh_classification")
        self.env.cr.execute(
            "INSERT INTO _l10n_do_fiscal_migr_wh_classification (tax_id, classification) VALUES (%s, %s), (%s, %s)",
            (prof_itbis.id, "itbis_withholding_professional", prof_isr.id, "isr_withholding_professional"),
        )
        self.env.flush_all()

        self.post_migrate.migrate(self.env.cr, "20.0.3.17.5")
        self.env.invalidate_all()

        # Verify SQL-recomputed is_domestic after unlinking position_gov from ret_5_income_gov.
        self.assertNotIn(gov_pos_b, gov_ret_b.fiscal_position_ids)
        self.assertTrue(gov_ret_b.is_domestic)
        self.env.cr.execute("SELECT is_domestic FROM account_tax WHERE id = %s", (gov_ret_b.id,))
        self.assertEqual(self.env.cr.fetchone(), (True,))

        # Verify recreated statutory taxes and Spanish translations without overwriting user edits.
        recreated_gov_b = chart_b.ref("l10n_do_fiscal_tax_group_gov_sale", raise_if_not_found=False)
        recreated_cdt_a = chart_a.ref("l10n_do_fiscal_tax_cdt_purchase", raise_if_not_found=False)
        self.assertTrue(recreated_gov_b)
        self.assertTrue(recreated_cdt_a)
        self.assertEqual(
            recreated_cdt_a.with_context(lang="es_DO").description, "2% CDT Contribución Telecomunicaciones"
        )
        self.assertEqual(tax_18_a.with_context(lang="es_DO").invoice_label, "18% ITBIS Ventas")
        self.assertEqual(tax_18_b.with_context(lang="es_DO").invoice_label, "Mi Etiqueta 18%")
        self.assertEqual(card_journal.with_context(lang="es_DO").name, "Cobros con tarjeta (2)")

        # Verify bulk account purchase type seeding and user override preservation.
        self.assertEqual(rent_a.l10n_do_purchase_type, "3")
        self.assertEqual(rent_b.l10n_do_purchase_type, "3")
        self.assertEqual(custom_a.l10n_do_purchase_type, "6")

        # Verify bulk stashed professional withholding restoration and billed-ITBIS linking.
        tag_wh_itbis_prof = self.env.ref("l10n_do_fiscal.tag_tax_wh_itbis_individual")
        tag_wh_isr_prof = self.env.ref("l10n_do_fiscal.tag_tax_wh_isr_fees")
        self.assertIn(tag_wh_itbis_prof, prof_itbis.repartition_line_ids.tag_ids)
        self.assertEqual(prof_itbis.l10n_do_fiscal_withholding_itbis_tax_id, chart_b.ref("tax_18_purch_serv"))
        self.assertIn(tag_wh_isr_prof, prof_isr.repartition_line_ids.tag_ids)
