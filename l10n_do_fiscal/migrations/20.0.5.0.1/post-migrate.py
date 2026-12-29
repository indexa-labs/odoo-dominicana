from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Recompute withholding_deducted_amount_currency on posted Dominican credit notes."""
    cr.execute(
        """
        SELECT id
          FROM account_move
         WHERE state = 'posted'
           AND move_type IN ('in_refund', 'out_refund')
           AND withholding_total_amount_currency > 0
           AND COALESCE(withholding_deducted_amount_currency, 0) < withholding_total_amount_currency
        """
    )
    move_ids = [row[0] for row in cr.fetchall()]
    if not move_ids:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    moves = (
        env["account.move"]
        .browse(move_ids)
        .filtered(lambda move: move.company_id.account_fiscal_country_id.code == "DO")
    )
    if moves:
        moves._compute_deducted_withholding_amount()
        env.flush_all()
