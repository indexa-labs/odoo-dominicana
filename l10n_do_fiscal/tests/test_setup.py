from datetime import date
from unittest.mock import patch

from freezegun import freeze_time
from lxml import etree
from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import HttpCase, TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

from .common import INDEXA_PAYLOAD, fake_taxpayer_directory, payload_response, record_ecf_only_date


@tagged("post_install", "-at_install")
class DominicanSetupTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Dominican setup",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        record_ecf_only_date(cls.company)

    def _complete_company_details(self):
        self.company.vat = "131793916"
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"

    def _activate(self, document_type, **values):
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": document_type.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
                **values,
            }
        )
        authorization.action_activate()
        self.company.invalidate_recordset()
        return authorization

    def _checklist(self, company=None):
        return (company or self.company)._l10n_do_fiscal_setup_checklist()

    def test_the_setup_is_a_page_on_the_company(self):
        action = self.company.action_open_l10n_do_fiscal_setup()
        self.assertEqual(
            (action["res_model"], action["target"], action["path"]),
            ("l10n_do_fiscal.setup.checklist", "current", "dominican-setup"),
        )
        checklist = self.env["l10n_do_fiscal.setup.checklist"].browse(action["res_id"])
        self.assertEqual(checklist.company_id, self.company)
        self.assertEqual(
            action["views"], [(self.env.ref("l10n_do_fiscal.view_company_form_l10n_do_fiscal_setup").id, "form")]
        )
        # The page's breadcrumb says what it is for, and the company keeps its name everywhere else.
        self.assertEqual(checklist.display_name, "Set Up Your Company to Invoice")
        self.assertEqual(self.company.display_name, "Dominican setup")

        menu_action = self.env.ref("l10n_do_fiscal.action_open_l10n_do_fiscal_setup")
        admin = self.env.ref("base.user_admin")
        admin.company_ids |= self.company
        self.assertEqual(menu_action.path, "dominican-setup")
        menu_res = menu_action.with_user(admin).run()
        self.assertEqual(self.env["l10n_do_fiscal.setup.checklist"].browse(menu_res["res_id"]).company_id, self.company)
        # /odoo/<company id>/dominican-setup opens that company's page, whichever company is current.
        other_company = self.env["res.company"].create(
            {"name": "Otra empresa dominicana", "country_id": self.env.ref("base.do").id}
        )
        admin.company_ids |= other_company
        other_res = menu_action.with_user(admin).with_context(active_id=other_company.id).run()
        self.assertEqual(
            self.env["l10n_do_fiscal.setup.checklist"].browse(other_res["res_id"]).company_id, other_company
        )
        # An expired checklist ID matching another company's ID must not open that unrelated company.
        expired_res = (
            self.env["l10n_do_fiscal.setup.checklist"]
            .with_user(admin)
            .with_company(self.company)
            .action_open_for_route(res_id=other_company.id, company_id=self.company.id)
        )
        self.assertEqual(
            self.env["l10n_do_fiscal.setup.checklist"].browse(expired_res["res_id"]).company_id, self.company
        )
        # An inaccessible company_id never gets a checklist created for it; falls back to env.company.
        restricted_user = new_test_user(
            self.env,
            login="do_setup_single_company",
            groups="base.group_system,account.group_account_manager",
            company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)],
        )
        blocked_res = (
            self.env["l10n_do_fiscal.setup.checklist"]
            .with_user(restricted_user)
            .with_company(self.company)
            .action_open_for_route(res_id=False, company_id=other_company.id)
        )
        self.assertEqual(
            self.env["l10n_do_fiscal.setup.checklist"].browse(blocked_res["res_id"]).company_id, self.company
        )

        foreign_company = self.env["res.company"].create({"name": "Foreign company"})
        with self.assertRaisesRegex(UserError, "Dominican Republic as its fiscal country"):
            foreign_company.action_open_l10n_do_fiscal_setup()
        self.assertFalse(self._checklist(foreign_company).l10n_do_fiscal_setup_next_step)

    def test_each_step_opens_a_window_that_returns_to_the_page(self):
        company_action = self.company.action_l10n_do_fiscal_setup_company()
        self.assertEqual(
            (company_action["res_model"], company_action["res_id"], company_action["target"]),
            ("res.company", self.company.id, "new"),
        )
        self.assertEqual(company_action["views"][0][0], self.env.ref("account.res_company_form_view_onboarding").id)

        itbis_action = self.company.action_l10n_do_fiscal_setup_itbis()
        self.assertEqual((itbis_action["res_id"], itbis_action["target"]), (self.env.company.id, "new"))
        self.assertEqual(
            itbis_action["views"][0][0], self.env.ref("l10n_do_fiscal.view_company_form_l10n_do_fiscal_itbis").id
        )

        b02_action = self.company.action_l10n_do_fiscal_setup_add_b02_ncfs()
        self.assertEqual((b02_action["res_model"], b02_action["target"]), ("l10n_do_fiscal.ncf.authorization", "new"))
        self.assertEqual(b02_action["context"]["default_document_type_id"], self.env.ref("l10n_do_fiscal.b02_ncf").id)
        self.assertEqual(b02_action["context"]["default_company_id"], self.company.id)
        b01_action = self.company.action_l10n_do_fiscal_setup_add_b01_ncfs()
        self.assertEqual(b01_action["context"]["default_document_type_id"], self.env.ref("l10n_do_fiscal.b01_ncf").id)

        date_action = self.company.action_l10n_do_fiscal_setup_ecf_contingency()
        self.assertEqual((date_action["res_model"], date_action["target"]), ("l10n_do_fiscal.ecf.contingency", "new"))

        # The pages an accountant reviews open on top of the setup page, so the breadcrumb leads back to it.
        journals_action = self.company.action_l10n_do_fiscal_setup_journals()
        self.assertEqual(
            journals_action["domain"],
            [*self.env["account.journal"]._check_company_domain(self.company), ("type", "in", ("cash", "bank"))],
        )
        self.assertEqual(journals_action["target"], "current")
        authorizations_action = self.company.action_l10n_do_fiscal_setup_authorizations()
        self.assertEqual(authorizations_action["domain"], [("company_id", "=", self.company.id)])
        self.assertEqual(authorizations_action["target"], "current")
        settings_action = self.company.action_l10n_do_fiscal_setup_accounting_settings()
        self.assertEqual(settings_action["res_model"], "res.config.settings")

        invoice_action = self.company.action_l10n_do_fiscal_create_invoice()
        self.assertEqual((invoice_action["res_model"], invoice_action["target"]), ("account.move", "current"))

    def test_create_invoice_opens_an_invoice_of_the_pages_company(self):
        other = self.env["res.company"].create(
            {
                "name": "Otra empresa dominicana",
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.env.ref("base.DOP").id,
            }
        )
        self.env.user.company_ids |= other
        self.env["account.chart.template"].try_loading("do", other, install_demo=False)
        # The active company stays the first one, as when the page opens from another company's dashboard card.
        env = self.env(context=dict(self.env.context, allowed_company_ids=(self.company | other).ids))
        self.assertEqual(env.company, self.company)
        action = other.with_env(env).action_l10n_do_fiscal_create_invoice()
        invoice = env["account.move"].with_context(**action["context"]).create({})
        self.assertEqual(
            (invoice.move_type, invoice.company_id, invoice.journal_id),
            ("out_invoice", other, other._l10n_do_fiscal_default_sales_journal()),
        )

    def test_the_next_step_moves_from_the_company_to_the_ncfs_to_invoicing(self):
        company = self.company
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_identity, "Dominican setup")
        self.assertEqual(
            (self._checklist().l10n_do_fiscal_setup_company_state, self._checklist().l10n_do_fiscal_setup_company_hint),
            ("missing", "Enter your company's RNC or your cédula."),
        )
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_next_step, "company")
        # The Add NCFs buttons wait for the RNC, which the DGII authorization needs.
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_numbering_hint, "Complete your company details first.")
        self.assertEqual(
            (self._checklist().l10n_do_fiscal_setup_b02_state, self._checklist().l10n_do_fiscal_setup_b01_state),
            ("missing", "missing"),
        )
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_accounting_state, "ready")

        company.vat = "131793916"
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_company_hint, "Choose your company's tax regime.")
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_identity, "Dominican setup · 131793916")

        company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_company_state, "ready")
        self.assertFalse(self._checklist().l10n_do_fiscal_setup_company_hint)
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_next_step, "numbering")
        self.assertEqual(
            (
                self._checklist().l10n_do_fiscal_setup_numbering_state,
                self._checklist().l10n_do_fiscal_setup_numbering_hint,
            ),
            ("missing", "Add the NCFs the DGII authorized for you."),
        )
        self.assertFalse(self._checklist().l10n_do_fiscal_setup_has_authorizations)

        self._activate(self.env.ref("l10n_do_fiscal.b01_ncf"), valid_through="2099-12-31")
        # Every sale to a customer without an RNC takes a Factura de Consumo, so its NCFs come first.
        self.assertEqual(
            (self._checklist().l10n_do_fiscal_setup_b02_state, self._checklist().l10n_do_fiscal_setup_b01_state),
            ("missing", "ready"),
        )
        self.assertEqual(
            (
                self._checklist().l10n_do_fiscal_setup_numbering_state,
                self._checklist().l10n_do_fiscal_setup_next_step,
            ),
            ("missing", "numbering"),
        )
        self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        self.assertEqual(
            (self._checklist().l10n_do_fiscal_setup_b02_state, self._checklist().l10n_do_fiscal_setup_b01_state),
            ("ready", "ready"),
        )
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_numbering_state, "ready")
        self.assertTrue(self._checklist().l10n_do_fiscal_setup_has_authorizations)
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_next_step, "done")

    def test_a_business_that_sells_only_to_consumers_needs_no_factura_de_credito_fiscal_ncfs(self):
        self._complete_company_details()
        self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        self.assertEqual(
            (self._checklist().l10n_do_fiscal_setup_b01_state, self._checklist().l10n_do_fiscal_setup_next_step),
            ("optional", "done"),
        )

    def test_the_setup_dialog_saves_and_activates_the_ncfs_in_one_call(self):
        self._complete_company_details()
        action = self.company.action_l10n_do_fiscal_setup_add_b02_ncfs()
        Authorization = self.env["l10n_do_fiscal.ncf.authorization"]

        def use_ncfs(first, last):
            with Form(Authorization.with_context(**action["context"]), view=action["views"][0][0]) as form:
                form.authorized_on = "2026-01-01"
                form.sequence_start = first
                form.sequence_end = last
            return form.record

        authorization = use_ncfs(1, 50)
        self.assertRecordValues(authorization, [{"state": "active", "next_number": 1}])
        # A refused activation fails the save, and the request's rollback takes the new record with it.
        with self.assertRaisesRegex(ValidationError, "overlaps"), self.env.cr.savepoint():
            use_ncfs(40, 60)
        self.assertEqual(Authorization.search([("company_id", "=", self.company.id)]), authorization)

    def test_a_missing_itbis_opens_its_own_window(self):
        self._complete_company_details()
        self.company.account_sale_tax_id = False
        checklist = self._checklist()
        self.assertEqual(
            (
                checklist.l10n_do_fiscal_setup_accounting_state,
                checklist.l10n_do_fiscal_setup_accounting_hint,
                checklist.l10n_do_fiscal_setup_accounting_fix,
                checklist.l10n_do_fiscal_setup_next_step,
            ),
            ("missing", "Choose the ITBIS you charge on your sales.", "tax", "accounting"),
        )
        self.company.account_sale_tax_id = (
            self.env["account.chart.template"].with_company(self.company).ref("tax_18_sale")
        )
        self.company.account_purchase_tax_id = False
        self.assertEqual(
            self._checklist().l10n_do_fiscal_setup_accounting_hint, "Choose the ITBIS you pay on your purchases."
        )

    def test_another_companys_itbis_counts_as_missing(self):
        other = self.env["res.company"].create(
            {
                "name": "Otra empresa con ITBIS",
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.env.ref("base.DOP").id,
            }
        )
        self.env["account.chart.template"].try_loading("do", other, install_demo=False)
        self.company.account_sale_tax_id = other.account_sale_tax_id
        checklist = self._checklist()
        self.assertEqual(
            (checklist.l10n_do_fiscal_setup_accounting_hint, checklist.l10n_do_fiscal_setup_accounting_fix),
            ("Choose the ITBIS you charge on your sales.", "tax"),
        )
        # The ITBIS window offers only the company's own taxes, or its parent's for a branch.
        arch = etree.fromstring(
            self.env["res.company"].get_view(self.env.ref("l10n_do_fiscal.view_company_form_l10n_do_fiscal_itbis").id)[
                "arch"
            ]
        )
        for field in arch.xpath("//field[@name='account_sale_tax_id' or @name='account_purchase_tax_id']"):
            self.assertIn("('company_id', 'parent_of', id)", field.get("domain"))

    def test_the_accounting_row_checks_the_journal_native_invoicing_will_select(self):
        self.env["account.journal"].create(
            {
                "name": "First purchase journal",
                "code": "FIRST",
                "type": "purchase",
                "company_id": self.company.id,
                "sequence": -1,
                "l10n_latam_use_documents": False,
            }
        )
        self.company.invalidate_recordset()
        checklist = self._checklist()
        self.assertEqual(
            (checklist.l10n_do_fiscal_setup_accounting_hint, checklist.l10n_do_fiscal_setup_accounting_fix),
            (
                "Odoo can't record your purchases yet. Ask your accountant to review the chart of accounts.",
                "settings",
            ),
        )

    def test_the_accounting_row_detects_missing_native_product_accounts_and_payment_journals(self):
        income_account = self.company.income_account_id
        self.company.income_account_id = False
        self.company.invalidate_recordset()
        self.assertEqual(
            self._checklist().l10n_do_fiscal_setup_accounting_hint,
            "Odoo can't record your sales yet. Ask your accountant to review the chart of accounts.",
        )
        self.company.income_account_id = income_account
        expense_account = self.company.expense_account_id
        self.company.expense_account_id = False
        self.company.invalidate_recordset()
        checklist = self._checklist()
        self.assertEqual(
            (checklist.l10n_do_fiscal_setup_accounting_hint, checklist.l10n_do_fiscal_setup_accounting_fix),
            (
                "Odoo can't record your purchases yet. Ask your accountant to review the chart of accounts.",
                "settings",
            ),
        )
        self.company.expense_account_id = expense_account
        journals = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("l10n_do_payment_form", "=", "card")]
        )
        journals.active = False
        self.company.invalidate_recordset()
        checklist = self._checklist()
        self.assertEqual(
            (checklist.l10n_do_fiscal_setup_accounting_hint, checklist.l10n_do_fiscal_setup_accounting_fix),
            ("Odoo can't record card payments yet. Ask your accountant to review the card journal.", "journals"),
        )

    def test_an_owner_who_invoices_with_a_cedula_or_an_issued_rnc_numbers_invoices(self):
        # The DGII registers a Dominican individual under their cédula, so it is the issuer's RNC. It also issued
        # some RNCs that fail their check digit; the taxpayer lookup marks them.
        for values, start in (
            ({"vat": "00113918205"}, 1),
            ({"vat": "131793917", "l10n_do_dgii_issued_exception": True}, 101),
        ):
            with self.subTest(vat=values["vat"]):
                entity = self.env["res.company"].create(
                    {
                        "name": f"Owner {start}",
                        "country_id": self.env.ref("base.do").id,
                        "currency_id": self.env.ref("base.DOP").id,
                    }
                )
                self.env.user.company_ids |= entity
                self.env["account.chart.template"].try_loading("do", entity, install_demo=False)
                record_ecf_only_date(entity)
                entity.partner_id.write({"l10n_do_fiscal_tax_regime": "ordinary", **values})
                self.assertFalse(self._checklist(entity).l10n_do_fiscal_setup_company_hint)

                authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
                    {
                        "company_id": entity.id,
                        "document_type_id": self.env.ref("l10n_do_fiscal.b02_ncf").id,
                        "sequence_start": start,
                        "sequence_end": start + 49,
                        "authorized_on": "2026-01-01",
                    }
                )
                authorization.action_activate()
                self.assertEqual(authorization.issuer_rnc, values["vat"])
                invoice = (
                    self.env["account.move"]
                    .with_company(entity)
                    .create(
                        {
                            "move_type": "out_invoice",
                            "company_id": entity.id,
                            "partner_id": self.env["res.partner"].create({"name": "Cliente"}).id,
                            "invoice_line_ids": [Command.create({"name": "Consultoría", "price_unit": 1000})],
                        }
                    )
                )
                invoice.action_post()
                self.assertEqual(invoice._l10n_do_get_ncf(), f"B02{start:08d}")

    def test_a_cedula_kept_only_as_the_cedula_identifier_is_asked_for_as_the_tax_id(self):
        # Invoices and the DGII reports print the company's tax ID, so the page asks for it there.
        self.company.partner_id.write({"additional_identifiers": {"DO_CEDULA": "00113918205"}})
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.assertEqual(
            self._checklist().l10n_do_fiscal_setup_company_hint, "Enter your company's RNC or your cédula."
        )

    def test_ncf_readiness_does_not_consume_a_number(self):
        self._complete_company_details()
        authorization = self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_b02_state, "ready")
        self.assertEqual(authorization.next_number, 1)
        authorization.action_suspend()
        self.company.invalidate_recordset()
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_b02_state, "missing")

    def _draft_invoice(self):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.env["res.partner"].create({"name": "Cliente"}).id,
                "invoice_line_ids": [Command.create({"name": "Consultoría", "price_unit": 1000})],
            }
        )

    def test_a_new_invoice_leads_an_administrator_to_the_unfinished_setup(self):
        invoice = self._draft_invoice()
        alert = invoice._get_alerts()["l10n_do_fiscal_setup"]
        self.assertEqual(
            {key: alert[key] for key in ("level", "message", "action_text")},
            {
                "level": "warning",
                "message": "Before your first invoice, finish setting up your company.",
                "action_text": "Set Up Your Company",
            },
        )
        self.assertEqual(
            (alert["action"]["res_model"], alert["action"]["path"]),
            ("l10n_do_fiscal.setup.checklist", "dominican-setup"),
        )
        self.assertEqual(
            self.env["l10n_do_fiscal.setup.checklist"].browse(alert["action"]["res_id"]).company_id,
            self.company,
        )
        # Only a user who can open the setup page is sent there.
        billing_user = new_test_user(
            self.env,
            login="do_setup_billing",
            groups="account.group_account_invoice",
            company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)],
        )
        self.assertNotIn("l10n_do_fiscal_setup", invoice.with_user(billing_user)._get_alerts())
        # Its steps change the company and the settings, which an accounting manager without Settings cannot do.
        manager = new_test_user(
            self.env,
            login="do_setup_accounting_manager",
            groups="account.group_account_manager",
            company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)],
        )
        self.assertFalse(manager.has_group("base.group_system"))
        self.assertNotIn("l10n_do_fiscal_setup", invoice.with_user(manager)._get_alerts())
        menu = self.env.ref("l10n_do_fiscal.menu_l10n_do_fiscal_setup")
        self.assertFalse(menu.with_user(manager)._filter_visible_menus())
        self.assertEqual(menu._filter_visible_menus(), menu)
        with self.assertRaises(AccessError):
            self.env.ref("l10n_do_fiscal.action_open_l10n_do_fiscal_setup").with_user(manager).run()
        # The e-CF only date and contingency stay theirs to record.
        self.assertTrue(self.env.ref("l10n_do_fiscal.menu_ecf_contingency").with_user(manager)._filter_visible_menus())

        self._complete_company_details()
        self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_next_step, "done")
        self.assertNotIn("l10n_do_fiscal_setup", invoice._get_alerts())

        invoice.action_post()
        self.company.partner_id.l10n_do_fiscal_tax_regime = False
        self.assertEqual(self._checklist().l10n_do_fiscal_setup_next_step, "company")
        self.assertNotIn("l10n_do_fiscal_setup", invoice._get_alerts())
        # After the company's first invoice, posting refusals and their buttons say what is missing.
        self.assertNotIn("l10n_do_fiscal_setup", self._draft_invoice()._get_alerts())

    def test_a_first_invoice_reset_and_cancelled_still_counts(self):
        # An invoice with an NCF cannot be reset, so the first one goes through a journal without documents.
        journal = self.env["account.journal"].create(
            {
                "name": "Facturas sin NCF",
                "code": "SNCF",
                "type": "sale",
                "company_id": self.company.id,
                "sequence": 99,
                "l10n_latam_use_documents": False,
            }
        )
        first = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Cliente"}).id,
                "invoice_line_ids": [Command.create({"name": "Consultoría", "price_unit": 1000})],
            }
        )
        self.assertIn("l10n_do_fiscal_setup", self._draft_invoice()._get_alerts())
        first.action_post()
        first.button_draft()
        first.button_cancel()
        self.assertEqual((first.state, first.posted_before), ("cancel", True))
        self.assertNotIn("l10n_do_fiscal_setup", self._draft_invoice()._get_alerts())

    def test_settings_rights_without_accounting_administration_do_not_open_the_setup(self):
        # Adding NCFs needs the Accounting Administrator role as well.
        user = new_test_user(
            self.env,
            login="do_setup_settings_billing",
            groups="base.group_system,account.group_account_invoice",
            company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)],
        )
        self.assertFalse(user.has_group("account.group_account_manager"))
        self.assertNotIn("l10n_do_fiscal_setup", self._draft_invoice().with_user(user)._get_alerts())
        menu = self.env.ref("l10n_do_fiscal.menu_l10n_do_fiscal_setup")
        self.assertNotIn(menu.id, self.env["ir.ui.menu"].with_user(user).load_menus(False))
        self.assertIn(menu.id, self.env["ir.ui.menu"].load_menus(False))
        with self.assertRaises(AccessError):
            self.env.ref("l10n_do_fiscal.action_open_l10n_do_fiscal_setup").with_user(user).run()
        journal = self.company._l10n_do_fiscal_default_sales_journal()
        self.assertNotEqual(journal.with_user(user)._get_onboarding_action_data()["title"], "Set Up Your Company")
        self.assertEqual(journal._get_onboarding_action_data()["title"], "Set Up Your Company")

    def test_a_branch_uses_its_parent_companys_journals(self):
        branch = self.env["res.company"].create(
            {"name": "Sucursal Santiago", "parent_id": self.company.id, "country_id": self.env.ref("base.do").id}
        )
        self.env.user.company_ids |= branch
        # Odoo loads the parent's chart defaults on a branch when the transaction commits.
        self.env.cr.precommit.run()
        self.assertFalse(
            self.env["account.journal"].search([("company_id", "=", branch.id), ("type", "in", ("cash", "bank"))])
        )
        self.assertRecordValues(
            self._checklist(branch),
            [{"l10n_do_fiscal_setup_accounting_state": "ready", "l10n_do_fiscal_setup_accounting_fix": False}],
        )

    def test_review_journals_on_a_branch_opens_the_journals_it_uses(self):
        branch = self.env["res.company"].create(
            {"name": "Sucursal La Vega", "parent_id": self.company.id, "country_id": self.env.ref("base.do").id}
        )
        self.env.user.company_ids |= branch
        action = branch.action_l10n_do_fiscal_setup_journals()

        journals = self.env["account.journal"].search(action["domain"])
        self.assertTrue(journals)
        self.assertEqual(journals.company_id, self.company)

    def test_ncfs_that_cannot_number_for_another_reason_say_why_instead_of_asking_for_more(self):
        self._complete_company_details()
        authorization = self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        # A restored copy of the database keeps the authorization of the original.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE l10n_do_fiscal_ncf_authorization SET owner_database_uuid = 'another-copy' WHERE id = %s",
            [authorization.id],
        )
        self.env.invalidate_all()

        checklist = self._checklist()
        self.assertRecordValues(
            checklist,
            [
                {
                    "l10n_do_fiscal_setup_next_step": "numbering",
                    "l10n_do_fiscal_setup_b02_state": "missing",
                    "l10n_do_fiscal_setup_numbering_blocked": True,
                }
            ],
        )
        self.assertIn("different copy of the Odoo database", checklist.l10n_do_fiscal_setup_numbering_hint)

    def test_ncfs_valid_through_today_in_santo_domingo_are_ready_that_evening_in_utc(self):
        self.env.user.tz = False
        self._complete_company_details()
        self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        self._activate(self.env.ref("l10n_do_fiscal.b01_ncf"), valid_through="2026-11-14")
        # 23:30 on the 14th in Santo Domingo, already the 15th in UTC.
        with freeze_time("2026-11-15 03:30:00"):
            self.company.invalidate_recordset()
            self.assertEqual(self._checklist().l10n_do_fiscal_setup_b01_state, "ready")

    @freeze_time("2026-11-20 16:00:00")
    def test_the_setup_alert_and_the_date_alert_do_not_stack(self):
        self.company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        invoice = self._draft_invoice()
        self.assertTrue(invoice._l10n_do_fiscal_is_b_invoice())
        alerts = invoice._get_alerts()
        self.assertIn("l10n_do_fiscal_setup", alerts)
        self.assertNotIn("l10n_do_fiscal_b_series_date", alerts)
        # With the company details done, only the date stops the invoice. Without a step on the page that ends
        # the refusal, the invoice's own date alert says how to clear it; with one, the page does.
        self._complete_company_details()
        self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        Company = type(self.company)
        for leads_past_refusal, shown, hidden in (
            (False, "l10n_do_fiscal_b_series_date", "l10n_do_fiscal_setup"),
            (True, "l10n_do_fiscal_setup", "l10n_do_fiscal_b_series_date"),
        ):
            with (
                self.subTest(leads_past_refusal=leads_past_refusal),
                patch.object(
                    Company, "_l10n_do_fiscal_setup_leads_past_refusal", lambda self, value=leads_past_refusal: value
                ),
            ):
                alerts = invoice._get_alerts()
                self.assertIn(shown, alerts)
                self.assertNotIn(hidden, alerts)

    def test_the_customer_field_names_the_dominican_tax_ids_only_for_a_dominican_company(self):
        def placeholder(company):
            arch = etree.fromstring(
                self.env["account.move"]
                .with_company(company)
                .get_view(self.env.ref("account.view_move_form").id)["arch"]
            )
            (field,) = arch.xpath("//field[@name='partner_id'][@widget='res_partner_many2one']")
            return field.get("placeholder")

        foreign = self.env["res.company"].create({"name": "Foreign invoicing company"})
        self.env.user.company_ids |= foreign
        self.assertEqual(placeholder(self.company), "Search a name, RNC, or cédula...")
        self.assertEqual(placeholder(foreign), "Search a name or Tax ID...")

    @freeze_time("2026-11-08 16:00:00")
    def test_the_ready_banner_says_through_which_day_b_series_ncfs_invoice(self):
        self._complete_company_details()
        self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        self.company.l10n_do_fiscal_ecf_only_from = False
        checklist = self._checklist()
        self.assertEqual(checklist.l10n_do_fiscal_setup_next_step, "done")
        self.assertEqual(checklist.l10n_do_fiscal_setup_ecf_only, "No e-CF only date recorded")
        self.assertEqual(checklist.l10n_do_fiscal_setup_ready_message, "Your company is ready to invoice")
        self.company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        self.assertEqual(
            self._checklist().l10n_do_fiscal_setup_ready_message,
            "Your company can invoice with B-series NCFs through 11/14/2026. From 11/15/2026, you will need "
            "electronic invoices.",
        )
        with freeze_time("2026-11-20 16:00:00"):
            self.env["l10n_do_fiscal.contingency"].create(
                {
                    "company_id": self.company.id,
                    "contingency_type": "b_series_15d",
                    "date_start": "2026-11-19",
                    "authority_reference": "OFV total",
                }
            )
            # During a post-cutover contingency, the end date is shown once in ecf_only (not repeated in ready banner).
            self.assertIn("December 3, 2026", self._checklist().l10n_do_fiscal_setup_ecf_only)
            self.assertEqual(self._checklist().l10n_do_fiscal_setup_ready_message, "Your company is ready to invoice")

    @freeze_time("2026-11-20 16:00:00")
    def test_after_the_e_cf_only_date_the_ncfs_point_to_electronic_invoicing(self):
        self._complete_company_details()
        self._activate(self.env.ref("l10n_do_fiscal.b02_ncf"))
        self.company.l10n_do_fiscal_ecf_only_from = False
        self.assertFalse(self._checklist().l10n_do_fiscal_setup_b_series_refused)
        self.company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 15)
        checklist = self._checklist()
        self.assertTrue(checklist.l10n_do_fiscal_setup_b_series_refused)
        self.assertEqual(checklist.l10n_do_fiscal_setup_b02_state, "ready")
        self.assertEqual(
            (checklist.l10n_do_fiscal_setup_numbering_state, checklist.l10n_do_fiscal_setup_numbering_hint),
            ("missing", "To invoice, connect an electronic invoicing service."),
        )
        self.assertEqual(checklist.l10n_do_fiscal_setup_next_step, "numbering")


@tagged("post_install", "-at_install")
class DominicanSetupTourTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "Dominican setup tour",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        admin = cls.env.ref("base.user_admin")
        admin.company_ids |= company
        admin.company_id = company
        admin.lang = "en_US"
        cls.company = company

    def _complete_company_details(self):
        self.company.vat = "131793916"
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"

    def test_a_new_owner_sets_up_the_company_from_a_new_invoice_and_invoices(self):
        record_ecf_only_date(self.company)
        # Odoo shows the Invoicing dashboard, and its journal cards, to users with basic accounting.
        self.env.ref("base.user_admin").group_ids |= self.env.ref("account.group_account_basic")
        with fake_taxpayer_directory({"131793916": payload_response(INDEXA_PAYLOAD)}):
            self.start_tour(
                "/odoo/action-account.action_move_out_invoice_type/new", "l10n_do_fiscal_setup_new_owner", login="admin"
            )
        self.assertEqual(self.company.vat, "131793916")
        self.assertEqual(self.company.partner_id.l10n_do_fiscal_tax_regime, "ordinary")
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].search([("company_id", "=", self.company.id)])
        self.assertRecordValues(
            authorization,
            [{"document_type_id": self.env.ref("l10n_do_fiscal.b02_ncf").id, "state": "active", "next_number": 1}],
        )

    def test_a_refused_invoice_adds_its_ncfs_and_is_confirmed_again(self):
        record_ecf_only_date(self.company)
        self._complete_company_details()
        b02 = self.env.ref("l10n_do_fiscal.b02_ncf")
        suspended = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": b02.id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
            }
        )
        suspended.action_activate()
        suspended.action_suspend()
        product = self.env["product.product"].create({"name": "Consultoría", "type": "service"})
        invoice = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.env["res.partner"].create({"name": "Cliente"}).id,
                    "l10n_latam_document_type_id": b02.id,
                    "invoice_line_ids": [Command.create({"product_id": product.id, "price_unit": 1000})],
                }
            )
        )

        self.start_tour(
            f"/odoo/action-account.action_move_out_invoice_type/{invoice.id}",
            "l10n_do_fiscal_refused_invoice_adds_ncfs",
            login="admin",
        )
        # The refused range left nothing behind: one suspended range and one in use.
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"].search(
            [("company_id", "=", self.company.id)], order="sequence_start"
        )
        self.assertRecordValues(
            authorizations,
            [
                {"sequence_start": 1, "state": "suspended", "next_number": 1},
                {"sequence_start": 51, "state": "active", "next_number": 52},
            ],
        )
        self.assertEqual((invoice.state, invoice._l10n_do_get_ncf()), ("posted", "B0200000051"))

    def test_setup_registers_and_activates_a_b01_authorization(self):
        self._complete_company_details()
        self.start_tour("/odoo/dominican-setup", "l10n_do_fiscal_setup_register_b01_authorization", login="admin")

        authorization = self.env["l10n_do_fiscal.ncf.authorization"].search(
            [
                ("company_id", "=", self.company.id),
                ("document_type_id", "=", self.env.ref("l10n_do_fiscal.b01_ncf").id),
            ]
        )
        self.assertEqual(len(authorization), 1)
        self.assertEqual(
            (authorization.state, authorization.starting_number, authorization.next_number), ("active", 121, 121)
        )
        self.assertFalse(authorization.authority_reference)
        self.assertFalse(authorization.evidence_file)

    def test_a_grande_local_records_its_ecf_only_date_from_the_setup(self):
        self.start_tour("/odoo/dominican-setup", "l10n_do_fiscal_setup_record_ecf_only_date", login="admin")
        self.assertEqual(self.company.l10n_do_fiscal_ecf_only_from, date(2026, 11, 1))

    def test_a_manager_clears_a_refused_draft_by_recording_a_contingency_from_its_alert(self):
        # The localization's own alert: a setup page step that ends the refusal would lead there instead.
        self.enterContext(
            patch.object(type(self.company), "_l10n_do_fiscal_setup_leads_past_refusal", lambda self: False)
        )
        self.company.l10n_do_fiscal_ecf_only_from = date(2026, 11, 1)
        b01 = self.env.ref("l10n_do_fiscal.b01_ncf")
        self._complete_company_details()
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": b01.id,
                "sequence_start": 1,
                "sequence_end": 100,
                "authorized_on": "2020-01-01",
                "valid_through": "2099-12-31",
                "authority_reference": "DGII-TEST",
            }
        )
        authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
        authorization.action_activate()
        buyer = self.env["res.partner"].create({"name": "Cliente con RNC", "vat": "101000007"})
        product = self.env["product.product"].create({"name": "Consultoría", "type": "service"})
        invoice = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": buyer.id,
                    "invoice_date": self.company._l10n_do_fiscal_today(),
                    "l10n_latam_document_type_id": b01.id,
                    "invoice_line_ids": [Command.create({"product_id": product.id, "price_unit": 1000})],
                }
            )
        )

        self.start_tour(
            f"/odoo/action-account.action_move_out_invoice_type/{invoice.id}",
            "l10n_do_fiscal_draft_alert_records_a_contingency",
            login="admin",
        )
        self.assertEqual(
            self.company._l10n_do_fiscal_contingency_days()[0],
            self.company._l10n_do_fiscal_today(),
        )
        self.assertEqual((invoice.state, invoice._l10n_do_get_ncf()), ("posted", "B0100000001"))
