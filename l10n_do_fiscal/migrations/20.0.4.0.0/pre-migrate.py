from odoo.tools import SQL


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
    """Migrate payment forms, contingency stash, item kind, and tax codes before init_models."""
    for table in ("account_journal", "account_payment_method_line", "pos_payment_method"):
        if _column_exists(cr, table, "l10n_do_payment_form"):
            cr.execute(
                SQL(
                    "UPDATE %s SET l10n_do_payment_form = 'barter' WHERE l10n_do_payment_form = 'swap'",
                    SQL.identifier(table),
                )
            )

    if _column_exists(cr, "res_company", "l10n_do_fiscal_contingency_start") and _column_exists(
        cr, "res_company", "l10n_do_fiscal_contingency_reference"
    ):
        cr.execute(
            """
            CREATE TABLE IF NOT EXISTS _l10n_do_fiscal_mig_contingency (
                company_id INTEGER,
                date_start DATE,
                authority_reference VARCHAR
            )
            """
        )
        cr.execute(
            """
            INSERT INTO _l10n_do_fiscal_mig_contingency (company_id, date_start, authority_reference)
            SELECT id, l10n_do_fiscal_contingency_start, l10n_do_fiscal_contingency_reference
              FROM res_company
             WHERE l10n_do_fiscal_contingency_start IS NOT NULL
               AND l10n_do_fiscal_contingency_reference IS NOT NULL
            """
        )
        cr.execute(
            """
            UPDATE res_company
               SET l10n_do_fiscal_contingency_start = NULL,
                   l10n_do_fiscal_contingency_reference = NULL
             WHERE l10n_do_fiscal_contingency_start IS NOT NULL
                OR l10n_do_fiscal_contingency_reference IS NOT NULL
            """
        )

    if not _column_exists(cr, "product_template", "l10n_do_item_kind"):
        cr.execute("ALTER TABLE product_template ADD COLUMN l10n_do_item_kind VARCHAR")
        cr.execute(
            """
            UPDATE product_template
               SET l10n_do_item_kind = CASE
                   WHEN type = 'service' THEN 'service'
                   ELSE 'goods'
               END
            """
        )

    if not _column_exists(cr, "account_move_line", "l10n_do_item_kind"):
        cr.execute("ALTER TABLE account_move_line ADD COLUMN l10n_do_item_kind VARCHAR")
        cr.execute(
            """
            UPDATE account_move_line AS aml
               SET l10n_do_item_kind = CASE
                   WHEN pt.id IS NOT NULL THEN COALESCE(
                       pt.l10n_do_item_kind,
                       CASE WHEN pt.type = 'service' THEN 'service' ELSE 'goods' END
                   )
                   ELSE 'service'
               END
              FROM (
                  SELECT aml2.id AS line_id, pt2.id, pt2.l10n_do_item_kind, pt2.type
                    FROM account_move_line AS aml2
               LEFT JOIN product_product AS pp2 ON pp2.id = aml2.product_id
               LEFT JOIN product_template AS pt2 ON pt2.id = pp2.product_tmpl_id
              ) AS pt
             WHERE pt.line_id = aml.id
            """
        )

    if _column_exists(cr, "account_tax", "l10n_do_special_regime_additional_code") and not _column_exists(
        cr, "account_tax", "l10n_do_additional_tax_code"
    ):
        cr.execute("ALTER TABLE account_tax ADD COLUMN l10n_do_additional_tax_code VARCHAR")
        cr.execute(
            """
            UPDATE account_tax
               SET l10n_do_additional_tax_code = l10n_do_special_regime_additional_code
             WHERE l10n_do_special_regime_additional_code IS NOT NULL
            """
        )
