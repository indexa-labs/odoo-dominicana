# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from unittest.mock import patch


def patch_external_ecf_posting_guards(test_cls):
    """Skip external e-CF provider overrides during report fixture setup."""
    move_cls = test_cls.env.registry["account.move"]
    for base in move_cls.__mro__:
        module_name = getattr(base, "__module__", "")
        if not module_name.startswith("odoo.addons.") or module_name.startswith(
            ("odoo.addons.l10n_do_fiscal.", "odoo.addons.l10n_do_dgii_reports.")
        ):
            continue
        if "_l10n_do_dgii_report_eligibility" not in base.__dict__:
            continue
        if "_post" in base.__dict__:

            def _skip_post(self, soft=True, _cls=base):
                return super(_cls, self)._post(soft=soft)

            p_post = patch.object(base, "_post", _skip_post)
            p_post.start()
            test_cls.addClassCleanup(p_post.stop)
        for method_name in (
            "_compute_name",
            "_is_manual_document_number",
            "_must_check_constrains_date_sequence",
            "_l10n_do_get_ncf",
        ):
            if method_name in base.__dict__:

                def _skip_method(self, _cls=base, _m=method_name):
                    return getattr(super(_cls, self), _m)()

                patcher = patch.object(base, method_name, _skip_method)
                patcher.start()
                test_cls.addClassCleanup(patcher.stop)
