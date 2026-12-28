# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later


def migrate(cr, version):
    """Align posted pre-upgrade POS payment form snapshots with explicit POS payment method forms."""
    cr.execute(
        """
        UPDATE account_payment ap
           SET l10n_do_payment_form = ppm.l10n_do_payment_form
          FROM pos_payment_method ppm,
               account_journal aj,
               account_move am,
               res_company rc,
               res_country rco
         WHERE ap.pos_payment_method_id = ppm.id
           AND ap.journal_id = aj.id
           AND ap.move_id = am.id
           AND ap.company_id = rc.id
           AND rc.account_fiscal_country_id = rco.id
           AND rco.code = 'DO'
           AND am.state = 'posted'
           AND ppm.l10n_do_payment_form IS NOT NULL
           AND ppm.l10n_do_payment_form <> ''
           AND ppm.l10n_do_payment_form IS DISTINCT FROM aj.l10n_do_payment_form
           AND ap.l10n_do_payment_form IS DISTINCT FROM ppm.l10n_do_payment_form
           AND (
               ap.l10n_do_payment_form IS NULL
               OR ap.l10n_do_payment_form = aj.l10n_do_payment_form
           )
        """
    )
