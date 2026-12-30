# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

import ast
import operator
import re

from odoo import api, models
from odoo.exceptions import UserError, ValidationError

_CROSS_REPORT_RE = re.compile(
    r"cross_report\(\s*(?P<report>[^,\s)]+)(?:\s*,\s*(?P<force_date_scope>force_date_scope))?\s*\)"
)
_IF_BOUND_RE = re.compile(r"if_(?P<dir>above|below)\(\s*(?:[A-Z]{3}\(\s*)?(?P<bound>[+-]?\d+(?:\.\d+)?)\s*\)?\s*\)")

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_CARRY_FORWARD_RULES = {
    "IT1_29": ("IT1_34",),
    "IR17_32": ("IR17_34", "IR17_25_31"),
    "IR17_25_29": ("IR17_25_31", "IR17_34"),
}


class DgiiReportEvaluator(models.AbstractModel):
    _name = "l10n_do_dgii_reports.report.evaluator"
    _description = "Community Declarative Tax Return Evaluator"

    @api.model
    def _custom_method_map(self):
        return {
            "anexo_a_ncf_01_31": "_custom_anexo_a_ncf_01_31",
            "anexo_a_ncf_02_32": "_custom_anexo_a_ncf_02_32",
            "anexo_a_ncf_03_33": "_custom_anexo_a_ncf_03_33",
            "anexo_a_ncf_04_34": "_custom_anexo_a_ncf_04_34",
            "anexo_a_ncf_12": "_custom_anexo_a_ncf_12",
            "anexo_a_ncf_14_44": "_custom_anexo_a_ncf_14_44",
            "anexo_a_ncf_15_45": "_custom_anexo_a_ncf_15_45",
            "anexo_a_ncf_16_46": "_custom_anexo_a_ncf_16_46",
            "anexo_a_other_positive": "_custom_anexo_a_art338_over_30_days",
            "anexo_a_pay_bucket": "_custom_anexo_a_pay_bucket",
            "anexo_a_income_bucket": "_custom_anexo_a_income_bucket",
            "anexo_a_itbis_withheld_others": "_custom_anexo_a_itbis_withheld_others",
            "anexo_a_itbis_withheld_state": "_custom_anexo_a_itbis_withheld_state",
            "anexo_a_art338_over_30_days": "_custom_anexo_a_art338_over_30_days",
            "anexo_a_606_special_regimes": "_custom_anexo_a_606_special_regimes",
            "anexo_a_itbis_deductible": "_custom_anexo_a_itbis_deductible",
            "anexo_a_prop_amount": "_custom_anexo_a_prop_amount",
            "anexo_a_prop_coeff": "_custom_anexo_a_prop_coeff",
            "it1_exempt_bucket": "_custom_it1_exempt_bucket",
            "it1_taxed_base": "_custom_it1_taxed_base",
            "it1_tax_charged": "_custom_it1_tax_charged",
            "it1_deductible_bucket": "_custom_it1_deductible_bucket",
            "it1_section_a_box": "_custom_it1_section_a_box",
            "ir17_box_amount": "_custom_ir17_box_amount",
            "r9c_box_amount": "_custom_r9c_box_amount",
        }

    @api.model
    def _resolve_report(self, report_ref, use_sudo=False):
        Report = self.env["account.report"].sudo() if use_sudo else self.env["account.report"]
        if isinstance(report_ref, models.BaseModel):
            return report_ref
        if isinstance(report_ref, int):
            return Report.browse(report_ref)
        ref_str = str(report_ref).strip()
        if ref_str.isdigit():
            return Report.browse(int(ref_str))
        rec = self.env.ref(ref_str, raise_if_not_found=False)
        if not rec or rec._name != "account.report":
            raise UserError(self.env._("Unknown DGII report definition: %s", report_ref))
        return rec.sudo() if use_sudo else rec

    @api.model
    def _report_xml_code(self, report):
        xmlids = report.get_external_id()
        full = xmlids.get(report.id) or ""
        return full.split(".", 1)[-1] if full else f"report_{report.id}"

    @api.model
    def _eval_ast_node(self, node, lookup_fn):
        if isinstance(node, ast.Expression):
            return self._eval_ast_node(node.body, lookup_fn)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](self._eval_ast_node(node.operand, lookup_fn))
        if isinstance(node, ast.BinOp):
            left = self._eval_ast_node(node.left, lookup_fn)
            right = self._eval_ast_node(node.right, lookup_fn)
            if isinstance(node.op, ast.Div):
                return 0.0 if right == 0.0 else left / right
            if type(node.op) in _BIN_OPS:
                return _BIN_OPS[type(node.op)](left, right)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return float(lookup_fn(node.value.id, node.attr))
        if isinstance(node, ast.Name):
            return float(lookup_fn(node.id, "balance"))
        raise ValidationError(self.env._("Unsupported AST expression node in report aggregation: %s", ast.dump(node)))

    @api.model
    def _eval_aggregation_formula(self, formula, lookup_fn):
        try:
            tree = ast.parse((formula or "").strip(), mode="eval")
        except SyntaxError as error:
            raise ValidationError(
                self.env._("Invalid aggregation formula '%(formula)s': %(err)s", formula=formula, err=error)
            ) from error
        return self._eval_ast_node(tree, lookup_fn)

    @api.model
    def _apply_subformula_bound(self, value, subformula):
        if not subformula:
            return value
        match = _IF_BOUND_RE.search(subformula)
        if not match:
            return value
        bound = float(match.group("bound"))
        if match.group("dir") == "above":
            return value if value > bound else 0.0
        return value if value < bound else 0.0

    @api.model
    def _prior_box_amounts(self, prior_declaration):
        if not prior_declaration:
            return {}
        return {line.code: line.amount for line in prior_declaration.return_line_ids if line.code}

    @api.model
    def _external_value_for(self, anchor_company, expr, date_to, prior_boxes, use_sudo=False, external_overrides=None):
        line_code = expr.report_line_id.code or ""
        if external_overrides and line_code in external_overrides:
            override_val = external_overrides[line_code]
            if override_val is not None:
                return float(override_val)
        ExternalValue = self.env["account.report.external.value"]
        if use_sudo:
            ExternalValue = ExternalValue.sudo()
        record = ExternalValue.search(
            [
                ("company_id", "=", anchor_company.id),
                ("target_report_expression_id", "=", expr.id),
                ("date", "=", date_to),
            ],
            order="id desc",
            limit=1,
        )
        if record:
            return float(record.value or 0.0)
        for source_code in _CARRY_FORWARD_RULES.get(line_code, ()):
            if source_code in prior_boxes:
                return float(prior_boxes[source_code] or 0.0)
        return 0.0

    @api.model
    def evaluate_report(
        self,
        report_xmlid,
        anchor_company,
        date_from,
        date_to,
        prior_declaration=False,
        use_sudo=False,
        external_overrides=None,
        stream_cache=None,
    ):
        """Evaluate a declarative ``account.report`` (or composite section report) in pure Odoo Community.

        Returns ``{"lines": [...], "warnings": [...]}``.
        """
        streams = self.env["l10n_do_dgii_reports.event.streams"]
        _anchor, unit_companies, _rnc, has_archived = streams.resolve_tax_unit_scope(
            anchor_company, require_full_access=False
        )
        effective_sudo = bool(use_sudo or has_archived)
        root_report = self._resolve_report(report_xmlid, use_sudo=effective_sudo)
        sections = root_report.section_report_ids if root_report.section_report_ids else root_report
        prior_boxes = self._prior_box_amounts(prior_declaration)

        docs = streams.document_stream(
            unit_companies, date_from, date_to, use_sudo=effective_sudo, stream_cache=stream_cache
        )
        art338_ids = set(docs["art_338_cn_moves"].ids)
        anexo_quantities = (
            streams.anexo_a_quantities(
                unit_companies, date_from, date_to, use_sudo=effective_sudo, stream_cache=stream_cache
            )
            if any(self._report_xml_code(sec) == "report_anexo_a" for sec in sections)
            else {}
        )
        method_map = self._custom_method_map()

        memo = {}  # (report.id, line_code, expr_label) -> float
        visiting = set()
        line_index = {}  # (report.id, line_code) -> account.report.line

        def _ensure_report_indexed(rep):
            for rep_line in rep.line_ids:
                if rep_line.code:
                    line_index[(rep.id, rep_line.code)] = rep_line

        for sec in sections:
            _ensure_report_indexed(sec)

        def _eval_expression(rep, line, expr):
            key = (rep.id, line.code or f"__id_{line.id}", expr.label)
            if key in memo:
                return memo[key]
            if key in visiting:
                raise ValidationError(
                    self.env._("Circular dependency in report formula for %s.", line.code or line.name)
                )
            visiting.add(key)
            try:
                engine = expr.engine
                val = 0.0
                if engine == "tax_tags":
                    # Exclude Art. 338 >30-day credit notes on sales tax_tags lines so they do not reduce ITBIS.
                    val = streams.tag_sum(
                        unit_companies,
                        date_from,
                        date_to,
                        expr.formula,
                        use_sudo=effective_sudo,
                        scope="documents",
                        exclude_move_ids=art338_ids,
                        stream_cache=stream_cache,
                    )
                elif engine == "external":
                    val = self._external_value_for(
                        anchor_company,
                        expr,
                        date_to,
                        prior_boxes,
                        use_sudo=effective_sudo,
                        external_overrides=external_overrides,
                    )
                elif engine == "custom":
                    method_key = (expr.formula or "").strip()
                    method_name = method_map.get(method_key)
                    if not method_name:
                        raise ValidationError(self.env._("Custom report method '%s' is not allowlisted.", method_key))
                    ctx_proxy = _LazyEvaluatorContext(lambda code: _lookup_any_section(code, "balance"))
                    val = getattr(streams, method_name)(
                        unit_companies,
                        date_from,
                        date_to,
                        subformula=expr.subformula,
                        use_sudo=effective_sudo,
                        evaluator_ctx=ctx_proxy,
                        stream_cache=stream_cache,
                    )
                elif engine == "aggregation":
                    formula = (expr.formula or "").strip()
                    if formula == "sum_children":
                        val = sum(
                            _eval_expression(
                                rep,
                                child,
                                child.expression_ids.filtered(lambda e: e.label == expr.label)[:1],
                            )
                            for child in line.children_ids
                            if child.expression_ids.filtered(lambda e: e.label == expr.label)
                        )
                    else:
                        target_rep = rep
                        if expr.subformula:
                            if cross_match := _CROSS_REPORT_RE.search(expr.subformula):
                                target_rep = self._resolve_report(cross_match.group("report"), use_sudo=effective_sudo)
                                _ensure_report_indexed(target_rep)

                        def _lookup(code, label):
                            target_line = line_index.get((target_rep.id, code))
                            if not target_line:
                                return 0.0
                            target_expr = target_line.expression_ids.filtered(lambda e: e.label == label)[:1]
                            if not target_expr:
                                return 0.0
                            return _eval_expression(target_rep, target_line, target_expr)

                        if line.code == "ANEXO_A_55":
                            ctx_proxy = _LazyEvaluatorContext(lambda code: _lookup_any_section(code, "balance"))
                            prop_amt = _lookup("ANEXO_A_53", "balance")
                            raw_coeff = streams._custom_anexo_a_prop_coeff(
                                unit_companies,
                                date_from,
                                date_to,
                                use_sudo=effective_sudo,
                                evaluator_ctx=ctx_proxy,
                                stream_cache=stream_cache,
                                rounded=False,
                            )
                            val = prop_amt * raw_coeff
                        else:
                            val = self._eval_aggregation_formula(formula, _lookup)
                            val = self._apply_subformula_bound(val, expr.subformula)

                if expr.figure_type == "percentage" or (line.code == "ANEXO_A_54"):
                    val = round(float(val), 6)
                else:
                    val = anchor_company.currency_id.round(float(val))
                memo[key] = val
                return val
            finally:
                visiting.discard(key)

        def _lookup_any_section(code, label):
            for sec in sections:
                if (sec.id, code) in line_index:
                    tline = line_index[(sec.id, code)]
                    texpr = tline.expression_ids.filtered(lambda e: e.label == label)[:1]
                    if texpr:
                        return _eval_expression(sec, tline, texpr)
            for extra_xmlid in (
                "l10n_do_dgii_reports.report_anexo_a",
                "l10n_do_dgii_reports.report_it1_main",
                "l10n_do_dgii_reports.report_r9c",
            ):
                extra_rep = self.env.ref(extra_xmlid, raise_if_not_found=False)
                if extra_rep:
                    extra_rep = extra_rep.sudo() if effective_sudo else extra_rep
                    _ensure_report_indexed(extra_rep)
                    if (extra_rep.id, code) in line_index:
                        tline = line_index[(extra_rep.id, code)]
                        texpr = tline.expression_ids.filtered(lambda e: e.label == label)[:1]
                        if texpr:
                            return _eval_expression(extra_rep, tline, texpr)
            return 0.0

        lines_out = []
        values_by_code = {}
        display_seq = 0
        for sec in sections:
            report_code = self._report_xml_code(sec)
            current_section_name = sec.name
            for line in sec.line_ids.sorted(key=lambda rep_line: (rep_line.sequence, rep_line.id)):
                bal_expr = line.expression_ids.filtered(lambda e: e.label == "balance")[:1]
                if not bal_expr:
                    current_section_name = line.name
                    continue
                amount = _eval_expression(sec, line, bal_expr)
                if line.code:
                    values_by_code[line.code] = amount
                section_label = line.parent_id.name if line.parent_id else current_section_name
                display_seq += 10
                qty = int(anexo_quantities.get(line.code or "", 0))
                if line.code == "ANEXO_A_10" and qty == 0 and not anchor_company.currency_id.is_zero(amount):
                    qty = 1
                lines_out.append(
                    {
                        "sequence": display_seq,
                        "report_code": report_code,
                        "section_name": section_label,
                        "code": line.code or "",
                        "name": line.name,
                        "report_line_id": line.id,
                        "expression_id": bal_expr.id,
                        "engine": bal_expr.engine,
                        "is_editable": bal_expr.engine == "external" and line.code != "ANEXO_A_27",
                        "quantity": qty,
                        "amount": amount,
                    }
                )

        warnings = []
        box32 = values_by_code.get("IT1_32", 0.0)
        if not anchor_company.currency_id.is_zero(box32):
            b26 = values_by_code.get("IT1_26", 0.0)
            b27 = values_by_code.get("IT1_27", 0.0)
            b28 = values_by_code.get("IT1_28", 0.0)
            b29 = values_by_code.get("IT1_29", 0.0)
            b30 = values_by_code.get("IT1_30", 0.0)
            b31 = values_by_code.get("IT1_31", 0.0)
            currency = anchor_company.currency_id
            diff_guide = currency.round(max(b26 - b28 - b29 - b30 - b31 - box32, 0.0))
            favor_guide = currency.round(max(b27 + b28 + b29 + b30 + b31 + box32 - b26, 0.0))
            diff_excel = currency.round(max(b26 - b28 - b29 - b30 - b31 + box32, 0.0))
            favor_excel = currency.round(max(b27 + b28 + b29 + b30 + b31 - box32 - b26, 0.0))
            warnings.append(
                {
                    "code": "IT1_32",
                    "box": "IT1_32",
                    "guide_diff": diff_guide,
                    "guide_favor": favor_guide,
                    "excel_diff": diff_excel,
                    "excel_favor": favor_excel,
                    "message": self.env._(
                        "IT-1 Box 32 (%(box32)s) has conflicting sign rules in DGII's printed guide vs workbook. "
                        "With -Box 32 (printed guide): Box 33 = %(g_diff)s, Box 34 = %(g_fav)s. "
                        "With +Box 32 (Excel workbook): Box 33 = %(e_diff)s, Box 34 = %(e_fav)s. "
                        "Verify the resulting amounts directly in the Oficina Virtual before filing.",
                        box32=currency.format(box32),
                        g_diff=currency.format(diff_guide),
                        g_fav=currency.format(favor_guide),
                        e_diff=currency.format(diff_excel),
                        e_fav=currency.format(favor_excel),
                    ),
                }
            )

        return {"lines": lines_out, "warnings": warnings}


class _LazyEvaluatorContext:
    def __init__(self, getter):
        self._getter = getter

    def get(self, key, default=0.0):
        val = self._getter(key)
        return default if val is None else val
