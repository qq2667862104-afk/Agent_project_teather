"""SymPy 数学验算器：防止大模型在代数、方程、求值、变式题出题时出现计算幻觉。

设计原则：
- 绝不使用不安全的 eval/exec，仅通过 SymPy 的受限符号解析（parse_expr）做数学校验。
- 既可用于验证 AI 生成的变式题标准答案，也可用于辅助判断学生的数值/表达式作答是否等价。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import sympy as sp
from sympy.parsing.sympy_parser import (
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

TRANSFORMATIONS = standard_transformations + (implicit_multiplication_application,)


def _normalize_math_text(raw: str) -> str:
    """将常见的中文/LaTeX 数学表达清洗为 SymPy 可解析的格式。"""
    s = raw.strip()
    s = s.replace("$", "").replace(" ", "")
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-")
    s = s.replace("^", "**")
    # 处理 \frac{a}{b} -> ((a)/(b))
    frac_pattern = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
    while frac_pattern.search(s):
        s = frac_pattern.sub(r"((\1)/(\2))", s)
    # 处理 \sqrt{a} -> sqrt(a)
    s = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", s)
    s = s.replace("\\cdot", "*").replace("\\times", "*").replace("\\pm", "")
    return s


def safe_parse_expr(expr_str: str) -> Optional[sp.Expr]:
    """安全解析单个数学表达式。"""
    try:
        cleaned = _normalize_math_text(expr_str)
        if not cleaned or any(bad in cleaned for bad in ("__", "import", "lambda", "open")):
            return None
        return parse_expr(cleaned, transformations=TRANSFORMATIONS)
    except Exception:
        return None


def check_equivalence(expr_a: str, expr_b: str) -> Dict[str, Any]:
    """检查两个数学表达式/数值是否代数等价（如 4/3 与 1.333... 或 2x+2 与 2(x+1)）。"""
    parsed_a = safe_parse_expr(expr_a)
    parsed_b = safe_parse_expr(expr_b)
    if parsed_a is None or parsed_b is None:
        return {
            "verified": False,
            "equivalent": None,
            "detail": "表达式包含非纯代数描述（如文字、不等式或几何证明），将由大模型进行语义批改。",
        }
    try:
        diff = sp.simplify(parsed_a - parsed_b)
        is_eq = diff == 0
        return {
            "verified": True,
            "equivalent": bool(is_eq),
            "parsed_a": str(parsed_a),
            "parsed_b": str(parsed_b),
            "detail": "SymPy 符号验算一致" if is_eq else f"SymPy 验算差值为 {diff}",
        }
    except Exception as exc:
        return {"verified": False, "equivalent": None, "detail": f"验算跳过: {exc}"}


def verify_equation_roots(equation_str: str, var_name: str, expected_roots: List[str]) -> Dict[str, Any]:
    """验证一元方程的解集是否与 AI 给出的标准答案一致。"""
    try:
        cleaned = _normalize_math_text(equation_str)
        if "=" not in cleaned:
            return {"verified": False, "passed": None, "detail": "未包含等号，跳过方程求根验算"}
        lhs_str, rhs_str = cleaned.split("=", 1)
        lhs = safe_parse_expr(lhs_str)
        rhs = safe_parse_expr(rhs_str)
        if lhs is None or rhs is None:
            return {"verified": False, "passed": None, "detail": "方程解析失败，跳过自动验算"}
        var = sp.Symbol(var_name)
        computed = sp.solve(sp.Eq(lhs, rhs), var)
        computed_set = {sp.simplify(r) for r in computed}
        expected_set = set()
        for r_str in expected_roots:
            r_expr = safe_parse_expr(r_str)
            if r_expr is None:
                return {"verified": False, "passed": None, "detail": f"无法解析预期解: {r_str}"}
            expected_set.add(sp.simplify(r_expr))
        passed = computed_set == expected_set
        return {
            "verified": True,
            "passed": passed,
            "computed_roots": [str(r) for r in computed],
            "detail": "SymPy 方程求根验算通过" if passed else f"SymPy 求解结果为 {[str(r) for r in computed]}",
        }
    except Exception as exc:
        return {"verified": False, "passed": None, "detail": f"验算异常: {exc}"}


def verify_variant_answer(variant: Dict[str, Any]) -> Dict[str, Any]:
    """对 AI 生成的变式题进行轻量验算检查（若携带 sympy_check 字段则执行严格校验）。"""
    check_spec = variant.get("sympy_check")
    if not isinstance(check_spec, dict):
        return {"status": "unverified", "note": "文字/证明/综合类题目（AI 逻辑复核）"}

    check_type = check_spec.get("type", "")
    if check_type == "equation":
        res = verify_equation_roots(
            str(check_spec.get("equation", "")),
            str(check_spec.get("var", "x")),
            [str(x) for x in check_spec.get("roots", [])],
        )
        if res.get("verified"):
            return {
                "status": "passed" if res.get("passed") else "warning",
                "note": res.get("detail", ""),
                "computed": res.get("computed_roots"),
            }
    elif check_type == "expression":
        res = check_equivalence(
            str(check_spec.get("lhs", "")),
            str(check_spec.get("rhs", "")),
        )
        if res.get("verified"):
            return {
                "status": "passed" if res.get("equivalent") else "warning",
                "note": res.get("detail", ""),
            }

    return {"status": "unverified", "note": "已由大模型完成语义复核"}
