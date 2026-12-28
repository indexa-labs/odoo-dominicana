# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later


def _column_exists(cr, table, column):
    cr.execute(
        """
        SELECT 1
          FROM information_schema.columns
         WHERE table_name = %s
           AND column_name = %s
        """,
        (table, column),
    )
    return bool(cr.fetchone())


def migrate(cr, version):
    """Preserve l10n_do_tax_classification values and stash untagged withholdings before field removal."""
    if not _column_exists(cr, "account_tax", "l10n_do_tax_classification"):
        return

    cr.execute("ALTER TABLE account_tax ADD COLUMN IF NOT EXISTS l10n_do_invoicing_indicator VARCHAR")
    cr.execute("ALTER TABLE account_tax ADD COLUMN IF NOT EXISTS l10n_do_additional_tax_code VARCHAR")

    cr.execute(
        """
        UPDATE account_tax
           SET l10n_do_invoicing_indicator = CASE l10n_do_tax_classification
                   WHEN 'non_billable' THEN '0'
                   WHEN 'itbis_18' THEN '1'
                   WHEN 'itbis_16' THEN '2'
                   WHEN 'zero_rated' THEN '3'
                   WHEN 'exempt' THEN '4'
               END
         WHERE l10n_do_tax_classification IN (
                   'non_billable',
                   'itbis_18',
                   'itbis_16',
                   'zero_rated',
                   'exempt'
               )
           AND l10n_do_invoicing_indicator IS NULL
           AND l10n_do_additional_tax_code IS NULL
           AND is_withholding_tax IS NOT TRUE
        """
    )
    cr.execute(
        """
        UPDATE account_tax
           SET l10n_do_additional_tax_code = '001'
         WHERE l10n_do_tax_classification = 'legal_tip'
           AND l10n_do_invoicing_indicator IS NULL
           AND l10n_do_additional_tax_code IS NULL
           AND is_withholding_tax IS NOT TRUE
        """
    )

    cr.execute(
        """
        CREATE TABLE IF NOT EXISTS _l10n_do_fiscal_migr_wh_classification (
            tax_id INTEGER,
            classification VARCHAR
        )
        """
    )
    cr.execute("DELETE FROM _l10n_do_fiscal_migr_wh_classification")
    cr.execute(
        """
        INSERT INTO _l10n_do_fiscal_migr_wh_classification (tax_id, classification)
        SELECT id, l10n_do_tax_classification
          FROM account_tax
         WHERE l10n_do_tax_classification IN (
                   'itbis_withholding',
                   'isr_withholding',
                   'itbis_withholding_professional',
                   'isr_withholding_professional'
               )
        """
    )
