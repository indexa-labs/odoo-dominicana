from collections import defaultdict
from datetime import date

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.misc import format_date

from .account_move import CANCELLATION_TYPES

MAX_608_ROWS = 4999
_SELF_ISSUED_PURCHASE_PREFIXES = frozenset({"B11", "B13", "B17"})
_VALID_CANCELLATION_CODES = frozenset(code for code, _label in CANCELLATION_TYPES)


class L10nDoFiscalNcfNumber(models.Model):
    _name = "l10n_do_fiscal.ncf.number"
    _description = "B-series NCF assignment"
    _order = "id"
    _check_company_auto = True

    _namespace_number_unique = models.UniqueIndex("(issuer_rnc, document_type_id, sequence_number)")
    _origin_unique = models.UniqueIndex("(move_id) WHERE move_id IS NOT NULL")
    _disposition_consistency = models.Constraint(
        "CHECK("
        "(state = 'assigned' AND move_id IS NOT NULL AND annulled_on IS NULL AND annulment_reason IS NULL) OR "
        "(state = 'annulled' AND annulled_on IS NOT NULL AND annulment_reason IS NOT NULL)"
        ")",
        "An assigned NCF must link to an invoice without void details, and a voided NCF must record its date and reason.",
    )

    authorization_id = fields.Many2one(
        "l10n_do_fiscal.ncf.authorization",
        required=True,
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
        index=True,
    )
    company_id = fields.Many2one("res.company", required=True, readonly=True, copy=False, index=True)
    issuer_rnc = fields.Char(string="Issuer RNC", required=True, readonly=True, copy=False)
    document_type_id = fields.Many2one(
        "l10n_latam.document.type",
        string="Document type",
        required=True,
        readonly=True,
        copy=False,
        ondelete="restrict",
        index=True,
    )
    sequence_number = fields.Integer(string="Sequence number", required=True, readonly=True, copy=False)
    fiscal_number = fields.Char(string="Fiscal number", required=True, readonly=True, copy=False)
    move_id = fields.Many2one(
        "account.move",
        string="Invoice",
        required=False,
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
    )
    state = fields.Selection(
        [
            ("assigned", "Assigned"),
            ("annulled", "Voided"),
        ],
        string="Status",
        required=True,
        default="assigned",
        readonly=True,
        copy=False,
        index=True,
    )
    assigned_at = fields.Datetime(
        string="Assigned on", required=True, readonly=True, copy=False, default=fields.Datetime.now
    )
    annulled_on = fields.Date(string="Voided On", readonly=True, copy=False, index=True)
    annulment_reason = fields.Selection(
        CANCELLATION_TYPES,
        string="Void Reason",
        readonly=True,
        copy=False,
    )
    void_move_id = fields.Many2one(
        "account.move",
        string="Offsetting Entry",
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
        index=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.su and self.env.context.get("l10n_do_fiscal_internal_annul_create"):
            prepared_values = [self._l10n_do_fiscal_prepare_annulled_create_values(vals) for vals in vals_list]
            return super().create(prepared_values)
        if not (self.env.su and self.env.context.get("l10n_do_fiscal_internal_create")):
            raise AccessError(self.env._("NCF assignments can only be created by the invoice posting workflow."))
        prepared_values = [self._l10n_do_fiscal_prepare_create_values(vals) for vals in vals_list]
        numbers_by_auth = defaultdict(list)
        for vals in prepared_values:
            numbers_by_auth[vals["authorization_id"]].append(vals["sequence_number"])
        authorizations = self.env["l10n_do_fiscal.ncf.authorization"].browse(list(numbers_by_auth))
        for authorization in authorizations:
            nums = numbers_by_auth[authorization.id]
            sorted_nums = sorted(nums)
            if (
                len(set(nums)) != len(nums)
                or sorted_nums[0] < authorization.starting_number
                or sorted_nums[-1] > authorization.sequence_end
            ):
                raise ValidationError(
                    self.env._("The assigned number does not match its authorization and posted invoice.")
                )
            expected_end = authorization.next_number - 1
            if sorted_nums[-1] != expected_end:
                # Allow trailing pre-annulled unused numbers immediately after sorted_nums[-1] up to next_number - 1.
                trailing_gap = set(range(sorted_nums[-1] + 1, authorization.next_number))
                if not trailing_gap or not self._l10n_do_fiscal_numbers_are_annulled(authorization, trailing_gap):
                    raise ValidationError(
                        self.env._("The assigned number does not match its authorization and posted invoice.")
                    )
            internal_gap = set(range(sorted_nums[0], sorted_nums[-1] + 1)) - set(sorted_nums)
            if internal_gap and not self._l10n_do_fiscal_numbers_are_annulled(authorization, internal_gap):
                raise ValidationError(
                    self.env._("The assigned number does not match its authorization and posted invoice.")
                )
        return super().create(prepared_values)

    @api.model
    def _l10n_do_fiscal_numbers_are_annulled(self, authorization, sequence_numbers):
        """Return True when every number in sequence_numbers already exists as an annulled row on authorization."""
        count = self.sudo().search_count(
            [
                ("issuer_rnc", "=", authorization.issuer_rnc),
                ("document_type_id", "=", authorization.document_type_id.id),
                ("sequence_number", "in", list(sequence_numbers)),
                ("state", "=", "annulled"),
            ]
        )
        return count == len(sequence_numbers)

    @api.model
    def _l10n_do_fiscal_prepare_create_values(self, vals):
        """Validate and retain an invoice-origin assignment before creating its row."""
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].browse(vals.get("authorization_id"))
        move = self.env["account.move"].browse(vals.get("move_id"))
        sequence_number = vals.get("sequence_number")
        prefix = authorization.document_type_id.doc_code_prefix
        allowed_move_types = (
            ("in_invoice",) if prefix in _SELF_ISSUED_PURCHASE_PREFIXES else ("out_invoice", "out_refund")
        )
        if (
            not authorization.exists()
            or len(authorization) != 1
            or authorization.state not in ("active", "exhausted")
            or not move.exists()
            or len(move) != 1
            or move.state != "posted"
            or move.company_id._l10n_do_tax_unit_anchor_id() != authorization.company_id.id
            or move.l10n_latam_document_type_id != authorization.document_type_id
            or move.move_type not in allowed_move_types
            or not isinstance(sequence_number, int)
            or isinstance(sequence_number, bool)
            or sequence_number < authorization.starting_number
            or sequence_number > authorization.sequence_end
            or move.l10n_latam_document_number != f"{sequence_number:08d}"
            or authorization.issuer_rnc != authorization._validated_company_rnc(authorization.company_id)
        ):
            raise ValidationError(
                self.env._("The assigned number does not match its authorization and posted invoice.")
            )
        fiscal_number = f"{prefix}{sequence_number:08d}"
        return {
            **vals,
            "company_id": move.company_id.id,
            "issuer_rnc": authorization.issuer_rnc,
            "document_type_id": authorization.document_type_id.id,
            "fiscal_number": fiscal_number,
            "state": "assigned",
            "annulled_on": False,
            "annulment_reason": False,
        }

    @api.model
    def _l10n_do_fiscal_prepare_annulled_create_values(self, vals):
        """Validate an unused spoiled/lost NCF number before creating its annulled row."""
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].browse(vals.get("authorization_id"))
        sequence_number = vals.get("sequence_number")
        annulled_on = fields.Date.to_date(vals.get("annulled_on"))
        annulment_reason = vals.get("annulment_reason")
        if (
            not authorization.exists()
            or len(authorization) != 1
            or authorization.state not in ("active", "exhausted")
            or vals.get("move_id")
            or not isinstance(sequence_number, int)
            or isinstance(sequence_number, bool)
            or sequence_number < authorization.starting_number
            or sequence_number > authorization.sequence_end
            or not isinstance(annulled_on, date)
            or annulment_reason not in _VALID_CANCELLATION_CODES
            or authorization.issuer_rnc != authorization._validated_company_rnc(authorization.company_id)
        ):
            raise ValidationError(
                self.env._("The voided fiscal number does not match its authorization or void details.")
            )
        prefix = authorization.document_type_id.doc_code_prefix
        return {
            "authorization_id": authorization.id,
            "company_id": authorization.company_id.id,
            "issuer_rnc": authorization.issuer_rnc,
            "document_type_id": authorization.document_type_id.id,
            "sequence_number": sequence_number,
            "fiscal_number": f"{prefix}{sequence_number:08d}",
            "move_id": False,
            "state": "annulled",
            "annulled_on": annulled_on,
            "annulment_reason": annulment_reason,
        }

    @api.model
    def _l10n_do_fiscal_check_annulment_rights(self, annulled_on, annulment_reason, company=None):
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can void fiscal numbers."))
        annulled_date = fields.Date.to_date(annulled_on)
        if not isinstance(annulled_date, date):
            raise ValidationError(self.env._("Enter a valid void date."))
        today = company._l10n_do_fiscal_today() if company else fields.Date.context_today(self)
        if annulled_date > today:
            raise ValidationError(self.env._("The void date cannot be in the future."))
        if annulment_reason not in _VALID_CANCELLATION_CODES:
            raise ValidationError(self.env._("Select a valid DGII void reason."))
        return annulled_date

    @api.model
    def _l10n_do_fiscal_check_lock_date(self, company, annulled_date, journal=None):
        locks = [
            company._get_user_fiscal_lock_date(journal) if journal else False,
            company.user_fiscalyear_lock_date,
            company.user_tax_lock_date,
            company.user_hard_lock_date,
        ]
        effective_lock = max((d for d in locks if d and d > date.min), default=False)
        if effective_lock and annulled_date <= effective_lock:
            raise UserError(
                self.env._(
                    "Cannot void fiscal numbers on %(date)s because the period is locked through %(lock_date)s.",
                    date=format_date(self.env, annulled_date),
                    lock_date=format_date(self.env, effective_lock),
                )
            )

    @api.model
    def _l10n_do_fiscal_check_608_limit(self, company, annulled_date, new_count):
        month_start = annulled_date.replace(day=1)
        next_month_start = (
            date(annulled_date.year + 1, 1, 1)
            if annulled_date.month == 12
            else date(annulled_date.year, annulled_date.month + 1, 1)
        )
        unit_company_ids = company._l10n_do_tax_unit_company_ids()
        existing = self.sudo().search_count(
            [
                ("company_id", "in", unit_company_ids),
                ("state", "=", "annulled"),
                ("annulled_on", ">=", month_start),
                ("annulled_on", "<", next_month_start),
            ]
        )
        total = existing + new_count
        if total > MAX_608_ROWS:
            raise UserError(
                self.env._(
                    "Voiding %(new)s number(s) would bring %(period)s to %(total)s voided numbers, exceeding the "
                    "DGII Format 608 limit of %(limit)s per month.",
                    new=new_count,
                    period=annulled_date.strftime("%Y-%m"),
                    total=total,
                    limit=MAX_608_ROWS,
                )
            )

    def _l10n_do_fiscal_check_contingency_before_annul(self):
        for number in self:
            move = number.move_id.sudo()
            if not move:
                continue
            if move.l10n_do_contingency_replacement_state == "accepted":
                raise UserError(
                    self.env._(
                        "Cannot void %(ncf)s because its code-4 replacement e-CF has already been accepted.",
                        ncf=number.fiscal_number,
                    )
                )
            replacement = move.l10n_do_contingency_replacement_ecf_id
            if (
                replacement
                and replacement.state == "posted"
                and replacement._l10n_do_dgii_report_eligibility()[0] in ("include", "unresolved")
            ):
                raise UserError(
                    self.env._(
                        "Cannot void %(ncf)s while its code-4 replacement e-CF is in flight or accepted.",
                        ncf=number.fiscal_number,
                    )
                )

    def _l10n_do_fiscal_annul(self, annulled_on, annulment_reason, void_move=None):
        """Transition assigned B-series NCF numbers to voided for Format 608."""
        company = self[:1].company_id if self else None
        annulled_date = self._l10n_do_fiscal_check_annulment_rights(annulled_on, annulment_reason, company=company)
        if not self:
            return self
        self.check_access("read")
        self._l10n_do_fiscal_check_contingency_before_annul()
        counts_by_company = defaultdict(int)
        for number in self:
            if number.state != "assigned":
                raise UserError(self.env._("Fiscal number %(ncf)s is already voided.", ncf=number.fiscal_number))
            if number.authorization_id.authorized_on and annulled_date < number.authorization_id.authorized_on:
                raise ValidationError(
                    self.env._(
                        "The void date cannot precede the authorization date of %(ncf)s.",
                        ncf=number.fiscal_number,
                    )
                )
            if number.move_id and number.move_id.invoice_date and annulled_date < number.move_id.invoice_date:
                raise ValidationError(
                    self.env._(
                        "The void date cannot precede the invoice date of %(ncf)s.",
                        ncf=number.fiscal_number,
                    )
                )
            self._l10n_do_fiscal_check_lock_date(
                number.company_id,
                annulled_date,
                journal=void_move.journal_id if void_move else (number.move_id.journal_id if number.move_id else None),
            )
            counts_by_company[number.company_id] += 1
        for comp, count in counts_by_company.items():
            self._l10n_do_fiscal_check_608_limit(comp, annulled_date, count)
        vals = {
            "state": "annulled",
            "annulled_on": annulled_date,
            "annulment_reason": annulment_reason,
        }
        if void_move:
            vals["void_move_id"] = void_move.id
        self.sudo().with_context(l10n_do_fiscal_internal_annul=True).write(vals)
        self.env["l10n_do_fiscal.contingency"].invalidate_model(["pending_replacement_count"], flush=False)
        return self

    @api.model
    def _l10n_do_fiscal_annul_unused_range(
        self, authorization, sequence_start, sequence_end, annulled_on, annulment_reason
    ):
        """Record spoiled or lost unused numbers from an active authorization as voided for Format 608."""
        authorization.ensure_one()
        annulled_date = self._l10n_do_fiscal_check_annulment_rights(
            annulled_on, annulment_reason, company=authorization.company_id
        )
        authorization.check_access("write")
        self._l10n_do_fiscal_check_lock_date(authorization.company_id, annulled_date)
        if (
            isinstance(sequence_start, int)
            and not isinstance(sequence_start, bool)
            and isinstance(sequence_end, int)
            and not isinstance(sequence_end, bool)
            and sequence_start <= sequence_end
        ):
            self._l10n_do_fiscal_check_608_limit(
                authorization.company_id, annulled_date, sequence_end - sequence_start + 1
            )
        authorization._l10n_do_fiscal_reserve_unused_annulment(sequence_start, sequence_end, annulled_date)
        vals_list = [
            {
                "authorization_id": authorization.id,
                "sequence_number": seq,
                "annulled_on": annulled_date,
                "annulment_reason": annulment_reason,
            }
            for seq in range(sequence_start, sequence_end + 1)
        ]
        return self.sudo().with_context(l10n_do_fiscal_internal_annul_create=True).create(vals_list)

    def write(self, vals):
        internal_annul = (
            self.env.su
            and self.env.context.get("l10n_do_fiscal_internal_annul")
            and vals.keys() <= {"state", "annulled_on", "annulment_reason", "void_move_id"}
            and {"state", "annulled_on", "annulment_reason"} <= vals.keys()
            and vals.get("state") == "annulled"
            and all(number.state == "assigned" for number in self)
        )
        if internal_annul:
            return super().write(vals)
        if vals:
            raise UserError(self.env._("An NCF assignment cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_unassigned(self):
        if self:
            raise UserError(self.env._("An assigned fiscal number cannot be deleted or made available again."))
