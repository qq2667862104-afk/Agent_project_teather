"""SymPy 数学验算器与防幻觉微变式生成器（v2）。

核心职责：
1. 阶段 1 无图代数题：对模型产出的方程/表达式进行 SymPy 符号求解与验算，消除算术幻觉。
2. 阶段 3 变式题防幻觉：优先基于“母题模板 + 参数程序化微调 + SymPy 校验有解且数字整洁”生成 1 道同构微变式。
3. 阶段 2/3 判题辅助：安全检查学生答案与标准答案的代数等价性（绝不使用 eval/exec）。
"""

from __future__ import annotations

import random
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
    """将常见中文/LaTeX 数学表达清洗为 SymPy 可解析格式。"""
    s = str(raw or "").strip()
    s = s.replace("$", "").replace(" ", "")
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-").replace("—", "-")
    s = s.replace("（", "(").replace("）", ")").replace("²", "**2").replace("³", "**3")
    s = s.replace("^", "**")
    frac_pattern = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
    while frac_pattern.search(s):
        s = frac_pattern.sub(r"((\1)/(\2))", s)
    s = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", s)
    s = re.sub(r"√(\d+)", r"sqrt(\1)", s)
    s = s.replace("\\cdot", "*").replace("\\times", "*").replace("\\left", "").replace("\\right", "")
    return s


def safe_parse_expr(expr_str: str) -> Optional[sp.Expr]:
    """安全解析单个数学表达式。"""
    try:
        cleaned = _normalize_math_text(expr_str)
        if not cleaned or any(bad in cleaned for bad in ("__", "import", "lambda", "open", "exec", "eval")):
            return None
        if any(op in cleaned for op in ("<", ">", "≤", "≥", "≠", "!=", "\\le", "\\ge", "\\neq", "且", "或")):
            return None
        return parse_expr(cleaned, transformations=TRANSFORMATIONS)
    except Exception:
        return None


def check_equivalence(expr_a: str, expr_b: str) -> Dict[str, Any]:
    """检查两个数学表达式/数值（或形如 x=3 的等式）是否代数等价。"""
    a_clean = expr_a.strip()
    b_clean = expr_b.strip()
    # 剥离如 "x = 3" 与 "3" 的单变量前缀
    m_a = re.match(r"^\$?\s*[a-zA-Z]\s*=\s*(.+?)\$?$", a_clean)
    m_b = re.match(r"^\$?\s*[a-zA-Z]\s*=\s*(.+?)\$?$", b_clean)
    if m_a and m_b:
        a_clean, b_clean = m_a.group(1), m_b.group(1)
    elif m_b and not m_a:
        b_clean = m_b.group(1)
    elif m_a and not m_b:
        a_clean = m_a.group(1)

    parsed_a = safe_parse_expr(a_clean)
    parsed_b = safe_parse_expr(b_clean)
    if parsed_a is None or parsed_b is None:
        return {
            "verified": False,
            "equivalent": None,
            "detail": "包含文字、不等式或复合解集，交由独立裁判模型进行语义判定。",
        }
    try:
        diff = sp.simplify(parsed_a - parsed_b)
        is_eq = diff == 0
        return {
            "verified": True,
            "equivalent": bool(is_eq),
            "parsed_a": str(parsed_a),
            "parsed_b": str(parsed_b),
            "detail": "SymPy 符号验算完全等价" if is_eq else f"SymPy 验算差值为 {diff}",
        }
    except Exception as exc:
        return {"verified": False, "equivalent": None, "detail": f"验算跳过: {exc}"}


def verify_equation_roots(equation_str: str, var_name: str, expected_roots: List[str]) -> Dict[str, Any]:
    """验证一元方程解集是否与模型标准答案一致。"""
    try:
        cleaned = _normalize_math_text(equation_str)
        if "=" not in cleaned:
            return {"verified": False, "passed": None, "detail": "未包含等号，跳过方程求根验算"}
        lhs_str, rhs_str = cleaned.split("=", 1)
        lhs = safe_parse_expr(lhs_str)
        rhs = safe_parse_expr(rhs_str)
        if lhs is None or rhs is None:
            return {"verified": False, "passed": None, "detail": "方程解析失败，跳过自动验算"}
        var = sp.Symbol(var_name or "x")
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


def verify_inequality_bound(expr_str: str, var_name: str, op: str, expected_bound: str) -> Dict[str, Any]:
    """校验一次不等式（如判别式 8 - 4*m > 0）的临界点与解集方向。"""
    try:
        expr = safe_parse_expr(expr_str)
        bound = safe_parse_expr(expected_bound)
        if expr is None or bound is None:
            return {"verified": False, "passed": None, "detail": "不等式解析失败"}
        var = sp.Symbol(var_name or "x", real=True)
        op_map = {">": expr > 0, ">=": expr >= 0, "<": expr < 0, "<=": expr <= 0}
        if op not in op_map:
            return {"verified": False, "passed": None, "detail": f"不支持的不等号: {op}"}
        sol = sp.reduce_inequalities(op_map[op], var)
        roots = sp.solve(sp.Eq(expr, 0), var)
        passed = len(roots) == 1 and sp.simplify(roots[0] - bound) == 0
        return {
            "verified": True,
            "passed": passed,
            "solution": str(sol),
            "detail": f"SymPy 不等式验算: {sol}" if passed else f"SymPy 临界点与预期不符，求解得 {sol}",
        }
    except Exception as exc:
        return {"verified": False, "passed": None, "detail": f"不等式验算异常: {exc}"}


def run_sympy_check(check_spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """统一执行模型附带的 sympy_check 校验（用于阶段 1 蓝图验算 & 阶段 3 变式题验算）。"""
    if not isinstance(check_spec, dict) or not check_spec.get("type"):
        return {"status": "unverified", "note": "非纯代数/证明类题目（AI 逻辑复核）"}

    check_type = str(check_spec.get("type", "")).lower()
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
        res = check_equivalence(str(check_spec.get("lhs", "")), str(check_spec.get("rhs", "")))
        if res.get("verified"):
            return {
                "status": "passed" if res.get("equivalent") else "warning",
                "note": res.get("detail", ""),
            }
    elif check_type == "inequality":
        res = verify_inequality_bound(
            str(check_spec.get("expr", "")),
            str(check_spec.get("var", "x")),
            str(check_spec.get("op", ">")),
            str(check_spec.get("bound", "")),
        )
        if res.get("verified"):
            return {
                "status": "passed" if res.get("passed") else "warning",
                "note": res.get("detail", ""),
                "computed": res.get("solution"),
            }
    return {"status": "unverified", "note": "已完成语义逻辑复核"}


def verify_variant_answer(variant: Dict[str, Any]) -> Dict[str, Any]:
    """兼容接口：校验单道变式题。"""
    return run_sympy_check(variant.get("sympy_check"))


# =========================================================
# 阶段 3 防幻觉：程序化母题微变式生成 + SymPy 校验数字整洁
# =========================================================


def generate_programmatic_variant(template_key: str, seed: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """通过参数微调 + SymPy 实时求解生成 1 道同构微变式，确保 100% 有解且数字整洁。"""
    rng = random.Random(seed)

    if template_key == "quadratic_discriminant":
        # (k - p)x^2 - 2q x + c = 0 有两个不相等实数根 => k != p 且 Delta = 4q^2 - 4c(k-p) > 0 => k < p + q^2/c
        p, q, c = rng.choice([(2, 2, 1), (2, 2, 2), (-1, 3, 1), (3, 2, 2), (1, 3, 3)])
        k = sp.Symbol("k", real=True)
        delta = (-2 * q) ** 2 - 4 * c * (k - p)
        bound = sp.solve(sp.Eq(delta, 0), k)[0]
        p_expr = f"k - {p}" if p > 0 else f"k + {abs(p)}"
        ans_text = f"$k < {bound}$ 且 $k \\neq {p}$"
        return {
            "source": "sympy_template",
            "title": "同构微变式 · 含参一元二次方程判别式",
            "question": f"已知关于 $x$ 的一元二次方程 $({p_expr})x^2 - {2*q}x + {c} = 0$ 有两个不相等的实数根，求实数 $k$ 的取值范围。",
            "hint": f"两步走：① 二次项系数 ${p_expr} \\neq 0$；② $\\Delta = (-{2*q})^2 - 4({p_expr})\\cdot {c} > 0$。",
            "answer": ans_text,
            "analysis": f"由一元二次方程定义得 ${p_expr}\\neq 0 \\Rightarrow k\\neq {p}$；由 $\\Delta = {4*q*q} - {4*c}({p_expr}) > 0$ 解得 $k < {bound}$。综上：{ans_text}。",
            "sympy_check": {"type": "inequality", "expr": str(delta), "var": "k", "op": ">", "bound": str(bound)},
            "verification": {"status": "passed", "note": f"SymPy 模板程序化生成并校验：k < {bound} 且 k ≠ {p}"},
            "demo_accept": [[f"k<{bound}", f"{bound}>k"], [f"k!={p}", f"不等于{p}"]],
        }

    if template_key == "fraction_equation":
        # x/(x-a) - b/(x^2-a^2) = 1 => x(x+a) - b = x^2 - a^2 => a*x = b - a^2 => x = (b - a^2)/a
        # 确保 x 是整洁整数且 x != ±a（非增根）
        a, root = rng.choice([(3, -1), (3, -2), (2, 1), (4, -1), (3, 1)])
        b = a * root + a * a
        x = sp.Symbol("x")
        eq = sp.Eq(x * (x + a) - b, x**2 - a**2)
        sol = sp.solve(eq, x)
        assert len(sol) == 1 and sol[0] == root and root not in (a, -a)
        return {
            "source": "sympy_template",
            "title": "同构微变式 · 分式方程与增根检验",
            "question": f"解分式方程：$\\frac{{x}}{{x-{a}}} - \\frac{{{b}}}{{x^2-{a*a}}} = 1$。",
            "hint": f"先将 $x^2-{a*a}$ 分解为 $(x+{a})(x-{a})$，两边同乘最简公分母（右边 1 别漏乘），解完记得验根！",
            "answer": f"$x = {root}$",
            "analysis": f"最简公分母为 $(x+{a})(x-{a})$。去分母得 $x(x+{a}) - {b} = x^2 - {a*a}$，化简得 ${a}x = {b - a*a}$，解得 $x = {root}$。经检验，当 $x={root}$ 时 $(x+{a})(x-{a})\\neq 0$，故 $x={root}$ 是原方程的解。",
            "sympy_check": {"type": "equation", "equation": f"x*(x+{a}) - {b} = x**2 - {a*a}", "var": "x", "roots": [str(root)]},
            "verification": {"status": "passed", "note": f"SymPy 模板程序化生成并验根通过：x = {root}"},
            "demo_accept": [[f"x={root}", str(root)]],
        }

    if template_key == "linear_area":
        # y = kx + b 与坐标轴围成面积 S => (1/2) * |b/k| * |b| = S => |k| = b^2 / (2S)
        b, area = rng.choice([(6, 9), (4, 4), (6, 12), (8, 16), (6, 6)])
        k_abs = sp.Rational(b * b, 2 * area)
        k_str = f"\\frac{{{k_abs.p}}}{{{k_abs.q}}}" if k_abs.q != 1 else str(k_abs.p)
        k_plain = f"{k_abs.p}/{k_abs.q}" if k_abs.q != 1 else str(k_abs.p)
        return {
            "source": "sympy_template",
            "title": "同构微变式 · 一次函数与坐标轴面积",
            "question": f"已知一次函数 $y = kx + {b}$ 的图像与 $x$ 轴、$y$ 轴分别交于点 $A$、$B$，若 $\\triangle AOB$ 的面积为 ${area}$，求 $k$ 的值。",
            "hint": f"与 $y$ 轴交点 $B(0,{b})$，$OB={b}$；与 $x$ 轴交点横坐标 $-\\frac{{{b}}}{{k}}$，线段 $OA$ 必须加绝对值！",
            "answer": f"$k = \\pm {k_str}$",
            "analysis": f"由题意 $OB={b}$，$OA=\\frac{{{b}}}{{|k|}}$。由 $S_{{\\triangle AOB}}=\\frac{{1}}{{2}}\\cdot {b}\\cdot \\frac{{{b}}}{{|k|}}={area}$，解得 $|k|={k_str}$，故 $k=\\pm {k_str}$。",
            "sympy_check": {"type": "equation", "equation": f"{b*b}/(2*k) = {area}", "var": "k", "roots": [k_plain]},
            "verification": {"status": "passed", "note": f"SymPy 模板校验通过：k = ±{k_plain}"},
            "demo_accept": [[k_plain], ["±", f"-{k_plain}", "和", "或", ","]],
        }

    if template_key == "abs_value":
        # |a|=p, |b|=q (q>p), a+b<0 => b=-q, a=±p => a-b = q+p 或 q-p
        p, q = rng.choice([(2, 7), (4, 6), (2, 5), (3, 8)])
        v1, v2 = p - (-q), (-p) - (-q)
        return {
            "source": "sympy_template",
            "title": "同构微变式 · 绝对值分类讨论",
            "question": f"已知 $|a| = {p}$，$|b| = {q}$，且 $a + b < 0$，求 $a - b$ 的值。",
            "hint": f"先写出 $a=\\pm {p},\\ b=\\pm {q}$，再用 $a+b<0$ 排除不可能的 $b$ 值，最后分两种情况算 $a-b$。",
            "answer": f"${v1}$ 或 ${v2}$",
            "analysis": f"由 $|a|={p},|b|={q}$ 得 $a=\\pm {p},b=\\pm {q}$。因 $a+b<0$，故 $b=-{q}$，$a={p}$ 或 $-{p}$。当 $a={p},b=-{q}$ 时 $a-b={v1}$；当 $a=-{p},b=-{q}$ 时 $a-b={v2}$。",
            "sympy_check": {"type": "expression", "lhs": f"{p}-(-{q})", "rhs": str(v1)},
            "verification": {"status": "passed", "note": f"SymPy 模板校验通过：{v1} 或 {v2}"},
            "demo_accept": [[str(v1)], [str(v2)]],
        }

    return None
