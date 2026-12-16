"""初中数学标准知识点体系 + 错因标签库 + 演示模式内置教研蓝图（v2）。

用途：
1. 约束模型打标使用统一规范的知识点与错因名称，保证错题统计可聚合。
2. 演示模式（未配置任何 API Key）下，提供 4 道经典题的【隐藏解题蓝图】，
   让“分步投喂 + 独立裁判 + 3 级梯度提示 + 单道微变式”全链路零成本可体验。
"""

from __future__ import annotations

from typing import Any, Dict, List

KNOWLEDGE_TREE: Dict[str, Dict[str, List[str]]] = {
    "七年级上": {
        "有理数": ["数轴与相反数", "绝对值的几何意义", "有理数混合运算", "科学记数法"],
        "整式的加减": ["同类项与合并同类项", "去括号与整体代入求值"],
        "一元一次方程": ["解一元一次方程", "行程问题", "工程与利润问题", "含参一元一次方程"],
        "几何图形初步": ["线段中点与动点问题", "角的平分线与余补角"],
    },
    "七年级下": {
        "相交线与平行线": ["平行线的判定与性质", "拐点模型（猪蹄/铅笔模型）"],
        "实数": ["平方根与算术平方根", "立方根与实数估算"],
        "平面直角坐标系": ["点的坐标特征", "平移与面积计算"],
        "二元一次方程组": ["代入与加减消元法", "实际应用题", "含参方程组"],
        "不等式与不等式组": ["一元一次不等式解法", "含参不等式组求取值范围"],
    },
    "八年级上": {
        "三角形": ["三角形三边关系", "内角和与外角性质", "飞镖模型与8字模型"],
        "全等三角形": ["SSS/SAS/ASA/AAS/HL判定", "角平分线性质", "倍长中线模型", "截长补短模型", "手拉手模型"],
        "轴对称": ["垂直平分线性质", "等腰三角形三线合一", "将军饮马最短路径"],
        "整式的乘法与因式分解": ["幂的运算", "完全平方公式与平方差公式", "因式分解（提公因式/公式/十字相乘）"],
        "分式": ["分式有意义与值为零的条件", "分式化简求值", "分式方程与增根问题"],
    },
    "八年级下": {
        "二次根式": ["二次根式双重非负性", "二次根式化简与分母有理化"],
        "勾股定理": ["勾股定理与逆定理", "折叠问题中的勾股方程", "最短路径展开"],
        "平行四边形": ["平行四边形性质与判定", "矩形/菱形/正方形综合", "中位线定理"],
        "一次函数": ["一次函数图像与性质", "待定系数法求解析式", "一次函数与方程/不等式", "一次函数动点与面积"],
    },
    "九年级上": {
        "一元二次方程": ["配方法与公式法", "因式分解法解方程", "根的判别式 Δ 与根的个数", "韦达定理（根与系数关系）", "增长率与面积应用题"],
        "二次函数": ["二次函数解析式与顶点式", "图像系数 a/b/c 符号判断", "最值与区间最值", "二次函数与几何综合（面积/等腰/相似）"],
        "旋转": ["中心对称", "旋转全等与半角模型"],
        "圆": ["垂径定理", "圆周角定理", "切线的判定与性质", "扇形弧长与面积"],
    },
    "九年级下": {
        "反比例函数": ["反比例函数 k 的几何意义", "反比例函数与一次函数交点综合"],
        "相似三角形": ["A字型与8字型相似", "一线三等角（K字型）模型", "射影定理与位似"],
        "锐角三角函数": ["特殊角三角函数值", "解直角三角形实际应用（仰角/俯角/坡度）"],
    },
}

# v2 错因标签：必须细化，禁止笼统写“粗心”
ERROR_REASON_TAGS: List[Dict[str, str]] = [
    {"id": "concept", "name": "概念混淆", "desc": "定义、定理条件或公式记忆不牢、张冠李戴"},
    {"id": "missing_case", "name": "分类讨论漏解", "desc": "未考虑多解、参数为0、图形位置不同等情况"},
    {"id": "hidden_cond", "name": "审题漏隐含条件", "desc": "忽略分母≠0、二次项系数≠0、根号非负、长度为正等"},
    {"id": "aux_line", "name": "辅助线/模型想不到", "desc": "几何题找不到切入点，未识别经典模型"},
    {"id": "transform", "name": "代数变形卡壳", "desc": "配方、因式分解、整体代入等变形思路受阻"},
    {"id": "calculation", "name": "计算粗心", "desc": "移项变号、去括号、通分或算术出错"},
]
ERROR_REASON_NAMES = [t["name"] for t in ERROR_REASON_TAGS]

# v1 旧标签 -> v2 标签
LEGACY_REASON_MAP = {
    "概念/公式混淆": "概念混淆",
    "漏掉分类讨论": "分类讨论漏解",
    "审题漏隐含条件": "审题漏隐含条件",
    "辅助线/模型没想到": "辅助线/模型想不到",
    "代数变形/化简卡壳": "代数变形卡壳",
    "计算/符号失误": "计算粗心",
}


def normalize_error_reason(name: str) -> str:
    name = (name or "").strip()
    if name in ERROR_REASON_NAMES:
        return name
    if name in LEGACY_REASON_MAP:
        return LEGACY_REASON_MAP[name]
    for std in ERROR_REASON_NAMES:
        if std[:2] in name:
            return std
    return "概念混淆"


def get_all_knowledge_points() -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    for grade, chapters in KNOWLEDGE_TREE.items():
        for chapter, points in chapters.items():
            for point in points:
                items.append({"grade": grade, "chapter": chapter, "point": point})
    return items


def knowledge_catalog_snippet() -> str:
    """压缩成提示词片段（固定文本，利于 Prompt 前缀缓存）。"""
    lines = []
    for grade, chapters in KNOWLEDGE_TREE.items():
        chap_str = "；".join(f"{chap}（{'、'.join(pts)}）" for chap, pts in chapters.items())
        lines.append(f"- {grade}：{chap_str}")
    return (
        "【初中数学标准知识点目录】\n"
        + "\n".join(lines)
        + f"\n【标准错因标签（只能从中选一项）】：{'、'.join(ERROR_REASON_NAMES)}"
    )


SAMPLE_PROBLEMS: List[Dict[str, Any]] = [
    {
        "id": "quadratic_discriminant",
        "title": "九上 · 一元二次方程（含参隐含条件坑）",
        "text": "已知关于 $x$ 的一元二次方程 $(m-1)x^2 - 2x + 1 = 0$ 有两个不相等的实数根，求实数 $m$ 的取值范围。",
        "difficulty": 2,
    },
    {
        "id": "fraction_equation",
        "title": "八上 · 分式方程（增根必考陷阱）",
        "text": "解方程：$\\frac{x}{x-2} - \\frac{2}{x^2-4} = 1$。",
        "difficulty": 1,
    },
    {
        "id": "linear_function",
        "title": "八下 · 一次函数与面积综合",
        "text": "已知一次函数 $y = kx + 4$ 的图像与 $x$ 轴、$y$ 轴分别交于点 $A$、$B$，若 $\\triangle AOB$ 的面积为 $6$，求 $k$ 的值。",
        "difficulty": 2,
    },
    {
        "id": "abs_value",
        "title": "七上 · 绝对值与分类讨论",
        "text": "已知 $|a| = 3$，$|b| = 5$，且 $a + b < 0$，求 $a - b$ 的值。",
        "difficulty": 1,
    },
]


# =========================================================
# 演示模式内置【隐藏解题蓝图】（结构与真实 BLUEPRINT_MODEL 输出完全一致）
# accept：每个子列表是“任一命中即可”的关键词组，全部组命中才判本步通过
# =========================================================

DEMO_BLUEPRINTS: Dict[str, Dict[str, Any]] = {
    "quadratic_discriminant": {
        "final_answer": "$m<2$ 且 $m\\neq 1$",
        "steps": [
            {
                "goal": "锁定隐含条件：二次项系数不为 0",
                "question": "题目明确说这是“一元二次方程”。二次项系数 $(m-1)$ 必须满足什么条件？",
                "hints": [
                    "想一想：如果二次项系数等于 0，这个方程还算“一元二次”方程吗？",
                    "一元二次方程 $ax^2+bx+c=0$ 的定义里有一个硬性要求：$a\\neq 0$。",
                    "所以第一步先写下 $m-1\\neq 0$，你能把它化简成关于 $m$ 的限制吗？",
                ],
                "key_point": "$m-1\\neq 0 \\Rightarrow m\\neq 1$",
                "accept": [["m!=1", "m-1!=0", "不等于1"]],
                "options": [
                    {"id": "A", "label": "$m - 1 \\neq 0$，即 $m \\neq 1$", "is_correct": True, "error_reason": ""},
                    {"id": "B", "label": "$m - 1 > 0$，即 $m > 1$", "is_correct": False, "error_reason": "概念混淆"},
                    {"id": "C", "label": "不需要限制，直接算判别式 $\\Delta$", "is_correct": False, "error_reason": "审题漏隐含条件"},
                ],
            },
            {
                "goal": "用判别式刻画“两个不相等的实数根”",
                "question": "“有两个不相等的实数根”对应判别式 $\\Delta$ 满足什么？请代入 $a=m-1,\\ b=-2,\\ c=1$ 列式并解出 $m$ 的范围。",
                "hints": [
                    "方程根的个数是由哪个量决定的？",
                    "两个不相等的实数根 $\\Leftrightarrow \\Delta=b^2-4ac>0$。",
                    "$\\Delta=(-2)^2-4(m-1)\\cdot 1=8-4m$，令它 $>0$ 解一下。",
                ],
                "key_point": "$8-4m>0 \\Rightarrow m<2$",
                "accept": [["m<2", "2>m"]],
                "options": [
                    {"id": "A", "label": "$\\Delta = 8 - 4m \\ge 0 \\Rightarrow m \\le 2$", "is_correct": False, "error_reason": "概念混淆"},
                    {"id": "B", "label": "$\\Delta = 8 - 4m > 0 \\Rightarrow m < 2$", "is_correct": True, "error_reason": ""},
                    {"id": "C", "label": "$\\Delta = 4 - 4m - 4 > 0 \\Rightarrow m < 0$", "is_correct": False, "error_reason": "计算粗心"},
                ],
            },
            {
                "goal": "合并两个条件写出最终范围",
                "question": "把前两步得到的两个条件合在一起，$m$ 的最终取值范围是什么？",
                "hints": [
                    "两个条件需要“同时成立”，应该取交集还是并集？",
                    "交集：既要满足第 1 步的限制，又要满足第 2 步的范围。",
                    "把“$m<2$”和“$m\\neq 1$”用“且”连接写出来。",
                ],
                "key_point": "$m<2$ 且 $m\\neq 1$",
                "accept": [["m<2", "2>m"], ["m!=1", "不等于1"]],
                "options": [
                    {"id": "A", "label": "$m < 2$", "is_correct": False, "error_reason": "审题漏隐含条件"},
                    {"id": "B", "label": "$m < 2$ 且 $m \\neq 1$", "is_correct": True, "error_reason": ""},
                    {"id": "C", "label": "$1 < m < 2$", "is_correct": False, "error_reason": "概念混淆"},
                ],
            },
        ],
        "knowledge": {"grade": "九年级上", "chapter": "一元二次方程", "knowledge_point": "根的判别式 Δ 与根的个数"},
        "mother_model": "见含参二次项，先锁系数不为零",
        "summary_card": "【母题】含参一元二次方程根的个数求参数范围。\n【口诀】见含参二次项，先锁系数不为零；不等实根Δ>0，有实根Δ≥0。\n【易错】漏写 $a\\neq0$；没写“一元二次”时要分类讨论。\n【关联】判别式、韦达定理、抛物线与 $x$ 轴交点。",
        "pitfalls": ["漏写二次项系数 $a\\neq0$", "混淆“有实根”(Δ≥0)与“两个不等实根”(Δ>0)", "去括号 $-4(m-1)$ 符号出错"],
        "error_reason": "审题漏隐含条件",
        "variant_template": "quadratic_discriminant",
    },
    "fraction_equation": {
        "final_answer": "$x=-1$",
        "steps": [
            {
                "goal": "找最简公分母",
                "question": "观察分母 $x-2$ 与 $x^2-4$。先把 $x^2-4$ 因式分解，这个方程的最简公分母是什么？",
                "hints": [
                    "$x^2-4$ 能用哪个乘法公式分解？",
                    "平方差公式：$a^2-b^2=(a+b)(a-b)$。",
                    "$x^2-4=(x+2)(x-2)$，所以最简公分母就是它，你确认一下？",
                ],
                "key_point": "最简公分母 $(x+2)(x-2)$",
                "accept": [["(x+2)(x-2)", "(x-2)(x+2)", "x^2-4", "x²-4"]],
                "options": [
                    {"id": "A", "label": "$(x+2)(x-2)$", "is_correct": True, "error_reason": ""},
                    {"id": "B", "label": "$(x-2)(x^2-4)$", "is_correct": False, "error_reason": "代数变形卡壳"},
                    {"id": "C", "label": "$x-2$", "is_correct": False, "error_reason": "概念混淆"},
                ],
            },
            {
                "goal": "去分母化为整式方程并求解",
                "question": "两边同乘 $(x+2)(x-2)$，化成整式方程，解出 $x$ 等于多少？",
                "hints": [
                    "每一项（包括右边的 1）都要乘以公分母，别漏乘！",
                    "左边第一项变成 $x(x+2)$，第二项变成 $2$，右边变成 $x^2-4$。",
                    "整理 $x(x+2)-2=x^2-4$，两边的 $x^2$ 可以消掉，解一次方程。",
                ],
                "key_point": "$x^2+2x-2=x^2-4 \\Rightarrow x=-1$",
                "accept": [["x=-1", "-1"]],
                "options": [
                    {"id": "A", "label": "$x = -1$", "is_correct": True, "error_reason": ""},
                    {"id": "B", "label": "$x = 1$", "is_correct": False, "error_reason": "计算粗心"},
                    {"id": "C", "label": "$x = -3$", "is_correct": False, "error_reason": "计算粗心"},
                ],
            },
            {
                "goal": "检验增根",
                "question": "分式方程解完必须做哪一步？$x=-1$ 会不会让原分母为 0？最终结论是什么？",
                "hints": [
                    "分式方程去分母可能产生“增根”，最后一步一定要……？",
                    "把 $x=-1$ 代入最简公分母 $(x+2)(x-2)$，看看是否等于 0。",
                    "$(−1+2)(−1−2)=-3\\neq 0$，所以它不是增根。请写出结论。",
                ],
                "key_point": "检验：$x=-1$ 时公分母 $\\neq 0$，是原方程的解",
                "accept": [["检验", "验根", "不是增根", "是原方程的解", "!=0", "不为0", "符合", "成立"]],
                "options": [
                    {"id": "A", "label": "检验：公分母不为 $0$，$x=-1$ 是原方程的解", "is_correct": True, "error_reason": ""},
                    {"id": "B", "label": "$x=-1$ 是增根，原方程无解", "is_correct": False, "error_reason": "计算粗心"},
                    {"id": "C", "label": "不需要检验，直接写 $x=-1$", "is_correct": False, "error_reason": "审题漏隐含条件"},
                ],
            },
        ],
        "knowledge": {"grade": "八年级上", "chapter": "分式", "knowledge_point": "分式方程与增根问题"},
        "mother_model": "去分母必乘全，解完检验防增根",
        "summary_card": "【母题】可化为一元一次方程的分式方程。\n【口诀】分母先分解，同乘公分母，每项都要乘；解完必检验，增根要舍去。\n【易错】漏乘不含分母的项；忘记检验。\n【关联】平方差公式、增根求参数。",
        "pitfalls": ["去分母时漏乘不含分母的项", "解完忘记检验增根", "移项符号出错"],
        "error_reason": "审题漏隐含条件",
        "variant_template": "fraction_equation",
    },
    "linear_function": {
        "final_answer": "$k=\\pm\\frac{4}{3}$",
        "steps": [
            {
                "goal": "用 k 表示与 x 轴交点",
                "question": "$B(0,4)$ 已知，$OB=4$。令 $y=0$，点 $A$ 的横坐标用 $k$ 怎么表示？线段 $OA$ 等于多少？",
                "hints": [
                    "与 $x$ 轴的交点，纵坐标等于多少？",
                    "令 $kx+4=0$，解出 $x$ 即可；长度要加绝对值。",
                    "$x=-\\frac{4}{k}$，所以 $OA=\\left|-\\frac{4}{k}\\right|=\\frac{4}{|k|}$。",
                ],
                "key_point": "$A\\left(-\\frac{4}{k},0\\right)$，$OA=\\frac{4}{|k|}$",
                "accept": [["-4/k", "4/k", "4/|k|"]],
            },
            {
                "goal": "列面积方程",
                "question": "用 $OA$、$OB$ 表示 $\\triangle AOB$ 的面积，列出等于 $6$ 的方程，$|k|$ 等于多少？",
                "hints": [
                    "直角三角形面积 = 两条直角边乘积的一半。",
                    "$S=\\frac{1}{2}\\cdot OA\\cdot OB=\\frac{1}{2}\\cdot\\frac{4}{|k|}\\cdot 4$。",
                    "$\\frac{8}{|k|}=6$，解出 $|k|$。",
                ],
                "key_point": "$\\frac{8}{|k|}=6 \\Rightarrow |k|=\\frac{4}{3}$",
                "accept": [["4/3", "8/|k|"]],
            },
            {
                "goal": "去绝对值，分类写出 k",
                "question": "由 $|k|=\\frac{4}{3}$，$k$ 的值有几个？分别是多少？",
                "hints": [
                    "绝对值等于一个正数，原数有几种可能？",
                    "$|k|=a\\ (a>0)$ 时 $k=\\pm a$，两种都满足题意吗？",
                    "$k=\\frac{4}{3}$ 或 $k=-\\frac{4}{3}$，交点分别在 $x$ 轴负半轴/正半轴，都成立。",
                ],
                "key_point": "$k=\\pm\\frac{4}{3}$",
                "accept": [["4/3"], ["±", "-4/3", "两个", ",", "和"]],
            },
        ],
        "knowledge": {"grade": "八年级下", "chapter": "一次函数", "knowledge_point": "一次函数动点与面积"},
        "mother_model": "坐标化长度加绝对值，求参记得分正负",
        "summary_card": "【母题】一次函数与坐标轴围成三角形面积求参。\n【口诀】交点坐标先求出，长度必须加绝对，面积方程列出来，正负两解别漏掉。\n【易错】$OA$ 忘加绝对值导致漏解。\n【关联】待定系数法、动点面积。",
        "pitfalls": ["线段长度忘加绝对值", "只写一个 $k$ 值漏解", "交点横坐标符号算错"],
        "error_reason": "分类讨论漏解",
        "variant_template": "linear_area",
    },
    "abs_value": {
        "final_answer": "$a-b=8$ 或 $a-b=2$",
        "steps": [
            {
                "goal": "还原绝对值的所有可能",
                "question": "已知 $|a|=3$，$|b|=5$。$a$ 和 $b$ 各自可能取哪些值？",
                "hints": [
                    "绝对值表示到原点的距离，离原点 3 个单位的点有几个？",
                    "$|a|=3 \\Rightarrow a=\\pm 3$，$b$ 同理。",
                    "写出：$a=3$ 或 $-3$；$b=5$ 或 $-5$。",
                ],
                "key_point": "$a=\\pm3$，$b=\\pm5$",
                "accept": [["±3", "-3", "3或-3"], ["±5", "-5", "5或-5"]],
            },
            {
                "goal": "用 a+b<0 筛选",
                "question": "结合 $a+b<0$，$b$ 只能取哪个值？$a$ 的两个值还都可以吗？",
                "hints": [
                    "如果 $b=5$，无论 $a=3$ 还是 $-3$，$a+b$ 是正还是负？",
                    "$b=5$ 时 $a+b>0$，不满足；所以 $b=-5$。",
                    "$b=-5$ 时，$a=3$ 得 $-2<0$，$a=-3$ 得 $-8<0$，都满足。",
                ],
                "key_point": "$b=-5$，$a=\\pm 3$ 均可",
                "accept": [["b=-5", "-5"]],
            },
            {
                "goal": "分别计算 a-b",
                "question": "分两种情况计算 $a-b$ 的值。",
                "hints": [
                    "情况一 $a=3,b=-5$；情况二 $a=-3,b=-5$。",
                    "减去一个负数等于加上它的相反数。",
                    "$3-(-5)=8$，$-3-(-5)=2$。",
                ],
                "key_point": "$a-b=8$ 或 $2$",
                "accept": [["8"], ["2"]],
            },
        ],
        "knowledge": {"grade": "七年级上", "chapter": "有理数", "knowledge_point": "绝对值的几何意义"},
        "mother_model": "绝对值先还原正负，再用条件做筛选",
        "summary_card": "【母题】已知绝对值与和差符号求代数式的值。\n【口诀】绝对值，有两值，条件筛，逐一算。\n【易错】只取正值漏解；减负数符号出错。\n【关联】数轴、分类讨论思想。",
        "pitfalls": ["只考虑正值漏掉负值", "筛选时漏掉满足条件的情况", "减去负数时符号错误"],
        "error_reason": "分类讨论漏解",
        "variant_template": "abs_value",
    },
}


def detect_demo_problem(problem_text: str) -> str:
    """演示模式：把任意题干映射到最接近的内置蓝图。"""
    t = problem_text or ""
    if "x^2" in t and ("一元二次" in t or "实数根" in t or "判别式" in t):
        return "quadratic_discriminant"
    if "frac" in t or "分式" in t:
        return "fraction_equation"
    if "kx" in t or "一次函数" in t:
        return "linear_function"
    if "|" in t or "绝对值" in t:
        return "abs_value"
    return "quadratic_discriminant"
