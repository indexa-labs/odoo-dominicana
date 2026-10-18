# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons.l10n_do_fiscal.tools.install import refuse_open_pos_sessions

from . import models, wizards


def pre_init_hook(env):
    refuse_open_pos_sessions(env)


def post_init_hook(env):
    env["pos.config"]._l10n_do_pos_use_fiscal_journal()


def uninstall_hook(env):
    env["ir.module.module"]._l10n_do_pos_assert_no_retained_history()
