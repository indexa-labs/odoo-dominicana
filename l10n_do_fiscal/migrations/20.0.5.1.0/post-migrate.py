from odoo import SUPERUSER_ID, api


def _backfill_contingency_moves(env):
    cr = env.cr
    cr.execute(
        """
        SELECT id, company_id, date_start, date_end
          FROM l10n_do_fiscal_contingency
         WHERE contingency_type = 'b_series_15d'
           AND date_start IS NOT NULL
           AND date_end IS NOT NULL
         ORDER BY date_start ASC, id ASC
        """
    )
    contingencies = cr.fetchall()
    Company = env["res.company"]
    for contingency_id, company_id, date_start, date_end in contingencies:
        unit_ids = Company.browse(company_id)._l10n_do_tax_unit_company_ids()
        if not unit_ids:
            continue
        cr.execute(
            """
            UPDATE account_move AS m
               SET l10n_do_contingency_id = %s,
                   l10n_do_contingency_replacement_state = CASE
                       WHEN COALESCE(m.l10n_do_contingency_replacement_state, 'none') = 'none'
                       THEN 'pending'
                       ELSE m.l10n_do_contingency_replacement_state
                   END
             WHERE m.company_id = ANY(%s)
               AND m.state = 'posted'
               AND m.move_type IN ('out_invoice', 'out_refund')
               AND m.invoice_date BETWEEN %s AND %s
               AND m.l10n_do_contingency_id IS NULL
               AND EXISTS (
                   SELECT 1
                     FROM l10n_latam_document_type AS dt
                    WHERE dt.id = m.l10n_latam_document_type_id
                      AND dt.doc_code_prefix LIKE 'B%%'
               )
               AND EXISTS (
                   SELECT 1
                     FROM l10n_do_fiscal_ncf_number AS n
                    WHERE n.move_id = m.id
                      AND n.state = 'assigned'
               )
            """,
            (contingency_id, unit_ids, date_start, date_end),
        )


def _backfill_aviso_20_26_overrides(cr):
    # Pre-upgrade authorizations at 20.0.5.0.1 record overrides via authority_reference,
    # evidence_file, and a chatter message with attachment (no separate override columns).
    cr.execute(
        """
        UPDATE l10n_do_fiscal_ncf_authorization AS auth
           SET aviso_20_26_override = TRUE
         WHERE EXTRACT(YEAR FROM auth.authorized_on) <= 2025
           AND auth.valid_through > DATE '2026-12-31'
           AND COALESCE(auth.aviso_20_26_override, FALSE) = FALSE
           AND EXISTS (
               SELECT 1
                 FROM mail_message AS mm
                 JOIN message_attachment_rel AS mar ON mar.message_id = mm.id
                WHERE mm.model = 'l10n_do_fiscal.ncf.authorization'
                  AND mm.res_id = auth.id
                  AND (mm.body LIKE %s OR mm.body LIKE %s)
           )
        """,
        ("%DGII expiry override recorded:%", "%Excepción de vencimiento de la DGII registrada:%"),
    )


def _backfill_supplier_ncf_keys(env):
    cr = env.cr
    cr.execute(
        """
        SELECT l10n_do_supplier_ncf_key
          FROM account_move
         WHERE l10n_do_supplier_ncf_key IS NOT NULL
        """
    )
    seen_keys = {row[0] for row in cr.fetchall()}
    cr.execute(
        """
        SELECT m.id
          FROM account_move AS m
         WHERE m.state = 'posted'
           AND m.move_type IN ('in_invoice', 'in_refund')
           AND m.l10n_do_supplier_ncf_key IS NULL
         ORDER BY m.id ASC
        """
    )
    move_ids = [row[0] for row in cr.fetchall()]
    for move in env["account.move"].browse(move_ids):
        if not move._l10n_do_fiscal_is_manual_supplier_ncf():
            continue
        key = move._l10n_do_fiscal_supplier_ncf_key()
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        cr.execute(
            "UPDATE account_move SET l10n_do_supplier_ncf_key = %s WHERE id = %s",
            (key, move.id),
        )
    cr.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS account_move_l10n_do_supplier_ncf_key_uniq
            ON account_move (l10n_do_supplier_ncf_key)
         WHERE l10n_do_supplier_ncf_key IS NOT NULL
        """
    )


def migrate(cr, version):
    """Backfill contingency links, documented Aviso 20-26 overrides, and supplier NCF uniqueness keys."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    _backfill_contingency_moves(env)
    _backfill_aviso_20_26_overrides(cr)
    _backfill_supplier_ncf_keys(env)
