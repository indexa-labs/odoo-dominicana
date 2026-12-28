from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import HttpCase, new_test_user, tagged
from odoo.tools import BinaryBytes

from ..wizards import dgii_report
from .common import record_ecf_only_date

RNC = "131793916"
BUYER_RNC = "101850043"
BUYER_CEDULA = "00113918205"

# The 23 fields of a 607 detail line, in file order.
COLUMNS = (
    "buyer id,id type,ncf,modified ncf,income type,date,withholding date,amount,itbis,itbis withheld,"
    "itbis perceived,isr withheld,isr perceived,isc,other taxes,tip,cash,bank,card,credit,gift,swap,other form"
).split(",")


def row(**values):
    """A 607 detail line from the named fields; the others stay empty."""
    names = {name.replace(" ", "_"): name for name in COLUMNS}
    unknown = set(values) - set(names)
    assert not unknown, unknown
    return "|".join(values.get(name.replace(" ", "_"), "") for name in COLUMNS)


@tagged("post_install", "-at_install")
class DgiiReportTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        dop, usd = cls.env.ref("base.DOP"), cls.env.ref("base.USD")
        dop.active = usd.active = True
        company = cls.env["res.company"].create(
            {"name": "Ferretería Reportada", "country_id": cls.env.ref("base.do").id, "currency_id": dop.id}
        )
        company.vat = RNC
        record_ecf_only_date(company)
        cls.manager = new_test_user(
            cls.env,
            login="dgii_manager",
            groups="account.group_account_manager",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))
        cls.company = company.with_env(cls.env)
        chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.itbis = chart.ref("tax_18_sale")
        cls.isr_sale = chart.ref("ret_10_income_person_sale")
        withholding_account = cls.isr_sale.invoice_repartition_line_ids.mapped("account_id")[:1]
        cls.itbis_withhold_sale = cls.env["account.tax"].create(
            {
                "name": "30% ITBIS Retenido Ventas",
                "type_tax_use": "sale",
                "amount_type": "percent",
                "amount": -5.4,
                "is_withholding_tax": True,
                "tax_group_id": chart.ref("tax_group_itbis_retencion_30").id,
                "company_id": company.id,
                "invoice_repartition_line_ids": [
                    Command.create({"repartition_type": "base"}),
                    Command.create({"repartition_type": "tax", "account_id": withholding_account.id}),
                ],
                "refund_repartition_line_ids": [
                    Command.create({"repartition_type": "base"}),
                    Command.create({"repartition_type": "tax", "account_id": withholding_account.id}),
                ],
            }
        )
        cls.env["res.currency.rate"].create(
            {"currency_id": usd.id, "company_id": company.id, "name": "2026-01-01", "rate": 1 / 60}
        )
        for xmlid in ("b01_ncf", "b02_ncf", "b04_ncf"):
            authorization = cls.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": company.id,
                    "document_type_id": cls.env.ref(f"l10n_do_fiscal.{xmlid}").id,
                    "sequence_start": 1,
                    "sequence_end": 100,
                    "authorized_on": "2020-01-01",
                    "valid_through": "2099-12-31",
                    "authority_reference": "DGII-TEST",
                }
            )
            authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
            authorization.action_activate()
        cls.company_buyer = cls.env["res.partner"].create({"name": "Cliente con RNC", "vat": BUYER_RNC})
        cls.person_buyer = cls.env["res.partner"].create({"name": "Cliente con cédula", "vat": BUYER_CEDULA})
        cls.foreign_buyer = cls.env["res.partner"].create(
            {"name": "Turista Extranjero", "vat": "p-12345678", "country_id": cls.env.ref("base.us").id}
        )
        cls.anonymous = cls.env["res.partner"].create({"name": "Consumidor Final"})
        cls.cash = cls.env["account.journal"].create(
            {"name": "Caja", "type": "cash", "code": "CAJA", "company_id": company.id}
        )
        cls.bank = cls.env["account.journal"].create(
            {"name": "Banco", "type": "bank", "code": "BANC", "company_id": company.id}
        )
        cls.swap = cls.env["account.journal"].create(
            {
                "name": "Permuta",
                "type": "bank",
                "code": "PERM",
                "company_id": company.id,
                "l10n_do_payment_form": "barter",
            }
        )

    def _invoice(
        self,
        partner=None,
        price=1000,
        date="2026-09-05",
        document="b01_ncf",
        currency=None,
        taxes=True,
        post=True,
    ):
        if taxes is True:
            tax_ids = self.itbis.ids
        elif taxes is False:
            tax_ids = []
        else:
            tax_ids = taxes.ids
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": (partner or self.company_buyer).id,
                "invoice_date": date,
                "l10n_latam_document_type_id": self.env.ref(f"l10n_do_fiscal.{document}").id,
                "currency_id": (currency or self.company.currency_id).id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Servicio",
                            "quantity": 1,
                            "price_unit": price,
                            "tax_ids": tax_ids,
                        }
                    )
                ],
            }
        )
        if post:
            invoice.action_post()
        return invoice

    def _credit_note(self, invoice, partner=None, price=None, date=None, taxes=True, post=True):
        if taxes is True:
            tax_ids = self.itbis.ids
        elif taxes is False:
            tax_ids = []
        else:
            tax_ids = taxes.ids
        note = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": (partner or invoice.partner_id).id,
                "invoice_date": date or invoice.invoice_date,
                "reversed_entry_id": invoice.id,
                "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b04_ncf").id,
                "currency_id": invoice.currency_id.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Devolución",
                            "quantity": 1,
                            "price_unit": invoice.amount_untaxed if price is None else price,
                            "tax_ids": tax_ids,
                        }
                    )
                ],
            }
        )
        if post:
            note.action_post()
        return note

    def _pay(self, invoice, journal=None, date="2026-09-10", amount=None, withholdings=None, payment_method_line=None):
        vals = {"journal_id": (journal or self.bank).id, "payment_date": date}
        if payment_method_line:
            vals["payment_method_line_id"] = payment_method_line.id
        register = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create(vals)
        )
        if withholdings:
            register.withhold = "withhold_pay"
            register.withholding_line_ids = [
                Command.clear(),
                *[
                    Command.create(
                        {
                            "tax_id": tax.id,
                            "account_id": tax.invoice_repartition_line_ids.mapped("account_id")[:1].id,
                            "base_amount": base_amount,
                        }
                    )
                    for tax, base_amount in withholdings
                ],
            ]
        if amount is not None:
            register.amount = amount
        return register._create_payments()

    def _report(self, report_type="607", month="9", year=2026):
        wizard = (
            self.env["l10n_do_fiscal.dgii.report"]
            .with_user(self.manager)
            .create(
                {
                    "report_type": report_type,
                    "month": str(month),
                    "year": year,
                }
            )
        )
        wizard.action_download()
        return wizard.file_data.content.decode(), wizard

    def test_the_download_action_serves_the_file_to_the_browser(self):
        self._invoice()
        wizard = (
            self.env["l10n_do_fiscal.dgii.report"]
            .with_user(self.manager)
            .create({"report_type": "607", "month": "9", "year": 2026})
        )
        url = wizard.action_download()["url"]

        self.authenticate("dgii_manager", "dgii_manager")
        response = self.url_open(url)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["Content-Disposition"].endswith(f"DGII_F_607_{RNC}_202609.txt"))
        self.assertEqual(response.content, wizard.file_data.content)

    def test_607_header_crlf_credit_sale_and_usd_conversion(self):
        inv_dop = self._invoice(price=1000, date="2026-09-05")
        inv_usd = self._invoice(price=100, date="2026-09-06", currency=self.env.ref("base.USD"))

        content, _wizard = self._report("607", 9, 2026)

        self.assertFalse(content.endswith("\r\n"))
        self.assertEqual(
            content.split("\r\n"),
            [
                f"607|{RNC}|202609|2",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_dop._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260905",
                    amount="1000.00",
                    itbis="180.00",
                    credit="1180.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_usd._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260906",
                    amount="6000.00",
                    itbis="1080.00",
                    credit="7080.00",
                ),
            ],
        )

    def test_607_original_b02_threshold_fallback_and_conflict(self):
        # Small consumer invoice (< 250,000 DOP untaxed): omitted from 607 detail, summarized in wizard.
        small_b02 = self._invoice(partner=self.anonymous, price=1000, date="2026-09-01", document="b02_ncf")
        small_note = self._credit_note(small_b02, partner=self.anonymous, price=1000, date="2026-09-02")

        # Consumer invoice with untaxed < 250,000 (220,000) even though total >= 250,000 (259,600):
        # DGII Pre-Validador filters 607 B02 detail by untaxed amount, so it must stay out of 607 detail.
        mid_b02 = self._invoice(partner=self.person_buyer, price=220000, date="2026-09-03", document="b02_ncf")
        mid_note = self._credit_note(mid_b02, partner=self.anonymous, price=5000, date="2026-09-04")

        # Consumer invoice with untaxed >= 250,000 (250,000): listed in 607 detail AND counted in consumer summary.
        large_b02 = self._invoice(partner=self.person_buyer, price=250000, date="2026-09-05", document="b02_ncf")
        # Credit note with anonymous partner falls back to original B02's buyer ID.
        fallback_note = self._credit_note(large_b02, partner=self.anonymous, price=10000, date="2026-09-06")

        content, wizard = self._report("607", 9, 2026)

        # Consumer summary includes ALL B02 invoices (< 250k and >= 250k untaxed), never double-counted.
        self.assertEqual((wizard.consumer_count, wizard.consumer_amount), (3, 471000.0))
        self.assertEqual(
            content.split("\r\n"),
            [
                f"607|{RNC}|202609|4",
                row(
                    ncf=small_note._l10n_do_get_ncf(),
                    modified_ncf=small_b02._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260902",
                    amount="1000.00",
                    itbis="180.00",
                ),
                row(
                    buyer_id=BUYER_CEDULA,
                    id_type="2",
                    ncf=mid_note._l10n_do_get_ncf(),
                    modified_ncf=mid_b02._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260904",
                    amount="5000.00",
                    itbis="900.00",
                ),
                row(
                    buyer_id=BUYER_CEDULA,
                    id_type="2",
                    ncf=large_b02._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260905",
                    amount="250000.00",
                    itbis="45000.00",
                    credit="283200.00",
                    other_form="11800.00",
                ),
                row(
                    buyer_id=BUYER_CEDULA,
                    id_type="2",
                    ncf=fallback_note._l10n_do_get_ncf(),
                    modified_ncf=large_b02._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260906",
                    amount="10000.00",
                    itbis="1800.00",
                ),
            ],
        )

        # Conflicting buyer ID between credit note and original document stops the report.
        self._credit_note(large_b02, partner=self.company_buyer, price=1000, date="2026-09-07")
        with self.assertRaisesRegex(UserError, "does not match the original document"):
            self._report("607", 9, 2026)

    def test_607_high_value_b02_allows_foreign_type_3_id(self):
        foreign_b02 = self._invoice(partner=self.foreign_buyer, price=260000, date="2026-09-08", document="b02_ncf")

        content, wizard = self._report("607", 9, 2026)

        self.assertEqual((wizard.consumer_count, wizard.consumer_amount), (1, 260000.0))
        self.assertEqual(
            content.split("\r\n"),
            [
                f"607|{RNC}|202609|1",
                row(
                    buyer_id="P12345678",
                    id_type="3",
                    ncf=foreign_b02._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260908",
                    amount="260000.00",
                    itbis="46800.00",
                    credit="306800.00",
                ),
            ],
        )

    def test_607_payment_forms_including_swap(self):
        inv_cash = self._invoice(price=1000, date="2026-09-05")
        self._pay(inv_cash, journal=self.cash, date="2026-09-06")

        inv_swap = self._invoice(price=2000, date="2026-09-07")
        self._pay(inv_swap, journal=self.swap, date="2026-09-08")

        # One bank journal distinguishes bank transfers from card settlements via payment method lines.
        manual_in = self.env.ref("account.account_payment_method_manual_in")
        card_method_line = self.env["account.payment.method.line"].create(
            {
                "name": "Card Settlement",
                "payment_method_id": manual_in.id,
                "journal_id": self.bank.id,
                "l10n_do_payment_form": "card",
            }
        )
        inv_card = self._invoice(price=1500, date="2026-09-09")
        self._pay(inv_card, journal=self.bank, date="2026-09-10", payment_method_line=card_method_line)

        content, _wizard = self._report("607", 9, 2026)
        self.assertEqual(
            content.split("\r\n"),
            [
                f"607|{RNC}|202609|3",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_cash._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260905",
                    amount="1000.00",
                    itbis="180.00",
                    cash="1180.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_swap._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260907",
                    amount="2000.00",
                    itbis="360.00",
                    swap="2360.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_card._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260909",
                    amount="1500.00",
                    itbis="270.00",
                    card="1770.00",
                ),
            ],
        )

    def test_607_payment_time_withholding_same_and_later_month(self):
        # Invoice 1: August invoice paid with withholding in August (partial) and September (remaining).
        inv_aug = self._invoice(price=1000, date="2026-08-15")
        self._pay(
            inv_aug,
            journal=self.bank,
            date="2026-08-20",
            amount=500,
            withholdings=[(self.itbis_withhold_sale, 500)],
        )
        self._pay(
            inv_aug,
            journal=self.bank,
            date="2026-09-12",
            amount=680,
            withholdings=[(self.itbis_withhold_sale, 1000)],
        )

        # Invoice 2: August invoice paid in September WITHOUT withholding (must NOT repeat in September).
        inv_plain = self._invoice(price=500, date="2026-08-18")
        self._pay(inv_plain, journal=self.bank, date="2026-09-14")

        # August 607: only August withholding (27.00) on inv_aug, inv_plain on credit.
        aug_content, _wizard = self._report("607", 8, 2026)
        self.assertEqual(
            aug_content.split("\r\n"),
            [
                f"607|{RNC}|202608|2",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_aug._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260815",
                    withholding_date="20260820",
                    amount="1000.00",
                    itbis="180.00",
                    itbis_withheld="27.00",
                    bank="473.00",
                    credit="680.00",
                    other_form="27.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_plain._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260818",
                    amount="500.00",
                    itbis="90.00",
                    credit="590.00",
                ),
            ],
        )

        # September 607: only inv_aug with September withholding (54.00), never doubling August's 27.00 or inv_plain.
        sep_content, _wizard = self._report("607", 9, 2026)
        self.assertEqual(
            sep_content.split("\r\n"),
            [
                f"607|{RNC}|202609|1",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_aug._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260815",
                    withholding_date="20260912",
                    amount="1000.00",
                    itbis="180.00",
                    itbis_withheld="54.00",
                    bank="626.00",
                    credit="500.00",
                    other_form="54.00",
                ),
            ],
        )

    def test_607_invoice_line_withholding_unpaid_paid_later_and_credit_note(self):
        taxes = self.itbis | self.isr_sale

        # Unpaid in August, paid by bank in September -> balances to gross 1180 in both months.
        inv_later = self._invoice(price=1000, date="2026-08-10", taxes=taxes)
        self._pay(inv_later, journal=self.bank, date="2026-09-05")

        # Paid by bank in same month (August).
        inv_same = self._invoice(price=1000, date="2026-08-12", taxes=taxes)
        self._pay(inv_same, journal=self.bank, date="2026-08-15")

        # Settled solely by credit note in August -> NOT recognized as customer withholding.
        inv_cn = self._invoice(price=1000, date="2026-08-20", taxes=taxes)
        cn = self._credit_note(inv_cn, price=1000, date="2026-08-21", taxes=taxes)

        aug_content, _wizard = self._report("607", 8, 2026)
        self.assertEqual(
            aug_content.split("\r\n"),
            [
                f"607|{RNC}|202608|4",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_later._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260810",
                    amount="1000.00",
                    itbis="180.00",
                    credit="1180.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_same._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260812",
                    withholding_date="20260815",
                    amount="1000.00",
                    itbis="180.00",
                    isr_withheld="100.00",
                    bank="1080.00",
                    other_form="100.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_cn._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260820",
                    amount="1000.00",
                    itbis="180.00",
                    other_form="1180.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=cn._l10n_do_get_ncf(),
                    modified_ncf=inv_cn._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260821",
                    amount="1000.00",
                    itbis="180.00",
                ),
            ],
        )

        # September 607: inv_later recognized when paid by bank; inv_same already settled in August so omitted.
        sep_content, _wizard = self._report("607", 9, 2026)
        self.assertEqual(
            sep_content.split("\r\n"),
            [
                f"607|{RNC}|202609|1",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=inv_later._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260810",
                    withholding_date="20260905",
                    amount="1000.00",
                    itbis="180.00",
                    isr_withheld="100.00",
                    bank="1080.00",
                    other_form="100.00",
                ),
            ],
        )

    def test_608_cancelled_numbers_validation_row_and_empty_month(self):
        # Empty month produces header with 0 count ("en cero").
        empty_content, _wizard = self._report("608", 7, 2026)
        self.assertEqual(empty_content, f"608|{RNC}|202607|0")

        # Posted B-series invoice voided via the manager annulment wizard appears in 608 and leaves 607.
        posted = self._invoice(date="2026-09-05")
        posted_ncf = posted._l10n_do_get_ncf()
        (
            self.env["l10n_do_fiscal.ncf.annulment"]
            .with_user(self.manager)
            .with_context(active_model="account.move", active_id=posted.id)
            .create({"annulled_on": "2026-09-10", "annulment_reason": "02"})
            .action_annul()
        )

        # Spoiled unused B-series number also appears in 608 on its annulment date.
        b01_auth = self.env["l10n_do_fiscal.ncf.authorization"].search(
            [
                ("company_id", "=", self.company.id),
                ("document_type_id", "=", self.env.ref("l10n_do_fiscal.b01_ncf").id),
                ("state", "=", "active"),
            ],
            limit=1,
        )
        spoiled_seq = b01_auth.next_number
        spoiled_ncf = f"B01{spoiled_seq:08d}"
        (
            self.env["l10n_do_fiscal.ncf.annulment"]
            .with_user(self.manager)
            .create(
                {
                    "mode": "unused_range",
                    "company_id": self.company.id,
                    "authorization_id": b01_auth.id,
                    "sequence_start": spoiled_seq,
                    "sequence_end": spoiled_seq,
                    "annulled_on": "2026-09-12",
                    "annulment_reason": "01",
                }
            )
            .action_annul()
        )

        # Annulled number in October must not appear in September's 608.
        oct_seq = b01_auth.next_number
        (
            self.env["l10n_do_fiscal.ncf.annulment"]
            .with_user(self.manager)
            .create(
                {
                    "mode": "unused_range",
                    "company_id": self.company.id,
                    "authorization_id": b01_auth.id,
                    "sequence_start": oct_seq,
                    "sequence_end": oct_seq,
                    "annulled_on": "2026-10-02",
                    "annulment_reason": "01",
                }
            )
            .action_annul()
        )

        content, _wizard = self._report("608", 9, 2026)
        self.assertEqual(
            content,
            f"608|{RNC}|202609|2\r\n{posted_ncf}|20260910|02\r\n{spoiled_ncf}|20260912|01",
        )
        # Voided invoice must not be emitted in 607.
        sales_content, _wizard = self._report("607", 9, 2026)
        self.assertEqual(sales_content, f"607|{RNC}|202609|0")

        # Exceeding the 4,999-row DGII Format 608 limit raises a clear UserError.
        with (
            patch.object(dgii_report, "MAX_608_ROWS", 1),
            self.assertRaisesRegex(UserError, "at most 1 rows per file"),
        ):
            self._report("608", 9, 2026)

        # Legacy pre-upgrade cancelled B-series draft without a reason stops the 608 report with an actionable error.
        legacy_draft = self._invoice(date="2026-09-14", post=False)
        legacy_draft.l10n_latam_document_number = "B0100000099"
        legacy_draft.button_cancel()
        with self.assertRaisesRegex(UserError, "B0100000099: choose its void reason"):
            self._report("608", 9, 2026)

        # Once its void reason is set, the legacy cancelled draft exports cleanly in 608.
        legacy_draft.l10n_do_fiscal_cancellation_type = "05"
        # A legacy cancelled draft whose NCF is already covered by an ncf.number record is deduplicated.
        duplicate_draft = self._invoice(date="2026-09-13", post=False)
        duplicate_draft.l10n_latam_document_number = spoiled_ncf
        duplicate_draft.button_cancel()

        legacy_content, _wizard = self._report("608", 9, 2026)
        self.assertEqual(
            legacy_content,
            f"608|{RNC}|202609|3\r\n{posted_ncf}|20260910|02\r\n{spoiled_ncf}|20260912|01\r\nB0100000099|20260914|05",
        )

    def test_607_always_excludes_electronic_invoices_and_e32_summary(self):
        self.assertNotIn("include_electronic", self.env["l10n_do_fiscal.dgii.report"]._fields)
        e31 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E31")], limit=1
        )
        e32 = self.env["l10n_latam.document.type"].search(
            [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", "E32")], limit=1
        )
        for doc_type, number, partner, price in (
            (e31, "E310000000001", self.company_buyer, 1000),
            (e32, "E320000000001", self.person_buyer, 300000),
        ):
            ecf = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "partner_id": partner.id,
                    "invoice_date": "2026-09-15",
                    "l10n_latam_document_type_id": doc_type.id,
                    "l10n_latam_document_number": number,
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Servicio", "quantity": 1, "price_unit": price, "tax_ids": self.itbis.ids}
                        )
                    ],
                }
            )
            # Mark posted without an e-CF issuer module to verify 607 and consumer summary never include e-CFs.
            ecf.write({"state": "posted"})

        excluded_content, wizard = self._report("607", 9, 2026)
        self.assertEqual(excluded_content, f"607|{RNC}|202609|0")
        self.assertEqual((wizard.consumer_count, wizard.consumer_amount), (0, 0.0))

    def test_607_and_608_consolidate_tax_unit_branches_and_guard_partial_access(self):
        branch = self.env["res.company"].create(
            {
                "name": "Sucursal Santiago",
                "parent_id": self.company.id,
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.company.currency_id.id,
            }
        )
        self.env["account.chart.template"].try_loading("do", branch, install_demo=False)
        self.manager.company_ids |= branch
        unit_ids = [self.company.id, branch.id]
        env_unit = self.env(context=dict(self.env.context, allowed_company_ids=unit_ids))

        anchor_inv = self._invoice(price=1000, date="2026-09-05")
        branch_itbis = env_unit["account.chart.template"].with_company(branch).ref("tax_18_sale")
        branch_inv = (
            env_unit["account.move"]
            .with_company(branch)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": branch.id,
                    "partner_id": self.company_buyer.id,
                    "invoice_date": "2026-09-06",
                    "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Servicio Sucursal",
                                "quantity": 1,
                                "price_unit": 2000,
                                "tax_ids": branch_itbis.ids,
                            }
                        )
                    ],
                }
            )
        )
        branch_inv.action_post()

        # Without the branch enabled in allowed_company_ids, generating 607/608 raises a clear UserError.
        with self.assertRaisesRegex(UserError, "Sucursal Santiago"):
            self._report("607", 9, 2026)

        def download(report_type, company):
            wizard = (
                self.env["l10n_do_fiscal.dgii.report"]
                .with_user(self.manager)
                .with_company(company)
                .with_context(allowed_company_ids=unit_ids)
                .create({"report_type": report_type, "month": "9", "year": 2026})
            )
            wizard.action_download()
            return wizard.file_data.content.decode()

        # Anchor's 607 includes both Anchor's and Branch's B01 invoices, and Branch's 607 produces the identical file.
        anchor_607 = download("607", self.company)
        branch_607 = download("607", branch)
        self.assertEqual(anchor_607, branch_607)
        self.assertEqual(
            anchor_607.split("\r\n"),
            [
                f"607|{RNC}|202609|2",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=anchor_inv._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260905",
                    amount="1000.00",
                    itbis="180.00",
                    credit="1180.00",
                ),
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=branch_inv._l10n_do_get_ncf(),
                    income_type="1",
                    date="20260906",
                    amount="2000.00",
                    itbis="360.00",
                    credit="2360.00",
                ),
            ],
        )

        # Void Branch's B01 -> Anchor's and Branch's 608 both include Branch's voided NCF under Anchor's RNC.
        branch_ncf = branch_inv._l10n_do_get_ncf()
        (
            self.env["l10n_do_fiscal.ncf.annulment"]
            .with_user(self.manager)
            .with_company(branch)
            .with_context(allowed_company_ids=unit_ids, active_model="account.move", active_id=branch_inv.id)
            .create({"annulled_on": "2026-09-10", "annulment_reason": "02"})
            .action_annul()
        )
        anchor_608 = download("608", self.company)
        branch_608 = download("608", branch)
        self.assertEqual(anchor_608, branch_608)
        self.assertEqual(anchor_608, f"608|{RNC}|202609|1\r\n{branch_ncf}|20260910|02")

    def test_607_and_608_include_archived_tax_unit_branch(self):
        branch = self.env["res.company"].create(
            {
                "name": "Sucursal Archivada",
                "parent_id": self.company.id,
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.company.currency_id.id,
            }
        )
        self.env["account.chart.template"].try_loading("do", branch, install_demo=False)
        self.manager.company_ids |= branch
        unit_ids = [self.company.id, branch.id]
        env_unit = self.env(context=dict(self.env.context, allowed_company_ids=unit_ids))
        branch_itbis = env_unit["account.chart.template"].with_company(branch).ref("tax_18_sale")

        def branch_invoice(price, inv_date):
            inv = (
                env_unit["account.move"]
                .with_company(branch)
                .create(
                    {
                        "move_type": "out_invoice",
                        "company_id": branch.id,
                        "partner_id": self.company_buyer.id,
                        "invoice_date": inv_date,
                        "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                        "invoice_line_ids": [
                            Command.create(
                                {"name": "Servicio", "quantity": 1, "price_unit": price, "tax_ids": branch_itbis.ids}
                            )
                        ],
                    }
                )
            )
            inv.action_post()
            return inv

        kept_inv = branch_invoice(1000, "2026-09-05")
        void_inv = branch_invoice(2000, "2026-09-06")
        kept_ncf = kept_inv._l10n_do_get_ncf()
        void_ncf = void_inv._l10n_do_get_ncf()
        (
            self.env["l10n_do_fiscal.ncf.annulment"]
            .with_user(self.manager)
            .with_company(branch)
            .with_context(allowed_company_ids=unit_ids, active_model="account.move", active_id=void_inv.id)
            .create({"annulled_on": "2026-09-10", "annulment_reason": "02"})
            .action_annul()
        )

        # Archive the branch; Anchor's 607 and 608 must still include the archived branch's documents.
        branch.active = False

        content_607, _wizard = self._report("607", 9, 2026)
        self.assertEqual(
            content_607.split("\r\n"),
            [
                f"607|{RNC}|202609|1",
                row(
                    buyer_id=BUYER_RNC,
                    id_type="1",
                    ncf=kept_ncf,
                    income_type="1",
                    date="20260905",
                    amount="1000.00",
                    itbis="180.00",
                    credit="1180.00",
                ),
            ],
        )
        content_608, _wizard = self._report("608", 9, 2026)
        self.assertEqual(content_608, f"608|{RNC}|202609|1\r\n{void_ncf}|20260910|02")

    def test_607_payment_form_snapshot_survives_journal_form_change(self):
        card_journal = self.env["account.journal"].create(
            {
                "name": "Banco Tarjeta",
                "type": "bank",
                "code": "BTAR",
                "company_id": self.company.id,
                "l10n_do_payment_form": "card",
            }
        )
        manual_in = self.env.ref("account.account_payment_method_manual_in")
        method_line = card_journal.inbound_payment_method_line_ids.filtered(
            lambda line: line.payment_method_id == manual_in
        )[:1]
        method_line.l10n_do_payment_form = False

        inv_card = self._invoice(price=1500, date="2026-09-09")
        payment = self._pay(inv_card, journal=card_journal, date="2026-09-10", payment_method_line=method_line)
        self.assertEqual(payment.l10n_do_payment_form, "card")

        before, _wizard = self._report("607", 9, 2026)
        self.assertIn(f"|{inv_card._l10n_do_get_ncf()}|", before)
        self.assertEqual(before.split("\r\n")[1].split("|")[18], "1770.00")

        # Changing the journal's payment form later must not alter the snapshotted payment or historical 607 row.
        card_journal.l10n_do_payment_form = "other"
        self.assertEqual(payment.l10n_do_payment_form, "card")
        after, _wizard = self._report("607", 9, 2026)
        self.assertEqual(after, before)

    def test_607_payment_reset_to_draft_and_repost_updates_payment_form(self):
        card_journal = self.env["account.journal"].create(
            {
                "name": "Banco Tarjeta Repost",
                "type": "bank",
                "code": "BTRP",
                "company_id": self.company.id,
                "l10n_do_payment_form": "card",
            }
        )
        inv = self._invoice(price=1000, date="2026-09-05")
        payment = self._pay(inv, journal=self.cash, date="2026-09-06")
        self.assertEqual(payment.l10n_do_payment_form, "cash")

        cash_607, _wizard = self._report("607", 9, 2026)
        self.assertEqual(cash_607.split("\r\n")[1].split("|")[16], "1180.00")
        self.assertEqual(cash_607.split("\r\n")[1].split("|")[18], "")

        # Resetting to draft clears the snapshot; reposting on a card journal refreshes it to card.
        card_method_line = card_journal.inbound_payment_method_line_ids[:1]
        card_method_line.payment_account_id = card_journal.default_account_id
        payment.action_draft()
        self.assertFalse(payment.l10n_do_payment_form)
        payment.write({"journal_id": card_journal.id, "payment_method_line_id": card_method_line.id})
        payment.action_post()
        self.assertEqual(payment.l10n_do_payment_form, "card")
        (inv.line_ids + payment.move_id.line_ids).filtered(
            lambda line: line.account_id.account_type == "asset_receivable" and not line.reconciled
        ).reconcile()

        card_607, _wizard = self._report("607", 9, 2026)
        self.assertEqual(card_607.split("\r\n")[1].split("|")[16], "")
        self.assertEqual(card_607.split("\r\n")[1].split("|")[18], "1180.00")

    def test_table_i_additional_tax_code_isc_classification(self):
        tax_039 = self.env["account.tax"].create(
            {
                "name": "ISC Ad-Valorem Cigarrillos 10",
                "type_tax_use": "sale",
                "amount_type": "percent",
                "amount": 20.0,
                "company_id": self.company.id,
                "l10n_do_additional_tax_code": "039",
            }
        )
        tax_005 = self.env["account.tax"].create(
            {
                "name": "Primera Placa 17%",
                "type_tax_use": "sale",
                "amount_type": "percent",
                "amount": 17.0,
                "company_id": self.company.id,
                "l10n_do_additional_tax_code": "005",
            }
        )
        wizard = self.env["l10n_do_fiscal.dgii.report"].new(
            {"company_id": self.company.id, "report_type": "607", "month": "9", "year": 2026}
        )
        kinds = wizard._tax_group_kinds(self.company)
        self.assertEqual(wizard._tax_kind(tax_039, kinds), "isc")
        self.assertEqual(wizard._tax_kind(tax_005, kinds), "other")
