from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.misc import format_date

from ..models.account_move import CANCELLATION_TYPES


class NcfAnnulment(models.TransientModel):
    """Annul a posted B-series invoice NCF or record spoiled/lost unused NCF numbers for Format 608."""

    _name = "l10n_do_fiscal.ncf.annulment"
    _description = "Void fiscal numbers"

    mode = fields.Selection(
        [
            ("invoice", "Void posted invoice"),
            ("unused_range", "Record spoiled or lost numbers"),
        ],
        required=True,
        default="invoice",
    )
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        domain="[('account_fiscal_country_id.code', '=', 'DO')]",
    )
    move_id = fields.Many2one(
        "account.move",
        string="Invoice",
        domain="[('company_id', '=', company_id), ('state', '=', 'posted'), ('l10n_do_fiscal_ncf_number_ids.state', '=', 'assigned')]",
    )
    fiscal_number = fields.Char(
        string="Fiscal Number",
        related="move_id.l10n_do_fiscal_ncf_number_id.fiscal_number",
        readonly=True,
    )
    has_open_credit_note = fields.Boolean(compute="_compute_has_open_credit_note")
    authorization_id = fields.Many2one(
        "l10n_do_fiscal.ncf.authorization",
        domain="[('company_id', '=', company_id), ('state', '=', 'active')]",
    )
    sequence_start = fields.Integer(string="From Number")
    sequence_end = fields.Integer(string="To Number")
    preview_range = fields.Char(
        string="Numbers to Void",
        compute="_compute_preview_range",
    )
    annulled_on = fields.Date(
        string="Date",
        required=True,
        default=lambda self: self.env.company._l10n_do_fiscal_today(),
    )
    annulment_reason = fields.Selection(
        CANCELLATION_TYPES,
        string="Reason",
        required=True,
    )

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        if self.env.context.get("active_model") == "account.move" and self.env.context.get("active_id"):
            move = self.env["account.move"].browse(self.env.context["active_id"])
            if move.exists():
                defaults.setdefault("mode", "invoice")
                defaults.setdefault("move_id", move.id)
                defaults.setdefault("company_id", move.company_id.id)
        elif self.env.context.get("active_model") == "l10n_do_fiscal.ncf.authorization" and self.env.context.get(
            "active_id"
        ):
            auth = self.env["l10n_do_fiscal.ncf.authorization"].browse(self.env.context["active_id"])
            if auth.exists():
                defaults.setdefault("mode", "unused_range")
                defaults.setdefault("authorization_id", auth.id)
                defaults.setdefault("company_id", auth.company_id.id)
                defaults.setdefault("sequence_start", auth.next_number)
                defaults.setdefault("sequence_end", auth.next_number)
        return defaults

    @api.onchange("authorization_id")
    def _onchange_authorization_id(self):
        if self.authorization_id and not self.sequence_start:
            self.sequence_start = self.authorization_id.next_number
            self.sequence_end = self.authorization_id.next_number

    @api.depends("move_id.payment_state")
    def _compute_has_open_credit_note(self):
        for wizard in self:
            wizard.has_open_credit_note = bool(
                wizard.move_id and wizard.move_id.payment_state in ("paid", "in_payment", "partial")
            )

    @api.depends("authorization_id.document_prefix", "sequence_start", "sequence_end")
    def _compute_preview_range(self):
        for wizard in self:
            prefix = wizard.authorization_id.document_prefix
            start = wizard.sequence_start
            end = wizard.sequence_end
            if not (prefix and start and end and 0 < start <= end):
                wizard.preview_range = False
                continue
            first = f"{prefix}{start:08d}"
            if start == end:
                wizard.preview_range = self.env._("%(first)s (1 number)", first=first)
            else:
                count = end - start + 1
                wizard.preview_range = self.env._(
                    "%(first)s – %(last)s (%(count)s numbers)",
                    first=first,
                    last=f"{prefix}{end:08d}",
                    count=count,
                )

    def _l10n_do_fiscal_offsetting_journal(self, company):
        journal = self.env["account.journal"].search(
            [("company_id", "parent_of", company.id), ("type", "=", "general")],
            order="company_id desc, id",
            limit=1,
        )
        if not journal:
            raise UserError(
                self.env._(
                    "Create a Miscellaneous journal in %(company)s to post the offsetting reversal entry.",
                    company=company.name,
                )
            )
        return journal

    def _l10n_do_fiscal_post_offsetting_reversal(self, move, ncf_number):
        """Post an offsetting miscellaneous entry that balances the voided invoice without consuming a B04 NCF
        and without resetting the posted invoice to draft."""
        reason_label = dict(self._fields["annulment_reason"]._description_selection(self.env)).get(
            self.annulment_reason, self.annulment_reason
        )
        journal = self._l10n_do_fiscal_offsetting_journal(move.company_id)
        reversal_lines = []
        for line in move.line_ids.filtered(lambda record: record.display_type not in ("line_section", "line_note")):
            line_vals = {
                "account_id": line.account_id.id,
                "partner_id": line.partner_id.id,
                "name": line.name,
                "currency_id": line.currency_id.id,
                "amount_currency": -line.amount_currency,
                "debit": line.credit,
                "credit": line.debit,
                "tax_tag_ids": [Command.set(line.tax_tag_ids.ids)],
            }
            if line.analytic_distribution:
                line_vals["analytic_distribution"] = line.analytic_distribution
            reversal_lines.append(Command.create(line_vals))
        reversal = (
            self.env["account.move"]
            .with_company(move.company_id)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": journal.id,
                    "date": self.annulled_on,
                    "ref": self.env._("Voided fiscal number %s", ncf_number.fiscal_number),
                    "line_ids": reversal_lines,
                }
            )
        )
        reversal._post(soft=False)
        for account in move.line_ids.filtered(
            lambda record: record.account_id.reconcile and not record.reconciled
        ).account_id:
            to_reconcile = (move.line_ids | reversal.line_ids).filtered(
                lambda record, acc=account: record.account_id == acc and not record.reconciled
            )
            if len(to_reconcile) > 1:
                to_reconcile.reconcile()
        move.message_post(
            body=self.env._(
                "Fiscal number %(ncf)s was voided on %(date)s (%(reason)s). Offsetting entry: %(reversal)s.",
                ncf=ncf_number.fiscal_number,
                date=format_date(self.env, self.annulled_on),
                reason=reason_label,
                reversal=reversal.name,
            )
        )
        return reversal

    def action_annul(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(self.env._("Only accounting managers can void fiscal numbers."))
        if self.mode == "invoice":
            if not self.move_id:
                raise ValidationError(self.env._("Select the posted B-series invoice to void."))
            move = self.move_id
            if move.state != "posted" or not move.l10n_do_fiscal_ncf_number_id:
                raise UserError(
                    self.env._("Only posted B-series invoices with an assigned NCF can be voided with this wizard.")
                )
            if move.reversal_move_ids.filtered(lambda record: record.state == "posted"):
                raise UserError(self.env._("This invoice already has a posted credit note and cannot be voided."))
            if move.debit_note_ids.filtered(lambda record: record.state == "posted"):
                raise UserError(self.env._("This invoice already has a posted debit note and cannot be voided."))
            ncf_number = move.l10n_do_fiscal_ncf_number_id
            if ncf_number.state != "assigned":
                raise UserError(self.env._("Fiscal number %(ncf)s is already voided.", ncf=ncf_number.fiscal_number))
            journal = self._l10n_do_fiscal_offsetting_journal(move.company_id)
            annulled_date = ncf_number._l10n_do_fiscal_check_annulment_rights(
                self.annulled_on, self.annulment_reason, company=move.company_id
            )
            ncf_number._l10n_do_fiscal_check_lock_date(move.company_id, annulled_date, journal=journal)
            ncf_number._l10n_do_fiscal_check_608_limit(move.company_id, annulled_date, 1)
            reversal = self._l10n_do_fiscal_post_offsetting_reversal(move, ncf_number)
            ncf_number._l10n_do_fiscal_annul(annulled_date, self.annulment_reason, void_move=reversal)
        else:
            if not self.authorization_id:
                raise ValidationError(self.env._("Select the active NCF authorization."))
            self.env["l10n_do_fiscal.ncf.number"]._l10n_do_fiscal_annul_unused_range(
                self.authorization_id,
                self.sequence_start,
                self.sequence_end,
                self.annulled_on,
                self.annulment_reason,
            )
        return {"type": "ir.actions.act_window_close"}
