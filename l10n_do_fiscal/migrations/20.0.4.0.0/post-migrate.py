from collections import defaultdict
from datetime import timedelta

from odoo import SUPERUSER_ID, api
from odoo.addons.l10n_do_fiscal.tools.payment_forms import resolve_payment_form
from odoo.exceptions import UserError


def _migrate_same_rnc_branches(env):
    """Consolidate same-RNC branch cutoffs, regimes, and NCF authorizations onto each Tax-Unit Anchor."""
    Company = env["res.company"].with_context(active_test=False)
    Auth = env["l10n_do_fiscal.ncf.authorization"].with_context(active_test=False)

    do_companies = Company.search([("account_fiscal_country_id.code", "=", "DO")])
    by_anchor = defaultdict(list)
    for company in do_companies:
        anchor = company._l10n_do_tax_unit_company()
        if anchor != company:
            by_anchor[anchor].append(company)

    for anchor, branches in by_anchor.items():
        branch_ids = [b.id for b in branches]

        branch_cutoffs = [(b, b.l10n_do_fiscal_ecf_only_from) for b in branches if b.l10n_do_fiscal_ecf_only_from]
        if branch_cutoffs:
            if anchor.l10n_do_fiscal_ecf_only_from:
                for branch, b_date in branch_cutoffs:
                    if b_date != anchor.l10n_do_fiscal_ecf_only_from:
                        raise UserError(
                            env._(
                                "Cannot consolidate Tax Filing Unit: %(anchor)s has e-CF cutoff %(anchor_date)s, "
                                "which conflicts with %(branch)s (%(branch_date)s).",
                                anchor=anchor.name,
                                anchor_date=anchor.l10n_do_fiscal_ecf_only_from,
                                branch=branch.name,
                                branch_date=b_date,
                            )
                        )
            else:
                anchor.l10n_do_fiscal_ecf_only_from = min(b_date for _, b_date in branch_cutoffs)
            env.cr.execute(
                "UPDATE res_company SET l10n_do_fiscal_ecf_only_from = NULL WHERE id = ANY(%s)",
                (branch_ids,),
            )

        anchor_regime = anchor.partner_id.l10n_do_fiscal_tax_regime
        branch_regimes = [
            (b, b.partner_id.l10n_do_fiscal_tax_regime) for b in branches if b.partner_id.l10n_do_fiscal_tax_regime
        ]
        if branch_regimes:
            distinct_regimes = {reg for _, reg in branch_regimes}
            if anchor_regime:
                for branch, b_reg in branch_regimes:
                    if b_reg != anchor_regime:
                        raise UserError(
                            env._(
                                "Cannot consolidate Tax Filing Unit: %(anchor)s has tax regime '%(anchor_reg)s', "
                                "which conflicts with %(branch)s ('%(branch_reg)s').",
                                anchor=anchor.name,
                                anchor_reg=anchor_regime,
                                branch=branch.name,
                                branch_reg=b_reg,
                            )
                        )
            elif len(distinct_regimes) > 1:
                first_b, first_reg = branch_regimes[0]
                conflict_b, conflict_reg = next((b, r) for b, r in branch_regimes if r != first_reg)
                raise UserError(
                    env._(
                        "Cannot consolidate Tax Filing Unit for %(anchor)s: %(b1)s has tax regime '%(r1)s', "
                        "which conflicts with %(b2)s ('%(r2)s').",
                        anchor=anchor.name,
                        b1=first_b.name,
                        r1=first_reg,
                        b2=conflict_b.name,
                        r2=conflict_reg,
                    )
                )
            else:
                anchor.partner_id.l10n_do_fiscal_tax_regime = next(iter(distinct_regimes))

        branch_auths = Auth.search([("company_id", "in", branch_ids)])
        if not branch_auths:
            continue
        anchor_live = Auth.search(
            [
                ("company_id", "=", anchor.id),
                ("state", "in", ("active", "exhausted", "suspended")),
            ]
        )
        branch_live = branch_auths.filtered(lambda a: a.state in ("active", "exhausted", "suspended"))
        all_live = list(anchor_live) + list(branch_live)
        branch_auth_id_set = set(branch_auths.ids)
        for idx, left in enumerate(all_live):
            for right in all_live[idx + 1 :]:
                if left.id not in branch_auth_id_set and right.id not in branch_auth_id_set:
                    continue
                if left.document_type_id != right.document_type_id:
                    continue
                if (left.issuer_rnc or "") != (right.issuer_rnc or ""):
                    continue
                if left.sequence_start <= right.sequence_end and right.sequence_start <= left.sequence_end:
                    raise UserError(
                        env._(
                            "Cannot transfer %(doc)s authorization %(r1_start)s..%(r1_end)s from %(c1)s: "
                            "it overlaps with %(r2_start)s..%(r2_end)s on %(c2)s.",
                            doc=left.document_type_id.name,
                            r1_start=left.sequence_start,
                            r1_end=left.sequence_end,
                            c1=left.company_id.name,
                            r2_start=right.sequence_start,
                            r2_end=right.sequence_end,
                            c2=right.company_id.name,
                        )
                    )
        env.cr.execute(
            "UPDATE l10n_do_fiscal_ncf_authorization SET company_id = %s WHERE id = ANY(%s)",
            (anchor.id, branch_auths.ids),
        )
    env.invalidate_all()


def _backfill_posted_payment_forms(env):
    """Snapshot l10n_do_payment_form on posted Dominican payments missing it."""
    payments = env["account.payment"].search(
        [
            ("move_id.state", "=", "posted"),
            ("l10n_do_payment_form", "=", False),
            ("company_id.account_fiscal_country_id.code", "=", "DO"),
        ]
    )
    for payment in payments:
        pos_method = getattr(payment, "pos_payment_method_id", False)
        form = (
            resolve_payment_form(pos_method)
            or resolve_payment_form(payment.payment_method_line_id)
            or resolve_payment_form(payment.journal_id)
        )
        if form:
            env.cr.execute(
                "UPDATE account_payment SET l10n_do_payment_form = %s WHERE id = %s",
                (form, payment.id),
            )
    if payments:
        env.invalidate_all()


def _restore_stashed_contingencies(env):
    """Restore stashed res.company contingencies into l10n_do_fiscal.contingency."""
    env.cr.execute(
        """
        SELECT 1
          FROM information_schema.tables
         WHERE table_name = '_l10n_do_fiscal_mig_contingency'
        """
    )
    if not env.cr.fetchone():
        return

    env.cr.execute("SELECT company_id, date_start, authority_reference FROM _l10n_do_fiscal_mig_contingency")
    rows = env.cr.fetchall()
    Contingency = env["l10n_do_fiscal.contingency"]
    Company = env["res.company"].with_context(active_test=False)
    for company_id, date_start, authority_reference in rows:
        company = Company.browse(company_id).exists()
        if not company:
            continue
        anchor = company._l10n_do_tax_unit_company()
        existing = Contingency.search(
            [
                ("company_id", "=", anchor.id),
                ("date_start", "=", date_start),
                ("authority_reference", "=", authority_reference),
            ],
            limit=1,
        )
        if not existing:
            Contingency.create(
                {
                    "company_id": anchor.id,
                    "contingency_type": "b_series_15d",
                    "date_start": date_start,
                    "date_end": date_start + timedelta(days=14),
                    "authority_reference": authority_reference,
                    "state": "active",
                }
            )
    env.cr.execute("DROP TABLE _l10n_do_fiscal_mig_contingency")


def migrate(cr, version):
    """Sync Phase 1 taxes/tags/account purchase types, consolidate same-RNC branches, backfill payments, and restore contingencies."""
    env = api.Environment(cr, SUPERUSER_ID, {"tracking_disable": True})
    env["account.chart.template"]._l10n_do_fiscal_update_existing_companies()
    _migrate_same_rnc_branches(env)
    _backfill_posted_payment_forms(env)
    _restore_stashed_contingencies(env)
