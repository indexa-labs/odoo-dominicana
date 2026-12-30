# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import BinaryValue

from ..tools.acquirer_csv import MAX_CSV_BYTES, AcquirerCsvError, parse_acquirer_retention_csv, sanitize_csv_text

_CARD_RETENTION_TAG_XMLID = "l10n_do_fiscal.tag_tax_wh_itbis_card_n0623"
_CARD_RETENTION_ACCOUNT_CODE = "11080301"


def _decode_uploaded_csv(env, file_value):
    if not file_value:
        raise UserError(env._("Upload an acquirer CSV file before previewing."))
    if isinstance(file_value, BinaryValue):
        if file_value.size > MAX_CSV_BYTES:
            raise ValidationError(
                env._("CSV file exceeds the maximum allowed size of %(limit)s bytes.", limit=MAX_CSV_BYTES)
            )
        raw_bytes = file_value.content
    elif isinstance(file_value, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(file_value)
    else:
        raise ValidationError(env._("Uploaded CSV file is not valid binary content."))
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise ValidationError(
            env._("CSV file exceeds the maximum allowed size of %(limit)s bytes.", limit=MAX_CSV_BYTES)
        )
    return raw_bytes


def _translate_csv_warning(env, item):
    code = item.get("code")
    params = item.get("params") or {}
    if code == "no_data_rows":
        return env._("CSV file contains no data rows.")
    if code == "outside_period_rows":
        return env._(
            "%(count)s row(s) fall outside %(period)s (%(min_date)s to %(max_date)s, "
            "often Fri-Thu straddling settlement weeks). Excluded retained total outside "
            "%(period)s: %(outside_retained_total)s.",
            count=params.get("count", 0),
            period=params.get("period", ""),
            min_date=params.get("min_date", ""),
            max_date=params.get("max_date", ""),
            outside_retained_total=params.get("outside_retained_total", "0.00"),
        )
    if code == "refund_rows_included":
        return env._(
            "%(count)s refund or negative adjustment row(s) were included and reduced the totals.",
            count=params.get("count", 0),
        )
    if code == "reference_formula_sanitized":
        return env._(
            "Formula-like characters were sanitized in %(count)s reference value(s) "
            "(first at row %(first_row)s: '%(sample)s').",
            count=params.get("count", 0),
            first_row=params.get("first_row", 0),
            sample=sanitize_csv_text(params.get("sample", ""), 40),
        )
    return sanitize_csv_text(item.get("message") or "", 300)


def _translate_csv_error(env, err):
    if not isinstance(err, AcquirerCsvError):
        return sanitize_csv_text(str(err), 300)
    code = err.code
    params = err.params or {}
    if code == "file_too_large":
        return env._(
            "CSV file exceeds the maximum allowed size of %(limit)s bytes.", limit=params.get("limit", MAX_CSV_BYTES)
        )
    if code == "empty_file":
        return env._("CSV file is empty.")
    if code == "no_header":
        return env._("CSV file has no header row.")
    if code == "unknown_delimiter":
        return env._("Could not detect CSV delimiter (expected ',' or ';').")
    if code == "duplicate_header":
        return env._("CSV contains ambiguous duplicate header '%(header)s'.", header=params.get("header", ""))
    if code == "duplicate_column_mapping":
        return env._(
            "Columns '%(first)s' and '%(second)s' cannot map to the same CSV column.",
            first=params.get("first", ""),
            second=params.get("second", ""),
        )
    if code == "missing_retention_column":
        return env._("CSV is missing a required ITBIS retention column.")
    if code == "missing_required_columns":
        return env._("CSV is missing required columns: %(columns)s.", columns=params.get("columns", ""))
    if code == "too_many_rows":
        return env._("CSV file exceeds the maximum allowed row count of %(limit)s.", limit=params.get("limit", 0))
    if code == "inconsistent_row_width":
        return env._(
            "Row %(row)s: expected %(expected)s columns, got %(actual)s.",
            row=params.get("row", 0),
            expected=params.get("expected", 0),
            actual=params.get("actual", 0),
        )
    if code == "missing_date":
        return env._("Row %(row)s: missing transaction date.", row=params.get("row", 0))
    if code == "invalid_date":
        return env._("Row %(row)s: invalid date '%(value)s'.", row=params.get("row", 0), value=params.get("value", ""))
    if code == "missing_number":
        return env._(
            "Row %(row)s: missing numeric value for '%(field)s'.",
            row=params.get("row", 0),
            field=params.get("field", ""),
        )
    if code == "ambiguous_number":
        return env._(
            "Row %(row)s: ambiguous number '%(value)s' for '%(field)s'. Include decimal digits.",
            row=params.get("row", 0),
            value=params.get("value", ""),
            field=params.get("field", ""),
        )
    if code == "number_too_large":
        return env._(
            "Row %(row)s: number '%(value)s' for '%(field)s' exceeds %(limit)s integer digits.",
            row=params.get("row", 0),
            value=params.get("value", ""),
            field=params.get("field", ""),
            limit=params.get("limit", 15),
        )
    if code == "invalid_number":
        return env._(
            "Row %(row)s: invalid number '%(value)s' for '%(field)s'.",
            row=params.get("row", 0),
            value=params.get("value", ""),
            field=params.get("field", ""),
        )
    return sanitize_csv_text(str(err), 300)


def format_csv_preview(env, parsed, period):
    lines = [
        env._("Acquirer: %(acquirer)s | Period: %(period)s", acquirer=parsed["acquirer_detected"], period=period),
        env._(
            "Rows: %(total)s total (%(inside)s in period, %(outside)s outside, %(refunds)s refunds)",
            total=parsed["row_count"],
            inside=parsed["in_period_row_count"],
            outside=parsed["outside_period_row_count"],
            refunds=parsed["refund_row_count"],
        ),
        env._(
            "In-period totals: Gross %(gross)s, Retained %(retained)s, Commission %(commission)s",
            gross=parsed["in_period_gross_total"],
            retained=parsed["in_period_retained_total"],
            commission=parsed["in_period_commission_total"],
        ),
    ]
    if parsed["outside_period_row_count"]:
        lines.append(
            env._(
                "Outside-period retained excluded: %(amount)s",
                amount=parsed["outside_period_retained_total"],
            )
        )
    warning_items = parsed.get("warning_items")
    if warning_items:
        for item in warning_items:
            lines.append(
                env._("Warning: %(message)s", message=sanitize_csv_text(_translate_csv_warning(env, item), 300))
            )
    else:
        for warning in parsed["warnings"]:
            lines.append(env._("Warning: %(message)s", message=sanitize_csv_text(warning, 300)))
    return "\n".join(lines)


class DgiiCardDepositWizard(models.TransientModel):
    _name = "l10n_do_dgii_reports.card.deposit.wizard"
    _description = "Record Acquirer Card Deposit (Norma General 06-2023)"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        readonly=True,
        default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(related="company_id.currency_id", readonly=True)
    date = fields.Date(
        string="Deposit Date",
        required=True,
        default=fields.Date.context_today,
    )
    journal_id = fields.Many2one(
        "account.journal",
        string="Bank Journal",
        required=True,
        domain="[('company_id', '=', company_id), ('type', '=', 'bank')]",
    )
    clearing_account_id = fields.Many2one(
        "account.account",
        string="Card Clearing Account",
        domain="[('company_ids', 'in', company_id)]",
    )
    retention_account_id = fields.Many2one(
        "account.account",
        string="Card Retention Account (11080301)",
        domain="[('company_ids', 'in', company_id), ('code', '=', '11080301')]",
    )
    gross_amount = fields.Monetary(
        string="Gross Card Sales",
        currency_field="currency_id",
        default=0.0,
    )
    retained_amount = fields.Monetary(
        string="ITBIS Retained (NG 06-2023)",
        currency_field="currency_id",
        default=0.0,
    )
    book_commission = fields.Boolean(
        string="Book Acquirer Commission",
        default=False,
        help=(
            "Enable this option only if you do NOT enter the acquirer's monthly commission invoice "
            "as a vendor bill. Leave it disabled when commissions are recorded via vendor bills "
            "to avoid double-booking the expense."
        ),
    )
    commission_amount = fields.Monetary(
        currency_field="currency_id",
        default=0.0,
    )
    commission_account_id = fields.Many2one(
        "account.account",
        string="Commission Expense Account",
        domain="[('company_ids', 'in', company_id)]",
        help="Required only when Book Acquirer Commission is enabled. Do not double-book vendor-billed commissions.",
    )
    net_amount = fields.Monetary(
        string="Net Bank Deposit",
        currency_field="currency_id",
        compute="_compute_net_amount",
    )
    reference = fields.Char(string="Settlement Reference")

    csv_file = fields.Binary(string="Acquirer CSV", attachment=False)
    csv_filename = fields.Char(string="CSV File Name")
    csv_acquirer_detected = fields.Char(string="Detected Acquirer", readonly=True)
    csv_outside_period_retained = fields.Monetary(
        string="Outside-Period Retained",
        currency_field="currency_id",
        readonly=True,
    )
    csv_preview_summary = fields.Text(string="CSV Preview", readonly=True)

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        company_id = vals.get("company_id") or self.env.context.get("default_company_id") or self.env.company.id
        company = self.env["res.company"].browse(company_id)
        if company.exists():
            if "journal_id" in fields_list and not vals.get("journal_id"):
                journal = self.env["account.journal"].search(
                    [("company_id", "=", company.id), ("type", "=", "bank")],
                    order="id",
                    limit=1,
                )
                if journal:
                    vals["journal_id"] = journal.id
            if "retention_account_id" in fields_list and not vals.get("retention_account_id"):
                retention_acct = (
                    self.env["account.account"]
                    .with_company(company)
                    .search(
                        [("company_ids", "in", company.id), ("code", "=", _CARD_RETENTION_ACCOUNT_CODE)],
                        limit=1,
                    )
                )
                if retention_acct:
                    vals["retention_account_id"] = retention_acct.id
        return vals

    @api.depends("gross_amount", "retained_amount", "commission_amount", "book_commission")
    def _compute_net_amount(self):
        for wizard in self:
            commission = wizard.commission_amount if wizard.book_commission else 0.0
            wizard.net_amount = (wizard.gross_amount or 0.0) - (wizard.retained_amount or 0.0) - (commission or 0.0)

    def _check_access_and_company(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can record acquirer card deposits."))
        if not self.env.su and self.company_id.id not in self.env.companies.ids:
            raise AccessError(
                self.env._(
                    "Switch to company %(company)s before recording this card deposit.", company=self.company_id.name
                )
            )

    def _reload_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Record Card Deposit"),
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_preview_csv(self):
        self._check_access_and_company()
        if not self.date:
            raise ValidationError(self.env._("Select a deposit date before previewing a CSV statement."))
        period = f"{self.date.year:04d}-{self.date.month:02d}"
        try:
            raw_bytes = _decode_uploaded_csv(self.env, self.csv_file)
            parsed = parse_acquirer_retention_csv(raw_bytes, period, translate=self.env._)
        except ValueError as err:
            raise ValidationError(_translate_csv_error(self.env, err)) from err

        self.write(
            {
                "gross_amount": float(parsed["in_period_gross_total"]),
                "retained_amount": float(parsed["in_period_retained_total"]),
                "commission_amount": float(parsed["in_period_commission_total"]),
                "csv_acquirer_detected": parsed["acquirer_detected"],
                "csv_outside_period_retained": float(parsed["outside_period_retained_total"]),
                "csv_preview_summary": format_csv_preview(self.env, parsed, period),
            }
        )
        return self._reload_wizard()

    def _validate_accounts_and_amounts(self):
        self.ensure_one()
        company = self.company_id
        currency = self.currency_id
        if not self.date:
            raise ValidationError(self.env._("Enter a deposit date."))
        if self.journal_id.company_id != company or self.journal_id.type != "bank":
            raise ValidationError(self.env._("Select a bank journal belonging to %(company)s.", company=company.name))
        bank_account = self.journal_id.default_account_id
        if not bank_account:
            raise UserError(
                self.env._(
                    "Configure a default account on bank journal %(journal)s first.", journal=self.journal_id.name
                )
            )
        if company not in bank_account.company_ids:
            raise ValidationError(
                self.env._("The bank journal's default account must belong to %(company)s.", company=company.name)
            )
        if not self.clearing_account_id:
            raise ValidationError(self.env._("Select a card clearing account."))
        if not self.retention_account_id:
            raise ValidationError(self.env._("Select the card retention account (11080301)."))
        if company not in self.clearing_account_id.company_ids:
            raise ValidationError(self.env._("The clearing account must belong to %(company)s.", company=company.name))
        if company not in self.retention_account_id.company_ids:
            raise ValidationError(
                self.env._("The card retention account must belong to %(company)s.", company=company.name)
            )
        gross = currency.round(self.gross_amount or 0.0)
        retained = currency.round(self.retained_amount or 0.0)
        commission = currency.round(self.commission_amount or 0.0) if self.book_commission else 0.0
        if currency.compare_amounts(gross, 0.0) <= 0:
            raise ValidationError(self.env._("Gross card sales must be greater than zero."))
        if currency.compare_amounts(retained, 0.0) < 0:
            raise ValidationError(self.env._("Retained ITBIS cannot be negative."))
        if (
            currency.compare_amounts(retained, 0.0) > 0
            and self.retention_account_id.with_company(company).code != _CARD_RETENTION_ACCOUNT_CODE
        ):
            raise ValidationError(
                self.env._(
                    "Card retention must be posted to account 11080301 (got %(code)s).",
                    code=self.retention_account_id.with_company(company).code or "",
                )
            )
        if self.book_commission and currency.compare_amounts(commission, 0.0) < 0:
            raise ValidationError(self.env._("Commission amount cannot be negative."))
        active_accounts = [bank_account, self.retention_account_id, self.clearing_account_id]
        if self.book_commission and currency.compare_amounts(commission, 0.0) > 0:
            if not self.commission_account_id:
                raise ValidationError(
                    self.env._("Select a commission expense account when booking acquirer commission.")
                )
            if company not in self.commission_account_id.company_ids:
                raise ValidationError(
                    self.env._("The commission expense account must belong to %(company)s.", company=company.name)
                )
            active_accounts.append(self.commission_account_id)
        if len({acct.id for acct in active_accounts}) != len(active_accounts):
            raise ValidationError(
                self.env._("The bank, card retention, clearing, and commission accounts must all be distinct.")
            )

        net = currency.round(gross - retained - commission)
        if currency.compare_amounts(net, 0.0) <= 0:
            raise ValidationError(
                self.env._("Net bank deposit must be positive after subtracting retained ITBIS and commission.")
            )
        return bank_account, gross, retained, commission, net

    def action_post_deposit(self):
        self._check_access_and_company()
        company = self.company_id
        currency = self.currency_id
        bank_account, gross, retained, commission, net = self._validate_accounts_and_amounts()

        has_tax_impact = not currency.is_zero(retained)
        lock_dates = company._get_violated_lock_dates(self.date, has_tax_impact, self.journal_id)
        if lock_dates:
            lock_labels = ", ".join(str(d) for d, _field in lock_dates)
            raise UserError(
                self.env._(
                    "Cannot post this card deposit on %(date)s because the period is locked (%(locks)s).",
                    date=self.date,
                    locks=lock_labels,
                )
            )

        card_tag = self.env.ref(_CARD_RETENTION_TAG_XMLID)
        label = sanitize_csv_text(self.reference, 80) if self.reference else self.env._("Acquirer card deposit")
        line_vals = [
            Command.create(
                {
                    "name": label,
                    "account_id": bank_account.id,
                    "debit": net,
                    "credit": 0.0,
                }
            ),
        ]
        if has_tax_impact:
            line_vals.append(
                Command.create(
                    {
                        "name": self.env._("Card ITBIS retention (NG 06-2023)"),
                        "account_id": self.retention_account_id.id,
                        "debit": retained,
                        "credit": 0.0,
                        "tax_tag_ids": [Command.set([card_tag.id])],
                    }
                )
            )
        if self.book_commission and not currency.is_zero(commission):
            line_vals.append(
                Command.create(
                    {
                        "name": self.env._("Acquirer card commission"),
                        "account_id": self.commission_account_id.id,
                        "debit": commission,
                        "credit": 0.0,
                    }
                )
            )
        line_vals.append(
            Command.create(
                {
                    "name": label,
                    "account_id": self.clearing_account_id.id,
                    "debit": 0.0,
                    "credit": gross,
                }
            )
        )

        move = (
            self.env["account.move"]
            .with_company(company)
            .create(
                {
                    "move_type": "entry",
                    "company_id": company.id,
                    "journal_id": self.journal_id.id,
                    "date": self.date,
                    "ref": label,
                    "line_ids": line_vals,
                }
            )
        )
        move.action_post()
        return {
            "type": "ir.actions.act_window",
            "name": move.display_name,
            "res_model": "account.move",
            "res_id": move.id,
            "view_mode": "form",
            "target": "current",
        }
