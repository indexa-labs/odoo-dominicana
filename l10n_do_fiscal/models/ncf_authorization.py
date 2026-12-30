import re
from datetime import date, timedelta

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tools.misc import format_date
from odoo.tools.partner_identifiers import is_identifier_void
from odoo.tools.sql import table_exists

# The DGII registers a company under a 9-digit RNC and a Dominican individual under their 11-digit cédula.
_RNC_PATTERN = re.compile(r"\d{9}|\d{11}")
_QUICK_PASTE_NCF_PATTERN = re.compile(r"(B\d{2})(\d{8})", re.IGNORECASE)
# The B documents this add-on issues: their DGII code and internal type.
_B_DOCUMENT_TYPES = {
    "B01": ("01", "invoice"),
    "B02": ("02", "invoice"),
    "B04": ("04", "credit_note"),
    "B11": ("11", "invoice"),
    "B13": ("13", "invoice"),
    "B14": ("14", "invoice"),
    "B15": ("15", "invoice"),
    "B16": ("16", "invoice"),
    "B17": ("17", "invoice"),
}
# DGII Norma General 06-2018, articles 6 and 7(c): B-series sequences follow the 2-calendar-year validity limit.
# B01 and special/self-issued B types require an explicit expiry date; B02 and B04 default to 31 December of
# authorized_on.year + 1 and fall back to that same 2-calendar-year limit when left blank. Aviso 20-26
# (23 December 2026) explicitly names unused 2025 sequences for the 1 January 2027 lapse; this policy
# conservatively caps authorizations granted in 2025 or earlier unless overridden.
_B_REQUIRED_EXPIRY_PREFIXES = {"B01", "B11", "B13", "B14", "B15", "B16", "B17"}
_B_FALLBACK_EXPIRY_PREFIXES = {"B02", "B04"}
_AVISO_20_26_GRANT_YEAR = 2025
_AVISO_20_26_CAP_DATE = date(2026, 12, 31)
_MAX_NCF_SEQUENCE = 99_999_999
_SEQUENCE_HELP = (
    "As stated in the DGII's response to your request in the Oficina Virtual (Solicitudes > Comprobantes Fiscales)."
)
NUMBERS_LEFT_ALERT_PARAMETER = "l10n_do_fiscal.ncf_alert_numbers_left"
DAYS_LEFT_ALERT_PARAMETER = "l10n_do_fiscal.ncf_alert_days_left"
DEFAULT_NUMBERS_LEFT_ALERT = 50
DEFAULT_DAYS_LEFT_ALERT = 30


class L10nDoFiscalNcfAuthorization(models.Model):
    _name = "l10n_do_fiscal.ncf.authorization"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _description = "B-series NCF authorization"
    _order = "authorized_on, id"
    _check_company_auto = True
    _check_company_domain = models.check_company_domain_parent_of

    _sequence_bounds = models.Constraint(
        "CHECK(sequence_start > 0 AND sequence_start <= sequence_end AND sequence_end <= 99999999)",
        "The authorized range must be between 1 and 99,999,999.",
    )
    _next_number_bounds = models.Constraint(
        "CHECK(next_number >= sequence_start AND next_number <= sequence_end + 1)",
        "The next number must be inside the authorized range.",
    )

    company_id = fields.Many2one(
        "res.company",
        required=True,
        index=True,
        ondelete="restrict",
        default=lambda self: self.env.company._l10n_do_tax_unit_company(),
    )
    issuer_rnc = fields.Char(string="Issuer RNC", required=True, readonly=True, copy=False, index=True)
    document_type_id = fields.Many2one(
        "l10n_latam.document.type",
        string="NCF Type",
        required=True,
        readonly=True,
        copy=False,
        ondelete="restrict",
        domain="[('country_id.code', '=', 'DO'), ('doc_code_prefix', 'in', ['B01', 'B02', 'B04', 'B11', 'B13', 'B14', 'B15', 'B16', 'B17'])]",
    )
    quick_paste = fields.Char(
        string="Paste First & Last NCF",
        store=False,
        copy=False,
    )
    sequence_start = fields.Integer(
        string="First Number", required=True, readonly=True, copy=False, help=_SEQUENCE_HELP
    )
    sequence_end = fields.Integer(string="Last Number", required=True, readonly=True, copy=False, help=_SEQUENCE_HELP)
    next_number = fields.Integer(required=True, readonly=True, copy=False)
    starting_number = fields.Integer(
        string="First Number to Issue",
        compute="_compute_starting_number",
        store=True,
        readonly=False,
        copy=False,
        help="If you already used part of this range in another system, enter the first unused number.",
    )
    document_prefix = fields.Char(related="document_type_id.doc_code_prefix")
    next_ncf = fields.Char(string="Next NCF", compute="_compute_next_ncf")
    owner_database_uuid = fields.Char(string="Activating Database UUID", readonly=True, copy=False)
    authorized_on = fields.Date(string="Authorization Date", required=True, readonly=True, copy=False)
    valid_through = fields.Date(
        compute="_compute_valid_through",
        store=True,
        readonly=False,
        copy=False,
        help="Expiry date of this B-series sequence (DGII Norma General 06-2018, articles 6 and 7(c)).",
    )
    effective_valid_through = fields.Date(
        string="Effective Expiry",
        compute="_compute_effective_valid_through",
    )
    aviso_20_26_applies = fields.Boolean(compute="_compute_effective_valid_through")
    aviso_20_26_override = fields.Boolean(
        string="Aviso 20-26 Override Recorded",
        readonly=True,
        copy=False,
        help="Set when a documented DGII expiry override extends an authorization granted in 2025 or earlier past December 31, 2026.",
    )
    authority_reference = fields.Char(string="DGII Reference", readonly=True, copy=False)
    evidence_file = fields.Binary(string="DGII Evidence", copy=False)
    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("active", "Active"),
            ("suspended", "Suspended"),
            ("exhausted", "Exhausted"),
        ],
        string="Status",
        required=True,
        default="draft",
        readonly=True,
        copy=False,
        index=True,
    )
    numbers_left = fields.Integer(compute="_compute_numbers_left")
    usage_percent = fields.Float(string="Used", compute="_compute_usage_percent")
    needs_next_authorization = fields.Boolean(compute="_compute_needs_next_authorization")

    @api.onchange("quick_paste")
    def _onchange_quick_paste(self):
        if not self.quick_paste or self.state != "draft":
            return
        matches = _QUICK_PASTE_NCF_PATTERN.findall(self.quick_paste)
        if not matches:
            return
        prefix = matches[0][0].upper()
        if any(match_prefix.upper() != prefix for match_prefix, _num in matches):
            return {
                "warning": {
                    "title": self.env._("Mismatched NCF prefixes"),
                    "message": self.env._("The pasted start and end NCFs must share the same B-series prefix."),
                }
            }
        doc_type = (
            self.env["l10n_latam.document.type"].search(
                [("country_id.code", "=", "DO"), ("doc_code_prefix", "=", prefix)],
                limit=1,
            )
            if prefix in _B_DOCUMENT_TYPES
            else self.env["l10n_latam.document.type"]
        )
        if not doc_type:
            return {
                "warning": {
                    "title": self.env._("Unsupported NCF prefix"),
                    "message": self.env._(
                        "Prefix %(prefix)s does not match an available B-series document type.",
                        prefix=prefix,
                    ),
                }
            }
        start = int(matches[0][1])
        end = int(matches[-1][1])
        if not (0 < start <= end <= _MAX_NCF_SEQUENCE):
            return
        self.document_type_id = doc_type
        self.sequence_start = start
        self.sequence_end = end
        self.starting_number = start

    @api.depends("authorized_on")
    def _compute_valid_through(self):
        for authorization in self:
            if authorization.state == "draft" and authorization.authorized_on:
                authorization.valid_through = date(authorization.authorized_on.year + 1, 12, 31)
            elif authorization.state == "draft":
                authorization.valid_through = False

    def _l10n_do_fiscal_uncapped_valid_through(self):
        """Return ``(uncapped_expiry, capped_by_aviso)``.

        Aviso 20-26 explicitly names 2025 authorizations; policy conservatively caps ``authorized_on.year <= 2025``
        at 2026-12-31 unless a documented DGII expiry override is recorded.
        """
        self.ensure_one()
        if self.valid_through:
            uncapped = self.valid_through
        elif self.document_type_id.doc_code_prefix in _B_FALLBACK_EXPIRY_PREFIXES and self.authorized_on:
            uncapped = date(self.authorized_on.year + 1, 12, 31)
        else:
            uncapped = False
        capped = bool(
            uncapped
            and self.authorized_on
            and self.authorized_on.year <= _AVISO_20_26_GRANT_YEAR
            and uncapped > _AVISO_20_26_CAP_DATE
            and not self.aviso_20_26_override
        )
        return uncapped, capped

    def _l10n_do_fiscal_effective_valid_through(self):
        """Return the governing expiry date: explicit valid_through, or Dec 31 of authorized_on.year + 1
        (DGII Norma General 06-2018, article 6), capped conservatively at 2026-12-31 for authorizations granted
        in 2025 or earlier unless a documented DGII expiry override is recorded."""
        uncapped, capped = self._l10n_do_fiscal_uncapped_valid_through()
        return _AVISO_20_26_CAP_DATE if capped else uncapped

    @api.depends("valid_through", "document_type_id", "authorized_on", "aviso_20_26_override")
    def _compute_effective_valid_through(self):
        for authorization in self:
            uncapped, capped_by_aviso = authorization._l10n_do_fiscal_uncapped_valid_through()
            authorization.effective_valid_through = _AVISO_20_26_CAP_DATE if capped_by_aviso else uncapped
            blank_2025_fallback = bool(
                not authorization.valid_through
                and authorization.document_type_id.doc_code_prefix in _B_FALLBACK_EXPIRY_PREFIXES
                and authorization.authorized_on
                and authorization.authorized_on.year == _AVISO_20_26_GRANT_YEAR
            )
            authorization.aviso_20_26_applies = capped_by_aviso or blank_2025_fallback

    @api.depends("sequence_start")
    def _compute_starting_number(self):
        for authorization in self:
            authorization.starting_number = authorization.sequence_start

    @api.depends("document_prefix", "starting_number", "next_number", "state")
    def _compute_next_ncf(self):
        for authorization in self:
            number = authorization.starting_number if authorization.state == "draft" else authorization.next_number
            authorization.next_ncf = (
                f"{authorization.document_prefix}{number:08d}" if authorization.document_prefix and number else False
            )

    @api.constrains("starting_number", "sequence_start", "sequence_end")
    def _check_starting_number(self):
        for authorization in self:
            if not authorization.sequence_start <= authorization.starting_number <= authorization.sequence_end:
                raise ValidationError(self.env._("The first number to issue must be inside the authorized range."))

    @api.depends("sequence_end", "next_number")
    def _compute_numbers_left(self):
        annulled_ahead = {}
        real_auths = self.filtered("id")
        if real_auths:
            for auth_id, count in (
                self.env["l10n_do_fiscal.ncf.number"]
                .sudo()
                ._read_group(
                    [("authorization_id", "in", real_auths.ids), ("state", "=", "annulled")],
                    ["authorization_id"],
                    ["sequence_number:array_agg"],
                )
            ):
                annulled_ahead[auth_id.id] = count or []
        for authorization in self:
            if not authorization.sequence_end:
                authorization.numbers_left = 0
                continue
            raw_left = max(0, authorization.sequence_end - authorization.next_number + 1)
            future_annulled = sum(
                1
                for num in annulled_ahead.get(authorization.id, ())
                if authorization.next_number <= num <= authorization.sequence_end
            )
            authorization.numbers_left = max(0, raw_left - future_annulled)

    @api.depends("sequence_start", "sequence_end", "starting_number", "numbers_left", "state")
    def _compute_usage_percent(self):
        for authorization in self:
            start = authorization.starting_number or authorization.sequence_start
            total = authorization.sequence_end - start + 1 if authorization.sequence_end and start else 0
            if total <= 0 or authorization.state == "draft":
                authorization.usage_percent = 0.0
            else:
                used = max(0, min(total, total - authorization.numbers_left))
                authorization.usage_percent = round(used * 100.0 / total, 1)

    def _compute_needs_next_authorization(self):
        due = {}
        for authorization in self:
            namespace = (authorization.company_id, authorization.document_type_id)
            if authorization.state == "active" and namespace not in due:
                due[namespace] = self._l10n_do_fiscal_due_authorization(*namespace)
            authorization.needs_next_authorization = authorization == due.get(namespace)

    @api.depends("document_type_id", "sequence_start", "sequence_end")
    def _compute_display_name(self):
        for authorization in self:
            prefix = authorization.document_type_id.doc_code_prefix
            authorization.display_name = (
                f"{prefix} · {authorization.sequence_start}–{authorization.sequence_end}"
                if prefix and authorization.sequence_end
                else self.env._("New authorization")
            )

    @api.model
    def _validated_company_rnc(self, company):
        if not company:
            raise ValidationError(self.env._("The authorization issuer must be a Dominican Republic company."))
        fiscal_country, partner_country, raw_vat, valid_rnc = company._l10n_do_tax_unit_rnc_info()
        if fiscal_country != "DO" or partner_country != "DO":
            raise ValidationError(self.env._("The authorization issuer must be a Dominican Republic company."))
        # Invoices, receipts, and the DGII reports print the Tax-Unit Anchor's tax ID, so the issuer RNC lives there.
        if is_identifier_void(raw_vat):
            anchor_id = company._l10n_do_tax_unit_anchor_id()
            if anchor_id in self.env.companies.ids:
                anchor = self.env["res.company"].browse(anchor_id)
                raise RedirectWarning(
                    self.env._("Add your company's RNC, or your cédula. The DGII issues fiscal numbers to it."),
                    anchor.action_l10n_do_fiscal_setup_company(),
                    self.env._("Add RNC"),
                )
            raise UserError(
                self.env._(
                    "Add the RNC or cédula on %(company)s. The DGII issues fiscal numbers to it.",
                    company=company._l10n_do_tax_unit_anchor_name(),
                )
            )
        # The buyer rule also accepts a number the DGII issued despite its check digit.
        rnc = re.sub(r"\D", "", valid_rnc)
        if not _RNC_PATTERN.fullmatch(rnc):
            raise ValidationError(self.env._("Check your company's RNC or cédula. That number is not valid."))
        return rnc

    @api.model
    def _validate_document_type(self, document_type):
        prefix = document_type.doc_code_prefix
        if document_type.country_id.code != "DO" or _B_DOCUMENT_TYPES.get(prefix) != (
            document_type.code,
            document_type.internal_type,
        ):
            raise ValidationError(
                self.env._(
                    "Only B-series Dominican fiscal document types (B01, B02, B04, B11, B13, B14, B15, B16, B17) "
                    "are supported for NCF authorizations."
                )
            )

    @api.model
    def _l10n_do_fiscal_reserve_next_number(self, company, document_type, assignment_date, numbered_on=None):
        """Select one active authorization and consume capacity through its native owner."""
        issuer_rnc, authorizations = self._l10n_do_fiscal_numbering_candidates(company, document_type)
        expired = False
        future_authorization = None
        for authorization in authorizations:
            sequence_number = authorization._take_next_number(assignment_date, numbered_on)
            if sequence_number:
                return {
                    "authorization_id": authorization.id,
                    "issuer_rnc": issuer_rnc,
                    "sequence_number": sequence_number,
                }
            if sequence_number is None:
                expired = True
            elif (
                authorization.authorized_on
                and assignment_date < authorization.authorized_on
                and not future_authorization
            ):
                future_authorization = authorization
        self._l10n_do_fiscal_raise_no_numbering(
            company,
            document_type,
            issuer_rnc,
            expired,
            future_authorization=future_authorization,
            document_date=assignment_date,
        )

    @api.model
    def _l10n_do_fiscal_check_numbering(self, company, document_type, document_date):
        """Raise what reserving a number for this document would raise, without reserving one."""
        issuer_rnc, authorizations = self._l10n_do_fiscal_numbering_candidates(company, document_type)
        expired = False
        future_authorization = None
        for authorization in authorizations:
            sequence_number = authorization._l10n_do_fiscal_usable_number(document_date)
            if sequence_number:
                return
            if sequence_number is None:
                expired = True
            elif (
                authorization.authorized_on and document_date < authorization.authorized_on and not future_authorization
            ):
                future_authorization = authorization
        self._l10n_do_fiscal_raise_no_numbering(
            company,
            document_type,
            issuer_rnc,
            expired,
            future_authorization=future_authorization,
            document_date=document_date,
        )

    @api.model
    def _l10n_do_fiscal_numbering_candidates(self, company, document_type):
        self._validate_document_type(document_type)
        anchor_id = company._l10n_do_tax_unit_anchor_id()
        issuer_rnc = self._validated_company_rnc(company)
        return issuer_rnc, self.sudo().search(
            [
                ("company_id", "=", anchor_id),
                ("issuer_rnc", "=", issuer_rnc),
                ("document_type_id", "=", document_type.id),
                ("state", "=", "active"),
            ],
            order="authorized_on, id",
        )

    @api.model
    def _l10n_do_fiscal_raise_no_numbering(
        self, company, document_type, issuer_rnc, expired, future_authorization=None, document_date=None
    ):
        anchor_id = company._l10n_do_tax_unit_anchor_id()
        other_company_authorization = self.sudo().search(
            [
                ("company_id", "!=", anchor_id),
                ("issuer_rnc", "=", issuer_rnc),
                ("document_type_id", "=", document_type.id),
                ("state", "!=", "draft"),
            ],
            limit=1,
        )
        if other_company_authorization:
            raise UserError(
                self.env._(
                    "This RNC and document type are assigned to another Odoo company. Two Odoo companies cannot use the same RNC and document type."
                )
            )
        if expired:
            message = self.env._(
                "The %(document_type)s authorization has expired. Add the NCFs of the new DGII authorization to keep numbering.",
                document_type=document_type.doc_code_prefix,
            )
        elif future_authorization and document_date:
            message = self.env._(
                "The active %(document_type)s authorization was granted on %(authorized_on)s and cannot number a "
                "document dated %(document_date)s. Register an earlier authorization or adjust the document date.",
                document_type=f"{document_type.name} ({document_type.doc_code_prefix})",
                authorized_on=format_date(self.env, future_authorization.authorized_on),
                document_date=format_date(self.env, document_date),
            )
        else:
            message = self.env._(
                "No active %(document_type)s authorization matches this company's RNC. Add the NCFs the DGII "
                "authorized to number this document.",
                document_type=document_type.doc_code_prefix,
            )
        # The same dialog as the setup page's Add NCFs; it closes back onto the refused invoice.
        if anchor_id not in self.env.companies.ids:
            raise UserError(message)
        raise RedirectWarning(message, company._l10n_do_fiscal_setup_add_ncfs(document_type), self.env._("Add NCFs"))

    @api.model
    def _l10n_do_fiscal_renewal_capacity(self, company, document_type):
        """Return the authorizations that number this document type, those usable today, and those that stay valid
        past the alert window.

        Numbering moves on to the next active authorization of the same company and document type, so an
        authorization registered ahead of time counts toward the numbers and validity left.
        """
        try:
            authorizations = self._l10n_do_fiscal_numbering_candidates(company, document_type)[1]
        except (RedirectWarning, UserError):
            # Without a valid company RNC nothing numbers, and posting already says why.
            authorizations = self.browse()
        today = company._l10n_do_fiscal_today()
        days_alert = self.env["ir.config_parameter"].sudo().get_int(DAYS_LEFT_ALERT_PARAMETER, DEFAULT_DAYS_LEFT_ALERT)
        alert_date = today + timedelta(days=days_alert)
        usable = authorizations.filtered(
            lambda authorization: (authorization._l10n_do_fiscal_effective_valid_through() or today) >= today
        )
        lasting = usable.filtered(
            lambda authorization: (
                not authorization._l10n_do_fiscal_effective_valid_through()
                or authorization._l10n_do_fiscal_effective_valid_through() > alert_date
            )
        )
        return authorizations, usable, lasting

    @api.model
    def _l10n_do_fiscal_due_authorization(self, company, document_type):
        """Return the authorization numbering now when its document type needs the next authorization."""
        authorizations, usable, lasting = self._l10n_do_fiscal_renewal_capacity(company, document_type)
        numbers_alert = (
            self.env["ir.config_parameter"].sudo().get_int(NUMBERS_LEFT_ALERT_PARAMETER, DEFAULT_NUMBERS_LEFT_ALERT)
        )
        if not authorizations or sum(lasting.mapped("numbers_left")) > numbers_alert:
            return self.browse()
        return (usable or authorizations)[:1]

    def _l10n_do_fiscal_renewal_notice(self):
        """Say why this due authorization's document type needs the next authorization, in the user's language."""
        self.ensure_one()
        document_type = self.document_type_id
        name = f"{document_type.name} ({document_type.doc_code_prefix})"
        _authorizations, usable, lasting = self._l10n_do_fiscal_renewal_capacity(self.company_id, document_type)
        numbers_left = sum(usable.mapped("numbers_left"))
        numbers_alert = (
            self.env["ir.config_parameter"].sudo().get_int(NUMBERS_LEFT_ALERT_PARAMETER, DEFAULT_NUMBERS_LEFT_ALERT)
        )
        if not usable:
            return self.env._(
                "The %(document_type)s authorization has expired. Add the NCFs of the new DGII authorization to keep numbering.",
                document_type=name,
            )
        if numbers_left <= numbers_alert:
            return self.env._(
                "%(count)s %(document_type)s numbers are left. Request the next authorization in the DGII Oficina "
                "Virtual and add its NCFs in Odoo.",
                document_type=name,
                count=numbers_left,
            )
        # Enough numbers are left, so some of them expire within the alert window.
        return self.env._(
            "The %(document_type)s authorization expires on %(date)s. Request the next authorization in the DGII "
            "Oficina Virtual and add its NCFs in Odoo.",
            document_type=name,
            date=format_date(
                self.env,
                max(auth._l10n_do_fiscal_effective_valid_through() for auth in (usable - lasting)),
            ),
        )

    @api.model
    def _cron_schedule_next_authorization_activities(self):
        """Ask each accounting administrator to register the next authorization of a document type running out."""
        activity_type = self.env.ref("l10n_do_fiscal.mail_activity_type_register_next_authorization")
        administrators = self.env.ref("account.group_account_manager").all_user_ids
        active = self.sudo().search([("state", "=", "active")])
        for company, document_type in {
            (authorization.company_id, authorization.document_type_id) for authorization in active
        }:
            # From the e-CF only date, outside a contingency, the company needs no further B-series numbers.
            if company._l10n_do_fiscal_b_series_refusal():
                continue
            authorization = self._l10n_do_fiscal_due_authorization(company, document_type)
            # Like Fleet's contract renewal, an authorization is reminded once, even after the activity is done.
            if (
                not authorization
                or activity_type in authorization.with_context(active_test=False).activity_ids.activity_type_id
            ):
                continue
            unit_company_ids = company._l10n_do_tax_unit_company_ids()
            for user in administrators.filtered_domain([("company_ids", "in", unit_company_ids)]):
                authorization.activity_schedule(
                    activity_type_id=activity_type.id,
                    note=authorization.with_context(lang=user.lang)._l10n_do_fiscal_renewal_notice(),
                    user_id=user.id,
                )

    @api.model
    def _current_database_uuid(self):
        return self.env["ir.config_parameter"].sudo().get_str("database.uuid")

    @api.model_create_multi
    def create(self, vals_list):
        if "default_owner_database_uuid" in self.env.context:
            raise ValidationError(
                self.env._("Odoo assigns the authorization's database. You cannot provide this value.")
            )
        if "default_aviso_20_26_override" in self.env.context:
            raise ValidationError(self.env._("Use Record DGII Expiry Override to record an Aviso 20-26 override."))
        prepared_values = []
        for vals in vals_list:
            if (
                vals.get("state", "draft") != "draft"
                or "next_number" in vals
                or "issuer_rnc" in vals
                or "owner_database_uuid" in vals
                or "aviso_20_26_override" in vals
            ):
                raise ValidationError(
                    self.env._(
                        "Create authorizations as drafts. Odoo fills in the issuer RNC and, on activation, the database."
                    )
                )
            company = self.env["res.company"].browse(vals.get("company_id") or self.env.company.id)
            document_type = self.env["l10n_latam.document.type"].browse(vals.get("document_type_id"))
            if not company or not document_type:
                raise ValidationError(self.env._("Select a valid company and document type."))
            self._validate_document_type(document_type)
            anchor_id = company._l10n_do_tax_unit_anchor_id()
            if not self.env.su and anchor_id not in self.env.companies.ids:
                raise AccessError(
                    self.env._(
                        "Only users with access to %(company)s can manage B-series NCF authorizations for this tax unit.",
                        company=company._l10n_do_tax_unit_anchor_name(),
                    )
                )
            prepared_values.append(
                {
                    **vals,
                    "company_id": anchor_id,
                    "issuer_rnc": self._validated_company_rnc(company),
                    "state": "draft",
                    "starting_number": vals.get("starting_number", vals.get("sequence_start", 0)),
                    "next_number": vals.get("starting_number", vals.get("sequence_start", 0)),
                }
            )
        authorizations = super().create(prepared_values)
        if any(authorizations.mapped("aviso_20_26_override")):
            raise ValidationError(self.env._("Use Record DGII Expiry Override to record an Aviso 20-26 override."))
        # The setup dialog saves and activates in one call, so a refused activation leaves no draft behind.
        if self.env.context.get("l10n_do_fiscal_activate_on_create"):
            authorizations.action_activate()
        return authorizations

    @api.constrains(
        "company_id",
        "issuer_rnc",
        "document_type_id",
        "sequence_start",
        "sequence_end",
        "authorized_on",
        "valid_through",
    )
    def _check_authorization_facts(self):
        for authorization in self:
            self._validate_document_type(authorization.document_type_id)
            if authorization.issuer_rnc != self._validated_company_rnc(authorization.company_id):
                raise ValidationError(self.env._("The saved RNC no longer matches the validated company RNC."))
            prefix = authorization.document_type_id.doc_code_prefix
            if prefix in _B_REQUIRED_EXPIRY_PREFIXES and not authorization.valid_through:
                raise ValidationError(
                    self.env._("Enter the expiry date shown on the DGII %(prefix)s authorization.", prefix=prefix)
                )
            if authorization.valid_through and authorization.valid_through < authorization.authorized_on:
                raise ValidationError(self.env._("The expiry date cannot precede the authorization date."))
            if authorization.sequence_start <= 0 or authorization.sequence_end > _MAX_NCF_SEQUENCE:
                raise ValidationError(self.env._("The authorized range must be between 1 and 99,999,999."))
            if authorization.sequence_start > authorization.sequence_end:
                raise ValidationError(self.env._("The range start cannot exceed its end."))

    @api.model
    def _lock_namespace(self, issuer_rnc, document_type_id):
        namespace_key = f"{issuer_rnc}:{document_type_id}"
        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (namespace_key,),
        )

    @api.model
    def _namespace_conflicts(
        self,
        issuer_rnc,
        document_type_id,
        company_id,
        sequence_start,
        sequence_end,
        exclude_id,
    ):
        namespace_domain = [
            ("issuer_rnc", "=", issuer_rnc),
            ("document_type_id", "=", document_type_id),
            ("state", "!=", "draft"),
            ("id", "!=", exclude_id),
        ]
        authorizations = self.sudo()
        return {
            "other_company": bool(
                authorizations.search_count([*namespace_domain, ("company_id", "!=", company_id)], limit=1)
            ),
            "overlapping_range": bool(
                authorizations.search_count(
                    [
                        *namespace_domain,
                        ("sequence_start", "<=", sequence_end),
                        ("sequence_end", ">=", sequence_start),
                    ],
                    limit=1,
                )
            ),
        }

    def _l10n_do_fiscal_check_anchor_write_access(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and self.company_id.id not in self.env.companies.ids:
            raise AccessError(
                self.env._(
                    "Only users with access to %(company)s can manage B-series NCF authorizations for this tax unit.",
                    company=self.company_id._l10n_do_tax_unit_anchor_name(),
                )
            )

    def action_activate(self):
        if "default_owner_database_uuid" in self.env.context:
            raise ValidationError(
                self.env._("Odoo assigns the authorization's database. You cannot provide this value.")
            )
        if "default_aviso_20_26_override" in self.env.context:
            raise ValidationError(self.env._("Use Record DGII Expiry Override to record an Aviso 20-26 override."))
        for authorization in self:
            authorization._l10n_do_fiscal_check_anchor_write_access()
            if authorization.state != "draft":
                raise UserError(self.env._("Only draft authorizations can be activated."))
            self._lock_namespace(authorization.issuer_rnc, authorization.document_type_id.id)
            authorization.invalidate_recordset()
            if authorization.state != "draft":
                raise UserError(
                    self.env._("The authorization changed during activation. Refresh the record and try again.")
                )
            attachment = (
                self.env["ir.attachment"]
                .sudo()
                .search(
                    [
                        ("res_model", "=", authorization._name),
                        ("res_field", "=", "evidence_file"),
                        ("res_id", "=", authorization.id),
                    ]
                )
            )
            if attachment:
                attachment = attachment._l10n_do_fiscal_lock_authorization_evidence()
            namespace_facts = (
                authorization.issuer_rnc,
                authorization.document_type_id.id,
                authorization.company_id.id,
                authorization.sequence_start,
                authorization.sequence_end,
                authorization.id,
            )
            conflicts = [
                self._namespace_conflicts(*namespace_facts),
            ]
            with self.env.registry.cursor() as cr:
                # While this add-on installs, as its demo data activates, no committed authorization can exist yet.
                if table_exists(cr, self._table):
                    fresh_env = api.Environment(cr, SUPERUSER_ID, dict(self.env.context))
                    conflicts.append(fresh_env[authorization._name]._namespace_conflicts(*namespace_facts))
            other_company = any(conflict["other_company"] for conflict in conflicts)
            overlaps = any(conflict["overlapping_range"] for conflict in conflicts)
            if other_company:
                raise ValidationError(
                    self.env._(
                        "This RNC and document type already have an active authorization in another Odoo company. Two Odoo companies cannot use the same RNC and document type."
                    )
                )
            if overlaps:
                raise ValidationError(
                    self.env._(
                        "This range overlaps another authorization for the same RNC and document type. Correct the range before activation."
                    )
                )
            database_uuid = self._current_database_uuid()
            if not database_uuid:
                raise UserError(
                    self.env._("The Odoo database identity is unavailable. The authorization cannot be activated.")
                )
            authorization.sudo().with_context(l10n_do_fiscal_authorization_internal=True).write(
                {
                    "state": "active",
                    "owner_database_uuid": database_uuid,
                }
            )
        return True

    def action_suspend(self):
        for authorization in self:
            authorization._l10n_do_fiscal_check_anchor_write_access()
            if authorization.state != "active":
                raise UserError(self.env._("Only active authorizations can be suspended."))
            self._lock_namespace(authorization.issuer_rnc, authorization.document_type_id.id)
            authorization.invalidate_recordset()
            if authorization.state != "active":
                raise UserError(self.env._("The authorization changed while being suspended. Refresh and try again."))
            authorization.sudo().with_context(l10n_do_fiscal_authorization_internal=True).write(
                {
                    "state": "suspended",
                }
            )
        return True

    def _l10n_do_fiscal_lock_row(self):
        """Acquire a row-level FOR UPDATE lock on this authorization and verify database ownership."""
        self.ensure_one()
        self.env.cr.execute(f"SELECT id FROM {self._table} WHERE id = %s FOR UPDATE", (self.id,))
        if not self.env.cr.rowcount:
            return False
        self.invalidate_recordset()
        if self.state != "active":
            return False
        database_uuid = self._current_database_uuid()
        if not database_uuid or self.owner_database_uuid != database_uuid:
            raise UserError(
                self.env._(
                    "This authorization belongs to a different copy of the Odoo database. Do not assign more "
                    "NCFs until you confirm which database is the original."
                )
            )
        return True

    def _l10n_do_fiscal_next_available_number(self, start_from=None):
        """Return the first sequence number >= start_from (or next_number) not already recorded in ncf.number."""
        self.ensure_one()
        candidate = self.next_number if start_from is None else start_from
        if candidate > self.sequence_end:
            return False
        taken = set(
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search(
                [
                    ("issuer_rnc", "=", self.issuer_rnc),
                    ("document_type_id", "=", self.document_type_id.id),
                    ("sequence_number", ">=", candidate),
                    ("sequence_number", "<=", self.sequence_end),
                ]
            )
            .mapped("sequence_number")
        )
        while candidate in taken and candidate <= self.sequence_end:
            candidate += 1
        return candidate if candidate <= self.sequence_end else False

    def _take_next_number(self, invoice_date, numbered_on=None):
        self.ensure_one()
        if not self._l10n_do_fiscal_lock_row():
            return False
        next_number = self._l10n_do_fiscal_usable_number(invoice_date, numbered_on)
        if next_number:
            following = self._l10n_do_fiscal_next_available_number(next_number + 1)
            new_next = following if following else self.sequence_end + 1
            self.sudo().with_context(l10n_do_fiscal_authorization_internal=True).write(
                {
                    "next_number": new_next,
                    "state": "exhausted" if not following else self.state,
                }
            )
        return next_number

    def _l10n_do_fiscal_usable_number(self, invoice_date, numbered_on=None):
        """Return the number this authorization assigns to a document dated invoice_date and numbered on the
        Dominican day numbered_on, today by default.

        None means the date is past the authorization's expiry, and False that it cannot number at all.
        """
        self.ensure_one()
        if self.state != "active":
            return False
        database_uuid = self._current_database_uuid()
        if not database_uuid or self.owner_database_uuid != database_uuid:
            raise UserError(
                self.env._(
                    "This authorization belongs to a different copy of the Odoo database. Do not assign more "
                    "NCFs until you confirm which database is the original."
                )
            )
        candidate = self._l10n_do_fiscal_next_available_number()
        if not candidate:
            return False
        # NG 06-2018 Art. 6 & Art. 7(c): a backdated document cannot consume a sequence authorized later.
        if self.authorized_on and invoice_date < self.authorized_on:
            return False
        # The DGII's days, like the e-CF only date's: a user behind Santo Domingo is still on the day before.
        assignment_date = numbered_on or self.company_id._l10n_do_fiscal_today()
        effective_valid_through = self._l10n_do_fiscal_effective_valid_through()
        if effective_valid_through and max(invoice_date, assignment_date) > effective_valid_through:
            return None
        return candidate

    def _l10n_do_fiscal_reserve_unused_annulment(self, sequence_start, sequence_end, annulled_on):
        """Lock this active authorization, validate an unused sub-range for 608 annulment, and advance next_number
        when the annulled sub-range covers next_number."""
        self.ensure_one()
        if not self._l10n_do_fiscal_lock_row():
            raise UserError(self.env._("Only active authorizations can record spoiled or lost unused numbers."))
        if (
            not isinstance(sequence_start, int)
            or isinstance(sequence_start, bool)
            or not isinstance(sequence_end, int)
            or isinstance(sequence_end, bool)
            or sequence_start > sequence_end
            or sequence_start < self.starting_number
            or sequence_end > self.sequence_end
        ):
            raise ValidationError(
                self.env._(
                    "The numbers to void must be a valid range inside %(start)s–%(end)s.",
                    start=self.starting_number,
                    end=self.sequence_end,
                )
            )
        if self.authorized_on and annulled_on < self.authorized_on:
            raise ValidationError(
                self.env._(
                    "The void date cannot precede the authorization date (%(date)s).",
                    date=format_date(self.env, self.authorized_on),
                )
            )
        effective_valid_through = self._l10n_do_fiscal_effective_valid_through()
        if effective_valid_through and annulled_on > effective_valid_through:
            raise UserError(
                self.env._(
                    "Unused numbers from an expired authorization (valid through %(date)s) lapse passively and must "
                    "not be reported as voided in Format 608.",
                    date=format_date(self.env, effective_valid_through),
                )
            )
        if sequence_start < self.next_number:
            raise ValidationError(
                self.env._(
                    "Only unused numbers starting from %(next_number)s can be recorded as spoiled or lost. "
                    "To void a posted invoice, use the invoice void mode.",
                    next_number=self.next_number,
                )
            )
        existing = (
            self.env["l10n_do_fiscal.ncf.number"]
            .sudo()
            .search(
                [
                    ("issuer_rnc", "=", self.issuer_rnc),
                    ("document_type_id", "=", self.document_type_id.id),
                    ("sequence_number", ">=", sequence_start),
                    ("sequence_number", "<=", sequence_end),
                ],
                limit=1,
            )
        )
        if existing:
            raise ValidationError(
                self.env._(
                    "Fiscal number %(ncf)s is already recorded and cannot be voided again.",
                    ncf=existing.fiscal_number,
                )
            )
        if sequence_start == self.next_number:
            following = self._l10n_do_fiscal_next_available_number(sequence_end + 1)
            new_next = following if following else self.sequence_end + 1
            self.sudo().with_context(l10n_do_fiscal_authorization_internal=True).write(
                {
                    "next_number": new_next,
                    "state": "exhausted" if not following else self.state,
                }
            )

    def action_open_expiry_override(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can record a DGII expiry override."))
        self._l10n_do_fiscal_check_anchor_write_access()
        action = self.env.ref("l10n_do_fiscal.action_ncf_expiry_override")._get_action_dict()
        action["context"] = {"default_authorization_id": self.id}
        return action

    def _l10n_do_fiscal_apply_expiry_override(self, new_valid_through, authority_reference, evidence_file):
        """Extend or update an active authorization's expiry with documented DGII evidence and chatter audit."""
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can record a DGII expiry override."))
        self._l10n_do_fiscal_check_anchor_write_access()
        new_date = fields.Date.to_date(new_valid_through)
        reference = (authority_reference or "").strip()
        if not isinstance(new_date, date) or not reference or not evidence_file:
            raise ValidationError(
                self.env._("A DGII expiry override requires a new expiry date, DGII Reference, and DGII Evidence.")
            )
        if not self._l10n_do_fiscal_lock_row():
            raise UserError(self.env._("Only active authorizations can receive a DGII expiry override."))
        if self.authorized_on and new_date < self.authorized_on:
            raise ValidationError(self.env._("The expiry date cannot precede the authorization date."))
        old_expiry = self._l10n_do_fiscal_effective_valid_through()
        old_reference = self.authority_reference
        if old_expiry and new_date < old_expiry:
            raise ValidationError(
                self.env._(
                    "The new expiry date cannot be earlier than the current expiry date (%(date)s).",
                    date=format_date(self.env, old_expiry),
                )
            )
        update_vals = {
            "valid_through": new_date,
            "authority_reference": reference,
        }
        if (
            self.authorized_on
            and self.authorized_on.year <= _AVISO_20_26_GRANT_YEAR
            and new_date > _AVISO_20_26_CAP_DATE
        ):
            update_vals["aviso_20_26_override"] = True
        if not self.evidence_file:
            update_vals["evidence_file"] = evidence_file
        self.sudo().with_context(l10n_do_fiscal_expiry_override=True).write(update_vals)
        if "evidence_file" in update_vals:
            attachments = (
                self.env["ir.attachment"]
                .sudo()
                .search(
                    [
                        ("res_model", "=", self._name),
                        ("res_field", "=", "evidence_file"),
                        ("res_id", "=", self.id),
                    ]
                )
            )
            if attachments:
                attachments._l10n_do_fiscal_lock_authorization_evidence()
        raw_evidence = evidence_file.content if hasattr(evidence_file, "content") else evidence_file
        if isinstance(raw_evidence, str):
            raw_evidence = raw_evidence.encode()
        filename = getattr(evidence_file, "filename", None) or f"dgii_override_{self.id}.pdf"
        ref_note = (
            self.env._("%(old_ref)s → %(new_ref)s", old_ref=old_reference, new_ref=reference)
            if old_reference and old_reference != reference
            else reference
        )
        self.message_post(
            body=self.env._(
                "DGII expiry override recorded: %(old_date)s → %(new_date)s (reference: %(reference)s).",
                old_date=format_date(self.env, old_expiry) if old_expiry else self.env._("none"),
                new_date=format_date(self.env, new_date),
                reference=ref_note,
            ),
            attachments=[(filename, raw_evidence)],
        )
        return True

    def write(self, vals):
        internal_expiry_override = (
            self.env.su
            and self.env.context.get("l10n_do_fiscal_expiry_override")
            and vals.keys() <= {"valid_through", "authority_reference", "evidence_file", "aviso_20_26_override"}
            and all(authorization.state == "active" for authorization in self)
        )
        if internal_expiry_override:
            return super().write(vals)
        internal_write = (
            self.env.su
            and self.env.context.get("l10n_do_fiscal_authorization_internal")
            and vals.keys() <= {"state", "next_number", "owner_database_uuid"}
        )
        if internal_write:
            if "owner_database_uuid" in vals:
                database_uuid = self._current_database_uuid()
                if (
                    not database_uuid
                    or vals["owner_database_uuid"] != database_uuid
                    or any(authorization.owner_database_uuid for authorization in self)
                    or any(authorization.state != "draft" for authorization in self)
                ):
                    raise AccessError(
                        self.env._("The authorization's database can only be assigned once, when it is activated.")
                    )
            return super().write(vals)
        if {
            "state",
            "next_number",
            "issuer_rnc",
            "company_id",
            "document_type_id",
            "owner_database_uuid",
            "aviso_20_26_override",
        } & vals.keys():
            raise AccessError(
                self.env._(
                    "Use the buttons on the authorization; you cannot edit the issuer, status, next number, "
                    "or database directly."
                )
            )
        namespaces = sorted({(authorization.issuer_rnc, authorization.document_type_id.id) for authorization in self})
        for issuer_rnc, document_type_id in namespaces:
            self._lock_namespace(issuer_rnc, document_type_id)
        self.invalidate_recordset(["state"])
        if any(authorization.state != "draft" for authorization in self):
            raise UserError(
                self.env._("An accepted authorization cannot be changed. To correct it, register a new one.")
            )
        vals = dict(vals)
        if "starting_number" in vals:
            vals["next_number"] = vals["starting_number"]
        elif "sequence_start" in vals:
            vals["next_number"] = vals["sequence_start"]
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft_authorizations(self):
        namespaces = sorted({(authorization.issuer_rnc, authorization.document_type_id.id) for authorization in self})
        for issuer_rnc, document_type_id in namespaces:
            self._lock_namespace(issuer_rnc, document_type_id)
        self.invalidate_recordset(["state"])
        if any(authorization.state != "draft" for authorization in self):
            raise UserError(self.env._("An accepted authorization cannot be deleted."))
