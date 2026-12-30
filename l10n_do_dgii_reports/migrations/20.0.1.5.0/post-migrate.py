# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later


def migrate(cr, version):
    """Backfill Art. 77 IT-1 remittance dates and pooled IR-17/IT-1 totals on existing summaries."""
    cr.execute(
        """
        UPDATE l10n_do_dgii_reports_withholding_summary AS s
           SET itbis_remitted_on = it1.remitted_on
          FROM l10n_do_dgii_reports_declaration AS d
          JOIN LATERAL (
              SELECT cand.remitted_on
                FROM l10n_do_dgii_reports_declaration AS cand
               WHERE cand.company_id = d.company_id
                 AND cand.period_code = d.period_code
                 AND cand.declaration_type = 'it1'
                 AND cand.state IN ('filed', 'amended')
                 AND cand.remitted_on IS NOT NULL
               ORDER BY cand.revision DESC, cand.id DESC
               LIMIT 1
          ) AS it1 ON TRUE
         WHERE s.declaration_id = d.id
           AND s.itbis_remitted_on IS NULL
        """
    )
    cr.execute(
        """
        WITH totals AS (
            SELECT declaration_id,
                   ROUND(COALESCE(SUM(isr_withheld), 0)::numeric, 2) AS sum_ir17,
                   ROUND(COALESCE(SUM(itbis_withheld), 0)::numeric, 2) AS sum_itbis
              FROM l10n_do_dgii_reports_withholding_summary
             GROUP BY declaration_id
        )
        UPDATE l10n_do_dgii_reports_withholding_summary AS s
           SET pooled_ir17_total = CASE
                   WHEN COALESCE(s.pooled_ir17_total, 0) = 0 AND t.sum_ir17 > 0 THEN t.sum_ir17
                   ELSE s.pooled_ir17_total
               END,
               pooled_itbis_total = CASE
                   WHEN COALESCE(s.pooled_itbis_total, 0) = 0 AND t.sum_itbis > 0 THEN t.sum_itbis
                   ELSE s.pooled_itbis_total
               END
          FROM totals AS t
         WHERE s.declaration_id = t.declaration_id
           AND (
               (COALESCE(s.pooled_ir17_total, 0) = 0 AND t.sum_ir17 > 0)
               OR (COALESCE(s.pooled_itbis_total, 0) = 0 AND t.sum_itbis > 0)
           )
        """
    )
