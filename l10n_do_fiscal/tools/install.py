# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Checks that run before the add-ons install on a database that already has data."""

from odoo.exceptions import UserError
from odoo.tools import SQL


def refuse_open_pos_sessions(env):
    """Refuse the install while a Dominican point of sale has an open session.

    A session keeps the fiscal series and the invoice journal it opened with, so one left open would keep issuing
    invoices without a fiscal number after the install.
    """
    # The point of sale may load after this add-on, so read its tables rather than its models.
    env.flush_all()
    env.cr.execute("SELECT to_regclass('pos_session') IS NOT NULL")
    if not env.cr.fetchone()[0]:
        return
    env.cr.execute(
        SQL(
            """
            SELECT DISTINCT COALESCE(config.name->>%s, config.name->>'en_US')
              FROM pos_session session
              JOIN pos_config config ON config.id = session.config_id
              JOIN res_company company ON company.id = config.company_id
              JOIN res_country country ON country.id = company.account_fiscal_country_id
             WHERE session.state != 'closed' AND country.code = 'DO'
            """,
            env.lang or "en_US",
        )
    )
    registers = sorted(name for (name,) in env.cr.fetchall())
    if registers:
        raise UserError(
            env._(
                "Close the open point of sale sessions before installing the Dominican fiscal modules: %(registers)s. "
                "A session keeps its fiscal series from when it opened.",
                registers=", ".join(registers),
            )
        )
