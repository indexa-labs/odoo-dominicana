# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import SUPERUSER_ID, Command, api
from odoo.tools import SQL, float_compare


def _has_recognized_wh_tag(tax):
    tags = tax.repartition_line_ids.filtered(lambda line: line.repartition_type == "tax").tag_ids
    if not tags:
        return False
    ext_ids = tags.get_external_id()
    for tag in tags:
        xmlid = ext_ids.get(tag.id) or ""
        name = tag.name or ""
        if (
            xmlid.startswith("l10n_do_fiscal.tag_tax_wh_itbis_")
            or xmlid.startswith("l10n_do_fiscal.tag_tax_wh_isr_")
            or xmlid == "l10n_do.tag_tax_isr_purchase"
            or name.startswith("tax.wh.itbis.")
            or name.startswith("tax.wh.isr.")
            or name in ("A.50", "tax.isr.purchase")
        ):
            return True
    return False


def _remove_tax_tags(tax, tags):
    if not tags:
        return
    for rep_line in tax.repartition_line_ids:
        remaining = rep_line.tag_ids - tags
        if remaining != rep_line.tag_ids:
            rep_line.write({"tag_ids": [Command.set(remaining.ids)]})


def _attach_tax_tag(cr, rel_meta, tax, tag):
    if not tag:
        return
    attached = False
    for rep_line in tax.repartition_line_ids.filtered(lambda line: line.repartition_type == "tax"):
        if tag not in rep_line.tag_ids:
            rep_line.write({"tag_ids": [Command.set((rep_line.tag_ids | tag).ids)]})
            attached = True
    if attached and rel_meta:
        rel_table, col1, col2 = rel_meta
        cr.execute(
            SQL(
                """
                INSERT INTO %s (%s, %s)
                SELECT aml.id, %s
                  FROM account_move_line aml
                 WHERE aml.tax_line_id = %s
                ON CONFLICT DO NOTHING
                """,
                SQL.identifier(rel_table),
                SQL.identifier(col1),
                SQL.identifier(col2),
                tag.id,
                tax.id,
            )
        )


def migrate(cr, version):
    """Sync Phase 3A concept tags/flags and restore stashed legacy withholding classifications."""
    env = api.Environment(cr, SUPERUSER_ID, {"tracking_disable": True})
    chart_model = env["account.chart.template"]

    cr.execute(
        """
        SELECT 1
          FROM information_schema.tables
         WHERE table_name = '_l10n_do_fiscal_migr_wh_classification'
        """
    )
    has_stash = bool(cr.fetchone())
    rows = []
    if has_stash:
        cr.execute("SELECT tax_id, classification FROM _l10n_do_fiscal_migr_wh_classification")
        rows = cr.fetchall()

    chart_model._l10n_do_fiscal_update_existing_companies()

    if rows:
        Tax = env["account.tax"].with_context(active_test=False)
        Tag = env["account.account.tag"]
        tag_field = env["account.move.line"]._fields["tax_tag_ids"]
        rel_meta = (tag_field.relation, tag_field.column1, tag_field.column2)

        tag_a50 = chart_model._l10n_do_fiscal_resolve_tag("A.50") or Tag.search(
            [("name", "=", "A.50"), ("applicability", "=", "taxes")],
            limit=1,
        )
        tag_isr_purch = chart_model._l10n_do_fiscal_resolve_tag("l10n_do.tag_tax_isr_purchase")
        tag_wh_itbis_30 = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_itbis_services_30")
        tag_wh_itbis_prof = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_itbis_individual")
        tag_wh_isr_prof = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_isr_fees")
        tag_base_isr_prof = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_base_wh_isr_fees")
        tag_wh_itbis_sale = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_itbis_sale")
        tag_wh_isr_sale = chart_model._l10n_do_fiscal_resolve_tag("l10n_do_fiscal.tag_tax_wh_isr_sale")

        for tax_id, classification in rows:
            tax = Tax.browse(tax_id).exists()
            if not tax:
                continue
            if classification == "itbis_withholding":
                if not _has_recognized_wh_tag(tax):
                    if tax.type_tax_use == "sale":
                        target_tag = tag_wh_itbis_sale
                    elif float_compare(abs(tax.amount), 5.4, precision_digits=2) == 0:
                        target_tag = tag_wh_itbis_30 or tag_a50
                    elif float_compare(abs(tax.amount), 18.0, precision_digits=2) == 0:
                        target_tag = tag_wh_itbis_prof or tag_a50
                    else:
                        target_tag = tag_a50
                    _attach_tax_tag(cr, rel_meta, tax, target_tag)
            elif classification == "isr_withholding":
                if tag_wh_isr_prof and tag_wh_isr_prof in tax.repartition_line_ids.tag_ids:
                    _remove_tax_tags(tax, tag_wh_isr_prof | tag_base_isr_prof)
                    _attach_tax_tag(cr, rel_meta, tax, tag_wh_isr_sale if tax.type_tax_use == "sale" else tag_isr_purch)
                elif not _has_recognized_wh_tag(tax):
                    _attach_tax_tag(cr, rel_meta, tax, tag_wh_isr_sale if tax.type_tax_use == "sale" else tag_isr_purch)
            elif classification == "itbis_withholding_professional":
                _attach_tax_tag(cr, rel_meta, tax, tag_wh_itbis_prof)
                if (
                    not tax.l10n_do_fiscal_withholding_itbis_tax_id
                    and tax.is_withholding_tax
                    and tax.type_tax_use == "purchase"
                    and tax.amount == -18
                    and tax.company_id.chart_template == "do"
                ):
                    company_chart = chart_model.with_company(tax.company_id)
                    billed = company_chart.ref("tax_18_purch_serv", raise_if_not_found=False) or company_chart.ref(
                        "tax_18_purch", raise_if_not_found=False
                    )
                    if billed:
                        tax._l10n_do_fiscal_preset_classification(
                            {"l10n_do_fiscal_withholding_itbis_tax_id": billed.id}
                        )
            elif classification == "isr_withholding_professional":
                _attach_tax_tag(cr, rel_meta, tax, tag_wh_isr_prof)

    env.flush_all()
    if has_stash:
        cr.execute("DROP TABLE IF EXISTS _l10n_do_fiscal_migr_wh_classification")
