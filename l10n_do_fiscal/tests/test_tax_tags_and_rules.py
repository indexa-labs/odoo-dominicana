from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class DominicanTaxTagsAndRulesTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Etiquetas Fiscales SRL",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        company.partner_id.write(
            {
                "is_company": True,
                "vat": "101850043",
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.purchase_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "purchase")], limit=1
        )
        cls.sale_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "sale")], limit=1
        )
        cls.bank_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("l10n_do_payment_form", "=", "bank")], limit=1
        )
        cls.supplier = cls.env["res.partner"].create(
            {
                "name": "Servicios Corporativos SRL",
                "is_company": True,
                "vat": "131000002",
                "country_id": cls.env.ref("base.do").id,
                "l10n_do_fiscal_tax_regime": "ordinary",
            }
        )

    def _tag_names(self, tax, rep_type):
        return set(
            tax.repartition_line_ids.filtered(lambda line: line.repartition_type == rep_type).mapped("tag_ids.name")
        )

    def test_concept_tags_seeded_and_preserve_upstream_tags(self):
        security = self.chart.ref("ret_100_tax_security")
        self.assertIn("base.wh.itbis.security", self._tag_names(security, "base"))
        self.assertTrue({"tax.wh.itbis.security", "A.50"}.issubset(self._tag_names(security, "tax")))

        fees = self.chart.ref("ret_15_income_person")
        self.assertIn("base.wh.isr.fees", self._tag_names(fees, "base"))
        self.assertTrue({"tax.wh.isr.fees", "tax.isr.purchase"}.issubset(self._tag_names(fees, "tax")))

        bovine = self.chart.ref("l10n_do_fiscal_ret_1_income_bovine")
        self.assertEqual((bovine.amount, bovine.l10n_do_isr_type, bovine.is_withholding_tax), (-1.0, "9", True))
        self.assertIn("base.wh.isr.bovine", self._tag_names(bovine, "base"))
        self.assertTrue({"tax.wh.isr.bovine", "tax.isr.purchase"}.issubset(self._tag_names(bovine, "tax")))

        royalties = self.chart.ref("ret_15_income_foreign_royalties_technology")
        tech = self.chart.ref("l10n_do_fiscal_ret_15_income_foreign_tech")
        self.assertFalse(royalties.l10n_do_isr_type)
        self.assertFalse(tech.l10n_do_isr_type)
        self.assertIn("base.wh.isr.foreign_royalties_15", self._tag_names(royalties, "base"))
        self.assertIn("base.wh.isr.foreign_tech_15", self._tag_names(tech, "base"))

        bank_020 = self.chart.ref("l10n_do_fiscal_tax_020_bank")
        self.assertEqual((bank_020.amount, bank_020.type_tax_use), (0.2, "none"))

    def test_in_place_tag_sync_is_safe_on_posted_moves(self):
        self.purchase_journal.l10n_latam_use_documents = False
        moral = self.chart.ref("ret_30_tax_moral")
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.purchase_journal.id,
                "partner_id": self.supplier.id,
                "invoice_date": "2026-08-10",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Asesoría",
                            "price_unit": 1000.0,
                            "tax_ids": [Command.set((self.chart.ref("tax_18_purch_serv") | moral).ids)],
                        }
                    )
                ],
            }
        )
        bill.action_post()

        original_rep_ids = moral.repartition_line_ids.ids
        concept_tags = self.env.ref("l10n_do_fiscal.tag_base_wh_itbis_services_30") | self.env.ref(
            "l10n_do_fiscal.tag_tax_wh_itbis_services_30"
        )
        for rep_line in moral.repartition_line_ids:
            rep_line.write({"tag_ids": [Command.set((rep_line.tag_ids - concept_tags).ids)]})
        self.assertNotIn("base.wh.itbis.services_30", self._tag_names(moral, "base"))

        self.env["account.chart.template"]._l10n_do_fiscal_sync_tax_tags(self.company)
        self.assertEqual(moral.repartition_line_ids.ids, original_rep_ids)
        self.assertIn("base.wh.itbis.services_30", self._tag_names(moral, "base"))
        self.assertTrue({"tax.wh.itbis.services_30", "A.50"}.issubset(self._tag_names(moral, "tax")))

    def test_invoicing_indicator_and_additional_tax_code_rules(self):
        self.assertEqual(self.chart.ref("tax_18_sale").l10n_do_invoicing_indicator, "1")
        self.assertEqual(self.chart.ref("tax_16_sale").l10n_do_invoicing_indicator, "2")
        self.assertEqual(self.chart.ref("tax_0_sale_itbis").l10n_do_invoicing_indicator, "3")
        self.assertEqual(self.chart.ref("tax_0_sale").l10n_do_invoicing_indicator, "4")
        self.assertEqual(self.chart.ref("tax_tip_sale").l10n_do_additional_tax_code, "001")
        self.assertFalse(self.chart.ref("l10n_do_fiscal_tax_9_sale").l10n_do_invoicing_indicator)
        self.assertFalse(self.chart.ref("l10n_do_fiscal_tax_8_sale").l10n_do_invoicing_indicator)

        # Mutual exclusion: a tax cannot carry both an invoicing indicator and an additional tax code.
        with self.assertRaises(ValidationError):
            self.env["account.tax"].create(
                {
                    "name": "Indicador y adicional",
                    "amount": 18.0,
                    "type_tax_use": "sale",
                    "l10n_do_invoicing_indicator": "1",
                    "l10n_do_additional_tax_code": "002",
                }
            )
        # Withholding taxes cannot carry either.
        with self.assertRaises(ValidationError):
            self.env["account.tax"].create(
                {
                    "name": "Retención con indicador",
                    "amount": -18.0,
                    "type_tax_use": "purchase",
                    "is_withholding_tax": True,
                    "l10n_do_invoicing_indicator": "1",
                }
            )
        with self.assertRaises(ValidationError):
            self.env["account.tax"].create(
                {
                    "name": "Retención con adicional",
                    "amount": -2.0,
                    "type_tax_use": "purchase",
                    "is_withholding_tax": True,
                    "l10n_do_additional_tax_code": "002",
                }
            )
        cdt = self.env["account.tax"].create(
            {
                "name": "CDT 2%",
                "amount": 2.0,
                "type_tax_use": "sale",
                "l10n_do_additional_tax_code": "002",
            }
        )
        self.assertEqual(cdt.l10n_do_additional_tax_code, "002")

        # Indicator suggestion works on unclassified 18%/16% taxes and skips taxes with an additional code.
        custom_18 = self.env["account.tax"].create({"name": "Custom ITBIS 18", "amount": 18.0, "type_tax_use": "sale"})
        self.assertEqual(custom_18.l10n_do_invoicing_indicator_suggestion, "1")
        custom_18.action_l10n_do_fiscal_accept_suggestion()
        self.assertEqual(custom_18.l10n_do_invoicing_indicator, "1")
        self.assertFalse(custom_18.l10n_do_invoicing_indicator_suggestion)

        # Withholding kind helper covers concept tags, negative bill-booked withholdings, and group fallbacks.
        self.assertEqual(self.chart.ref("ret_30_tax_moral")._l10n_do_fiscal_withholding_kind(), "itbis_withholding")
        self.assertEqual(self.chart.ref("ret_15_income_person")._l10n_do_fiscal_withholding_kind(), "isr_withholding")
        self.assertFalse(self.chart.ref("tax_18_sale")._l10n_do_fiscal_withholding_kind())

    def test_ley_32_23_art_34_state_sales_keep_itbis_and_exempt_ecf_from_5_percent_isr(self):
        gov_pos = self.chart.ref("position_gov")
        itbis_18 = self.chart.ref("tax_18_sale")
        mapped = gov_pos.map_tax(itbis_18)
        self.assertEqual(mapped, self.chart.ref("l10n_do_fiscal_tax_group_gov_sale"))
        self.assertEqual(mapped.children_tax_ids, itbis_18 | self.chart.ref("ret_5_income_gov"))

        self.sale_journal.l10n_latam_use_documents = False
        b15 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B15")], limit=1
        )
        e45 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E45")], limit=1
        )
        inv_b15, inv_e45 = (
            self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "journal_id": self.sale_journal.id,
                    "partner_id": self.supplier.id,
                    "invoice_date": "2026-10-10",
                    "l10n_latam_document_type_id": doc_type.id,
                    "l10n_latam_document_number": number,
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Suministro", "price_unit": 1000.0, "tax_ids": [Command.set(mapped.ids)]}
                        )
                    ],
                }
            )
            for doc_type, number in ((b15, "B1500000001"), (e45, "E450000000001"))
        )
        self.assertEqual((inv_b15.amount_tax, inv_b15.withholding_total_amount_currency), (180.0, 50.0))
        self.assertEqual((inv_e45.amount_tax, inv_e45.withholding_total_amount_currency), (180.0, 0.0))

    def test_art_338_credit_note_over_30_days_uses_document_dates_not_today(self):
        self.sale_journal.l10n_latam_use_documents = False
        origin = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.sale_journal.id,
                "partner_id": self.supplier.id,
                "invoice_date": "2025-01-01",
                "invoice_line_ids": [Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": []})],
            }
        )
        cn_30, cn_31 = (
            self.env["account.move"].create(
                {
                    "move_type": "out_refund",
                    "journal_id": self.sale_journal.id,
                    "partner_id": self.supplier.id,
                    "reversed_entry_id": origin.id,
                    "invoice_date": cn_date,
                    "invoice_line_ids": [Command.create({"name": "Ajuste", "price_unit": 100.0, "tax_ids": []})],
                }
            )
            for cn_date in ("2025-01-31", "2025-02-01")
        )
        self.assertFalse(cn_30._l10n_do_fiscal_is_credit_note_over_30_days())
        self.assertFalse(cn_30.l10n_do_fiscal_is_credit_note_over_30_days)
        self.assertTrue(cn_31._l10n_do_fiscal_is_credit_note_over_30_days())
        self.assertTrue(cn_31.l10n_do_fiscal_is_credit_note_over_30_days)

    def test_pre_ng0226_e31_bill_paid_after_cutoff_shows_zero_residual_and_mixed_excess_message(self):
        e31 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E31")], limit=1
        )
        b01 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B01")], limit=1
        )
        taxes = self.chart.ref("tax_18_purch_serv") | self.chart.ref("ret_30_tax_moral")
        bill_e31 = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.purchase_journal.id,
                "partner_id": self.supplier.id,
                "invoice_date": "2026-09-10",
                "l10n_latam_document_type_id": e31.id,
                "l10n_latam_document_number": "E310000000901",
                "invoice_line_ids": [
                    Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": [Command.set(taxes.ids)]})
                ],
            }
        )
        bill_e31.action_post()
        self.assertEqual(bill_e31.withholding_residual_amount_currency, 54.0)

        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=bill_e31.ids)
            .create({"journal_id": self.bank_journal.id, "payment_date": "2026-09-16"})
        )
        payment = wizard._create_payments()
        self.assertEqual(payment.withholding_amount, 0.0)
        self.assertEqual(bill_e31.withholding_total_amount_currency, 0.0)
        self.assertEqual(bill_e31.withholding_residual_amount_currency, 0.0)
        self.assertEqual(bill_e31.withholding_net_residual_amount_currency, 0.0)

        # Mixed B01 + exempt E31 excess withholding directs user to reduce to non-exempt due.
        bill_b01 = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.purchase_journal.id,
                "partner_id": self.supplier.id,
                "invoice_date": "2026-09-20",
                "l10n_latam_document_type_id": b01.id,
                "l10n_latam_document_number": "B0100000902",
                "invoice_line_ids": [
                    Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": [Command.set(taxes.ids)]})
                ],
            }
        )
        bill_e31_2 = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.purchase_journal.id,
                "partner_id": self.supplier.id,
                "invoice_date": "2026-09-20",
                "l10n_latam_document_type_id": e31.id,
                "l10n_latam_document_number": "E310000000903",
                "invoice_line_ids": [
                    Command.create({"name": "Servicio", "price_unit": 1000.0, "tax_ids": [Command.set(taxes.ids)]})
                ],
            }
        )
        (bill_b01 | bill_e31_2).action_post()
        bad_payment = self.env["account.payment"].create(
            {
                "payment_type": "outbound",
                "partner_type": "supplier",
                "partner_id": self.supplier.id,
                "journal_id": self.bank_journal.id,
                "date": "2026-09-25",
                "amount": 2360.0,
                "withhold": "withhold_pay",
                "invoice_ids": [Command.set((bill_b01 | bill_e31_2).ids)],
                "withholding_line_ids": [
                    Command.create(
                        {
                            "tax_id": self.chart.ref("ret_30_tax_moral").id,
                            "account_id": self.company.withholding_tax_base_account_id.id,
                            "base_amount": 2000.0,
                        }
                    )
                ],
            }
        )
        with self.assertRaisesRegex(UserError, "Reduce the withholding to"):
            bad_payment.action_post()

    def test_bank_transfer_tax_helper_selects_rate_by_effective_date(self):
        Tax = self.env["account.tax"]
        before = Tax._l10n_do_fiscal_bank_transfer_tax(self.company, on_date="2026-07-02")
        on_cutoff = Tax._l10n_do_fiscal_bank_transfer_tax(self.company, on_date="2026-07-03")
        self.assertEqual(before, self.chart.ref("tax_0015_bank"))
        self.assertEqual(on_cutoff, self.chart.ref("l10n_do_fiscal_tax_020_bank"))
        self.assertIn("2026-07-02", before.description)
        self.assertIn("2026-07-03", on_cutoff.description)

    def test_upgrade_existing_company_seeds_phase1_taxes_gov_position_and_account_purchase_types(self):
        xmlids = (
            "l10n_do_fiscal_tax_020_bank",
            "l10n_do_fiscal_ret_1_income_bovine",
            "l10n_do_fiscal_ret_15_income_foreign_tech",
            "l10n_do_fiscal_tax_group_gov_sale",
        )
        phase1_taxes = self.env["account.tax"]
        for xmlid in xmlids:
            tax = self.chart.ref(xmlid, raise_if_not_found=False)
            if tax:
                phase1_taxes |= tax
        self.env["ir.model.data"].search([("model", "=", "account.tax"), ("res_id", "in", phase1_taxes.ids)]).unlink()
        phase1_taxes.unlink()

        gov_pos = self.chart.ref("position_gov")
        gov_ret = self.chart.ref("ret_5_income_gov")
        gov_ret.write({"fiscal_position_ids": [Command.link(gov_pos.id)]})

        rent_acc = self.chart.ref("l10n_do_61020800")
        ins_acc = self.chart.ref("l10n_do_61020600")
        custom_acc = self.chart.ref("l10n_do_61010100")
        (rent_acc | ins_acc).l10n_do_purchase_type = False
        custom_acc.l10n_do_purchase_type = "6"

        self.env["account.chart.template"]._l10n_do_fiscal_update_existing_companies()

        for xmlid in xmlids:
            self.assertTrue(self.chart.ref(xmlid, raise_if_not_found=False), f"Missing {xmlid}")
        self.assertEqual(
            self.chart.ref("l10n_do_fiscal_tax_group_gov_sale").tax_group_id,
            self.chart.ref("tax_group_itbis_18"),
        )
        self.assertEqual(rent_acc.l10n_do_purchase_type, "3")
        self.assertEqual(ins_acc.l10n_do_purchase_type, "11")
        self.assertEqual(custom_acc.l10n_do_purchase_type, "6")
        for acc_xmlid, expected in (
            ("l10n_do_11050100", "9"),
            ("l10n_do_21021200", "9"),
            ("l10n_do_11100200", "3"),
            ("l10n_do_11100300", "11"),
            ("l10n_do_11100500", "2"),
        ):
            acc = self.chart.ref(acc_xmlid, raise_if_not_found=False)
            if acc:
                self.assertEqual(acc.l10n_do_purchase_type, expected, acc_xmlid)

        itbis_18 = self.chart.ref("tax_18_sale")
        mapped = gov_pos.map_tax(itbis_18)
        self.assertEqual(mapped, self.chart.ref("l10n_do_fiscal_tax_group_gov_sale"))
        self.assertEqual(mapped.children_tax_ids, itbis_18 | gov_ret)

        self.sale_journal.l10n_latam_use_documents = False
        b15 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "B15")], limit=1
        )
        inv = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.sale_journal.id,
                "partner_id": self.supplier.id,
                "invoice_date": "2026-10-15",
                "l10n_latam_document_type_id": b15.id,
                "l10n_latam_document_number": "B1500000099",
                "invoice_line_ids": [
                    Command.create({"name": "Suministro", "price_unit": 1000.0, "tax_ids": [Command.set(mapped.ids)]})
                ],
            }
        )
        self.assertEqual((inv.amount_tax, inv.withholding_total_amount_currency), (180.0, 50.0))

    def test_sync_tax_tags_on_used_tax_avoids_cross_language_tracking_keyerror(self):
        # Odoo 20 stores translated dict keys in account.tax.repartition_lines_str, so a write in a
        # different language crashes _message_log_repartition_lines with KeyError on precommit.
        if not self.env["res.lang"]._lang_get("es_DO"):
            self.env["res.lang"]._activate_lang("es_DO")
        tax = self.chart.ref("tax_18_sale")
        self.sale_journal.l10n_latam_use_documents = False
        inv = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.sale_journal.id,
                "partner_id": self.supplier.id,
                "invoice_date": "2026-10-15",
                "invoice_line_ids": [
                    Command.create({"name": "Servicio", "price_unit": 100.0, "tax_ids": [Command.set(tax.ids)]})
                ],
            }
        )
        inv.action_post()
        self.assertTrue(tax.is_used)

        base_tag = self.env.ref("l10n_do_fiscal.tag_base_itbis_18_sale")
        base_rep = tax.repartition_line_ids.filtered(lambda line: line.repartition_type == "base")[:1]
        base_rep.with_context(tracking_disable=True).write({"tag_ids": [Command.unlink(base_tag.id)]})
        self.assertNotIn(base_tag, base_rep.tag_ids)

        # Automated sync/update calls must not queue mail.tracking on used taxes, preventing
        # Odoo 20's cross-language KeyError in account.tax._message_log_repartition_lines.
        self.env.cr.precommit.run()
        self.env.cr.precommit.data.pop("mail.tracking.account.tax", None)
        self.env["account.chart.template"].with_context(lang="es_DO")._l10n_do_fiscal_sync_tax_policy_flags(
            self.company
        )
        self.assertNotIn(tax.id, self.env.cr.precommit.data.get("mail.tracking.account.tax", {}))
        self.assertIn(base_tag, base_rep.tag_ids)

        base_rep.with_context(tracking_disable=True).write({"tag_ids": [Command.unlink(base_tag.id)]})
        self.env["account.chart.template"].with_context(lang="en_US")._l10n_do_fiscal_update_existing_companies()
        self.assertNotIn(tax.id, self.env.cr.precommit.data.get("mail.tracking.account.tax", {}))
        self.env.cr.precommit.run()
        self.assertIn(base_tag, base_rep.tag_ids)
