from datetime import date, timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_date

from .res_partner import LOOKUP_FIELDS, _compact_tax_id

# A contingency without e-CF lasts at most 15 calendar days (Decreto 587-24, art. 40); its start day is the first.
CONTINGENCY_CALENDAR_DAYS = 15

INCOME_TYPES = [
    ("01", "Operating income (non-financial)"),
    ("02", "Financial income"),
    ("03", "Extraordinary income"),
    ("04", "Rental income"),
    ("05", "Income from sale of depreciable assets"),
    ("06", "Other income"),
]

VALID_TAX_REGIMES = ("ordinary", "rst", "other")


class ResCompany(models.Model):
    _inherit = "res.company"

    def _l10n_do_fiscal_setup_payment_journals(self):
        """Complete unused Dominican payment journals with Odoo's accounts and manual methods."""
        for company in self.filtered(lambda company: company.chart_template == "do" and not company.parent_id):
            Journal = self.env["account.journal"].with_company(company).with_context(active_test=False)
            chart = self.env["account.chart.template"].with_company(company)
            journals = Journal.search(
                [
                    ("company_id", "=", company.id),
                    ("type", "in", ("cash", "bank")),
                    ("l10n_do_payment_form", "in", ("cash", "bank", "card")),
                    ("currency_id", "in", (False, company.currency_id.id)),
                ]
            )
            for journal in journals:
                # Mapping an old payment's method changes its reporting and reconciliation semantics.
                if (
                    not journal.active
                    or self.env["account.move"].search_count([("journal_id", "=", journal.id)], limit=1)
                    or self.env["account.payment"].search_count([("journal_id", "=", journal.id)], limit=1)
                ):
                    continue
                for direction, account_ref in (("inbound", "debit"), ("outbound", "credit")):
                    lines = journal[f"{direction}_payment_method_line_ids"].filtered(
                        lambda line: line.code == "manual" and not line.payment_account_id
                    )
                    account = (
                        journal.default_account_id
                        if journal.type == "cash"
                        else chart.ref(f"account_journal_payment_{account_ref}_account_id", raise_if_not_found=False)
                    )
                    if lines and account:
                        lines.payment_account_id = account

    l10n_do_fiscal_default_income_type = fields.Selection(
        INCOME_TYPES,
        string="Default Income Type",
        default="01",
        required=True,
        copy=False,
    )
    l10n_do_final_consumer_partner_id = fields.Many2one(
        "res.partner",
        string="Final Consumer",
        readonly=True,
        copy=False,
        help="Contact without an RNC for Facturas de Consumo and point-of-sale sales.",
    )

    l10n_do_fiscal_ecf_only_from = fields.Date(string="e-CF only from")

    l10n_do_fiscal_unclassified_tax_count = fields.Integer(
        string="Sales Taxes to Classify",
        compute="_compute_l10n_do_fiscal_unclassified_tax_count",
    )

    # What a taxpayer lookup on the company form records on the company's contact.
    l10n_do_dgii_status = fields.Char(related="partner_id.l10n_do_dgii_status")
    l10n_do_dgii_checked_on = fields.Date(related="partner_id.l10n_do_dgii_checked_on")
    l10n_do_dgii_payment_regime = fields.Char(related="partner_id.l10n_do_dgii_payment_regime")
    l10n_do_fiscal_tax_regime = fields.Selection(related="partner_id.l10n_do_fiscal_tax_regime", readonly=False)
    l10n_do_fiscal_tax_regime_from = fields.Date(
        string="Tax Regime Effective From",
        copy=False,
        help="First date on which the selected tax regime applies to monthly obligations and declarations.",
    )
    l10n_do_fiscal_tax_regime_history = fields.Json(
        string="Tax Regime History",
        copy=False,
        help="Effective-dated history of Dominican tax regime transitions for this tax unit.",
    )
    l10n_do_dgii_payment_regime_differs = fields.Boolean(related="partner_id.l10n_do_dgii_payment_regime_differs")
    l10n_do_dgii_issued_exception = fields.Boolean(related="partner_id.l10n_do_dgii_issued_exception")
    l10n_do_dgii_electronic_issuer = fields.Boolean(related="partner_id.l10n_do_dgii_electronic_issuer")
    l10n_do_tax_unit_company_id = fields.Many2one(
        "res.company",
        string="Tax Filing Unit Company",
        compute="_compute_l10n_do_tax_unit_company_id",
        help="Nearest ancestor company carrying its own Dominican RNC or cédula, owning shared B-series NCFs and declarations.",
    )
    l10n_do_tax_unit_name = fields.Char(
        string="Tax Filing Unit",
        compute="_compute_l10n_do_tax_unit_company_id",
    )
    l10n_do_is_tax_unit_branch = fields.Boolean(
        string="Tax Unit Branch",
        compute="_compute_l10n_do_tax_unit_company_id",
    )
    l10n_do_effective_ecf_only_from = fields.Date(
        string="Effective e-CF only from",
        compute="_compute_l10n_do_effective_tax_unit_policy",
    )
    l10n_do_effective_tax_regime = fields.Selection(
        [("ordinary", "Ordinary regime"), ("rst", "Simplified Tax Regime (RST)"), ("other", "Other regime")],
        string="Effective Tax Regime",
        compute="_compute_l10n_do_effective_tax_unit_policy",
    )

    @api.depends(
        "parent_id",
        "vat",
        "partner_id.vat",
        "l10n_do_fiscal_ecf_only_from",
        "partner_id.l10n_do_fiscal_tax_regime",
        "l10n_do_fiscal_tax_regime_from",
        "l10n_do_fiscal_tax_regime_history",
    )
    def _compute_l10n_do_effective_tax_unit_policy(self):
        for company in self:
            company.l10n_do_effective_ecf_only_from = company._l10n_do_fiscal_ecf_only_date()
            company.l10n_do_effective_tax_regime = company._l10n_do_tax_unit_tax_regime()

    @api.depends("parent_id", "vat", "partner_id.vat", "partner_id.l10n_do_dgii_issued_exception")
    def _compute_l10n_do_tax_unit_company_id(self):
        for company in self:
            anchor_id = company._l10n_do_tax_unit_anchor_id()
            company.l10n_do_tax_unit_company_id = anchor_id
            company.l10n_do_tax_unit_name = company._l10n_do_tax_unit_anchor_name()
            company.l10n_do_is_tax_unit_branch = anchor_id != company.id

    def _l10n_do_tax_unit_company(self):
        """Return the highest consecutive ancestor carrying this company's Dominican domestic tax ID, or root_id."""
        self.ensure_one()
        chain = self.sudo().parent_ids[::-1]
        anchor = None
        target_rnc = ""
        for company in chain:
            rnc = company.partner_id._l10n_do_valid_domestic_tax_id()
            if not target_rnc:
                if rnc:
                    target_rnc = rnc
                    anchor = company
            elif rnc == target_rnc:
                anchor = company
            elif rnc:
                break
        return self.browse((anchor or self.sudo().root_id).id)

    def _l10n_do_tax_unit_anchor_id(self):
        """Return the Tax-Unit Anchor company ID as a plain int without leaking elevated recordsets."""
        self.ensure_one()
        return self._l10n_do_tax_unit_company().id

    def _l10n_do_tax_unit_anchor_name(self):
        """Return the Tax-Unit Anchor company's name as a plain string via narrow sudo() scalar read."""
        self.ensure_one()
        anchor_id = self._l10n_do_tax_unit_anchor_id()
        return self.env["res.company"].sudo().browse(anchor_id).name or ""

    def _l10n_do_tax_unit_company_groups(self):
        """Return ``(active_unit_ids, archived_unit_ids)`` for this company's Tax Unit via narrow sudo()."""
        self.ensure_one()
        anchor_id = self._l10n_do_tax_unit_anchor_id()
        candidates = (
            self.env["res.company"].sudo().with_context(active_test=False).search([("id", "child_of", anchor_id)])
        )
        active_ids = []
        archived_ids = []
        for company in candidates:
            if company._l10n_do_tax_unit_anchor_id() != anchor_id:
                continue
            if company.active:
                active_ids.append(company.id)
            else:
                archived_ids.append(company.id)
        return active_ids, archived_ids

    def _l10n_do_tax_unit_company_ids(self, include_archived=True):
        """Return all company IDs belonging to this company's Tax Unit as plain ints."""
        active_ids, archived_ids = self._l10n_do_tax_unit_company_groups()
        return [*active_ids, *archived_ids] if include_archived else active_ids

    def _l10n_do_tax_unit_companies(self):
        """Return all active and archived companies in the same database whose Tax-Unit Anchor equals this company's Anchor."""
        self.ensure_one()
        return self.browse(self._l10n_do_tax_unit_company_ids())

    def _l10n_do_tax_unit_rnc_info(self):
        """Return ``(fiscal_country_code, partner_country_code, raw_vat, valid_rnc)`` for the Tax-Unit Anchor."""
        self.ensure_one()
        anchor = self.env["res.company"].sudo().browse(self._l10n_do_tax_unit_anchor_id())
        partner = anchor.partner_id
        return (
            anchor.account_fiscal_country_id.code or "",
            partner.country_id.code or "",
            partner.vat or "",
            partner._l10n_do_valid_domestic_tax_id() or "",
        )

    def _l10n_do_tax_unit_tax_regime(self):
        """Return the Tax-Unit Anchor's confirmed Dominican tax regime as a scalar string or False."""
        self.ensure_one()
        anchor = self.env["res.company"].sudo().browse(self._l10n_do_tax_unit_anchor_id())
        return anchor.partner_id.l10n_do_fiscal_tax_regime or False

    @api.model
    def _l10n_do_normalize_tax_regime_history(self, raw_history):
        """Validate and canonicalize effective-dated tax regime history entries."""
        if not isinstance(raw_history, list):
            raise ValidationError(self.env._("Tax regime history must be a list of effective-dated entries."))
        baseline = None
        dated = {}
        for entry in raw_history:
            if not isinstance(entry, dict):
                raise ValidationError(self.env._("Each tax regime history entry must be a mapping."))
            regime = entry.get("regime")
            if isinstance(regime, bool) or regime not in VALID_TAX_REGIMES:
                raise ValidationError(
                    self.env._("Invalid tax regime in history: %(regime)s.", regime=str(regime))
                )
            start = entry.get("from")
            if start is None or start is False:
                if baseline is not None:
                    raise ValidationError(self.env._("Tax regime history can contain at most one baseline entry."))
                baseline = regime
                continue
            if isinstance(start, bool) or not isinstance(start, str):
                raise ValidationError(
                    self.env._("Tax regime history effective dates must be ISO YYYY-MM-DD strings.")
                )
            try:
                parsed = date.fromisoformat(start)
            except ValueError as err:
                raise ValidationError(
                    self.env._("Invalid tax regime history date: %(value)s.", value=start)
                ) from err
            if parsed.isoformat() != start:
                raise ValidationError(
                    self.env._("Tax regime history effective dates must use strict YYYY-MM-DD format.")
                )
            dated[start] = regime

        result = []
        if baseline is not None:
            result.append({"from": None, "regime": baseline})
        for iso_date in sorted(dated):
            regime = dated[iso_date]
            if not result and regime == "ordinary":
                continue
            if result and result[-1]["regime"] == regime:
                continue
            result.append({"from": iso_date, "regime": regime})
        return result

    def _l10n_do_effective_tax_regime_history(self):
        """Return the normalized effective-dated tax regime history for this company's Tax Unit."""
        self.ensure_one()
        anchor = self.env["res.company"].sudo().browse(self._l10n_do_tax_unit_anchor_id())
        if anchor.l10n_do_fiscal_tax_regime_history:
            return self._l10n_do_normalize_tax_regime_history(anchor.l10n_do_fiscal_tax_regime_history)
        current = anchor.partner_id.l10n_do_fiscal_tax_regime or "ordinary"
        effective_from = anchor.l10n_do_fiscal_tax_regime_from
        if effective_from:
            return self._l10n_do_normalize_tax_regime_history(
                [
                    {"from": None, "regime": "ordinary"},
                    {"from": effective_from.isoformat(), "regime": current},
                ]
            )
        return [{"from": None, "regime": current}]

    def _l10n_do_tax_unit_tax_regime_for_date(self, target_date):
        """Return the effective tax regime on ``target_date`` using effective-dated regime history."""
        self.ensure_one()
        history = self._l10n_do_effective_tax_regime_history()
        if not target_date:
            return history[-1]["regime"] if history else (self._l10n_do_tax_unit_tax_regime() or "ordinary")
        target_iso = fields.Date.to_date(target_date).isoformat()
        resolved = "ordinary"
        for entry in history:
            start = entry.get("from")
            if start is None or start <= target_iso:
                resolved = entry["regime"]
            else:
                break
        return resolved

    def _l10n_do_check_rnc_immutability(self, new_vat):
        """Block changing a Tax-Unit Anchor's RNC once active or used B-series NCF authorizations exist."""
        Authorization = self.env["l10n_do_fiscal.ncf.authorization"].sudo()
        new_compact = _compact_tax_id(new_vat)
        for company in self:
            if company.account_fiscal_country_id.code != "DO":
                continue
            current_compact = _compact_tax_id(company.vat)
            if not current_compact or current_compact == new_compact:
                continue
            if Authorization.search_count(
                [("company_id", "=", company.id), ("state", "in", ("active", "exhausted", "suspended"))],
                limit=1,
            ):
                raise UserError(
                    self.env._(
                        "The RNC of %(company)s cannot be changed while B-series NCF authorizations exist for it. "
                        "Create a new company record for a different legal entity.",
                        company=company.name,
                    )
                )

    def _l10n_do_fiscal_unclassified_taxes(self):
        """Return the company's sales taxes that have no e-CF indicator or additional tax code."""
        self.ensure_one()
        domain = [
            ("company_id", "=", self.id),
            ("type_tax_use", "=", "sale"),
            ("amount_type", "!=", "group"),
            ("amount", ">=", 0),
            ("is_withholding_tax", "=", False),
            ("l10n_do_invoicing_indicator", "=", False),
            ("l10n_do_additional_tax_code", "=", False),
        ]
        if self.chart_template == "do":
            chart_taxes = (
                self.env["ir.model.data"]
                .sudo()
                .search_fetch(
                    [("model", "=", "account.tax"), ("module", "=", "account"), ("name", "=like", f"{self.id}\\_%")],
                    ["res_id"],
                )
            )
            domain.append(("id", "not in", chart_taxes.mapped("res_id")))
        return self.env["account.tax"].search(domain)

    def _compute_l10n_do_fiscal_unclassified_tax_count(self):
        for company in self:
            company.l10n_do_fiscal_unclassified_tax_count = (
                len(company._l10n_do_fiscal_unclassified_taxes())
                if company.account_fiscal_country_id.code == "DO"
                else 0
            )

    def action_l10n_do_fiscal_classify_taxes(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Sales Taxes to Classify"),
            "res_model": "account.tax",
            "views": [(self.env.ref("l10n_do_fiscal.account_tax_view_list_classify").id, "list")],
            "domain": [("id", "in", self._l10n_do_fiscal_unclassified_taxes().ids)],
            "target": "current",
        }

    @api.model_create_multi
    def create(self, vals_list):
        cleaned_list = []
        for vals in vals_list:
            vals = dict(vals)
            if "l10n_do_fiscal_tax_regime_history" in vals:
                raw_history = vals["l10n_do_fiscal_tax_regime_history"]
                if raw_history:
                    normalized = self._l10n_do_normalize_tax_regime_history(raw_history)
                    vals["l10n_do_fiscal_tax_regime_history"] = normalized or False
                else:
                    vals["l10n_do_fiscal_tax_regime_history"] = False
            cleaned_list.append(vals)
        lookups = [self._l10n_do_pop_lookup(vals) for vals in cleaned_list]
        companies = super().create(cleaned_list)
        for company, lookup in zip(companies, lookups, strict=True):
            if lookup:
                company.partner_id.write(lookup)
        return companies

    def write(self, vals):
        vals = dict(vals)
        if "vat" in vals:
            self._l10n_do_check_rnc_immutability(vals["vat"])
        has_explicit_history = "l10n_do_fiscal_tax_regime_history" in vals
        if has_explicit_history:
            raw_history = vals["l10n_do_fiscal_tax_regime_history"]
            if raw_history:
                normalized = self._l10n_do_normalize_tax_regime_history(raw_history)
                vals["l10n_do_fiscal_tax_regime_history"] = normalized or False
            else:
                vals["l10n_do_fiscal_tax_regime_history"] = False

        should_track_regime = (
            not has_explicit_history
            and ("l10n_do_fiscal_tax_regime" in vals or "l10n_do_fiscal_tax_regime_from" in vals)
        )
        prior_regime_state = {}
        if should_track_regime:
            for company in self:
                prior_regime_state[company.id] = (
                    company.partner_id.l10n_do_fiscal_tax_regime or "ordinary",
                    company.l10n_do_fiscal_tax_regime_from or False,
                    company._l10n_do_effective_tax_regime_history(),
                    bool(company.l10n_do_fiscal_tax_regime_history),
                )

        if lookup := self._l10n_do_pop_lookup(vals):
            self.partner_id.write(lookup)
        result = super().write(vals)
        if {
            "l10n_do_fiscal_ecf_only_from",
            "l10n_do_fiscal_tax_regime",
            "l10n_do_fiscal_tax_regime_from",
            "l10n_do_fiscal_tax_regime_history",
        }.intersection(vals):
            for company in self.filtered(lambda record: record.account_fiscal_country_id.code == "DO"):
                if company._l10n_do_tax_unit_anchor_id() != company.id:
                    raise UserError(
                        self.env._(
                            "%(branch)s shares its Tax Filing Unit with %(anchor)s. "
                            "Update the e-CF cutoff and tax regime on %(anchor)s instead.",
                            branch=company.name,
                            anchor=company._l10n_do_tax_unit_anchor_name(),
                        )
                    )

        if should_track_regime:
            for company in self:
                old_regime, old_from, old_history, had_stored_history = prior_regime_state[company.id]
                new_regime = company.partner_id.l10n_do_fiscal_tax_regime or "ordinary"
                new_from = company.l10n_do_fiscal_tax_regime_from or False
                if not new_from:
                    updated = False
                else:
                    new_from_iso = new_from.isoformat()
                    if (
                        "l10n_do_fiscal_tax_regime" not in vals
                        and "l10n_do_fiscal_tax_regime_from" in vals
                        and not had_stored_history
                        and not old_from
                    ):
                        entries = [{"from": None, "regime": "ordinary"}, {"from": new_from_iso, "regime": new_regime}]
                    else:
                        entries = [dict(e) for e in old_history]
                        if (
                            new_regime == old_regime
                            and old_from
                            and new_from != old_from
                            and entries
                            and entries[-1]["from"] == old_from.isoformat()
                            and entries[-1]["regime"] == old_regime
                        ):
                            entries.pop()
                        entries = [e for e in entries if e["from"] is None or e["from"] < new_from_iso]
                        entries.append({"from": new_from_iso, "regime": new_regime})
                    normalized = self._l10n_do_normalize_tax_regime_history(entries)
                    updated = normalized if normalized != [{"from": None, "regime": "ordinary"}] else False
                super(ResCompany, company).write({"l10n_do_fiscal_tax_regime_history": updated})
        return result

    @api.model
    def _l10n_do_pop_lookup(self, vals):
        """Take a taxpayer lookup and its tax ID out of company values, to write them on the contact together.

        Odoo's tax ID check must see an issued exception along with the tax ID it applies to, which one write of
        each related field would not do.
        """
        if not set(LOOKUP_FIELDS).intersection(vals):
            return {}
        return {name: vals.pop(name) for name in ("vat", *LOOKUP_FIELDS) if name in vals}

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type="form", **options):
        # The company form's lookup widget depends on the current company's fiscal country.
        key = super()._get_view_cache_key(view_id, view_type, **options)
        return (*key, self.env.company.account_fiscal_country_id.code)

    def _get_view_postprocessed(self, view, arch, **options):
        # As on the contact form, replace Partner Autocomplete's widget after every _get_view override.
        if arch.tag == "form" and self.env.company.account_fiscal_country_id.code == "DO":
            for node in arch.xpath("//field[@name='name' or @name='vat'][not(ancestor::field)]"):
                node.set("widget", "l10n_do_taxpayer_lookup")
        return super()._get_view_postprocessed(view, arch, **options)

    @api.constrains("l10n_do_final_consumer_partner_id")
    def _check_l10n_do_final_consumer(self):
        for company in self:
            partner = company.l10n_do_final_consumer_partner_id
            if partner and (partner.vat or (partner.company_id and partner.company_id not in company.parent_ids)):
                raise ValidationError(self.env._("The final consumer must belong to the company and have no tax ID."))

    def _l10n_do_fiscal_today(self):
        """Today in Dominican time: for a cron or a public user with no time zone, a date would start the evening before."""
        return fields.Date.context_today(self.with_context(tz="America/Santo_Domingo"))

    def _l10n_do_fiscal_b_series_default_date(self, soft=True):
        """The date of a B-series document that has none, which is today in Dominican time.

        In a soft post, a user behind Dominican time keeps their own today: Odoo would set a later date aside as a
        future move.
        """
        today = self._l10n_do_fiscal_today()
        return today if not soft else min(today, fields.Date.context_today(self))

    def _l10n_do_fiscal_ecf_only_date(self):
        """The date from which the company's Tax-Unit Anchor issues only e-CF, or False when none is recorded."""
        self.ensure_one()
        anchor = self.env["res.company"].sudo().browse(self._l10n_do_tax_unit_anchor_id())
        return anchor.l10n_do_fiscal_ecf_only_from or False

    def _l10n_do_fiscal_active_contingency(self, target_date=None):
        """Return the Tax-Unit Anchor's active ``b_series_15d`` contingency for ``target_date``, or an empty recordset.

        Prefers an active contingency covering ``target_date``; otherwise falls back only to the latest already-started
        active contingency so future scheduled contingencies never hide an active window.
        """
        self.ensure_one()
        target_date = target_date or self._l10n_do_fiscal_today()
        anchor_id = self._l10n_do_tax_unit_anchor_id()
        Contingency = self.env["l10n_do_fiscal.contingency"].sudo()
        base_domain = [
            ("company_id", "=", anchor_id),
            ("contingency_type", "=", "b_series_15d"),
            ("state", "=", "active"),
            ("authority_reference", "!=", False),
        ]
        covering = Contingency.search(
            [*base_domain, ("date_start", "<=", target_date), ("date_end", ">=", target_date)],
            order="date_start desc, id desc",
            limit=1,
        )
        record = covering or Contingency.search(
            [*base_domain, ("date_start", "<=", target_date)],
            order="date_end desc, id desc",
            limit=1,
        )
        if record and (record.authority_reference or "").strip() and record.date_start and record.date_end:
            return record
        return Contingency.browse()

    def _l10n_do_fiscal_contingency_days(self, target_date=None):
        """The first and last day of the Tax-Unit Anchor's active ``b_series_15d`` contingency for ``target_date``."""
        record = self._l10n_do_fiscal_active_contingency(target_date)
        if record:
            return record.date_start, record.date_end
        return False, False

    def _l10n_do_fiscal_b_series_refusal(self, document_date=None, numbered_on=None):
        """Return why this company cannot number a B-series document, or False when it can.

        Every day the document touches counts: the Dominican day it is numbered on, today unless given, and, when
        given, its date.
        """
        self.ensure_one()
        ecf_only_from = self._l10n_do_fiscal_ecf_only_date()
        if not ecf_only_from:
            return False
        numbered_on = numbered_on or self._l10n_do_fiscal_today()
        days = {numbered_on, document_date or numbered_on}
        if max(days) < ecf_only_from:
            return False
        start, end = self._l10n_do_fiscal_contingency_days(numbered_on)
        if start and all(start <= day <= end for day in days):
            return False
        if start and start <= numbered_on <= end:
            return self.env._(
                "This invoice is dated %(date)s, outside the DGII contingency recorded for %(start)s through %(end)s. "
                "Change the invoice date to one of those days.",
                date=format_date(self.env, document_date),
                start=format_date(self.env, start),
                end=format_date(self.env, end),
            )
        if numbered_on < ecf_only_from:
            return self.env._(
                "This invoice is dated %(date)s, and from %(ecf_only_from)s this company issues only electronic "
                "invoices. Change the invoice date to a day before %(ecf_only_from)s.",
                date=format_date(self.env, document_date),
                ecf_only_from=format_date(self.env, ecf_only_from),
            )
        if start and numbered_on > end:
            return self.env._(
                "The DGII contingency declared on %(start)s covered documents through %(end)s, the 15 calendar days "
                "the DGII allows, so this company issues only electronic invoices again. It numbers B-series documents "
                "only during a new contingency that it declares in the DGII's Oficina Virtual because it technically "
                "cannot issue e-CF, and that an accounting manager then records in Invoicing.",
                start=format_date(self.env, start),
                end=format_date(self.env, end),
            )
        return self.env._(
            "From %(date)s this company issues only electronic invoices. It numbers B-series documents only during a "
            "contingency that it declares in the DGII's Oficina Virtual because it technically cannot issue e-CF, "
            "and that an accounting manager then records in Invoicing.",
            date=format_date(self.env, ecf_only_from),
        )

    def _l10n_do_fiscal_b_series_allowed_through(self):
        """The last Dominican day, from today on, on which the company numbers B-series documents dated that day.

        Return False when it cannot today.
        """
        self.ensure_one()
        if self._l10n_do_fiscal_b_series_refusal():
            return False
        ecf_only_from = self._l10n_do_fiscal_ecf_only_date()
        if not ecf_only_from:
            return date.max
        today = self._l10n_do_fiscal_today()
        if today >= ecf_only_from:
            return self._l10n_do_fiscal_contingency_days(today)[1]
        # Days before the date are allowed, and a contingency covering ecf_only_from carries on past it.
        start, end = self._l10n_do_fiscal_contingency_days(ecf_only_from)
        if start and start <= ecf_only_from <= end:
            return end
        return ecf_only_from - timedelta(days=1)

    def _l10n_do_fiscal_issues_ecf(self):
        """Whether the company issues e-CF, so its invoices propose an electronic type before a B series."""
        self.ensure_one()
        return False

    def _l10n_do_fiscal_setup_leads_past_refusal(self):
        """Whether the setup page has a step that ends a refusal of B-series numbering after the e-CF only date.

        A refused invoice then leads to the page, instead of to the e-CF only date and contingency window.
        """
        self.ensure_one()
        return False

    def _l10n_do_fiscal_setup_checklist(self):
        """Return an in-memory setup checklist record for this company."""
        self.ensure_one()
        return self.env["l10n_do_fiscal.setup.checklist"].new({"company_id": self.id})

    @api.model
    def _l10n_do_fiscal_setup_allowed(self):
        """Whether the user can complete the setup page's steps.

        They change the company and the settings, and register NCF authorizations.
        """
        user = self.env.user
        return user.has_group("base.group_system") and user.has_group("account.group_account_manager")

    def action_open_l10n_do_fiscal_setup(self):
        """Open the setup page, a checklist of what the company still needs to invoice."""
        self.ensure_one()
        if not self._l10n_do_fiscal_setup_allowed():
            raise AccessError(
                self.env._("Setting up the company needs the Settings and the Accounting Administrator access rights.")
            )
        if self.account_fiscal_country_id.code != "DO":
            raise UserError(self.env._("Choose a company with Dominican Republic as its fiscal country."))
        checklist = self.env["l10n_do_fiscal.setup.checklist"].create({"company_id": self.id})
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Set Up Your Company to Invoice"),
            "res_model": "l10n_do_fiscal.setup.checklist",
            "res_id": checklist.id,
            "views": [(self.env.ref("l10n_do_fiscal.view_company_form_l10n_do_fiscal_setup").id, "form")],
            "target": "current",
            "path": "dominican-setup",
            "context": {"default_company_id": self.id},
        }

    def action_l10n_do_fiscal_setup_company(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Company Details"),
            "res_model": "res.company",
            "res_id": self.id,
            "views": [(self.env.ref("account.res_company_form_view_onboarding").id, "form")],
            "target": "new",
        }

    def action_l10n_do_fiscal_setup_itbis(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Choose the ITBIS"),
            "res_model": "res.company",
            "res_id": self.id,
            "views": [(self.env.ref("l10n_do_fiscal.view_company_form_l10n_do_fiscal_itbis").id, "form")],
            "target": "new",
        }

    def action_l10n_do_fiscal_setup_accounting_settings(self):
        self.ensure_one()
        action = self.env.ref("account.action_account_config")._get_action_dict()
        action["context"] = {"module": "account", "default_company_id": self.id}
        return action

    def action_l10n_do_fiscal_setup_journals(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Payment Journals"),
            "res_model": "account.journal",
            "views": [
                (self.env.ref("l10n_do_fiscal.view_l10n_do_fiscal_setup_journal_list").id, "list"),
                (False, "form"),
            ],
            # The journals the accounting step checks: a branch records its payments in its parent's.
            "domain": [*self.env["account.journal"]._check_company_domain(self), ("type", "in", ("cash", "bank"))],
            "context": {"default_company_id": self.id},
            "target": "current",
        }

    def action_l10n_do_fiscal_setup_add_b01_ncfs(self):
        return self._l10n_do_fiscal_setup_add_ncfs(self.env.ref("l10n_do_fiscal.b01_ncf"))

    def action_l10n_do_fiscal_setup_add_b02_ncfs(self):
        return self._l10n_do_fiscal_setup_add_ncfs(self.env.ref("l10n_do_fiscal.b02_ncf"))

    def _l10n_do_fiscal_setup_add_ncfs(self, document_type):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Add NCFs from the DGII"),
            "res_model": "l10n_do_fiscal.ncf.authorization",
            "views": [(self.env.ref("l10n_do_fiscal.view_ncf_authorization_setup_form").id, "form")],
            "context": {
                "default_company_id": self.id,
                "default_document_type_id": document_type.id,
                "dialog_size": "large",
                "l10n_do_fiscal_activate_on_create": True,
            },
            "target": "new",
        }

    def action_l10n_do_fiscal_setup_authorizations(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("NCF Authorizations"),
            "res_model": "l10n_do_fiscal.ncf.authorization",
            "view_mode": "list,form",
            "search_view_id": self.env.ref("l10n_do_fiscal.view_ncf_authorization_search").id,
            "domain": [("company_id", "=", self.id)],
            "context": {"default_company_id": self.id},
            "target": "current",
        }

    def action_l10n_do_fiscal_setup_ecf_contingency(self):
        self.ensure_one()
        action = self.env.ref("l10n_do_fiscal.action_ecf_contingency")._get_action_dict()
        action["context"] = {"default_company_id": self.id}
        return action

    def action_l10n_do_fiscal_create_invoice(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Create Invoice"),
            "res_model": "account.move",
            "views": [(self.env.ref("account.view_move_form").id, "form")],
            "context": {
                "default_move_type": "out_invoice",
                "default_company_id": self.id,
                "default_journal_id": self._l10n_do_fiscal_default_sales_journal().id,
            },
            "target": "current",
        }

    def _localization_use_documents(self):
        self.ensure_one()
        return (
            self.chart_template == "do"
            or self.account_fiscal_country_id.code == "DO"
            or super()._localization_use_documents()
        )

    def _l10n_do_fiscal_enable_journal_documents(self):
        journals = self.env["account.journal"].search(
            [
                ("company_id", "in", self.ids),
                ("type", "in", ("sale", "purchase")),
                ("l10n_latam_use_documents", "=", False),
            ]
        )
        used_journal_ids = {
            journal.id
            for journal, _count in self.env["account.move"]._read_group(
                [
                    ("journal_id", "in", journals.ids),
                    ("posted_before", "=", True),
                ],
                ["journal_id"],
                ["__count"],
            )
        }
        journals.filtered(lambda journal: journal.id not in used_journal_ids).write({"l10n_latam_use_documents": True})

    def _l10n_do_fiscal_default_sales_journal(self):
        """Return the sales journal that Odoo opens a new invoice in."""
        self.ensure_one()
        journals = self.env["account.journal"]
        return journals.search([*journals._check_company_domain(self), ("type", "=", "sale")], limit=1)

    def _l10n_do_fiscal_ensure_sales_journal(self):
        """Make the sales journal that new invoices open in a fiscal one.

        Odoo refuses to turn on documents in a journal with posted entries, so a company whose sales journal
        already has them gets a new fiscal sales journal, ahead of the others, as other localizations do.
        """
        Journal = self.env["account.journal"]
        for company in self:
            default = company._l10n_do_fiscal_default_sales_journal()
            if not default or default.l10n_latam_use_documents:
                continue
            taken_codes = set(
                Journal.with_context(active_test=False).search(Journal._check_company_domain(company)).mapped("code")
            )
            Journal.create(
                {
                    "name": "Facturas fiscales",
                    "code": next(c for c in ("FISC", *(f"FISC{n}" for n in range(2, 100))) if c not in taken_codes),
                    "type": "sale",
                    "company_id": company.id,
                    "sequence": default.sequence - 1,
                    "default_account_id": default.default_account_id.id,
                    "l10n_latam_use_documents": True,
                }
            )
