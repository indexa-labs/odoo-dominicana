# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import SUPERUSER_ID, api
from odoo.tools import SQL


def _recognized_wh_tag_ids(cr):
    cr.execute(
        """
        SELECT DISTINCT t.id
          FROM account_account_tag t
          LEFT JOIN ir_model_data imd
            ON imd.model = 'account.account.tag'
           AND imd.res_id = t.id
           AND imd.module IN ('l10n_do_fiscal', 'l10n_do')
         WHERE (
                   imd.module = 'l10n_do_fiscal'
               AND (imd.name LIKE 'tag_tax_wh_itbis_%' OR imd.name LIKE 'tag_tax_wh_isr_%')
               )
            OR (imd.module = 'l10n_do' AND imd.name = 'tag_tax_isr_purchase')
            OR EXISTS (
                SELECT 1
                  FROM jsonb_each_text(COALESCE(t.name, '{}'::jsonb)) AS j(k, v)
                 WHERE j.v LIKE 'tax.wh.itbis.%'
                    OR j.v LIKE 'tax.wh.isr.%'
                    OR j.v IN ('A.50', 'tax.isr.purchase')
            )
        """
    )
    return [row[0] for row in cr.fetchall()]


def migrate(cr, version):
    """Sync Phase 3A concept tags/flags and restore stashed legacy withholding classifications in bulk SQL."""
    env = api.Environment(cr, SUPERUSER_ID, {"tracking_disable": True})
    chart_model = env["account.chart.template"]

    cr.execute(
        """
        SELECT 1
          FROM information_schema.tables
         WHERE table_name = '_l10n_do_fiscal_migr_wh_classification'
        """
    )
    has_stash = bool(cr.fetchone())
    has_rows = False
    if has_stash:
        cr.execute("SELECT EXISTS (SELECT 1 FROM _l10n_do_fiscal_migr_wh_classification)")
        has_rows = bool(cr.fetchone()[0])

    chart_model._l10n_do_fiscal_update_existing_companies()

    if has_rows:
        env.flush_all()
        tag_a50_id = (
            chart_model._l10n_do_fiscal_resolve_tag("A.50")
            or env["account.account.tag"].search([("name", "=", "A.50"), ("applicability", "=", "taxes")], limit=1)
        ).id or None
        tag_isr_purch_id = chart_model._l10n_do_fiscal_resolve_tag("l10n_do.tag_tax_isr_purchase").id or None
        tag_wh_itbis_30_id = (
            chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_itbis_services_30").id or None
        )
        tag_wh_itbis_prof_id = (
            chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_itbis_individual").id or None
        )
        tag_wh_isr_prof_id = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_isr_fees").id or None
        tag_base_isr_prof_id = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_base_wh_isr_fees").id or None
        tag_wh_itbis_sale_id = (
            chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_itbis_sale").id or None
        )
        tag_wh_isr_sale_id = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_isr_sale").id or None

        recognized_tag_ids = _recognized_wh_tag_ids(cr)
        rep_field = env["account.tax.repartition.line"]._fields["tag_ids"]
        rep_rel = SQL.identifier(rep_field.relation)
        rep_col = SQL.identifier(rep_field.column1)
        rep_tag_col = SQL.identifier(rep_field.column2)
        aml_field = env["account.move.line"]._fields["tax_tag_ids"]
        aml_rel = SQL.identifier(aml_field.relation)
        aml_col = SQL.identifier(aml_field.column1)
        aml_tag_col = SQL.identifier(aml_field.column2)

        removed_isr_tax_ids = []
        if tag_wh_isr_prof_id:
            strip_tag_ids = [tag_id for tag_id in (tag_wh_isr_prof_id, tag_base_isr_prof_id) if tag_id]
            cr.execute(
                SQL(
                    """
                    WITH target_isr AS (
                        SELECT DISTINCT m.tax_id
                          FROM _l10n_do_fiscal_migr_wh_classification m
                          JOIN account_tax_repartition_line rl ON rl.tax_id = m.tax_id
                          JOIN %(rep_rel)s rel ON rel.%(rep_col)s = rl.id
                         WHERE m.classification = 'isr_withholding'
                           AND rel.%(rep_tag_col)s = %(prof_tag_id)s
                    ),
                    deleted AS (
                        DELETE FROM %(rep_rel)s rel
                         USING account_tax_repartition_line rl, target_isr ti
                         WHERE rel.%(rep_col)s = rl.id
                           AND rl.tax_id = ti.tax_id
                           AND rel.%(rep_tag_col)s = ANY(%(strip_tag_ids)s)
                    )
                    SELECT tax_id FROM target_isr
                    """,
                    rep_rel=rep_rel,
                    rep_col=rep_col,
                    rep_tag_col=rep_tag_col,
                    prof_tag_id=tag_wh_isr_prof_id,
                    strip_tag_ids=strip_tag_ids,
                )
            )
            removed_isr_tax_ids = [row[0] for row in cr.fetchall()]

        cr.execute(
            SQL(
                """
                WITH stashed AS (
                    SELECT DISTINCT m.tax_id, m.classification
                      FROM _l10n_do_fiscal_migr_wh_classification m
                      JOIN account_tax t ON t.id = m.tax_id
                ),
                has_recognized AS (
                    SELECT DISTINCT rl.tax_id
                      FROM account_tax_repartition_line rl
                      JOIN %(rep_rel)s rel ON rel.%(rep_col)s = rl.id
                     WHERE rl.repartition_type = 'tax'
                       AND rel.%(rep_tag_col)s = ANY(%(recognized_tag_ids)s::int[])
                ),
                to_attach AS (
                    SELECT DISTINCT s.tax_id, target.tag_id
                      FROM stashed s
                      JOIN account_tax t ON t.id = s.tax_id
                      LEFT JOIN has_recognized hr ON hr.tax_id = s.tax_id
                      CROSS JOIN LATERAL (
                          SELECT CASE s.classification
                              WHEN 'itbis_withholding' THEN
                                  CASE
                                      WHEN hr.tax_id IS NOT NULL THEN NULL
                                      WHEN t.type_tax_use = 'sale' THEN %(tag_wh_itbis_sale_id)s::int
                                      WHEN ROUND(ABS(t.amount)::numeric, 2) = 5.40
                                          THEN COALESCE(%(tag_wh_itbis_30_id)s::int, %(tag_a50_id)s::int)
                                      WHEN ROUND(ABS(t.amount)::numeric, 2) = 18.00
                                          THEN COALESCE(%(tag_wh_itbis_prof_id)s::int, %(tag_a50_id)s::int)
                                      ELSE %(tag_a50_id)s::int
                                  END
                              WHEN 'isr_withholding' THEN
                                  CASE
                                      WHEN s.tax_id = ANY(%(removed_isr_tax_ids)s::int[])
                                          OR hr.tax_id IS NULL
                                          THEN CASE
                                              WHEN t.type_tax_use = 'sale' THEN %(tag_wh_isr_sale_id)s::int
                                              ELSE %(tag_isr_purch_id)s::int
                                          END
                                      ELSE NULL
                                  END
                              WHEN 'itbis_withholding_professional' THEN %(tag_wh_itbis_prof_id)s::int
                              WHEN 'isr_withholding_professional' THEN %(tag_wh_isr_prof_id)s::int
                              ELSE NULL
                          END AS tag_id
                      ) AS target
                     WHERE target.tag_id IS NOT NULL
                ),
                inserted AS (
                    INSERT INTO %(rep_rel)s (%(rep_col)s, %(rep_tag_col)s)
                    SELECT rl.id, ta.tag_id
                      FROM to_attach ta
                      JOIN account_tax_repartition_line rl
                        ON rl.tax_id = ta.tax_id
                       AND rl.repartition_type = 'tax'
                    ON CONFLICT DO NOTHING
                    RETURNING %(rep_col)s AS rep_line_id, %(rep_tag_col)s AS tag_id
                ),
                attached_tax_tags AS (
                    SELECT DISTINCT rl.tax_id, ins.tag_id
                      FROM inserted ins
                      JOIN account_tax_repartition_line rl ON rl.id = ins.rep_line_id
                )
                INSERT INTO %(aml_rel)s (%(aml_col)s, %(aml_tag_col)s)
                SELECT aml.id, att.tag_id
                  FROM attached_tax_tags att
                  JOIN account_move_line aml ON aml.tax_line_id = att.tax_id
                ON CONFLICT DO NOTHING
                """,
                rep_rel=rep_rel,
                rep_col=rep_col,
                rep_tag_col=rep_tag_col,
                aml_rel=aml_rel,
                aml_col=aml_col,
                aml_tag_col=aml_tag_col,
                recognized_tag_ids=recognized_tag_ids,
                removed_isr_tax_ids=removed_isr_tax_ids,
                tag_a50_id=tag_a50_id,
                tag_isr_purch_id=tag_isr_purch_id,
                tag_wh_itbis_30_id=tag_wh_itbis_30_id,
                tag_wh_itbis_prof_id=tag_wh_itbis_prof_id,
                tag_wh_isr_prof_id=tag_wh_isr_prof_id,
                tag_wh_itbis_sale_id=tag_wh_itbis_sale_id,
                tag_wh_isr_sale_id=tag_wh_isr_sale_id,
            )
        )

        cr.execute(
            """
            SELECT DISTINCT t.id
              FROM _l10n_do_fiscal_migr_wh_classification m
              JOIN account_tax t ON t.id = m.tax_id
              JOIN res_company c ON c.id = t.company_id
             WHERE m.classification = 'itbis_withholding_professional'
               AND t.l10n_do_fiscal_withholding_itbis_tax_id IS NULL
               AND t.is_withholding_tax IS TRUE
               AND t.type_tax_use = 'purchase'
               AND t.amount = -18
               AND c.chart_template = 'do'
            """
        )
        prof_tax_ids = [row[0] for row in cr.fetchall()]
        if prof_tax_ids:
            env.invalidate_all()
            prof_taxes = env["account.tax"].with_context(active_test=False).browse(prof_tax_ids)
            refs = chart_model._l10n_do_fiscal_bulk_ref_map(
                prof_taxes.company_id,
                ("tax_18_purch_serv", "tax_18_purch"),
            )
            for tax in prof_taxes:
                cmap = refs.get(tax.company_id.id, {})
                billed_id = cmap.get("tax_18_purch_serv") or cmap.get("tax_18_purch")
                if billed_id:
                    tax._l10n_do_fiscal_preset_classification({"l10n_do_fiscal_withholding_itbis_tax_id": billed_id})

        env.flush_all()
        env.invalidate_all()

    if has_stash:
        cr.execute("DROP TABLE IF EXISTS _l10n_do_fiscal_migr_wh_classification")
