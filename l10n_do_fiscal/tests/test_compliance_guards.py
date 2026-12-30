import importlib.util
from datetime import date
from pathlib import Path
from unittest.mock import patch

from freezegun import freeze_time
from odoo import Command, api
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

ANCHOR_RNC = "131793916"
SUBSIDIARY_RNC = "101850043"
VENDOR_RNC = "131000002"
VENDOR_2_RNC = "131000012"


@tagged("post_install", "-at_install")
class ComplianceGuardsTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        do = cls.env.ref("base.do")
        dop = cls.env.ref("base.DOP")

        cls.anchor = cls.env["res.company"].create(
            {"name": "Grupo Cumplimiento SRL", "country_id": do.id, "currency_id": dop.id, "vat": ANCHOR_RNC}
        )
        cls.branch = cls.env["res.company"].create(
            {"name": "Sucursal Cumplimiento", "parent_id": cls.anchor.id, "country_id": do.id, "currency_id": dop.id}
        )
        cls.subsidiary = cls.env["res.company"].create(
            {
                "name": "Filial Cumplimiento SRL",
                "parent_id": cls.anchor.id,
                "country_id": do.id,
                "currency_id": dop.id,
                "vat": SUBSIDIARY_RNC,
            }
        )
        all_companies = cls.anchor | cls.branch | cls.subsidiary
        cls.env.user.company_ids |= all_companies
        cls.env["account.chart.template"].try_loading("do", cls.anchor, install_demo=False)
        cls.env["account.chart.template"].try_loading("do", cls.subsidiary, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=all_companies.ids))
        cls.anchor = cls.anchor.with_env(cls.env)
        cls.branch = cls.branch.with_env(cls.env)
        cls.subsidiary = cls.subsidiary.with_env(cls.env)
        all_companies._l10n_do_fiscal_enable_journal_documents()

        cls.branch_purchase_journal = cls.env["account.journal"].create(
            {
                "name": "Branch Purchases",
                "code": "BPUR",
                "type": "purchase",
                "company_id": cls.branch.id,
                "l10n_latam_use_documents": True,
            }
        )
        cls.sub_purchase_journal = cls.env["account.journal"].create(
            {
                "name": "Subsidiary Purchases",
                "code": "SPUR",
                "type": "purchase",
                "company_id": cls.subsidiary.id,
                "l10n_latam_use_documents": True,
            }
        )
        cls.anchor_purchase_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.anchor.id), ("type", "=", "purchase")], limit=1
        )
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.b04 = cls.env.ref("l10n_do_fiscal.b04_ncf")
        cls.e31 = cls.env.ref("l10n_do.ecf_31")
        cls.vendor = cls.env["res.partner"].create(
            {"name": "Suplidor Uno", "country_id": do.id, "vat": VENDOR_RNC, "is_company": True}
        )
        cls.vendor_child = cls.env["res.partner"].create(
            {"name": "Contacto Suplidor Uno", "parent_id": cls.vendor.id, "type": "invoice"}
        )
        cls.vendor_2 = cls.env["res.partner"].create(
            {"name": "Suplidor Dos", "country_id": do.id, "vat": VENDOR_2_RNC, "is_company": True}
        )
        cls.buyer = cls.env["res.partner"].create({"name": "Cliente Fiscal", "country_id": do.id, "vat": VENDOR_RNC})
        cls.manager = new_test_user(
            cls.env,
            login="compliance_manager",
            groups="account.group_account_manager",
            company_id=cls.anchor.id,
            company_ids=[Command.set(all_companies.ids)],
        )
        cls.branch_user = new_test_user(
            cls.env,
            login="compliance_branch_user",
            groups="account.group_account_invoice",
            company_id=cls.branch.id,
            company_ids=[Command.set(cls.branch.ids)],
        )

    def _authorize(self, doc_type, start, end, *, authorized_on, valid_through, with_evidence=True):
        vals = {
            "company_id": self.anchor.id,
            "document_type_id": doc_type.id,
            "sequence_start": start,
            "sequence_end": end,
            "authorized_on": authorized_on,
            "valid_through": valid_through,
            "authority_reference": "DGII-COMP",
        }
        if with_evidence:
            vals["evidence_file"] = BinaryBytes(b"%PDF-1.4", filename="grant.pdf")
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(vals)
        auth.action_activate()
        return auth

    def _post_fake_e_move(self, move, e_ncf, *, status="accepted"):
        if move.l10n_do_contingency_origin_move_id:
            move.write({"l10n_latam_document_number": e_ncf})
            self.env.cr.execute("UPDATE account_move SET state = 'posted' WHERE id = %s", (move.id,))
            self.env.cr.execute("UPDATE account_move_line SET parent_state = 'posted' WHERE move_id = %s", (move.id,))
            move.invalidate_recordset(["state"])
            move.line_ids.invalidate_recordset(["parent_state"])
        else:
            move.write({"l10n_latam_document_number": e_ncf, "state": "posted"})

    def _sale(self, doc_type, invoice_date, company=None):
        company = company or self.anchor
        return (
            self.env["account.move"]
            .with_company(company)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": company.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": invoice_date,
                    "l10n_latam_document_type_id": doc_type.id,
                    "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": []})],
                }
            )
        )

    def _bill(
        self,
        ncf,
        *,
        company=None,
        journal=None,
        partner=None,
        doc_type=None,
        invoice_date=date(2026, 10, 15),
        move_type="in_invoice",
    ):
        company = company or self.anchor
        if journal is None:
            if company == self.branch:
                journal = self.branch_purchase_journal
            elif company == self.subsidiary:
                journal = self.sub_purchase_journal
            else:
                journal = self.anchor_purchase_journal
        vals = {
            "move_type": move_type,
            "company_id": company.id,
            "journal_id": journal.id,
            "partner_id": (partner or self.vendor).id,
            "invoice_date": invoice_date,
            "date": invoice_date,
            "l10n_latam_document_type_id": (doc_type or self.b01).id,
            "l10n_do_purchase_type": "2",
            "invoice_line_ids": [Command.create({"name": "Compra", "price_unit": 500.0, "tax_ids": []})],
        }
        if ncf is not None:
            vals["l10n_latam_document_number"] = ncf
        return self.env["account.move"].with_company(company).create(vals)

    # ── D4: Contingency exit date & replacement counter ────────────────────────

    def test_contingency_close_day_3_sets_deadline_day_33_and_validates_bounds(self):
        contingency = (
            self.env["l10n_do_fiscal.contingency"]
            .with_user(self.manager)
            .create(
                {
                    "company_id": self.anchor.id,
                    "contingency_type": "b_series_15d",
                    "date_start": date(2026, 10, 10),
                    "authority_reference": "OFV-D4-01",
                }
            )
        )
        self.assertEqual(contingency.date_end, date(2026, 10, 24))
        self.assertEqual(contingency.replacement_deadline, date(2026, 11, 23))

        with self.assertRaises(ValidationError):
            contingency.action_close(exit_date=date(2026, 10, 9))
        with self.assertRaises(ValidationError):
            contingency.action_close(exit_date=date(2026, 10, 25))
        with freeze_time("2026-10-12 16:00:00"):
            with self.assertRaisesRegex(ValidationError, "future"):
                contingency.action_close(exit_date=date(2026, 10, 13))
            contingency.action_close(exit_date=date(2026, 10, 12))
        self.assertEqual(contingency.state, "closed")
        self.assertEqual(contingency.date_end, date(2026, 10, 12))
        self.assertEqual(contingency.replacement_deadline, date(2026, 11, 11))

        # Reopening restores the full 15-day window so B-series posting is unblocked.
        contingency.action_reopen()
        self.assertEqual(contingency.state, "active")
        self.assertEqual(contingency.date_end, date(2026, 10, 24))
        self.assertEqual(contingency.replacement_deadline, date(2026, 11, 23))

        # Default close without exit_date uses Dominican today clamped to [date_start, date_start + 14].
        contingency_auto = (
            self.env["l10n_do_fiscal.contingency"]
            .with_user(self.manager)
            .create(
                {
                    "company_id": self.anchor.id,
                    "contingency_type": "b_series_15d",
                    "date_start": date(2026, 11, 1),
                    "authority_reference": "OFV-D4-02",
                }
            )
        )
        with freeze_time("2026-11-03 16:00:00"):
            contingency_auto.action_close()
        self.assertEqual(contingency_auto.date_end, date(2026, 11, 3))
        self.assertEqual(contingency_auto.replacement_deadline, date(2026, 12, 3))

    def test_pending_replacement_count_decrements_only_on_accepted(self):
        self._authorize(self.b01, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 10, 1)

        with freeze_time("2026-10-12 16:00:00"):
            contingency = (
                self.env["l10n_do_fiscal.contingency"]
                .with_user(self.manager)
                .create(
                    {
                        "company_id": self.anchor.id,
                        "contingency_type": "b_series_15d",
                        "date_start": date(2026, 10, 10),
                        "authority_reference": "OFV-D4-CNT",
                    }
                )
            )
            inv_1 = self._sale(self.b01, date(2026, 10, 12))
            inv_2 = self._sale(self.b01, date(2026, 10, 12))
            inv_void = self._sale(self.b01, date(2026, 10, 12))
            (inv_1 | inv_2 | inv_void).action_post()

            self.assertEqual(inv_1.l10n_do_contingency_id, contingency)
            self.assertEqual(inv_1.l10n_do_contingency_replacement_state, "pending")
            self.assertEqual(contingency.pending_replacement_count, 3)

            # Annulled B-series moves are reported on 608 and do not require code-4 replacement.
            inv_void.l10n_do_fiscal_ncf_number_id._l10n_do_fiscal_annul(date(2026, 10, 12), "04")
            self.assertEqual(contingency.pending_replacement_count, 2)

            # A move linked to a different contingency is excluded from this contingency's count.
            other_cont = (
                self.env["l10n_do_fiscal.contingency"]
                .with_user(self.manager)
                .create(
                    {
                        "company_id": self.anchor.id,
                        "contingency_type": "b_series_15d",
                        "date_start": date(2026, 10, 10),
                        "authority_reference": "OFV-D4-OTHER",
                    }
                )
            )
            # Direct contingency assignment and unrelated contingency types are rejected.
            with self.assertRaises(AccessError):
                inv_2.with_user(self.manager).write({"l10n_do_contingency_id": other_cont.id})
            with self.assertRaises(AccessError):
                self.env["account.move"].with_context(default_l10n_do_contingency_id=other_cont.id).create(
                    {
                        "move_type": "out_invoice",
                        "company_id": self.anchor.id,
                        "partner_id": self.buyer.id,
                        "invoice_date": date(2026, 10, 12),
                        "l10n_latam_document_type_id": self.b01.id,
                        "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 100.0, "tax_ids": []})],
                    }
                )
            offline_cont = (
                self.env["l10n_do_fiscal.contingency"]
                .with_user(self.manager)
                .create(
                    {
                        "company_id": self.anchor.id,
                        "contingency_type": "offline_ecf_72h",
                        "date_start": date(2026, 10, 10),
                        "authority_reference": "OFV-D4-OFF",
                    }
                )
            )
            with self.assertRaisesRegex(ValidationError, "15-day B-series"):
                inv_2.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                    {"l10n_do_contingency_id": offline_cont.id}
                )
            inv_2.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {"l10n_do_contingency_id": other_cont.id}
            )
            self.assertEqual(contingency.pending_replacement_count, 1)
            self.assertEqual(other_cont.pending_replacement_count, 1)

            # Direct writes and context defaults cannot bypass the replacement linkage helper.
            with self.assertRaises(AccessError):
                inv_1.with_user(self.manager).write(
                    {
                        "l10n_do_contingency_replacement_ncf": "E310000000001",
                        "l10n_do_contingency_replacement_state": "accepted",
                    }
                )
            with self.assertRaises(AccessError):
                self.env["account.move"].with_context(default_l10n_do_contingency_replacement_state="accepted").create(
                    {
                        "move_type": "out_invoice",
                        "company_id": self.anchor.id,
                        "partner_id": self.buyer.id,
                        "invoice_date": date(2026, 10, 13),
                        "l10n_latam_document_type_id": self.b01.id,
                        "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 100.0, "tax_ids": []})],
                    }
                )

            # Invalid replacements (draft, wrong twin type, wrong tax unit, ineligible, voided original) are refused.
            draft_e31 = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 13),
                    "l10n_latam_document_type_id": self.e31.id,
                    "l10n_latam_document_number": "E310000000001",
                    "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": []})],
                }
            )
            with self.assertRaises(ValidationError):
                inv_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(draft_e31)

            e32 = self.env.ref("l10n_do.ecf_32")
            wrong_type = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 13),
                    "l10n_latam_document_type_id": e32.id,
                    "l10n_latam_document_number": "E320000000001",
                    "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": []})],
                }
            )
            wrong_type.write({"state": "posted"})
            with self.assertRaises(ValidationError):
                inv_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(wrong_type)

            sub_e31 = (
                self.env["account.move"]
                .with_company(self.subsidiary)
                .create(
                    {
                        "move_type": "out_invoice",
                        "company_id": self.subsidiary.id,
                        "partner_id": self.buyer.id,
                        "invoice_date": date(2026, 10, 13),
                        "l10n_latam_document_type_id": self.e31.id,
                        "l10n_latam_document_number": "E310000000002",
                        "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": []})],
                    }
                )
            )
            sub_e31.write({"state": "posted"})
            with self.assertRaisesRegex(ValidationError, "same tax filing unit"):
                inv_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(sub_e31)

            with self.assertRaisesRegex(ValidationError, "voided"):
                inv_void.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(draft_e31)

            self._post_fake_e_move(draft_e31, "E310000000001")
            with (
                patch.object(
                    type(draft_e31),
                    "_l10n_do_dgii_report_eligibility",
                    lambda rec: ("exclude", "authority_rejected") if rec == draft_e31 else ("include", None),
                ),
                self.assertRaisesRegex(ValidationError, "not eligible"),
            ):
                inv_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(draft_e31)

            # Validated eligible posted E31 decrements pending count to 0.
            inv_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                draft_e31, accepted_on=date(2026, 10, 14)
            )
            self.assertEqual(inv_1.l10n_do_contingency_replacement_ncf, "E310000000001")
            self.assertEqual(inv_1.l10n_do_contingency_replacement_ecf_id, draft_e31)
            self.assertEqual(inv_1.l10n_do_contingency_replacement_state, "accepted")
            self.assertEqual(inv_1.l10n_do_contingency_replacement_accepted_on, date(2026, 10, 14))
            self.assertEqual(contingency.pending_replacement_count, 0)

            # If the linked replacement later becomes ineligible, pending count reflects it again.
            with patch.object(
                type(draft_e31),
                "_l10n_do_dgii_report_eligibility",
                lambda rec: ("exclude", "authority_rejected") if rec == draft_e31 else ("include", None),
            ):
                contingency.invalidate_recordset(["pending_replacement_count"])
                self.assertEqual(contingency.pending_replacement_count, 1)
            contingency.invalidate_recordset(["pending_replacement_count"])
            self.assertEqual(contingency.pending_replacement_count, 0)

            # A legacy unlinked move inside the window with an assigned B-series NCF still counts until accepted.
            inv_1.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {
                    "l10n_do_contingency_id": False,
                    "l10n_do_contingency_replacement_ecf_id": False,
                    "l10n_do_contingency_replacement_ncf": False,
                    "l10n_do_contingency_replacement_state": "none",
                    "l10n_do_contingency_replacement_accepted_on": False,
                }
            )
            draft_e31.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
                {"l10n_do_contingency_origin_move_id": False}
            )
            self.assertEqual(contingency.pending_replacement_count, 1)
            inv_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                draft_e31, accepted_on=date(2026, 10, 14)
            )
            self.assertEqual(contingency.pending_replacement_count, 0)

    # ── D10: Aviso 20-26 cap on 2025-or-earlier authorizations ───────────────────

    def test_aviso_20_26_caps_2025_and_earlier_explicit_expiry_unless_overridden(self):
        auth_2025 = self._authorize(
            self.b01, 1, 20, authorized_on="2025-06-01", valid_through="2027-12-31", with_evidence=True
        )
        self.assertEqual(auth_2025.effective_valid_through, date(2026, 12, 31))
        self.assertTrue(auth_2025.aviso_20_26_applies)
        self.assertFalse(auth_2025.aviso_20_26_override)

        # Direct flag mutation is blocked on both create and write.
        with self.assertRaises(ValidationError):
            self.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": self.anchor.id,
                    "document_type_id": self.b01.id,
                    "sequence_start": 21,
                    "sequence_end": 30,
                    "authorized_on": "2025-06-01",
                    "valid_through": "2027-12-31",
                    "aviso_20_26_override": True,
                }
            )
        with self.assertRaises(ValidationError):
            self.env["l10n_do_fiscal.ncf.authorization"].with_context(default_aviso_20_26_override=True).create(
                {
                    "company_id": self.anchor.id,
                    "document_type_id": self.b01.id,
                    "sequence_start": 31,
                    "sequence_end": 40,
                    "authorized_on": "2025-06-01",
                    "valid_through": "2027-12-31",
                }
            )
        with self.assertRaises(AccessError):
            auth_2025.with_user(self.manager).write({"aviso_20_26_override": True})

        with freeze_time("2027-01-01 16:00:00"):
            with self.assertRaisesRegex(RedirectWarning, "B01 authorization has expired"):
                self._sale(self.b01, date(2027, 1, 1)).action_post()

            # Documented DGII expiry override lifts the cap.
            auth_2025.with_user(self.manager)._l10n_do_fiscal_apply_expiry_override(
                date(2027, 12, 31),
                "DGII-AV2026-EXC",
                BinaryBytes(b"%PDF-1.4\noverride\n", filename="override.pdf"),
            )
            self.assertTrue(auth_2025.aviso_20_26_override)
            self.assertFalse(auth_2025.aviso_20_26_applies)
            self.assertEqual(auth_2025.effective_valid_through, date(2027, 12, 31))
            inv_2027 = self._sale(self.b01, date(2027, 1, 1))
            inv_2027.action_post()
            self.assertEqual(inv_2027._l10n_do_get_ncf(), "B0100000001")

        # 2024 explicit valid_through > 2026-12-31 is also capped.
        auth_2024 = self._authorize(self.b01, 41, 50, authorized_on="2024-06-01", valid_through="2027-12-31")
        self.assertEqual(auth_2024.effective_valid_through, date(2026, 12, 31))
        self.assertTrue(auth_2024.aviso_20_26_applies)

        # 2026 authorization is NOT capped by Aviso 20-26.
        auth_2026 = self._authorize(self.b01, 51, 60, authorized_on="2026-06-01", valid_through="2027-12-31")
        self.assertEqual(auth_2026.effective_valid_through, date(2027, 12, 31))
        self.assertFalse(auth_2026.aviso_20_26_applies)

    # ── D9: Supplier NCF format & duplicate guard ──────────────────────────────

    def test_malformed_supplier_ncfs_rejected_without_silent_rewrite(self):
        bare_digits = self._bill("100000001", doc_type=self.b01)
        self.assertEqual(bare_digits.l10n_latam_document_number, "100000001")
        with self.assertRaises(ValidationError):
            bare_digits.action_post()

        for bad_ncf, doc_type in (
            ("B010000001", self.b01),
            ("B01000000001", self.b01),
            ("E3100000001", self.e31),
            ("B9900000001", self.b01),
            ("X0100000001", self.b01),
        ):
            with self.subTest(bad_ncf=bad_ncf):
                bill = self._bill(bad_ncf, doc_type=doc_type)
                with self.assertRaises(ValidationError):
                    bill.action_post()

        # Prefix mismatch injected past form auto-detection is still rejected on post.
        mismatch = self._bill("E310000000001", doc_type=self.e31)
        mismatch.write({"name": "B01 E310000000001", "l10n_latam_document_type_id": self.b01.id})
        with self.assertRaises(ValidationError):
            mismatch.action_post()

        # Legacy 19-character NCF allowed before May 1, 2018 and rejected on/after that date.
        legacy_ok = self._bill("A010010010100000001", doc_type=self.b01, invoice_date=date(2018, 4, 30))
        legacy_ok.action_post()
        self.assertEqual(legacy_ok.state, "posted")

        legacy_late = self._bill("A010010010100000002", doc_type=self.b01, invoice_date=date(2018, 5, 1))
        with self.assertRaisesRegex(ValidationError, "before May 1, 2018"):
            legacy_late.action_post()

    def test_duplicate_supplier_ncf_guard_scopes_to_tax_unit_partner_and_posted_moves(self):
        first = self._bill("b01-00000010", company=self.anchor, partner=self.vendor)
        first.action_post()
        self.assertEqual(first.l10n_latam_document_number, "B0100000010")

        # Duplicate on branch within the same tax unit (and child contact of same commercial partner) is blocked
        # without disclosing the anchor invoice name to a branch-only user.
        dup_branch = self._bill("B0100000010", company=self.branch, partner=self.vendor_child)
        with self.assertRaises(ValidationError) as ctx:
            dup_branch.with_user(self.branch_user).with_context(allowed_company_ids=self.branch.ids).action_post()
        self.assertNotIn(first.name, str(ctx.exception))

        # Same NCF posted in a single batch is rejected.
        batch_1 = self._bill("B0100000020", company=self.anchor, partner=self.vendor)
        batch_2 = self._bill("B01 00000020", company=self.branch, partner=self.vendor_child)
        with self.assertRaises(ValidationError):
            (batch_1 | batch_2).action_post()

        # Different partner record sharing the same normalized RNC cannot reuse the same NCF.
        dup_rnc_partner = (
            self.env["res.partner"]
            .with_context(no_vat_validation=True)
            .create(
                {
                    "name": "Suplidor Uno Duplicado",
                    "country_id": self.env.ref("base.do").id,
                    "vat": "131-00000-2",
                    "is_company": True,
                }
            )
        )
        dup_same_rnc = self._bill("B0100000010", company=self.anchor, partner=dup_rnc_partner)
        with self.assertRaises(ValidationError):
            dup_same_rnc.action_post()

        # Different supplier with the same NCF is allowed.
        diff_vendor = self._bill("B0100000010", company=self.anchor, partner=self.vendor_2)
        diff_vendor.action_post()
        self.assertEqual(diff_vendor.state, "posted")

        # Different tax filing unit (separate RNC subsidiary) with the same supplier & NCF is allowed.
        diff_unit = self._bill("B0100000010", company=self.subsidiary, partner=self.vendor)
        diff_unit.action_post()
        self.assertEqual(diff_unit.state, "posted")

        # Cancelled move is excluded from duplicate guard.
        cancelled = self._bill("B0100000030", company=self.anchor, partner=self.vendor)
        cancelled.action_post()
        self.assertTrue(cancelled.l10n_do_supplier_ncf_key)
        cancelled.button_draft()
        self.assertFalse(cancelled.l10n_do_supplier_ncf_key)
        cancelled.button_cancel()
        replacement = self._bill("B0100000030", company=self.anchor, partner=self.vendor)
        replacement.action_post()
        self.assertEqual(replacement.state, "posted")

        # Direct mutation of l10n_do_supplier_ncf_key is blocked.
        with self.assertRaises(AccessError):
            replacement.with_user(self.manager).write({"l10n_do_supplier_ncf_key": "fake"})

        # DO_CEDULA and vat with identical normalized digits share the same uniqueness identity across months.
        cedula_partner = self.env["res.partner"].create(
            {
                "name": "Persona Con Cedula",
                "country_id": self.env.ref("base.do").id,
                "additional_identifiers": {"DO_CEDULA": "001-1234567-3"},
            }
        )
        vat_partner = self.env["res.partner"].create(
            {
                "name": "Persona Con VAT",
                "country_id": self.env.ref("base.do").id,
                "vat": "00112345673",
            }
        )
        ced_bill = self._bill("B0100000040", partner=cedula_partner, invoice_date=date(2026, 9, 10))
        ced_bill.action_post()
        vat_bill = self._bill("B0100000040", partner=vat_partner, invoice_date=date(2026, 10, 15))
        with self.assertRaises(ValidationError):
            vat_bill.action_post()

    def test_duplicate_supplier_ncf_respects_scope_hook(self):
        move_cls = type(self.env["account.move"])

        def scoped_key(move):
            anchor_id = str(move.company_id._l10n_do_tax_unit_anchor_id())
            return f"{anchor_id}:alt" if move.ref == "ALT-SCOPE" else anchor_id

        with patch.object(move_cls, "_l10n_do_fiscal_supplier_ncf_scope", scoped_key):
            # Use anchor vs. branch (same tax filing unit) so Odoo's per-company
            # account_move_unique_name_latam index does not mask the scope hook.
            default_bill = self._bill("B0100000050", company=self.anchor, partner=self.vendor)
            default_bill.action_post()

            alt_bill = self._bill("B0100000050", company=self.branch, partner=self.vendor)
            alt_bill.ref = "ALT-SCOPE"
            alt_bill.action_post()
            self.assertEqual(alt_bill.state, "posted")
            self.assertNotEqual(default_bill.l10n_do_supplier_ncf_key, alt_bill.l10n_do_supplier_ncf_key)
            self.assertTrue(alt_bill.l10n_do_supplier_ncf_key.startswith(f"{self.anchor.id}:alt:"))

            dup_alt_bill = self._bill("B0100000050", company=self.anchor, partner=self.vendor)
            dup_alt_bill.ref = "ALT-SCOPE"
            with self.assertRaisesRegex(ValidationError, "already exists for this supplier in this tax filing unit"):
                dup_alt_bill.action_post()

            # Legacy unkeyed posted bills are isolated by scope too.
            legacy_default = self._bill("B0100000051", company=self.anchor, partner=self.vendor)
            legacy_default.action_post()
            self.env.cr.execute(
                "UPDATE account_move SET l10n_do_supplier_ncf_key = NULL WHERE id = %s",
                (legacy_default.id,),
            )
            legacy_default.invalidate_recordset(["l10n_do_supplier_ncf_key"])

            alt_vs_legacy = self._bill("B0100000051", company=self.branch, partner=self.vendor)
            alt_vs_legacy.ref = "ALT-SCOPE"
            alt_vs_legacy.action_post()
            self.assertEqual(alt_vs_legacy.state, "posted")

            dup_legacy_default = self._bill("B0100000051", company=self.branch, partner=self.vendor)
            with self.assertRaisesRegex(ValidationError, "already exists for this supplier in this tax filing unit"):
                dup_legacy_default.action_post()

    def test_supplier_ncf_unique_index_under_repeatable_read_concurrency(self):
        # Verify the partial unique index rejects concurrent REPEATABLE READ writes across two DB connections.
        test_key = "test_concurrency_anchor:vat:131000002:B0100009999"
        move_ids = []
        with self.registry.cursor() as cr_setup:
            cr_setup.execute(
                """
                SELECT indexname
                  FROM pg_indexes
                 WHERE tablename = 'account_move'
                   AND indexname = 'account_move_l10n_do_supplier_ncf_key_uniq'
                """
            )
            self.assertTrue(cr_setup.fetchone())
            env_setup = api.Environment(cr_setup, self.env.uid, {})
            journal = env_setup["account.journal"].search([("type", "=", "general")], limit=1)
            for suffix in ("A", "B"):
                move = (
                    env_setup["account.move"]
                    .with_company(journal.company_id)
                    .create(
                        {
                            "ref": f"CONC-TEST-{suffix}",
                            "date": date(2026, 10, 15),
                            "move_type": "entry",
                            "journal_id": journal.id,
                        }
                    )
                )
                move_ids.append(move.id)
            cr_setup.commit()

        try:
            with self.registry.cursor() as cr_a, self.registry.cursor() as cr_b:
                cr_a.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cr_b.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                # Take both snapshots before either transaction writes the uniqueness key.
                cr_a.execute("SELECT id FROM account_move WHERE l10n_do_supplier_ncf_key = %s", (test_key,))
                cr_b.execute("SELECT id FROM account_move WHERE l10n_do_supplier_ncf_key = %s", (test_key,))
                self.assertFalse(cr_a.fetchone())
                self.assertFalse(cr_b.fetchone())

                env_a = api.Environment(cr_a, self.env.uid, {})
                env_b = api.Environment(cr_b, self.env.uid, {})
                env_a["account.move"].browse(move_ids[0])._l10n_do_fiscal_set_supplier_ncf_key(test_key, "B0100009999")
                cr_a.commit()

                with self.assertRaises(ValidationError):
                    env_b["account.move"].browse(move_ids[1])._l10n_do_fiscal_set_supplier_ncf_key(
                        test_key, "B0100009999"
                    )
                cr_b.rollback()

            with self.registry.cursor() as cr_check:
                cr_check.execute(
                    "SELECT COUNT(*) FROM account_move WHERE l10n_do_supplier_ncf_key = %s",
                    (test_key,),
                )
                self.assertEqual(cr_check.fetchone()[0], 1)
        finally:
            with self.registry.cursor() as cr_clean:
                cr_clean.execute("DELETE FROM account_move WHERE id = ANY(%s)", (move_ids,))
                cr_clean.commit()

    def test_b11_refuses_active_registered_and_electronic_suppliers(self):
        b11 = self.env.ref("l10n_do_fiscal.b11_ncf")
        self._authorize(b11, 1, 10, authorized_on="2026-01-01", valid_through="2027-12-31")
        active_vendor = self.env["res.partner"].create(
            {
                "name": "Suplidor Activo",
                "country_id": self.env.ref("base.do").id,
                "vat": VENDOR_RNC,
                "l10n_do_dgii_status": "ACTIVO",
            }
        )
        electronic_vendor = self.env["res.partner"].create(
            {
                "name": "Suplidor Electrónico",
                "country_id": self.env.ref("base.do").id,
                "vat": VENDOR_2_RNC,
                "l10n_do_dgii_electronic_issuer": True,
            }
        )
        informal_vendor = self.env["res.partner"].create(
            {
                "name": "Suplidor Informal",
                "country_id": self.env.ref("base.do").id,
                "vat": "00112345673",
            }
        )
        active_bill = self._bill(None, partner=active_vendor, doc_type=b11)
        with self.assertRaisesRegex(UserError, "active registered taxpayer"):
            active_bill.action_post()

        electronic_bill = self._bill(None, partner=electronic_vendor, doc_type=b11)
        with self.assertRaisesRegex(UserError, "electronic issuer"):
            electronic_bill.action_post()

        informal_bill = self._bill(None, partner=informal_vendor, doc_type=b11)
        informal_bill.action_post()
        self.assertEqual(informal_bill._l10n_do_get_ncf(), "B1100000001")

    def test_post_migrate_20_0_5_1_0_backfills_contingency_and_overrides_idempotently(self):
        self._authorize(self.b01, 1, 10, authorized_on="2026-01-01", valid_through="2027-12-31")
        with freeze_time("2026-10-12 16:00:00"):
            contingency = (
                self.env["l10n_do_fiscal.contingency"]
                .with_user(self.manager)
                .create(
                    {
                        "company_id": self.anchor.id,
                        "contingency_type": "b_series_15d",
                        "date_start": date(2026, 10, 10),
                        "authority_reference": "OFV-MIG-01",
                    }
                )
            )
            branch_inv = self._sale(self.b01, date(2026, 10, 12), company=self.branch)
            branch_inv.action_post()
            self.env.cr.execute(
                """
                UPDATE account_move
                   SET l10n_do_contingency_id = NULL,
                       l10n_do_contingency_replacement_state = 'none'
                 WHERE id = %s
                """,
                (branch_inv.id,),
            )

        overridden_2025 = self._authorize(
            self.b01, 11, 20, authorized_on="2025-04-10", valid_through="2027-12-31", with_evidence=True
        )
        overridden_2025.with_user(self.manager)._l10n_do_fiscal_apply_expiry_override(
            date(2027, 12, 31),
            "DGII-MIG-EXT",
            BinaryBytes(b"%PDF-1.4\next\n", filename="ext.pdf"),
        )
        ordinary_2025 = self._authorize(
            self.b01, 21, 30, authorized_on="2025-04-10", valid_through="2027-12-31", with_evidence=True
        )
        self.env.cr.execute(
            "UPDATE l10n_do_fiscal_ncf_authorization SET aviso_20_26_override = FALSE WHERE id IN %s",
            ((overridden_2025.id, ordinary_2025.id),),
        )
        self.env.invalidate_all()

        script_path = Path(__file__).resolve().parent.parent / "migrations" / "20.0.5.1.0" / "post-migrate.py"
        spec = importlib.util.spec_from_file_location("post_migrate_20_0_5_1_0", script_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        module.migrate(self.env.cr, "20.0.5.0.1")
        module.migrate(self.env.cr, "20.0.5.0.1")
        self.env.invalidate_all()

        self.assertEqual(branch_inv.l10n_do_contingency_id, contingency)
        self.assertEqual(branch_inv.l10n_do_contingency_replacement_state, "pending")
        self.assertTrue(overridden_2025.aviso_20_26_override)
        self.assertEqual(overridden_2025.effective_valid_through, date(2027, 12, 31))
        self.assertFalse(ordinary_2025.aviso_20_26_override)
        self.assertEqual(ordinary_2025.effective_valid_through, date(2026, 12, 31))

        # Backfill l10n_do_supplier_ncf_key on posted manual supplier bills, skipping pre-existing duplicates.
        bill_1 = self._bill("B0100000050", company=self.anchor, partner=self.vendor)
        bill_1.action_post()
        expected_key = bill_1.l10n_do_supplier_ncf_key
        self.assertTrue(expected_key)
        self.env.cr.execute(
            "UPDATE account_move SET l10n_do_supplier_ncf_key = NULL WHERE id = %s",
            (bill_1.id,),
        )
        self.env.invalidate_all()
        module.migrate(self.env.cr, "20.0.5.0.1")
        self.env.invalidate_all()
        self.assertEqual(bill_1.l10n_do_supplier_ncf_key, expected_key)

    def test_contingency_with_linked_move_forbids_unit_and_type_change(self):
        self._authorize(self.b01, 1, 10, authorized_on="2026-01-01", valid_through="2027-12-31")
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 10, 1)
        with freeze_time("2026-10-12 16:00:00"):
            contingency = (
                self.env["l10n_do_fiscal.contingency"]
                .with_user(self.manager)
                .create(
                    {
                        "company_id": self.anchor.id,
                        "contingency_type": "b_series_15d",
                        "date_start": date(2026, 10, 10),
                        "authority_reference": "OFV-LOCK-UNIT",
                    }
                )
            )
            inv = self._sale(self.b01, date(2026, 10, 12))
            inv.action_post()
            self.assertEqual(inv.l10n_do_contingency_id, contingency)
            self.assertEqual(contingency.pending_replacement_count, 1)

            with self.assertRaisesRegex(UserError, "tax filing unit"):
                contingency.write({"company_id": self.subsidiary.id})
            with self.assertRaisesRegex(UserError, "type"):
                contingency.write({"contingency_type": "offline_ecf_72h"})

            self.assertEqual(contingency.company_id, self.anchor)
            self.assertEqual(contingency.contingency_type, "b_series_15d")
            self.assertEqual(contingency.pending_replacement_count, 1)

    def test_external_origin_ncf_validation_normalization_and_lock_guard(self):
        e34 = self.env.ref("l10n_do.ecf_34")
        # Valid B-series normalized on create.
        cn_b = self._bill("B0400000101", doc_type=self.b04, move_type="in_refund")
        self.assertTrue(cn_b.l10n_do_fiscal_show_external_origin_ncf)
        cn_b.write({"l10n_do_external_origin_ncf": "b01-0000-0010"})
        self.assertEqual(cn_b.l10n_do_external_origin_ncf, "B0100000010")

        # Valid E-series normalized on E34 credit note, and E34 may reference historical B-series.
        cn_e = self._bill("E340000000101", doc_type=e34, move_type="in_refund")
        cn_e.write({"l10n_do_external_origin_ncf": "e31 0000000001"})
        self.assertEqual(cn_e.l10n_do_external_origin_ncf, "E310000000001")
        cn_e.write({"l10n_do_external_origin_ncf": "b01-0000-0099"})
        self.assertEqual(cn_e.l10n_do_external_origin_ncf, "B0100000099")

        # Legacy 19-char NCF allowed before 2018-05-01 and rejected on/after 2018-05-01.
        cn_legacy = self._bill(
            "B0400000102",
            doc_type=self.b04,
            move_type="in_refund",
            invoice_date=date(2018, 4, 30),
        )
        cn_legacy.write({"l10n_do_external_origin_ncf": "A010010010100000001"})
        self.assertEqual(cn_legacy.l10n_do_external_origin_ncf, "A010010010100000001")
        with self.assertRaisesRegex(ValidationError, "before May 1, 2018"):
            self._bill(
                "B0400000103",
                doc_type=self.b04,
                move_type="in_refund",
                invoice_date=date(2018, 5, 1),
            ).write({"l10n_do_external_origin_ncf": "A010010010100000001"})

        # Cross-series B04 -> E31 rejected.
        with self.assertRaisesRegex(ValidationError, "cannot reference an electronic document"):
            cn_b.write({"l10n_do_external_origin_ncf": "E310000000001"})

        # Self-reference rejected (also when changed via l10n_latam_document_number).
        with self.assertRaisesRegex(ValidationError, "own NCF"):
            cn_b.write({"l10n_do_external_origin_ncf": "B0400000101"})

        # Invalid format rejected.
        with self.assertRaisesRegex(ValidationError, "Invalid external original NCF"):
            cn_b.write({"l10n_do_external_origin_ncf": "BAD123"})

        # Non-note bill rejected and view helper stays False.
        bill = self._bill("B0100000101")
        self.assertFalse(bill.l10n_do_fiscal_show_external_origin_ncf)
        with self.assertRaisesRegex(ValidationError, "credit or debit note"):
            bill.write({"l10n_do_external_origin_ncf": "B0100000009"})

        # Posted unlinked note allows setting external NCF while unlocked, blocks under tax_lock_date.
        cn_b.write({"l10n_do_external_origin_ncf": False})
        cn_b.action_post()
        cn_b.write({"l10n_do_external_origin_ncf": "b01 00000022"})
        self.assertEqual(cn_b.l10n_do_external_origin_ncf, "B0100000022")

        self.anchor.tax_lock_date = date(2026, 10, 31)
        try:
            with self.assertRaisesRegex(UserError, "period is locked"):
                cn_b.write({"l10n_do_external_origin_ncf": "B0100000023"})
        finally:
            self.anchor.tax_lock_date = False

        # Posted linked note forbids setting external NCF.
        bill.action_post()
        cn_linked = self._bill("B0400000104", doc_type=self.b04, move_type="in_refund")
        cn_linked.write({"reversed_entry_id": bill.id})
        self.assertFalse(cn_linked.l10n_do_fiscal_show_external_origin_ncf)
        cn_linked.action_post()
        with self.assertRaisesRegex(UserError, "already linked"):
            cn_linked.write({"l10n_do_external_origin_ncf": "B0100000099"})

    def test_register_pending_contingency_replacement_and_guards(self):
        self._authorize(self.b01, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        with freeze_time("2026-10-12 16:00:00"):
            contingency = (
                self.env["l10n_do_fiscal.contingency"]
                .with_user(self.manager)
                .create(
                    {
                        "company_id": self.anchor.id,
                        "contingency_type": "b_series_15d",
                        "date_start": date(2026, 10, 10),
                        "authority_reference": "OFV-REG-01",
                    }
                )
            )
            # Electronic issuer flag alone (without ecf_only_from) triggers contingency linkage.
            self.anchor.l10n_do_fiscal_ecf_only_from = False
            self.anchor.partner_id.l10n_do_dgii_electronic_issuer = True
            try:
                orig_1 = self._sale(self.b01, date(2026, 10, 12))
                orig_2 = self._sale(self.b01, date(2026, 10, 12))
                (orig_1 | orig_2).action_post()
            finally:
                self.anchor.partner_id.l10n_do_dgii_electronic_issuer = False

            self.assertEqual(orig_1.l10n_do_contingency_id, contingency)
            self.assertEqual(orig_1.l10n_do_contingency_replacement_state, "pending")

            # l10n_do_contingency_origin_move_id is protected on create (vals + default_) and write.
            with self.assertRaises(AccessError):
                self.env["account.move"].with_user(self.manager).create(
                    {
                        "move_type": "out_invoice",
                        "company_id": self.anchor.id,
                        "partner_id": self.buyer.id,
                        "invoice_date": date(2026, 10, 13),
                        "l10n_latam_document_type_id": self.e31.id,
                        "l10n_do_contingency_origin_move_id": orig_1.id,
                        "invoice_line_ids": [Command.create({"name": "S", "price_unit": 100.0, "tax_ids": []})],
                    }
                )
            with self.assertRaises(AccessError):
                self.env["account.move"].with_user(self.manager).with_context(
                    default_l10n_do_contingency_origin_move_id=orig_1.id
                ).create(
                    {
                        "move_type": "out_invoice",
                        "company_id": self.anchor.id,
                        "partner_id": self.buyer.id,
                        "invoice_date": date(2026, 10, 13),
                        "l10n_latam_document_type_id": self.e31.id,
                        "invoice_line_ids": [Command.create({"name": "S", "price_unit": 100.0, "tax_ids": []})],
                    }
                )

            draft_e31 = self._sale(self.e31, date(2026, 10, 13))
            draft_e31_b = self._sale(self.e31, date(2026, 10, 13))
            draft_e32 = self._sale(self.env.ref("l10n_do.ecf_32"), date(2026, 10, 13))
            sub_e31 = self._sale(self.e31, date(2026, 10, 13), company=self.subsidiary)

            with self.assertRaises(AccessError):
                draft_e31.with_user(self.manager).write({"l10n_do_contingency_origin_move_id": orig_1.id})

            # Non-manager cannot register pending replacement.
            with self.assertRaises(AccessError):
                orig_1.with_user(self.branch_user)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e31)

            # Invalid targets refused.
            with self.assertRaisesRegex(ValidationError, "E31"):
                orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e32)
            with self.assertRaisesRegex(ValidationError, "same tax filing unit"):
                orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(sub_e31)
            with self.assertRaisesRegex(ValidationError, "replace itself"):
                orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(orig_1)

            # Cancelled replacement refused.
            cancelled_e31 = self._sale(self.e31, date(2026, 10, 13))
            cancelled_e31.button_cancel()
            with self.assertRaises(ValidationError):
                orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(cancelled_e31)

            # Valid draft registration links both directions in pending state.
            orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e31)
            self.assertEqual(draft_e31.l10n_do_contingency_origin_move_id, orig_1)
            self.assertEqual(orig_1.l10n_do_contingency_replacement_ecf_id, draft_e31)
            self.assertEqual(orig_1.l10n_do_contingency_replacement_state, "pending")
            self.assertFalse(orig_1.l10n_do_contingency_replacement_ncf)
            self.assertFalse(orig_1.l10n_do_contingency_replacement_accepted_on)
            self.assertEqual(contingency.pending_replacement_count, 2)

            # Same replacement cannot be registered on another contingency B-series move.
            with self.assertRaisesRegex(ValidationError, "another contingency"):
                orig_2.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e31)

            # A second concurrent draft replacement on orig_1 is refused.
            with self.assertRaisesRegex(ValidationError, "in progress"):
                orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e31_b)

            # Cancelling draft_e31 allows re-registering draft_e31_b while preserving draft_e31's origin audit link.
            draft_e31.button_cancel()
            orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e31_b)
            self.assertEqual(draft_e31.l10n_do_contingency_origin_move_id, orig_1)
            self.assertEqual(draft_e31_b.l10n_do_contingency_origin_move_id, orig_1)
            self.assertEqual(orig_1.l10n_do_contingency_replacement_ecf_id, draft_e31_b)

            # Posted unresolved replacement blocks both re-registration and annulment (wizard + model).
            self._post_fake_e_move(draft_e31_b, "E310000000010", status="authority_rejected")
            with patch.object(
                type(draft_e31_b),
                "_l10n_do_dgii_report_eligibility",
                lambda rec: ("unresolved", "queued") if rec == draft_e31_b else ("include", None),
            ):
                draft_e31_c = self._sale(self.e31, date(2026, 10, 14))
                with self.assertRaisesRegex(ValidationError, "in progress"):
                    orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e31_c)
                annul_wiz = (
                    self.env["l10n_do_fiscal.ncf.annulment"]
                    .with_user(self.manager)
                    .with_context(active_model="account.move", active_id=orig_1.id)
                    .create({"annulled_on": date(2026, 10, 12), "annulment_reason": "04"})
                )
                with self.assertRaisesRegex(UserError, "in flight or accepted"):
                    annul_wiz.action_annul()
                self.assertFalse(orig_1.l10n_do_fiscal_ncf_number_id.void_move_id)
                with self.assertRaisesRegex(UserError, "in flight or accepted"):
                    orig_1.l10n_do_fiscal_ncf_number_id.with_user(self.manager)._l10n_do_fiscal_annul(
                        date(2026, 10, 12), "04"
                    )

            # Posted excluded replacement allows re-registration.
            with patch.object(
                type(draft_e31_b),
                "_l10n_do_dgii_report_eligibility",
                lambda rec: ("exclude", "authority_rejected") if rec == draft_e31_b else ("include", None),
            ):
                orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(draft_e31_c)
            self.assertEqual(orig_1.l10n_do_contingency_replacement_ecf_id, draft_e31_c)
            self.assertEqual(draft_e31_c.l10n_do_contingency_origin_move_id, orig_1)

            # Superseded replacement cannot be reset to draft or posted again.
            with self.assertRaisesRegex(UserError, "superseded"):
                draft_e31_b.button_draft()

            # Linking draft_e31_c to orig_2 fails because it is already linked to orig_1.
            self._post_fake_e_move(draft_e31_c, "E310000000011")
            with self.assertRaisesRegex(ValidationError, "another contingency"):
                orig_2.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(draft_e31_c)

            # A superseded move (no longer replacement_ecf_id on orig_1) still refuses orig_2 via origin_move_id,
            # and refuses posting via action_post().
            with self.assertRaisesRegex(ValidationError, "superseded"):
                draft_e31.action_post()
            self._post_fake_e_move(draft_e31, "E310000000013")
            with self.assertRaisesRegex(ValidationError, "different contingency"):
                orig_2.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(draft_e31)

            # Accepting draft_e31_c on orig_1 succeeds, blocks re-registration, annulment, overwrite, and reset to draft.
            orig_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                draft_e31_c, accepted_on=date(2026, 10, 14)
            )
            self.assertEqual(orig_1.l10n_do_contingency_replacement_state, "accepted")
            with self.assertRaisesRegex(UserError, r"Cannot reset (?:an accepted|or cancel)"):
                draft_e31_c.button_draft()
            extra_e31 = self._sale(self.e31, date(2026, 10, 14))
            self._post_fake_e_move(extra_e31, "E310000000014")
            with self.assertRaisesRegex(ValidationError, "already has an accepted"):
                orig_1.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(extra_e31)
            with self.assertRaisesRegex(ValidationError, "already has an accepted"):
                orig_1.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(
                    self._sale(self.e31, date(2026, 10, 14))
                )
            with self.assertRaisesRegex(UserError, "already been accepted"):
                orig_1.l10n_do_fiscal_ncf_number_id.with_user(self.manager)._l10n_do_fiscal_annul(
                    date(2026, 10, 12), "04"
                )

            # Direct link sets origin_move_id when unset.
            direct_e31 = self._sale(self.e31, date(2026, 10, 14))
            self._post_fake_e_move(direct_e31, "E310000000012")
            orig_2.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                direct_e31, accepted_on=date(2026, 10, 14)
            )
            self.assertEqual(direct_e31.l10n_do_contingency_origin_move_id, orig_2)

        # After contingency window expires, electronic issuer posting does NOT link to the expired fallback window.
        with freeze_time("2026-10-28 16:00:00"):
            self.anchor.partner_id.l10n_do_dgii_electronic_issuer = True
            try:
                late_b01 = self._sale(self.b01, date(2026, 10, 12))
                late_b01.action_post()
            finally:
                self.anchor.partner_id.l10n_do_dgii_electronic_issuer = False
            self.assertFalse(late_b01.l10n_do_contingency_id)
            self.assertEqual(late_b01.l10n_do_contingency_replacement_state, "none")

    def test_contingency_offset_entry_usd_gl_1x_cancel_and_type_a_3_day_cap(self):
        # Type A (offline_ecf_72h) enforces 3-calendar-day cap on write and on action_close(exit_date=None).
        with self.assertRaisesRegex(ValidationError, "3 calendar days"):
            self.env["l10n_do_fiscal.contingency"].with_user(self.manager).create(
                {
                    "company_id": self.anchor.id,
                    "contingency_type": "offline_ecf_72h",
                    "date_start": date(2026, 11, 1),
                    "date_end": date(2026, 11, 4),
                    "authority_reference": "OFV-72H-BAD",
                }
            )
        cont_72h = (
            self.env["l10n_do_fiscal.contingency"]
            .with_user(self.manager)
            .create(
                {
                    "company_id": self.anchor.id,
                    "contingency_type": "offline_ecf_72h",
                    "date_start": date(2026, 11, 1),
                    "authority_reference": "OFV-72H-OK",
                }
            )
        )
        self.assertEqual(cont_72h.date_end, date(2026, 11, 3))
        with freeze_time("2026-11-10 16:00:00"):
            cont_72h.action_close()
        self.assertEqual(cont_72h.date_end, date(2026, 11, 3))

        # l10n_do_contingency_offset_move_id is protected on create (vals + default_) and write.
        self._authorize(self.b01, 1, 20, authorized_on="2026-01-01", valid_through="2027-12-31")
        tax_18_sale = self.env["account.chart.template"].with_company(self.anchor).ref("tax_18_sale")
        usd = self.env.ref("base.USD")
        usd.active = True
        with freeze_time("2026-10-12 16:00:00"):
            self.env["l10n_do_fiscal.contingency"].with_user(self.manager).create(
                {
                    "company_id": self.anchor.id,
                    "contingency_type": "b_series_15d",
                    "date_start": date(2026, 10, 10),
                    "authority_reference": "OFV-GL-01",
                }
            )
            self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 10, 1)
            orig = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "currency_id": usd.id,
                    "invoice_currency_rate": 1 / 60.0,
                    "invoice_date": date(2026, 10, 12),
                    "l10n_latam_document_type_id": self.b01.id,
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Servicio USD", "price_unit": 100.0, "tax_ids": [Command.set(tax_18_sale.ids)]}
                        )
                    ],
                }
            )
            orig.action_post()

            dummy_offset = orig._l10n_do_fiscal_offsetting_journal(self.anchor)
            self.assertTrue(dummy_offset)
            with self.assertRaises(AccessError):
                orig.with_user(self.manager).write({"l10n_do_contingency_offset_move_id": orig.id})
            with self.assertRaises(AccessError):
                self.env["account.move"].with_user(self.manager).create(
                    {
                        "move_type": "out_invoice",
                        "company_id": self.anchor.id,
                        "partner_id": self.buyer.id,
                        "invoice_date": date(2026, 10, 12),
                        "l10n_latam_document_type_id": self.e31.id,
                        "l10n_do_contingency_offset_move_id": orig.id,
                        "invoice_line_ids": [Command.create({"name": "S", "price_unit": 100.0, "tax_ids": []})],
                    }
                )
            with self.assertRaises(AccessError):
                self.env["account.move"].with_user(self.manager).with_context(
                    default_l10n_do_contingency_offset_move_id=orig.id
                ).create(
                    {
                        "move_type": "out_invoice",
                        "company_id": self.anchor.id,
                        "partner_id": self.buyer.id,
                        "invoice_date": date(2026, 10, 12),
                        "l10n_latam_document_type_id": self.e31.id,
                        "invoice_line_ids": [Command.create({"name": "S", "price_unit": 100.0, "tax_ids": []})],
                    }
                )

            tax_account_ids = set(orig.line_ids.filtered("tax_line_id").account_id.ids)

            def _balances(moves):
                lines = moves.line_ids.filtered(lambda line: line.display_type not in ("line_section", "line_note"))
                rec = sum(line.balance for line in lines if line.account_id.account_type == "asset_receivable")
                rec_cur = sum(
                    line.amount_currency for line in lines if line.account_id.account_type == "asset_receivable"
                )
                rev = sum(line.balance for line in lines if line.account_id.account_type == "income")
                tax = sum(line.balance for line in lines if line.account_id.id in tax_account_ids)
                return round(rec, 2), round(rec_cur, 2), round(rev, 2), round(tax, 2)

            expected = _balances(orig)
            self.assertEqual(expected, (7080.0, 118.0, -6000.0, -1080.0))

            # l10n_do_is_contingency_offset is protected on create (vals + default_) and write.
            with self.assertRaises(AccessError):
                self.env["account.move"].with_user(self.manager).create(
                    {
                        "move_type": "entry",
                        "company_id": self.anchor.id,
                        "journal_id": dummy_offset.id,
                        "date": date(2026, 10, 12),
                        "l10n_do_is_contingency_offset": True,
                    }
                )
            with self.assertRaises(AccessError):
                self.env["account.move"].with_user(self.manager).with_context(
                    default_l10n_do_is_contingency_offset=True
                ).create(
                    {
                        "move_type": "entry",
                        "company_id": self.anchor.id,
                        "journal_id": dummy_offset.id,
                        "date": date(2026, 10, 12),
                    }
                )
            with self.assertRaises(AccessError):
                orig.with_user(self.manager).write({"l10n_do_is_contingency_offset": True})

            repl = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "currency_id": usd.id,
                    "invoice_currency_rate": 1 / 60.0,
                    "invoice_date": date(2026, 10, 13),
                    "l10n_latam_document_type_id": self.e31.id,
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Servicio USD", "price_unit": 100.0, "tax_ids": [Command.set(tax_18_sale.ids)]}
                        )
                    ],
                }
            )
            orig.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(repl)
            # Direct write({"state": "posted"}) is refused even with spoofed context keys.
            with self.assertRaisesRegex(UserError, "standard posting action"):
                repl.with_context(
                    _l10n_do_fiscal_contingency_state_transition=True,
                    l10n_do_fiscal_contingency_internal=True,
                ).write({"state": "posted"})
            self.assertEqual(repl.state, "draft")
            self.assertEqual(_balances((orig | repl).filtered(lambda m: m.state == "posted")), expected)
            self.assertFalse(repl.l10n_do_contingency_offset_move_id)
            with patch.object(type(repl), "_l10n_do_fiscal_e_document_types", lambda rec: self.e31):
                repl.write({"l10n_latam_document_number": "E310000000077"})
                repl.action_post()

            offset = repl.l10n_do_contingency_offset_move_id
            self.assertTrue(offset)
            self.assertTrue(offset.l10n_do_is_contingency_offset)
            self.assertEqual(offset.state, "posted")
            self.assertEqual(repl.payment_state, "paid")
            self.assertEqual(_balances(orig | repl | offset), expected)

            # Offset entry is protected across all 5 entrypoints, plus lines and reconciliations.
            self.assertFalse(offset.show_reset_to_draft_button)
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                offset.button_draft()
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                offset.button_cancel()
            for bad_vals in (
                {"state": "draft"},
                {"state": "cancel"},
                {"date": date(2026, 10, 14)},
                {"partner_id": self.vendor.id},
                {"currency_id": self.env.ref("base.DOP").id},
                {"line_ids": [Command.clear()]},
            ):
                with self.subTest(bad_vals=bad_vals), self.assertRaisesRegex(UserError, "contingency replacement"):
                    offset.write(bad_vals)
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                offset._reverse_moves(cancel=True)
            with self.assertRaises(UserError):
                offset.unlink()

            expense_account = self.env["account.account"].search(
                [("company_ids", "in", self.anchor.id), ("account_type", "=", "expense")], limit=1
            )
            self.assertTrue(expense_account)
            for user_env in (
                lambda rec: rec.with_user(self.manager),
                lambda rec: rec.with_user(self.manager).with_context(l10n_do_fiscal_contingency_offset_internal=True),
            ):
                with self.assertRaisesRegex(UserError, "contingency replacement"):
                    user_env(offset.line_ids[:1]).write({"account_id": expense_account.id})
                with self.assertRaisesRegex(UserError, "contingency replacement"):
                    user_env(self.env["account.move.line"]).create(
                        {
                            "move_id": offset.id,
                            "account_id": expense_account.id,
                            "name": "Extra",
                            "debit": 0.0,
                            "credit": 0.0,
                        }
                    )
                with self.assertRaisesRegex(UserError, "contingency replacement"):
                    user_env(offset.line_ids).remove_move_reconcile()
            with self.assertRaises(UserError):
                offset.with_user(self.manager).line_ids[:1].unlink()
            with self.assertRaises(UserError):
                offset.with_user(self.manager).with_context(l10n_do_fiscal_contingency_offset_internal=True).line_ids[
                    :1
                ].unlink()
            self.assertEqual(_balances(orig | repl | offset), expected)
            self.assertEqual(repl.amount_residual, 0.0)

            # Direct state writes (including spoofed context with a posted offset) are blocked on replacements.
            for bad_state in ("draft", "cancel"):
                with self.assertRaisesRegex(UserError, "document actions"):
                    repl.write({"state": bad_state})
                with self.assertRaisesRegex(UserError, "offsetting entry is still posted"):
                    repl.with_context(_l10n_do_fiscal_contingency_state_transition=True).write({"state": bad_state})
            self.assertEqual(repl.state, "posted")
            self.assertEqual(offset.state, "posted")

            # Cancelling a pending replacement unreconciles, cancels the offset, and clears the link,
            # while the retired offset remains durably flagged and protected.
            repl.button_cancel()
            self.assertEqual(offset.state, "cancel")
            self.assertFalse(repl.l10n_do_contingency_offset_move_id)
            self.assertTrue(offset.l10n_do_is_contingency_offset)
            self.assertEqual(_balances((orig | repl | offset).filtered(lambda m: m.state == "posted")), expected)

            # Direct write({"state": "posted"}) is refused for a cancelled linked replacement too.
            with self.assertRaisesRegex(UserError, "standard posting action"):
                repl.with_context(
                    _l10n_do_fiscal_contingency_state_transition=True,
                    l10n_do_fiscal_contingency_internal=True,
                ).write({"state": "posted"})
            self.assertEqual(repl.state, "cancel")

            # Successor replacement posts and accepts with its own offset; retired offset stays locked down.
            repl_2 = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "currency_id": usd.id,
                    "invoice_currency_rate": 1 / 60.0,
                    "invoice_date": date(2026, 10, 14),
                    "l10n_latam_document_type_id": self.e31.id,
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Servicio USD", "price_unit": 100.0, "tax_ids": [Command.set(tax_18_sale.ids)]}
                        )
                    ],
                }
            )
            orig.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(repl_2)
            self._post_fake_e_move(repl_2, "E310000000090")
            orig.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                repl_2, accepted_on=date(2026, 10, 14)
            )
            offset_2 = repl_2.l10n_do_contingency_offset_move_id
            self.assertTrue(offset_2)
            self.assertTrue(offset_2.l10n_do_is_contingency_offset)
            self.assertEqual(_balances(orig | repl_2 | offset_2), expected)

            retired_mgr = offset.with_user(self.manager)
            self.assertFalse(retired_mgr.show_reset_to_draft_button)
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                retired_mgr.button_draft()
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                retired_mgr.action_post()
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                retired_mgr.write({"state": "draft"})
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                retired_mgr.write({"state": "posted"})
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                retired_mgr.line_ids[:1].write({"account_id": expense_account.id})
            with self.assertRaisesRegex(UserError, "contingency replacement"):
                retired_mgr.unlink()
            self.assertEqual(
                _balances((orig | repl | offset | repl_2 | offset_2).filtered(lambda m: m.state == "posted")), expected
            )

            # Already-posted direct link creates offset (1x GL, 0 residual) and refuses payments/lock dates.
            orig_2 = self._sale(self.b01, date(2026, 10, 12))
            orig_2.action_post()
            expected_2 = _balances(orig_2)
            posted_direct = self._sale(self.e31, date(2026, 10, 13))
            self._post_fake_e_move(posted_direct, "E310000000078")
            self.assertFalse(posted_direct.l10n_do_contingency_offset_move_id)
            orig_2.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                posted_direct, accepted_on=date(2026, 10, 14)
            )
            direct_offset = posted_direct.l10n_do_contingency_offset_move_id
            self.assertTrue(direct_offset)
            self.assertEqual(direct_offset.state, "posted")
            self.assertEqual(posted_direct.payment_state, "paid")
            self.assertEqual(_balances(orig_2 | posted_direct | direct_offset), expected_2)

            # Refuse linking an already-posted replacement that has an external payment reconciliation.
            orig_3 = self._sale(self.b01, date(2026, 10, 12))
            orig_3.action_post()
            paid_e31 = self._sale(self.e31, date(2026, 10, 13))
            self._post_fake_e_move(paid_e31, "E310000000079")
            bank_journal = self.env["account.journal"].search(
                [("company_id", "=", self.anchor.id), ("type", "=", "bank")], limit=1
            )
            self.env["account.payment.register"].with_company(self.anchor).with_context(
                active_model="account.move", active_ids=paid_e31.ids
            ).create({"payment_date": date(2026, 10, 13), "journal_id": bank_journal.id})._create_payments()
            with self.assertRaisesRegex(ValidationError, "payments or reconciliations"):
                orig_3.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                    paid_e31, accepted_on=date(2026, 10, 14)
                )
            self.assertFalse(orig_3.l10n_do_contingency_replacement_ecf_id)
            self.assertFalse(paid_e31.l10n_do_contingency_origin_move_id)

            # Refuse linking an already-posted replacement in a locked period.
            locked_e31 = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 13),
                    "l10n_latam_document_type_id": self.e31.id,
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Servicio gravado", "price_unit": 100.0, "tax_ids": [Command.set(tax_18_sale.ids)]}
                        )
                    ],
                }
            )
            self._post_fake_e_move(locked_e31, "E310000000080")
            self.anchor.tax_lock_date = date(2026, 10, 31)
            try:
                with self.assertRaisesRegex(ValidationError, "locked"):
                    orig_3.with_user(self.manager)._l10n_do_fiscal_link_contingency_replacement(
                        locked_e31, accepted_on=date(2026, 10, 14)
                    )
            finally:
                self.anchor.tax_lock_date = False
            self.assertFalse(orig_3.l10n_do_contingency_replacement_ecf_id)
            self.assertFalse(locked_e31.l10n_do_contingency_origin_move_id)

            # Superseded replacement cannot be re-registered even after its successor is cancelled and unlinked.
            orig_4 = self._sale(self.b01, date(2026, 10, 12))
            orig_4.action_post()
            rep_a = self._sale(self.e31, date(2026, 10, 13))
            orig_4.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(rep_a)
            self._post_fake_e_move(rep_a, "E310000000081")
            with patch.object(
                type(rep_a),
                "_l10n_do_dgii_report_eligibility",
                lambda rec: ("exclude", "authority_rejected") if rec == rep_a else ("include", None),
            ):
                rep_b = self._sale(self.e31, date(2026, 10, 14))
                orig_4.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(rep_b)
            rep_b.button_cancel()
            rep_b.unlink()
            orig_4.invalidate_recordset(["l10n_do_contingency_replacement_ecf_id"])
            with self.assertRaisesRegex(ValidationError, "superseded"):
                orig_4.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(rep_a)
            rep_c = self._sale(self.e31, date(2026, 10, 15))
            orig_4.with_user(self.manager)._l10n_do_fiscal_register_pending_contingency_replacement(rep_c)
            self.assertEqual(orig_4.l10n_do_contingency_replacement_ecf_id, rep_c)
            self.assertEqual(rep_c.l10n_do_contingency_origin_move_id, orig_4)

            # Accepted replacement rejects direct state writes to draft or cancel.
            with self.assertRaisesRegex(UserError, "document actions"):
                posted_direct.write({"state": "draft"})
            with self.assertRaisesRegex(UserError, "document actions"):
                posted_direct.write({"state": "cancel"})
            with self.assertRaisesRegex(UserError, "Cannot reset or cancel"):
                posted_direct.with_context(_l10n_do_fiscal_contingency_state_transition=True).write({"state": "draft"})
            with self.assertRaisesRegex(UserError, "Cannot reset or cancel"):
                posted_direct.with_context(_l10n_do_fiscal_contingency_state_transition=True).write({"state": "cancel"})

    def test_post_guards_rst_b11_e41_zero_total_and_origin_prefixes(self):
        chart = self.env["account.chart.template"].with_company(self.anchor)
        tax_18 = chart.ref("tax_18_purch")
        tax_18_serv = chart.ref("tax_18_purch_serv")
        ret_30 = chart.ref("ret_30_tax_moral")
        ret_nonformal = chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or chart.ref(
            "ret_75_tax_nonformal"
        )
        b02 = self.env.ref("l10n_do_fiscal.b02_ncf")
        b11 = self.env.ref("l10n_do_fiscal.b11_ncf")
        e34 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E34")], limit=1
        )
        e41 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E41")], limit=1
        )

        # F8: Zero-total bills and invoices are refused at posting.
        zero_bill = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": self.vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b01.id,
                    "l10n_latam_document_number": "B0100008001",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [Command.create({"name": "Zero", "price_unit": 0.0, "tax_ids": []})],
                }
            )
        )
        with self.assertRaisesRegex(UserError, "zero total"):
            zero_bill.action_post()

        # F4: Disallowed external origin prefixes refused on purchases, allowed on sales credit notes.
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env["account.move"].with_company(self.anchor).create(
                {
                    "move_type": "in_refund",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": self.vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b04.id,
                    "l10n_latam_document_number": "B0400008001",
                    "l10n_do_external_origin_ncf": "B0200000001",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [Command.create({"name": "Note", "price_unit": 100.0, "tax_ids": []})],
                }
            )
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env["account.move"].with_company(self.anchor).create(
                {
                    "move_type": "in_refund",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": self.vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": e34.id,
                    "l10n_latam_document_number": "E340000008001",
                    "l10n_do_external_origin_ncf": "E320000000001",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [Command.create({"name": "Note", "price_unit": 100.0, "tax_ids": []})],
                }
            )
        sale_cn = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "out_refund",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": e34.id,
                    "l10n_do_external_origin_ncf": "E320000000001",
                    "invoice_line_ids": [Command.create({"name": "Refund", "price_unit": 100.0, "tax_ids": []})],
                }
            )
        )
        self.assertEqual(sale_cn.l10n_do_external_origin_ncf, "E320000000001")
        sale_b04 = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "out_refund",
                    "company_id": self.anchor.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b04.id,
                    "l10n_do_external_origin_ncf": "B0200000001",
                    "invoice_line_ids": [Command.create({"name": "Refund", "price_unit": 100.0, "tax_ids": []})],
                }
            )
        )
        self.assertEqual(sale_b04.l10n_do_external_origin_ncf, "B0200000001")
        self.assertTrue(b02)

        # F1: RST supplier bill with ITBIS requires 100% ITBIS withholding on every taxable line.
        rst_vendor = self.env["res.partner"].create(
            {
                "name": "Proveedor RST Guard SRL",
                "country_id": self.env.ref("base.do").id,
                "vat": VENDOR_RNC,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )
        rst_30 = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": rst_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b01.id,
                    "l10n_latam_document_number": "B0100008011",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Svc", "price_unit": 1000.0, "tax_ids": [Command.set((tax_18_serv | ret_30).ids)]}
                        )
                    ],
                }
            )
        )
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            rst_30.action_post()

        rst_partial_lines = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": rst_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b01.id,
                    "l10n_latam_document_number": "B0100008012",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Line 1",
                                "price_unit": 500.0,
                                "tax_ids": [Command.set((tax_18 | ret_nonformal).ids)],
                            }
                        ),
                        Command.create({"name": "Line 2", "price_unit": 500.0, "tax_ids": [Command.set(tax_18.ids)]}),
                    ],
                }
            )
        )
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            rst_partial_lines.action_post()

        rst_ok = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": rst_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b01.id,
                    "l10n_latam_document_number": "B0100008013",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Line 1",
                                "price_unit": 500.0,
                                "tax_ids": [Command.set((tax_18 | ret_nonformal).ids)],
                            }
                        )
                    ],
                }
            )
        )
        rst_ok.action_post()
        self.assertEqual(rst_ok.state, "posted")

        # F2: Taxable B11 and E41 require 100% ITBIS withholding; exempt B11 posts cleanly.
        self._authorize(b11, 1, 10, authorized_on="2026-01-01", valid_through="2027-12-31")
        informal_vendor = self.env["res.partner"].create(
            {
                "name": "Suplidor Informal Guard",
                "country_id": self.env.ref("base.do").id,
                "vat": "00112345673",
            }
        )
        b11_no_wh = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": informal_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": b11.id,
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create({"name": "Item", "price_unit": 500.0, "tax_ids": [Command.set(tax_18.ids)]})
                    ],
                }
            )
        )
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            b11_no_wh.action_post()

        b11_exempt = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": informal_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": b11.id,
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [Command.create({"name": "Exempt", "price_unit": 500.0, "tax_ids": []})],
                }
            )
        )
        b11_exempt.action_post()
        self.assertEqual(b11_exempt.state, "posted")

        e41_no_wh = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": self.vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": e41.id,
                    "l10n_latam_document_number": "E410000008022",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create({"name": "Item", "price_unit": 500.0, "tax_ids": [Command.set(tax_18.ids)]})
                    ],
                }
            )
        )
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            e41_no_wh.action_post()

        # RST buyer is exempt from the RST-supplier ITBIS withholding posting guard.
        self.anchor.partner_id.l10n_do_fiscal_tax_regime = "rst"
        rst_buyer_bill = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": rst_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b01.id,
                    "l10n_latam_document_number": "B0100008025",
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create({"name": "Goods", "price_unit": 500.0, "tax_ids": [Command.set(tax_18.ids)]})
                    ],
                }
            )
        )
        rst_buyer_bill.action_post()
        self.assertEqual(rst_buyer_bill.state, "posted")

    def test_post_guard_rejects_over_withholding_and_mixed_rates(self):
        chart = self.env["account.chart.template"].with_company(self.anchor)
        tax_18 = chart.ref("tax_18_purch")
        tax_16 = chart.ref("tax_16_purch")
        ret_18 = chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or chart.ref("ret_75_tax_nonformal")
        b11 = self.env.ref("l10n_do_fiscal.b11_ncf")
        self._authorize(b11, 1, 10, authorized_on="2026-01-01", valid_through="2027-12-31")
        informal_vendor = self.env["res.partner"].create(
            {
                "name": "Suplidor Mixto Informal",
                "country_id": self.env.ref("base.do").id,
                "vat": "00112345673",
            }
        )
        # 16% billed ITBIS with -18% withholding MUST be rejected (over-withholding).
        over_wh_bill = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": informal_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": b11.id,
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "16%", "price_unit": 1000.0, "tax_ids": [Command.set((tax_16 | ret_18).ids)]}
                        )
                    ],
                }
            )
        )
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            over_wh_bill.action_post()

        # Mixed 18% (withheld) + 16% (unwithheld) MUST be rejected.
        mixed_bad = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": informal_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": b11.id,
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "18%", "price_unit": 500.0, "tax_ids": [Command.set((tax_18 | ret_18).ids)]}
                        ),
                        Command.create({"name": "16%", "price_unit": 500.0, "tax_ids": [Command.set(tax_16.ids)]}),
                    ],
                }
            )
        )
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            mixed_bad.action_post()

        # Mixed 18% + 16% with exact matching -18% and -16% withholdings posts cleanly.
        tag_wh_100 = self.env.ref("l10n_do_fiscal.tag_tax_wh_itbis_informal_16")
        ret_16 = (
            self.env["account.tax"]
            .with_company(self.anchor)
            .create(
                {
                    "name": "Ret 100% ITBIS 16% Test",
                    "amount": -16.0,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "is_withholding_tax": True,
                    "tax_group_id": chart.ref("tax_group_ret").id,
                    "repartition_line_ids": [
                        Command.create({"repartition_type": "base", "document_type": "invoice"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "invoice",
                                "tag_ids": [Command.set([tag_wh_100.id])],
                            }
                        ),
                        Command.create({"repartition_type": "base", "document_type": "refund"}),
                        Command.create(
                            {
                                "repartition_type": "tax",
                                "document_type": "refund",
                                "tag_ids": [Command.set([tag_wh_100.id])],
                            }
                        ),
                    ],
                }
            )
        )
        mixed_ok = (
            self.env["account.move"]
            .with_company(self.anchor)
            .create(
                {
                    "move_type": "in_invoice",
                    "company_id": self.anchor.id,
                    "journal_id": self.anchor_purchase_journal.id,
                    "partner_id": informal_vendor.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": b11.id,
                    "l10n_do_purchase_type": "2",
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "18%", "price_unit": 500.0, "tax_ids": [Command.set((tax_18 | ret_18).ids)]}
                        ),
                        Command.create(
                            {"name": "16%", "price_unit": 500.0, "tax_ids": [Command.set((tax_16 | ret_16).ids)]}
                        ),
                    ],
                }
            )
        )
        mixed_ok.action_post()
        self.assertEqual(mixed_ok.state, "posted")

    def test_post_guard_supports_fixed_amount_itbis_withholding(self):
        chart = self.env["account.chart.template"].with_company(self.anchor)
        tax_18 = chart.ref("tax_18_purch")
        ret_18 = chart.ref("ret_100_tax_nonformal", raise_if_not_found=False) or chart.ref("ret_75_tax_nonformal")
        ret_tax_line = ret_18.invoice_repartition_line_ids.filtered(lambda r: r.repartition_type == "tax")[:1]
        ret_account = ret_tax_line.account_id
        ret_tags = ret_tax_line.tag_ids
        rst_vendor = self.env["res.partner"].create(
            {
                "name": "Suplidor RST Fijo SRL",
                "vat": "131793916",
                "country_id": self.env.ref("base.do").id,
                "is_company": True,
                "l10n_do_fiscal_tax_regime": "rst",
            }
        )

        def _make_fixed_wh(name, amount):
            return (
                self.env["account.tax"]
                .with_company(self.anchor)
                .create(
                    {
                        "name": name,
                        "amount": amount,
                        "amount_type": "fixed",
                        "type_tax_use": "purchase",
                        "is_withholding_tax": True,
                        "tax_group_id": chart.ref("tax_group_ret").id,
                        "repartition_line_ids": [
                            Command.create({"repartition_type": "base", "document_type": "invoice"}),
                            Command.create(
                                {
                                    "repartition_type": "tax",
                                    "document_type": "invoice",
                                    "account_id": ret_account.id,
                                    "tag_ids": [Command.set(ret_tags.ids)],
                                }
                            ),
                            Command.create({"repartition_type": "base", "document_type": "refund"}),
                            Command.create(
                                {
                                    "repartition_type": "tax",
                                    "document_type": "refund",
                                    "account_id": ret_account.id,
                                    "tag_ids": [Command.set(ret_tags.ids)],
                                }
                            ),
                        ],
                    }
                )
            )

        def _make_bill(ncf, wh_tax):
            return (
                self.env["account.move"]
                .with_company(self.anchor)
                .create(
                    {
                        "move_type": "in_invoice",
                        "company_id": self.anchor.id,
                        "journal_id": self.anchor_purchase_journal.id,
                        "partner_id": rst_vendor.id,
                        "invoice_date": date(2026, 10, 15),
                        "l10n_latam_document_type_id": self.b01.id,
                        "l10n_latam_document_number": ncf,
                        "l10n_do_purchase_type": "2",
                        "invoice_line_ids": [
                            Command.create(
                                {
                                    "name": "Fixed WH Item",
                                    "price_unit": 1000.0,
                                    "tax_ids": [Command.set((tax_18 | wh_tax).ids)],
                                }
                            )
                        ],
                    }
                )
            )

        wh_exact = _make_fixed_wh("Ret Fixed 180", -180.0)
        wh_over = _make_fixed_wh("Ret Fixed 200", -200.0)
        wh_under = _make_fixed_wh("Ret Fixed 150", -150.0)

        bill_ok = _make_bill("B0100009001", wh_exact)
        bill_ok.action_post()
        self.assertEqual(bill_ok.state, "posted")

        bill_over = _make_bill("B0100009002", wh_over)
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            bill_over.action_post()

        bill_under = _make_bill("B0100009003", wh_under)
        with self.assertRaisesRegex(UserError, "100% ITBIS withholding"):
            bill_under.action_post()
