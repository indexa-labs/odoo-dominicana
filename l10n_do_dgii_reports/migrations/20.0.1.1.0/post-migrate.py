# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later


def migrate(cr, version):
    """Drop the orphaned PostgreSQL table left by renaming it1.file.wizard to declaration.file.wizard."""
    cr.execute("DROP TABLE IF EXISTS l10n_do_dgii_reports_it1_file_wizard")
