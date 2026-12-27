from datetime import date, datetime, time, timedelta

from freezegun import freeze_time
from odoo import Command
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes

RNC = "131793916"
BUYER_RNC = "101850043"
TODAY = date(2026, 10, 19)
# Noon in Santo Domingo: authorization dates count Dominican days.
NOON = timedelta(hours=16)


@tagged("post_install", "-at_install")
@freeze_time(datetime.combine(TODAY, time()) + NOON)
class NextAuthorizationAlertTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company, other_company = cls.env["res.company"].create(
            [
                {
                    "name": name,
                    "country_id": cls.env.ref("base.do").id,
                    "currency_id": cls.env.ref("base.DOP").id,
                }
                for name in ("Colmado Avisado", "Otra Empresa")
            ]
        )
        company.vat = RNC
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.manager, cls.billing_clerk, cls.other_company_manager = (
            new_test_user(
                cls.env,
                login=login,
                groups=groups,
                company_id=user_company.id,
                company_ids=[Command.set(user_company.ids)],
            )
            for login, groups, user_company in (
                ("ncf_manager", "account.group_account_manager", company),
                ("ncf_clerk", "account.group_account_invoice", company),
                ("other_manager", "account.group_account_manager", other_company),
            )
        )
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        cls.authorizations = cls.env["l10n_do_fiscal.ncf.authorization"]
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.b02 = cls.env.ref("l10n_do_fiscal.b02_ncf")
        cls.reminder = cls.env.ref("l10n_do_fiscal.mail_activity_type_register_next_authorization")
        cls.service = cls.env["product.product"].create({"name": "Consultoría", "type": "service"})
        cls.buyer = cls.env["res.partner"].create({"name": "Cliente", "vat": BUYER_RNC})

    def _activate(self, document_type, sequence_start, sequence_end, valid_through=None, authorized_on="2026-10-01"):
        authorization = self.authorizations.create(
            {
                "company_id": self.company.id,
                "document_type_id": document_type.id,
                "sequence_start": sequence_start,
                "sequence_end": sequence_end,
                "authorized_on": authorized_on,
                "valid_through": valid_through or (TODAY + timedelta(days=365) if document_type == self.b01 else False),
                "authority_reference": f"DGII-{document_type.doc_code_prefix}-{sequence_start}",
            }
        )
        authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
        authorization.action_activate()
        return authorization

    def _due(self, document_type):
        return self.authorizations._l10n_do_fiscal_due_authorization(self.company, document_type)

    @staticmethod
    def _numbers_notice(count, document_type):
        return (
            f"{count} {document_type} numbers are left. Request the next authorization in the DGII Oficina Virtual "
            "and add its NCFs in Odoo."
        )

    @staticmethod
    def _expiry_notice(expiry):
        return (
            f"The Factura de Crédito Fiscal (B01) authorization expires on {expiry}. Request the next authorization "
            "in the DGII Oficina Virtual and add its NCFs in Odoo."
        )

    def _reminders(self, authorizations):
        return (
            self.env["mail.activity"]
            .with_context(active_test=False)
            .search(
                [
                    ("res_model", "=", authorizations._name),
                    ("res_id", "in", authorizations.ids),
                    ("activity_type_id", "=", self.reminder.id),
                ]
            )
        )

    def _draft_invoice(self, document_type):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.buyer.id,
                "invoice_date": TODAY,
                "l10n_latam_document_type_id": document_type.id,
                "invoice_line_ids": [Command.create({"product_id": self.service.id, "price_unit": 1000})],
            }
        )

    def test_the_numbers_left_alert_starts_at_its_threshold(self):
        authorization = self._activate(self.b02, 1, 51)
        self.assertEqual(authorization.numbers_left, 51)
        self.assertFalse(self._due(self.b02))
        self.assertFalse(authorization.needs_next_authorization)
        self.assertNotIn("l10n_do_fiscal_next_authorization", self._draft_invoice(self.b02).alerts or {})

        self.authorizations._l10n_do_fiscal_reserve_next_number(self.company, self.b02, TODAY)
        authorization.invalidate_recordset(["needs_next_authorization"])
        self.assertEqual(authorization.numbers_left, 50)
        self.assertEqual(self._due(self.b02), authorization)
        self.assertTrue(authorization.needs_next_authorization)
        self.assertEqual(
            self._draft_invoice(self.b02).alerts["l10n_do_fiscal_next_authorization"],
            {"level": "warning", "message": self._numbers_notice(50, "Factura de Consumo (B02)")},
        )

        self.env["ir.config_parameter"].sudo().set_int("l10n_do_fiscal.ncf_alert_numbers_left", 49)
        self.assertFalse(self._due(self.b02))

    def test_the_expiry_alert_starts_at_its_threshold(self):
        authorization = self._activate(self.b01, 1, 1000, valid_through=TODAY + timedelta(days=31))
        self.assertFalse(self._due(self.b01))

        with freeze_time(datetime.combine(TODAY, time()) + NOON + timedelta(days=1)):
            self.assertEqual(self._due(self.b01), authorization)
            self.assertEqual(
                self._draft_invoice(self.b01).alerts["l10n_do_fiscal_next_authorization"]["message"],
                self._expiry_notice("11/19/2026"),
            )

        with freeze_time(datetime.combine(TODAY, time()) + NOON + timedelta(days=32)):
            self.assertEqual(self._due(self.b01), authorization)
            self.assertEqual(
                authorization._l10n_do_fiscal_renewal_notice(),
                "The Factura de Crédito Fiscal (B01) authorization has expired. Add the NCFs of the new DGII "
                "authorization to keep numbering.",
            )

        # A 2026 B02 without valid_through follows NG 06-2018 Art. 6 (expires 31 Dec 2027) and warns in Dec 2027.
        b02_2026 = self._activate(self.b02, 1, 51, authorized_on="2026-10-01")
        with freeze_time(datetime(2027, 11, 1, 16, 0, 0)):
            self.assertFalse(self._due(self.b02))
        with freeze_time(datetime(2027, 12, 10, 16, 0, 0)):
            self.assertEqual(self._due(self.b02), b02_2026)
            self.assertIn("expires on 12/31/2027", b02_2026._l10n_do_fiscal_renewal_notice())
        with freeze_time(datetime(2028, 1, 1, 16, 0, 0)):
            self.assertEqual(self._due(self.b02), b02_2026)
            self.assertIn("has expired", b02_2026._l10n_do_fiscal_renewal_notice())
        b02_2026.action_suspend()

        # A 2025 B02 without valid_through lapses on 1 January 2027 (Aviso 20-26) and warns in December 2026.
        b02_2025 = self._activate(self.b02, 52, 500, authorized_on="2025-06-01")
        with freeze_time(datetime(2026, 12, 10, 16, 0, 0)):
            self.assertEqual(self._due(self.b02), b02_2025)
            self.assertIn("expires on 12/31/2026", b02_2025._l10n_do_fiscal_renewal_notice())
        with freeze_time(datetime(2027, 1, 1, 16, 0, 0)):
            self.assertEqual(self._due(self.b02), b02_2025)
            self.assertIn("has expired", b02_2025._l10n_do_fiscal_renewal_notice())
        b02_2025.action_suspend()

        # A B02 with an explicit valid_through warns and expires on that date.
        b02_expiring = self._activate(self.b02, 501, 1000, valid_through=TODAY + timedelta(days=15))
        self.assertEqual(self._due(self.b02), b02_expiring)
        self.assertIn("Factura de Consumo (B02)", b02_expiring._l10n_do_fiscal_renewal_notice())

    def test_an_authorization_registered_ahead_takes_over_without_an_alert(self):
        current = self._activate(self.b01, 1, 10, authorized_on="2026-01-01")
        queued = self._activate(self.b01, 11, 1000)
        self.assertFalse(self._due(self.b01))
        self.assertFalse((current | queued).filtered("needs_next_authorization"))

        numbers = [
            self.authorizations._l10n_do_fiscal_reserve_next_number(self.company, self.b01, TODAY)["sequence_number"]
            for _ in range(11)
        ]
        self.assertEqual(numbers, list(range(1, 12)))
        self.assertEqual((current.state, queued.state, queued.next_number), ("exhausted", "active", 12))
        self.authorizations._cron_schedule_next_authorization_activities()
        self.assertFalse(self._reminders(current | queued))

    def test_an_authorization_valid_past_the_window_covers_one_that_expires(self):
        expiring = self._activate(
            self.b01, 1, 1000, valid_through=TODAY + timedelta(days=10), authorized_on="2026-01-01"
        )
        self.assertEqual(self._due(self.b01), expiring)
        self.assertEqual(expiring._l10n_do_fiscal_renewal_notice(), self._expiry_notice("10/29/2026"))

        # Numbering stops with the expiring range when the next one holds too few numbers.
        self._activate(self.b01, 1001, 1050)
        self.assertEqual(self._due(self.b01), expiring)
        self.assertEqual(expiring._l10n_do_fiscal_renewal_notice(), self._expiry_notice("10/29/2026"))

        self._activate(self.b01, 1051, 2000)
        self.assertFalse(self._due(self.b01))
        self.assertFalse(expiring.needs_next_authorization)

    def test_the_reminder_goes_once_to_each_accounting_administrator_of_the_company(self):
        authorization = self._activate(self.b02, 1, 50)
        self.authorizations._cron_schedule_next_authorization_activities()
        reminders = self._reminders(authorization)
        self.assertIn(self.manager, reminders.user_id)
        self.assertNotIn(self.billing_clerk, reminders.user_id)
        self.assertNotIn(self.other_company_manager, reminders.user_id)
        self.assertEqual(len(reminders), len(reminders.user_id))
        manager_reminder = reminders.filtered(lambda reminder: reminder.user_id == self.manager)
        self.assertIn(self._numbers_notice(50, "Factura de Consumo (B02)"), manager_reminder.note)

        self.authorizations._cron_schedule_next_authorization_activities()
        self.assertEqual(self._reminders(authorization), reminders)

        manager_reminder.with_user(self.manager).action_done()
        self.assertFalse(manager_reminder.active)
        self.authorizations._cron_schedule_next_authorization_activities()
        self.assertEqual(self._reminders(authorization), reminders)

    def test_from_the_e_cf_only_date_a_refused_draft_and_the_reminders_leave_out_the_next_authorization(self):
        authorization = self._activate(self.b02, 1, 50)
        self.company.l10n_do_fiscal_ecf_only_from = TODAY
        draft = self._draft_invoice(self.b02)

        self.assertTrue(self.company._l10n_do_fiscal_b_series_refusal(TODAY))
        self.assertNotIn("l10n_do_fiscal_next_authorization", draft.alerts)
        self.authorizations._cron_schedule_next_authorization_activities()
        self.assertFalse(self._reminders(authorization))
