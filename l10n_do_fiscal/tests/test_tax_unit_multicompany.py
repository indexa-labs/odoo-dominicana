"""Tests for Phase 1 Tax-Unit multi-company NCF sharing, extended B-series, contingency log, and UX helpers."""

from datetime import date

from freezegun import freeze_time
from odoo import Command, fields
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

ANCHOR_RNC = "131793916"
SUBSIDIARY_RNC = "101850043"
BUYER_RNC = "131000002"


@tagged("post_install", "-at_install")
@freeze_time("2026-10-15 16:00:00")
class TaxUnitMultiCompanyAndContingencyTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        do = cls.env.ref("base.do")
        dop = cls.env.ref("base.DOP")

        cls.anchor = cls.env["res.company"].create(
            {"name": "Grupo Anchor SRL", "country_id": do.id, "currency_id": dop.id, "vat": ANCHOR_RNC}
        )
        cls.branch_1 = cls.env["res.company"].create(
            {"name": "Sucursal Este", "parent_id": cls.anchor.id, "country_id": do.id, "currency_id": dop.id}
        )
        cls.branch_2 = cls.env["res.company"].create(
            {"name": "Sucursal Oeste", "parent_id": cls.anchor.id, "country_id": do.id, "currency_id": dop.id}
        )
        cls.subsidiary = cls.env["res.company"].create(
            {
                "name": "Filial Independiente SRL",
                "parent_id": cls.anchor.id,
                "country_id": do.id,
                "currency_id": dop.id,
                "vat": SUBSIDIARY_RNC,
            }
        )
        cls.us_company = cls.env["res.company"].create(
            {
                "name": "US Affiliate LLC",
                "country_id": cls.env.ref("base.us").id,
                "currency_id": cls.env.ref("base.USD").id,
            }
        )
        all_companies = cls.anchor | cls.branch_1 | cls.branch_2 | cls.subsidiary | cls.us_company
        cls.env.user.company_ids |= all_companies
        cls.env["account.chart.template"].try_loading("do", cls.anchor, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=all_companies.ids))
        cls.anchor = cls.anchor.with_env(cls.env)
        cls.branch_1 = cls.branch_1.with_env(cls.env)
        cls.branch_2 = cls.branch_2.with_env(cls.env)
        cls.subsidiary = cls.subsidiary.with_env(cls.env)
        cls.us_company = cls.us_company.with_env(cls.env)
        cls.sub_sale_journal = cls.env["account.journal"].create(
            {
                "name": "Subsidiary Sales",
                "code": "SUBS",
                "type": "sale",
                "company_id": cls.subsidiary.id,
                "l10n_latam_use_documents": True,
            }
        )

        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.buyer = cls.env["res.partner"].create({"name": "Cliente Corporativo", "vat": BUYER_RNC})
        cls.service = cls.env["product.product"].create({"name": "Consultoría", "type": "service"})
        cls.manager = new_test_user(
            cls.env,
            login="tu_manager",
            groups="account.group_account_manager",
            company_id=cls.anchor.id,
            company_ids=[Command.set((cls.anchor | cls.branch_1 | cls.branch_2).ids)],
        )
        cls.billing_clerk = new_test_user(
            cls.env,
            login="tu_clerk",
            groups="account.group_account_invoice",
            company_id=cls.branch_1.id,
            company_ids=[Command.set((cls.anchor | cls.branch_1).ids)],
        )
        cls.branch_only_clerk = new_test_user(
            cls.env,
            login="tu_branch_only_clerk",
            groups="account.group_account_invoice",
            company_id=cls.branch_1.id,
            company_ids=[Command.set(cls.branch_1.ids)],
        )
        cls.branch_only_manager = new_test_user(
            cls.env,
            login="tu_branch_only_manager",
            groups="account.group_account_manager",
            company_id=cls.branch_1.id,
            company_ids=[Command.set(cls.branch_1.ids)],
        )

    def _authorize(self, company, document_type, start, end, valid_through="2027-12-31"):
        auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": company.id,
                "document_type_id": document_type.id,
                "sequence_start": start,
                "sequence_end": end,
                "authorized_on": "2026-01-01",
                "valid_through": valid_through,
                "authority_reference": f"DGII-{document_type.doc_code_prefix}-{start}",
                "evidence_file": BinaryBytes(b"%PDF-1.4", filename="dgii.pdf"),
            }
        )
        auth.action_activate()
        return auth

    def _as_manager(self, records):
        return records.with_user(self.manager).with_context(
            allowed_company_ids=(self.anchor | self.branch_1 | self.branch_2).ids
        )

    def _as_clerk(self, records):
        return records.with_user(self.billing_clerk).with_context(allowed_company_ids=(self.anchor | self.branch_1).ids)

    def _invoice(self, company, document_type=None, invoice_date=date(2026, 10, 15)):
        vals = {
            "move_type": "out_invoice",
            "partner_id": self.buyer.id,
            "invoice_date": invoice_date,
            "l10n_latam_document_type_id": (document_type or self.b01).id,
            "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 1000})],
        }
        if company == self.subsidiary:
            vals["journal_id"] = self.sub_sale_journal.id
        return self.env["account.move"].with_company(company).create(vals)

    def test_branches_share_anchor_ncf_pool_sequentially_while_subsidiary_and_us_stay_isolated(self):
        self.assertEqual(self.branch_1._l10n_do_tax_unit_company(), self.anchor)
        self.assertEqual(self.branch_2._l10n_do_tax_unit_company(), self.anchor)
        self.assertEqual(self.subsidiary._l10n_do_tax_unit_company(), self.subsidiary)

        # Creating an authorization on a branch normalizes ownership to the Tax-Unit Anchor.
        auth = self._authorize(self.branch_1, self.b01, 1, 50)
        self.assertEqual(auth.company_id, self.anchor)
        self.assertEqual(auth.issuer_rnc, ANCHOR_RNC)

        inv_a = self._invoice(self.anchor)
        inv_b1 = self._invoice(self.branch_1)
        inv_b2 = self._invoice(self.branch_2)
        (inv_a | inv_b1 | inv_b2).action_post()

        self.assertEqual(
            [inv_a._l10n_do_get_ncf(), inv_b1._l10n_do_get_ncf(), inv_b2._l10n_do_get_ncf()],
            ["B0100000001", "B0100000002", "B0100000003"],
        )
        self.assertEqual(inv_b1.l10n_do_fiscal_ncf_number_id.company_id, self.branch_1)
        self.assertEqual(inv_b1.l10n_do_fiscal_ncf_number_id.authorization_id, auth)
        self.assertEqual(inv_b2.l10n_do_fiscal_ncf_number_id.company_id, self.branch_2)
        self.assertEqual(auth.next_number, 4)

        # Distinct-RNC subsidiary cannot consume Anchor's pool.
        with self.assertRaises(RedirectWarning):
            self._invoice(self.subsidiary).action_post()
        sub_auth = self._authorize(self.subsidiary, self.b01, 1, 20)
        self.assertEqual((sub_auth.company_id, sub_auth.issuer_rnc), (self.subsidiary, SUBSIDIARY_RNC))
        inv_sub = self._invoice(self.subsidiary)
        inv_sub.action_post()
        self.assertEqual(inv_sub._l10n_do_get_ncf(), "B0100000001")

        # Non-DO company cannot create DO authorizations.
        with self.assertRaises(ValidationError):
            self._authorize(self.us_company, self.b01, 1, 10)

    def test_extended_b_series_authorizations_supported(self):
        for xmlid in ("b11_ncf", "b13_ncf", "b14_ncf", "b15_ncf", "b16_ncf", "b17_ncf"):
            doc_type = self.env.ref(f"l10n_do_fiscal.{xmlid}")
            with self.assertRaises(ValidationError):
                self._authorize(self.anchor, doc_type, 1, 10, valid_through=False)
            auth = self._authorize(self.anchor, doc_type, 1, 10, valid_through="2027-12-31")
            res = self.env["l10n_do_fiscal.ncf.authorization"]._l10n_do_fiscal_reserve_next_number(
                self.branch_1, doc_type, date(2026, 10, 15)
            )
            self.assertEqual((res["authorization_id"], res["sequence_number"]), (auth.id, 1))

    def test_contingency_log_defaults_replacement_tracking_and_bounds(self):
        self._authorize(self.anchor, self.b01, 1, 50)
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 10, 1)

        # Without a contingency, post-cutover B-series issuance is refused on both Anchor and Branch.
        with self.assertRaises(RedirectWarning):
            self._invoice(self.anchor, invoice_date=date(2026, 10, 15)).action_post()
        with self.assertRaises(RedirectWarning):
            self._invoice(self.branch_1, invoice_date=date(2026, 10, 15)).action_post()

        contingency = self._as_manager(self.env["l10n_do_fiscal.contingency"]).create(
            {
                "company_id": self.branch_1.id,
                "contingency_type": "b_series_15d",
                "date_start": date(2026, 10, 10),
                "authority_reference": "OFV-CONT-2026-01",
            }
        )
        self.assertEqual(contingency.company_id, self.anchor)
        self.assertEqual(contingency.date_end, date(2026, 10, 24))
        self.assertEqual(contingency.replacement_deadline, date(2026, 11, 23))
        self.assertFalse(self._as_manager(contingency).tax_unit_access_incomplete)
        self.assertTrue(self._as_clerk(contingency).tax_unit_access_incomplete)

        # Active contingency unblocks B-series on both Anchor and Branch during [date_start, date_end].
        inv_a = self._invoice(self.anchor, invoice_date=date(2026, 10, 15))
        inv_b1 = self._invoice(self.branch_1, invoice_date=date(2026, 10, 15))
        (inv_a | inv_b1).action_post()
        self.assertEqual(contingency.pending_replacement_count, 2)
        b04 = self.env.ref("l10n_do_fiscal.b04_ncf")
        self._authorize(self.anchor, b04, 1, 10)
        cn_a = inv_a._reverse_moves([{"l10n_latam_document_type_id": b04.id, "invoice_date": date(2026, 10, 16)}])
        cn_a.action_post()
        self.assertEqual(contingency.pending_replacement_count, 3)
        action = contingency.action_view_pending_replacements()
        self.assertEqual(action["res_model"], "account.move")

        # After date_end, B-series issuance is blocked again on both Anchor and Branch.
        with freeze_time("2026-10-25 16:00:00"):
            with self.assertRaises(RedirectWarning):
                self._invoice(self.anchor, invoice_date=date(2026, 10, 25)).action_post()
            with self.assertRaises(RedirectWarning):
                self._invoice(self.branch_1, invoice_date=date(2026, 10, 25)).action_post()

        with self.assertRaises(AccessError):
            self._as_clerk(contingency).action_close()
        self._as_manager(contingency).action_close()
        self.assertEqual(contingency.state, "closed")
        self._as_manager(contingency).action_reopen()
        self.assertEqual(contingency.state, "active")

        with self.assertRaises(ValidationError):
            self.env["l10n_do_fiscal.contingency"].create(
                {
                    "company_id": self.anchor.id,
                    "contingency_type": "b_series_15d",
                    "date_start": date(2026, 10, 1),
                    "date_end": date(2026, 10, 20),
                    "authority_reference": "OFV-TOO-LONG",
                }
            )

    def test_quick_paste_parses_ofv_ncf_range_and_lock_exception_and_parent_hard_lock(self):
        # Unknown B-series prefix does not populate document_type_id or sequence bounds (Blocker 3).
        with Form(self.env["l10n_do_fiscal.ncf.authorization"].with_company(self.anchor)) as form:
            form.quick_paste = "B9900000001 - B9900000010"
            self.assertFalse(form.document_type_id)
            self.assertEqual((form.sequence_start, form.sequence_end), (0, 0))
            form.quick_paste = "B0100000010 - B0100000050"
            self.assertEqual(form.document_type_id, self.b01)
            self.assertEqual((form.sequence_start, form.sequence_end, form.starting_number), (10, 50, 10))
            form.authorized_on = "2026-01-01"
        auth = form.record
        auth.action_activate()

        inv = self._invoice(self.branch_1, invoice_date=date(2026, 10, 10))
        inv2 = self._invoice(self.branch_1, invoice_date=date(2026, 10, 10))
        (inv | inv2).action_post()

        # Soft fiscalyear_lock_date can be bypassed with a valid account.lock_exception (Opus v3 #1).
        self.anchor.fiscalyear_lock_date = date(2026, 10, 12)
        self.env["account.lock_exception"].sudo().create(
            {
                "company_id": self.anchor.id,
                "user_id": self.manager.id,
                "lock_date_field": "fiscalyear_lock_date",
                "lock_date": date(2026, 9, 30),
                "end_datetime": "2099-12-31 23:59:59",
                "reason": "Approved 608 void",
            }
        )
        self.env.invalidate_all()
        # Open-credit warning flag reflects payment_state on the void wizard.
        wizard = self._as_manager(self.env["l10n_do_fiscal.ncf.annulment"]).create(
            {"mode": "invoice", "move_id": inv.id, "annulled_on": date(2026, 10, 11), "annulment_reason": "04"}
        )
        self.assertFalse(wizard.has_open_credit_note)
        wizard.action_annul()
        self.assertEqual(inv.l10n_do_fiscal_ncf_number_id.state, "annulled")

        # Parent hard_lock_date blocks voiding on branch_1 (tested last since hard_lock_date cannot be cleared).
        self.anchor.hard_lock_date = date(2026, 10, 12)
        with self.assertRaisesRegex(UserError, "locked"):
            self._as_manager(self.env["l10n_do_fiscal.ncf.annulment"]).create(
                {"mode": "invoice", "move_id": inv2.id, "annulled_on": date(2026, 10, 11), "annulment_reason": "04"}
            ).action_annul()

    def test_branch_only_users_post_b_series_read_policy_and_cannot_edit_anchor_policy(self):
        # B4 + B5: branch-only clerk and manager without Anchor in allowed_company_ids.
        self._authorize(self.anchor, self.b01, 1, 50)
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 12, 1)
        self.anchor.l10n_do_fiscal_tax_regime = "ordinary"

        clerk_env = self.env(user=self.branch_only_clerk, context={"allowed_company_ids": self.branch_1.ids})
        draft = clerk_env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.buyer.id,
                "invoice_date": date(2026, 10, 15),
                "l10n_latam_document_type_id": self.b01.id,
                "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 1000})],
            }
        )
        # Computing alerts and posting on branch_1 succeed with zero AccessError.
        self.assertIsInstance(draft.alerts, dict)
        draft.action_post()
        self.assertEqual(draft._l10n_do_get_ncf(), "B0100000001")

        # B4: branch-only manager reads effective policy on branch_1 cleanly.
        mgr_env = self.env(user=self.branch_only_manager, context={"allowed_company_ids": self.branch_1.ids})
        with Form(mgr_env["res.company"].browse(self.branch_1.id)) as form:
            self.assertEqual(fields.Date.to_date(form.l10n_do_effective_ecf_only_from), date(2026, 12, 1))
            self.assertEqual(form.l10n_do_tax_unit_name, self.anchor.name)
            self.assertEqual(form.l10n_do_effective_tax_regime, "ordinary")

        # B5: branch-only manager sees can_edit_policy=False and cannot save Anchor policy.
        wizard = mgr_env["l10n_do_fiscal.ecf.contingency"].create({"company_id": self.branch_1.id})
        self.assertFalse(wizard.can_edit_policy)
        self.assertEqual(wizard.tax_unit_anchor_name, self.anchor.name)
        with self.assertRaises(AccessError):
            wizard.action_save()
        self.assertEqual(self.anchor.l10n_do_fiscal_ecf_only_from, date(2026, 12, 1))

    def test_contingency_lifecycle_b1_s2_s3_s4(self):
        self._authorize(self.anchor, self.b01, 1, 50)
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 10, 1)

        # B1: record contingency via wizard -> close it -> both Anchor and Branch refuse B-series.
        wizard = self._as_manager(self.env["l10n_do_fiscal.ecf.contingency"]).create(
            {
                "company_id": self.anchor.id,
                "ecf_only_from": date(2026, 10, 1),
                "contingency_start": date(2026, 10, 10),
                "contingency_reference": "OFV-WIZ-OCT",
            }
        )
        wizard.action_save()
        oct_row = self.env["l10n_do_fiscal.contingency"].search(
            [("company_id", "=", self.anchor.id), ("authority_reference", "=", "OFV-WIZ-OCT")], limit=1
        )
        self.assertTrue(oct_row)

        # S4: write(company_id=branch_1) normalizes back to anchor.
        self._as_manager(oct_row).write({"company_id": self.branch_1.id})
        self.assertEqual(oct_row.company_id, self.anchor)

        # S3: a future active contingency (Jan 10) does NOT hide the currently active Oct window.
        future_row = self._as_manager(self.env["l10n_do_fiscal.contingency"]).create(
            {
                "company_id": self.anchor.id,
                "contingency_type": "b_series_15d",
                "date_start": date(2027, 1, 10),
                "authority_reference": "OFV-FUTURE-JAN",
            }
        )
        inv = self._invoice(self.branch_1, invoice_date=date(2026, 10, 15))
        inv.action_post()
        self.assertEqual(inv._l10n_do_get_ncf(), "B0100000001")

        # S4: deleting a contingency with issued numbers is refused; deleting one with 0 numbers succeeds.
        with self.assertRaisesRegex(UserError, "Close it instead"):
            oct_row.unlink()
        future_row.unlink()

        # B1: closing oct_row blocks B-series on both Anchor and Branch.
        self._as_manager(oct_row).action_close()
        with self.assertRaises(RedirectWarning):
            self._invoice(self.anchor, invoice_date=date(2026, 10, 15)).action_post()
        with self.assertRaises(RedirectWarning):
            self._invoice(self.branch_1, invoice_date=date(2026, 10, 15)).action_post()

        # B1: deleting a contingency with 0 issued numbers also blocks B-series.
        empty_row = self._as_manager(self.env["l10n_do_fiscal.contingency"]).create(
            {
                "company_id": self.anchor.id,
                "contingency_type": "b_series_15d",
                "date_start": date(2026, 10, 20),
                "authority_reference": "OFV-EMPTY",
            }
        )
        with freeze_time("2026-10-20 16:00:00"):
            self.assertFalse(self.anchor._l10n_do_fiscal_b_series_refusal(date(2026, 10, 20)))
            empty_row.unlink()
            self.assertTrue(self.anchor._l10n_do_fiscal_b_series_refusal(date(2026, 10, 20)))

        # S2: wizard after an ended active November contingency creates a new December row without modifying November.
        nov_row = self._as_manager(self.env["l10n_do_fiscal.contingency"]).create(
            {
                "company_id": self.anchor.id,
                "contingency_type": "b_series_15d",
                "date_start": date(2026, 11, 1),
                "authority_reference": "OFV-NOV",
            }
        )
        with freeze_time("2026-12-05 16:00:00"):
            dec_wizard = self._as_manager(self.env["l10n_do_fiscal.ecf.contingency"]).create(
                {
                    "company_id": self.anchor.id,
                    "ecf_only_from": date(2026, 10, 1),
                    "contingency_start": date(2026, 12, 1),
                    "contingency_reference": "OFV-DEC",
                }
            )
            dec_wizard.action_save()
        self.assertEqual((nov_row.date_start, nov_row.authority_reference), (date(2026, 11, 1), "OFV-NOV"))
        self.assertTrue(
            self.env["l10n_do_fiscal.contingency"].search(
                [("company_id", "=", self.anchor.id), ("authority_reference", "=", "OFV-DEC")], limit=1
            )
        )

    def test_branch_with_same_rnc_as_anchor_shares_tax_unit_s5(self):
        same_rnc_branch = self.env["res.company"].create(
            {
                "name": "Sucursal Mismo RNC",
                "parent_id": self.anchor.id,
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.env.ref("base.DOP").id,
                "vat": ANCHOR_RNC,
            }
        )
        self.env.user.company_ids |= same_rnc_branch
        branch_env = self.env(
            context=dict(
                self.env.context,
                allowed_company_ids=[*self.env.context.get("allowed_company_ids", []), same_rnc_branch.id],
            )
        )
        same_rnc_branch = same_rnc_branch.with_env(branch_env)
        self.buyer.with_company(same_rnc_branch).property_account_receivable_id = self.buyer.with_company(
            self.anchor
        ).property_account_receivable_id
        self.assertEqual(same_rnc_branch._l10n_do_tax_unit_company(), self.anchor)
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 11, 1)
        self.assertEqual(same_rnc_branch._l10n_do_fiscal_ecf_only_date(), date(2026, 11, 1))
        self._authorize(self.anchor, self.b01, 1, 50)
        inv = (
            branch_env["account.move"]
            .with_company(same_rnc_branch)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 15),
                    "l10n_latam_document_type_id": self.b01.id,
                    "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 1000})],
                }
            )
        )
        inv.action_post()
        self.assertEqual(inv._l10n_do_get_ncf(), "B0100000001")

    def test_end_to_end_b11_b13_b17_bills_and_b14_b15_b16_sales_s6(self):
        b11 = self.env.ref("l10n_do_fiscal.b11_ncf")
        b13 = self.env.ref("l10n_do_fiscal.b13_ncf")
        b14 = self.env.ref("l10n_do_fiscal.b14_ncf")
        b15 = self.env.ref("l10n_do_fiscal.b15_ncf")
        b16 = self.env.ref("l10n_do_fiscal.b16_ncf")
        b17 = self.env.ref("l10n_do_fiscal.b17_ncf")
        for doc_type in (b11, b13, b14, b15, b16, b17):
            self._authorize(self.anchor, doc_type, 1, 20)

        # Vendor bills with B11, B13, B17 (no manual document number typed -> auto-numbered).
        informal_vendor = self.env["res.partner"].create(
            {"name": "Proveedor Informal", "vat": "00112345673", "country_id": self.env.ref("base.do").id}
        )
        foreign_vendor = self.env["res.partner"].create(
            {"name": "Cloud Vendor Inc", "vat": "US-998877", "country_id": self.env.ref("base.us").id}
        )
        for doc_type, vendor, expected in (
            (b11, informal_vendor, "B1100000001"),
            (b13, informal_vendor, "B1300000001"),
            (b17, foreign_vendor, "B1700000001"),
        ):
            bill = (
                self.env["account.move"]
                .with_company(self.anchor)
                .create(
                    {
                        "move_type": "in_invoice",
                        "partner_id": vendor.id,
                        "invoice_date": date(2026, 10, 15),
                        "l10n_latam_document_type_id": doc_type.id,
                        "l10n_do_purchase_type": "2",
                        "invoice_line_ids": [
                            Command.create({"product_id": self.service.id, "price_unit": 500, "tax_ids": []})
                        ],
                    }
                )
            )
            bill.action_post()
            self.assertEqual(bill._l10n_do_get_ncf(), expected)

        # Negative buyer/supplier identity enforcement for external/API B11 and B17 creation.
        no_rnc_vendor = self.env["res.partner"].create({"name": "Sin RNC", "country_id": self.env.ref("base.do").id})
        for doc_type, vendor, expected_err in (
            (b11, no_rnc_vendor, "valid Dominican RNC or cédula"),
            (b17, informal_vendor, "foreign supplier"),
        ):
            bad_bill = (
                self.env["account.move"]
                .with_company(self.anchor)
                .create(
                    {
                        "move_type": "in_invoice",
                        "partner_id": vendor.id,
                        "invoice_date": date(2026, 10, 15),
                        "l10n_latam_document_type_id": doc_type.id,
                        "l10n_do_purchase_type": "2",
                        "invoice_line_ids": [
                            Command.create({"product_id": self.service.id, "price_unit": 100, "tax_ids": []})
                        ],
                    }
                )
            )
            with self.assertRaisesRegex(UserError, expected_err):
                bad_bill.action_post()

        # Sales invoices with B14, B15, B16 -> auto-numbered.
        special_buyer = self.env["res.partner"].create(
            {
                "name": "Zona Franca SRL",
                "vat": BUYER_RNC,
                "country_id": self.env.ref("base.do").id,
                "l10n_do_buyer_identity": "special_regime",
            }
        )
        gov_buyer = self.env["res.partner"].create(
            {
                "name": "Ministerio Público",
                "vat": BUYER_RNC,
                "country_id": self.env.ref("base.do").id,
                "l10n_do_government_entity_kind": "central_government",
            }
        )
        export_buyer = self.env["res.partner"].create(
            {
                "name": "Foreign Client LLC",
                "vat": "US-123456",
                "country_id": self.env.ref("base.us").id,
                "l10n_do_buyer_identity": "foreign",
            }
        )
        for doc_type, partner, expected in (
            (b14, special_buyer, "B1400000001"),
            (b15, gov_buyer, "B1500000001"),
            (b16, export_buyer, "B1600000001"),
        ):
            inv = (
                self.env["account.move"]
                .with_company(self.anchor)
                .create(
                    {
                        "move_type": "out_invoice",
                        "partner_id": partner.id,
                        "invoice_date": date(2026, 10, 15),
                        "l10n_latam_document_type_id": doc_type.id,
                        "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 1000})],
                    }
                )
            )
            inv.action_post()
            self.assertEqual(inv._l10n_do_get_ncf(), expected)

    def test_branch_only_manager_can_read_anchor_auth_but_cannot_mutate_it_r5(self):
        active_auth = self._authorize(self.anchor, self.b01, 1, 50)
        draft_auth = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.anchor.id,
                "document_type_id": self.b01.id,
                "sequence_start": 51,
                "sequence_end": 100,
                "authorized_on": "2026-01-01",
                "valid_through": "2027-12-31",
                "authority_reference": "DGII-DRAFT",
            }
        )
        inv = self._invoice(self.branch_1, invoice_date=date(2026, 10, 15))
        inv.action_post()

        mgr_env = self.env(user=self.branch_only_manager, context={"allowed_company_ids": self.branch_1.ids})
        # Reading Anchor's active authorization succeeds.
        self.assertEqual(mgr_env["l10n_do_fiscal.ncf.authorization"].browse(active_auth.id).next_number, 2)

        # Creating, activating, suspending, expiry-overriding, and voiding unused numbers all raise AccessError.
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": self.branch_1.id,
                    "document_type_id": self.b01.id,
                    "sequence_start": 101,
                    "sequence_end": 150,
                    "authorized_on": "2026-01-01",
                    "valid_through": "2027-12-31",
                }
            )
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_fiscal.ncf.authorization"].browse(draft_auth.id).action_activate()
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_fiscal.ncf.authorization"].browse(active_auth.id).action_suspend()
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_fiscal.ncf.authorization"].browse(active_auth.id).action_open_expiry_override()
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_fiscal.ncf.authorization"].browse(active_auth.id)._l10n_do_fiscal_apply_expiry_override(
                date(2028, 12, 31), "DGII-OVERRIDE", BinaryBytes(b"%PDF-1.4", filename="ext.pdf")
            )
        with self.assertRaises(AccessError):
            mgr_env["l10n_do_fiscal.ncf.annulment"].create(
                {
                    "mode": "unused_range",
                    "company_id": self.branch_1.id,
                    "authorization_id": active_auth.id,
                    "sequence_start": 2,
                    "sequence_end": 3,
                    "annulled_on": date(2026, 10, 15),
                    "annulment_reason": "01",
                }
            ).action_annul()

        # Voiding a posted invoice issued by branch_1 STILL succeeds.
        mgr_env["l10n_do_fiscal.ncf.annulment"].create(
            {
                "mode": "invoice",
                "company_id": self.branch_1.id,
                "move_id": inv.id,
                "annulled_on": date(2026, 10, 15),
                "annulment_reason": "04",
            }
        ).action_annul()
        self.assertEqual(inv.l10n_do_fiscal_ncf_number_id.state, "annulled")

    def test_contingency_date_edit_protection_and_new_declaration_f2(self):
        self._authorize(self.anchor, self.b01, 1, 50)
        self.anchor.l10n_do_fiscal_ecf_only_from = date(2026, 12, 1)

        dec_row = self._as_manager(self.env["l10n_do_fiscal.contingency"]).create(
            {
                "company_id": self.anchor.id,
                "contingency_type": "b_series_15d",
                "date_start": date(2026, 12, 20),
                "authority_reference": "OFV-DEC-20",
            }
        )
        with freeze_time("2026-12-27 16:00:00"):
            inv = self._invoice(self.anchor, invoice_date=date(2026, 12, 27))
            inv.action_post()

        # Editing date_start or date_end so Dec 27 falls outside raises UserError.
        with self.assertRaisesRegex(UserError, "removed days"):
            self._as_manager(dec_row).write({"date_start": date(2026, 12, 28)})
        with self.assertRaisesRegex(UserError, "removed days"):
            self._as_manager(dec_row).write({"date_end": date(2026, 12, 26)})

        # Recording a NEW DGII reference with a different start date on Jan 2 creates a second row leaving dec_row untouched.
        with freeze_time("2027-01-02 16:00:00"):
            self._as_manager(self.env["l10n_do_fiscal.ecf.contingency"]).create(
                {
                    "company_id": self.anchor.id,
                    "ecf_only_from": date(2026, 12, 1),
                    "contingency_start": date(2027, 1, 2),
                    "contingency_reference": "OFV-JAN-02",
                }
            ).action_save()
        self.assertEqual((dec_row.date_start, dec_row.authority_reference), (date(2026, 12, 20), "OFV-DEC-20"))
        jan_row = self.env["l10n_do_fiscal.contingency"].search(
            [("company_id", "=", self.anchor.id), ("authority_reference", "=", "OFV-JAN-02")], limit=1
        )
        self.assertTrue(jan_row)

        # With current (dec_row) + future (jan_row) active on Dec 27, wizard opens on current and clearing closes current only.
        with freeze_time("2026-12-27 16:00:00"):
            wiz = self._as_manager(self.env["l10n_do_fiscal.ecf.contingency"]).create({"company_id": self.anchor.id})
            self.assertEqual(wiz.active_contingency_id, dec_row)
            wiz.write({"contingency_start": False, "contingency_reference": False})
            wiz.action_save()
        self.assertEqual(dec_row.state, "closed")
        self.assertEqual(jan_row.state, "active")
