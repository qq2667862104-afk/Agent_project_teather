"""初中数学 AI 智能体核心状态机（Agent Engine）。

严格控制 7 步学习闭环的状态流转：
CONFIRM_PROBLEM -> HEURISTIC_TUTOR -> KNOWLEDGE_EXPAND -> VARIANT_PRACTICE（强制全部通关）-> COMPLETED（总结并自动归档错题库）
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from backend import database as db
from backend.config import config
from backend.knowledge_base import ERROR_REASON_TAGS, KNOWLEDGE_TREE, get_all_knowledge_points
from backend.llm_client import _extract_tag, llm_client
from backend.math_verifier import check_equivalence, verify_variant_answer
from backend.review_scheduler import compute_initial_next_review



def _parse_tagged_tutor_output(raw: str) -> Dict[str, Any]:
    """解析启发式讲解的标签输出；即使模型忘记写标签，也直接降级为正常纯文本回复，永不报错。"""
    reply = _extract_tag(raw, "REPLY")
    ready_str = _extract_tag(raw, "READY").lower()
    reason = _extract_tag(raw, "REASON")
    if not reply:
        # 清理可能残留的标签文本，直接展示完整教学回复
        cleaned = re.sub(r"</?(?:REPLY|READY|REASON)>", "", raw, flags=re.IGNORECASE).strip()
        reply = cleaned or "很好！我们继续下一步思考吧。"
    return {
        "reply": reply,
        "ready_for_next_stage": ready_str in ("true", "yes", "1", "是"),
        "detected_error_reason": reason,
    }


def _knowledge_catalog_prompt_snippet() -> str:
    """将初中数学知识点目录压缩成提示词片段，保证模型打标规范统一。"""
    lines = []
    for grade, chapters in KNOWLEDGE_TREE.items():
        chap_str = "；".join(
            f"{chap}（{'、'.join(pts)}）" for chap, pts in chapters.items()
        )
        lines.append(f"- {grade}：{chap_str}")
    reasons = "、".join(item["name"] for item in ERROR_REASON_TAGS)
    return (
        "【初中数学标准知识点目录】\n"
        + "\n".join(lines)
        + f"\n【标准错因标签（必须从中选一项最贴切的）】：{reasons}"
    )


# =========================================================
# 演示模式内置教研剧本（未配置 API Key 时可零成本体验完整 7 步链路）
# =========================================================


def _detect_demo_topic(problem_text: str) -> str:
    if "x^2" in problem_text or "一元二次" in problem_text or "判别式" in problem_text:
        return "quadratic"
    if "frac" in problem_text or "分式" in problem_text or "x-2" in problem_text:
        return "fraction"
    if "kx" in problem_text or "一次函数" in problem_text:
        return "linear"
    if "|" in problem_text or "绝对值" in problem_text:
        return "abs"
    return "quadratic"


def _demo_tutor_opening(problem_text: str, stuck_note: str) -> Dict[str, Any]:
    topic = _detect_demo_topic(problem_text)
    prefix = f"我看到你提到「{stuck_note}」，没关系，我们一步一步拆解！\n\n" if stuck_note else "好题！咱们不急着算最终答案，我带你一步一步把它拆透。\n\n"
    if topic == "quadratic":
        reply = (
            prefix
            + "【第 1 步 · 抓隐含条件】\n"
            + "题目明确说这是一个**“关于 $x$ 的一元二次方程”**，并且二次项系数是 $(m-1)$。\n"
            + "👉 请先思考：**为了让它真正是一个一元二次方程，二次项系数 $(m-1)$ 必须满足什么条件？**"
        )
    elif topic == "fraction":
        reply = (
            prefix
            + "【第 1 步 · 找最简公分母】\n"
            + "观察两个分母：$x-2$ 和 $x^2-4$。\n"
            + "👉 请先把 $x^2-4$ 因式分解，然后告诉我：**这个方程的最简公分母是什么？**"
        )
    elif topic == "linear":
        reply = (
            prefix
            + "【第 1 步 · 求坐标轴交点】\n"
            + "函数是 $y = kx + 4$。当 $x=0$ 时，$y=4$，所以与 $y$ 轴交点 $B(0, 4)$，线段 $OB=4$。\n"
            + "👉 请思考：**它与 $x$ 轴的交点 $A$ 的横坐标用 $k$ 怎么表示？线段 $OA$ 的长度为什么一定要加绝对值？**"
        )
    else:
        reply = (
            prefix
            + "【第 1 步 · 还原所有可能值】\n"
            + "已知 $|a|=3$，$|b|=5$。\n"
            + "👉 请先回答：**$a$ 和 $b$ 各自有哪些可能的取值？结合 $a+b<0$，能排除掉 $b$ 的哪个取值？**"
        )
    return {
        "reply": reply,
        "ready_for_next_stage": False,
        "detected_error_reason": "审题漏隐含条件",
    }


def _demo_tutor_reply(problem_text: str, round_num: int, user_msg: str, request_hint: bool) -> Dict[str, Any]:
    topic = _detect_demo_topic(problem_text)
    if topic == "quadratic":
        if round_num == 1:
            if request_hint:
                return {
                    "reply": "💡 **小提示**：如果 $m-1 = 0$，那 $x^2$ 项就消失变成一元一次方程了，所以必须要求 $m-1 \\neq 0$，也就是 $m \\neq 1$。\n\n那接下来进入**【第 2 步 · 判别式】**：题目要求**有两个不相等的实数根**，判别式 $\\Delta = b^2 - 4ac$ 应该满足大于 0、等于 0 还是小于 0？试着把 $a=m-1, b=-2, c=1$ 代进去算算！",
                    "ready_for_next_stage": False,
                    "detected_error_reason": "审题漏隐含条件",
                }
            return {
                "reply": "👍 很棒！第一关守住了：**$m-1 \\neq 0 \\Rightarrow m \\neq 1$**（很多同学就是漏了这一句丢分！）。\n\n现在进入**【第 2 步 · 列判别式不等式】**：\n方程有两个不相等的实数根，说明 $\\Delta = b^2 - 4ac > 0$。这里 $a=m-1,\\ b=-2,\\ c=1$。\n👉 请你动手算一下：$\\Delta = (-2)^2 - 4(m-1)\\cdot 1 > 0$ 解出来 $m$ 满足什么范围？把两个条件合起来最终答案是什么？",
                "ready_for_next_stage": False,
                "detected_error_reason": "审题漏隐含条件",
            }
        return {
            "reply": "🎉 **完全理顺啦！** 咱们核对一下完整推导：\n1. 由一元二次方程定义得：$m - 1 \\neq 0 \\Rightarrow m \\neq 1$；\n2. 由有两个不等实根得：$\\Delta = (-2)^2 - 4(m-1)\\times 1 = 8 - 4m > 0 \\Rightarrow m < 2$；\n3. 联立两个条件，最终答案是 **$m < 2$ 且 $m \\neq 1$**。\n\n你已经掌握了这道题的推导逻辑！请点击下方按钮进入**【知识点拓展与易错点剖析】**。",
            "ready_for_next_stage": True,
            "detected_error_reason": "审题漏隐含条件",
        }

    # 其他示例题演示 2 轮完成
    if round_num == 1:
        return {
            "reply": "👍 思路找对了！接下来最容易丢分的是**检验隐含条件 / 分类讨论**。\n👉 请试着把最终的数值结果写出来，顺便检查一下有没有增根或漏解？",
            "ready_for_next_stage": False,
            "detected_error_reason": "漏掉分类讨论",
        }
    return {
        "reply": "🎉 **非常棒！核心推导全部打通了！** 请点击下方按钮进入**【知识点拓展与易错点剖析】**，然后接受 3 道变式题的实战检验。",
        "ready_for_next_stage": True,
        "detected_error_reason": "漏掉分类讨论",
    }


def _demo_knowledge_expansion(problem_text: str) -> Dict[str, Any]:
    topic = _detect_demo_topic(problem_text)
    if topic == "quadratic":
        return {
            "core_point": "九年级上 · 一元二次方程 · 根的判别式 Δ 与根的个数",
            "prerequisite_points": [
                "一元二次方程的标准形式 $ax^2+bx+c=0$（核心前提：$a \\neq 0$）",
                "一元一次不等式的解法（注意两边同除以负数时不等号方向改变）",
            ],
            "related_points": [
                "方程“有实数根” → $\\Delta \\ge 0$（含相等和不等两种情况）",
                "韦达定理：$x_1+x_2=-\\frac{b}{a},\\ x_1x_2=\\frac{c}{a}$（常与判别式联考）",
                "二次函数图像与 $x$ 轴交点个数问题（本质与判别式完全相通）",
            ],
            "pitfalls": [
                "【头号大坑】看到“一元二次方程”，直接算 $\\Delta$，忘记写二次项系数 $a \\neq 0$！",
                "【审题文字坑】区分“方程有实数根”与“一元二次方程有实数根”——前者没说“一元二次”，需要分类讨论 $a=0$（退化为一次方程）和 $a\\neq 0$！",
                "【符号坑】代入 $b$ 时漏掉负号，或去括号 $-4(m-1)$ 错写成 $-4m-4$。",
            ],
            "exam_patterns": "中考和月考常考 3 种变形：① 给根的个数反求参数范围；② 结合整数解求最大/最小整数 $m$；③ 隐去“一元二次”四个字考分类讨论。",
        }
    return {
        "core_point": "初中数学核心高频考点（演示模式）",
        "prerequisite_points": ["代数式恒等变形与符号法则", "方程/函数的基本定义与隐含条件"],
        "related_points": ["分类讨论思想", "数形结合思想", "解后验根习惯"],
        "pitfalls": [
            "忽略分母不为 0、二次项系数不为 0、线段长度非负等隐含条件。",
            "去掉绝对值或开平方时只保留正数，漏掉负值情况。",
            "移项或去括号时忘记变号。",
        ],
        "exam_patterns": "常以填空压轴或计算首题出现，单题分值 3~6 分，极易因漏条件丢分。",
    }


def _demo_variants(problem_text: str) -> List[Dict[str, Any]]:
    raw_variants = [
        {
            "id": 1,
            "level": "第 1 关 · 同型换数巩固",
            "question": "已知关于 $x$ 的一元二次方程 $(k-2)x^2 - 4x + 2 = 0$ 有两个不相等的实数根，求实数 $k$ 的取值范围。",
            "hint": "两步走：① 二次项系数 $k-2 \\neq 0$；② $\\Delta = (-4)^2 - 4(k-2)\\cdot 2 > 0$。",
            "answer": "$k < 4$ 且 $k \\neq 2$",
            "analysis": "由 $k-2 \\neq 0$ 得 $k \\neq 2$；由 $\\Delta = 16 - 8(k-2) = 32 - 8k > 0$ 得 $k < 4$。综上：$k < 4$ 且 $k \\neq 2$。",
            "sympy_check": {"type": "equation", "equation": "16 - 8*(k-2) = 0", "var": "k", "roots": ["4"]},
            "demo_keywords": ["k<4", "2"],
        },
        {
            "id": 2,
            "level": "第 2 关 · 条件微变（含相等实根）",
            "question": "已知关于 $x$ 的一元二次方程 $(a+1)x^2 + 2x - 1 = 0$ **有实数根**，求 $a$ 的取值范围。",
            "hint": "注意这次说的是“有实数根”，所以 $\\Delta \\ge 0$（带等号），同时仍要满足 $a+1 \\neq 0$！",
            "answer": "$a \\ge -2$ 且 $a \\neq -1$",
            "analysis": "由一元二次方程定义得 $a \\neq -1$；由 $\\Delta = 2^2 - 4(a+1)(-1) = 4 + 4a + 4 = 4a + 8 \\ge 0$ 得 $a \\ge -2$。综上：$a \\ge -2$ 且 $a \\neq -1$。",
            "sympy_check": {"type": "equation", "equation": "4 + 4*(a+1) = 0", "var": "a", "roots": ["-2"]},
            "demo_keywords": ["-2", "-1"],
        },
        {
            "id": 3,
            "level": "第 3 关 · 中考高频文字陷阱",
            "question": "已知关于 $x$ 的**方程** $(m-1)x^2 - 2x + 1 = 0$ 有实数根，求实数 $m$ 的取值范围。（注意审题：这里没有“一元二次”四个字！）",
            "hint": "必须分类讨论！① 当 $m-1=0$ 即 $m=1$ 时，方程变成 $-2x+1=0$，有实根吗？② 当 $m \\neq 1$ 时再用 $\\Delta \\ge 0$。",
            "answer": "$m \\le 2$",
            "analysis": "① 当 $m=1$ 时，方程化为 $-2x+1=0$，解得 $x=\\frac{1}{2}$，满足有实根！② 当 $m \\neq 1$ 时，$\\Delta = 4 - 4(m-1) = 8-4m \\ge 0 \\Rightarrow m \\le 2$ 且 $m \\neq 1$。合并两种情况：$m \\le 2$！",
            "sympy_check": {"type": "equation", "equation": "8 - 4*m = 0", "var": "m", "roots": ["2"]},
            "demo_keywords": ["m<=2", "m≤2", "小于等于2"],
        },
    ]
    for v in raw_variants:
        v["verification"] = verify_variant_answer(v)
        v["status"] = "pending"
        v["attempts"] = 0
        v["student_answer"] = ""
        v["feedback"] = ""
    return raw_variants


def _demo_summary(session: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "pattern_name": "含参一元二次方程根的个数求参数范围",
        "key_steps": [
            "一审字眼：看清题目是“一元二次方程”（必须 $a\\neq 0$）还是普通“方程”（需分类讨论 $a=0$ 与 $a\\neq 0$）。",
            "二判符号：“两个不等实根”用 $\\Delta > 0$，“有两个实根/有实根”用 $\\Delta \\ge 0$，“无实根”用 $\\Delta < 0$。",
            "三联立检验：准确去括号解不等式，最后把 $a\\neq 0$ 与 $\\Delta$ 范围取交集（或分类取并集）。",
        ],
        "mnemonic": "见到含参二次项，先锁系数不为零；若无“二次”四个字，分类讨论莫偷懒；判别大小看清字，去括变号要复查！",
        "personal_advice": "本次 3 道梯度变式题全部通关！特别是第 3 关的分类讨论陷阱已经识破。系统已将本题收入错题库，半个月后会主动推送给你二次回炉检验！",
        "grade": "九年级上",
        "chapter": "一元二次方程",
        "knowledge_point": "根的判别式 Δ 与根的个数",
        "error_reason": session.get("detected_error_reason") or "审题漏隐含条件",
        "difficulty": "中等",
    }


# =========================================================
# 核心状态机业务方法
# =========================================================


def recognize_image_and_create_session(
    image_bytes: bytes, mime_type: str, image_url: str
) -> Dict[str, Any]:
    """第 1 步：拍照识题 -> 创建 CONFIRM_PROBLEM 会话等待学生核对题干。"""
    if config.is_demo_mode:
        ocr_result = {
            "problem_text": "已知关于 $x$ 的一元二次方程 $(m-1)x^2 - 2x + 1 = 0$ 有两个不相等的实数根，求实数 $m$ 的取值范围。",
            "geometry_description": "",
            "has_figure": False,
            "confidence_note": "⚠️ 当前未配置大模型 API Key（处于演示模式），系统无法真正识别你刚才上传的图片，当前仅显示内置示例题！请点击右上角「⚙️ 设置」填入 API Key 后重新上传即可真实识题。",
            "is_demo_fallback": True,
        }
    else:
        ocr_result = llm_client.recognize_problem_image(image_bytes, mime_type)

    session = db.create_session(
        problem_text=ocr_result.get("problem_text", ""),
        geometry_desc=ocr_result.get("geometry_description", ""),
        image_url=image_url,
        stage="CONFIRM_PROBLEM",
    )
    return {"session": session, "ocr": ocr_result}


def create_text_session(problem_text: str, geometry_desc: str = "") -> Dict[str, Any]:
    """直接输入文字或点击内置示例题创建会话。"""
    session = db.create_session(
        problem_text=problem_text.strip(),
        geometry_desc=geometry_desc.strip(),
        image_url="",
        stage="CONFIRM_PROBLEM",
    )
    return {"session": session}


def confirm_problem_and_start_tutor(
    session_id: str,
    problem_text: str,
    geometry_desc: str = "",
    student_stuck_note: str = "",
) -> Dict[str, Any]:
    """确认题干无误 -> 状态推进至 HEURISTIC_TUTOR，发出第一句苏格拉底启发式提问。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")

    problem_text = problem_text.strip()
    if not problem_text:
        raise ValueError("题目内容不能为空")

    if config.is_demo_mode:
        ai_res = _demo_tutor_opening(problem_text, student_stuck_note)
    else:
        system_prompt = (
            "你是一位极具耐心的中国初中数学名师，采用【苏格拉底启发式教学法】辅导学生。\n"
            "【绝对禁令】：第 1 轮绝对不能直接给出最终答案或完整解题过程！\n"
            "你的任务：\n"
            "1. 简短共情并肯定学生主动思考的态度；\n"
            "2. 帮学生拆解题目里的 1~2 个关键已知条件或隐含条件；\n"
            "3. 只提出【1 个】具体、跳一跳够得着的小思考题，引导学生迈出解题第一步。\n"
            "所有数学公式必须用 $...$ 包裹（不要使用 JSON）。\n"
            "请按以下标签格式输出：\n"
            "<REPLY>\n你的启发式引导内容（Markdown + $LaTeX$）\n</REPLY>\n"
            "<READY>false</READY>\n"
            "<REASON>初步推测学生可能的薄弱点（从：概念/公式混淆、漏掉分类讨论、审题漏隐含条件、辅助线/模型没想到、代数变形/化简卡壳、计算/符号失误 中选一项）</REASON>"
        )
        user_msg = f"题目：{problem_text}"
        if geometry_desc:
            user_msg += f"\n配图描述：{geometry_desc}"
        if student_stuck_note:
            user_msg += f"\n学生自述卡壳点：{student_stuck_note}"
        raw_reply = llm_client.chat_text(system_prompt, [{"role": "user", "content": user_msg}], temperature=0.35)
        ai_res = _parse_tagged_tutor_output(raw_reply)

    messages = [{"role": "assistant", "content": ai_res.get("reply", "")}]
    updated = db.update_session(
        session_id,
        stage="HEURISTIC_TUTOR",
        problem_text=problem_text,
        geometry_desc=geometry_desc,
        student_stuck_note=student_stuck_note,
        tutor_messages=messages,
        heuristic_round=0,
        detected_error_reason=ai_res.get("detected_error_reason", ""),
    )
    return {
        "session": updated,
        "ready_for_next_stage": False,
    }


def send_tutor_reply(
    session_id: str,
    user_message: str,
    request_hint: bool = False,
) -> Dict[str, Any]:
    """启发式讲解多轮互动：根据学生回答逐步引导，直到真正理清思路才允许进入下一阶段。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if session["stage"] != "HEURISTIC_TUTOR":
        raise ValueError(f"当前处于阶段 {session['stage']}，无法继续启发对话")

    messages: List[Dict[str, str]] = list(session["tutor_messages"])
    new_round = int(session["heuristic_round"]) + 1
    actual_user_msg = user_message.strip() or ("老师，我卡住了，能给一点小提示吗？" if request_hint else "")
    if not actual_user_msg:
        raise ValueError("请输入你的思考或回答")

    messages.append({"role": "user", "content": actual_user_msg})

    if config.is_demo_mode:
        ai_res = _demo_tutor_reply(session["problem_text"], new_round, actual_user_msg, request_hint)
    else:
        system_prompt = (
            "你是一位中国初中数学名师，正在用【苏格拉底启发式教学法】一对一讲题。\n"
            f"原题：{session['problem_text']}\n"
            + (f"配图描述：{session['geometry_desc']}\n" if session["geometry_desc"] else "")
            + f"当前是学生第 {new_round} 轮回复。\n"
            "教学规则：\n"
            "1. 先精准点评学生刚才的回答（对的地方明确表扬，错的地方温柔指出错因，绝不敷衍）；\n"
            "2. 如果学生还没推导完最终答案，继续引导下一步（每次只问 1 个清晰问题）；若学生请求提示或说不知道，给阶梯式小提示拆成更小一步；\n"
            "3. 当且仅当学生已经自己得出核心结论（或经过 3~4 轮引导已完整掌握核心步骤）时，给出清晰简洁的规范解答汇总，并在 <READY> 标签里写 true，告知学生可以点击进入【知识点与易错点拓展】；\n"
            "4. 所有公式用 $...$ LaTeX 格式，确保数学推导 100% 严谨无误（不要输出 JSON）。\n"
            "请按以下标签格式输出：\n"
            "<REPLY>\n你的回复内容（Markdown + $LaTeX$）\n</REPLY>\n"
            "<READY>true 或 false</READY>\n"
            "<REASON>从：概念/公式混淆、漏掉分类讨论、审题漏隐含条件、辅助线/模型没想到、代数变形/化简卡壳、计算/符号失误 中选一项</REASON>"
        )
        llm_messages = [{"role": m["role"], "content": m["content"]} for m in messages]
        raw_reply = llm_client.chat_text(system_prompt, llm_messages, temperature=0.3)
        ai_res = _parse_tagged_tutor_output(raw_reply)

    reply_text = str(ai_res.get("reply", ""))
    ready = bool(ai_res.get("ready_for_next_stage", False))
    # 防止第 1 轮太快跳过，除非学生一次性就完整准确答对；也防止超过 5 轮还没结束
    if new_round >= 5 and not ready:
        ready = True

    messages.append({"role": "assistant", "content": reply_text})
    updated = db.update_session(
        session_id,
        tutor_messages=messages,
        heuristic_round=new_round,
        detected_error_reason=ai_res.get("detected_error_reason") or session["detected_error_reason"],
    )
    return {
        "session": updated,
        "ready_for_next_stage": ready,
    }


def enter_knowledge_expand(session_id: str) -> Dict[str, Any]:
    """第 3 步：进入「关联知识点 + 易错点拓展」阶段。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if session["heuristic_round"] < 1:
        raise ValueError("请先至少参与一轮启发式思考，再解锁知识点拓展哦！")

    if session["knowledge_expansion"] and session["stage"] == "KNOWLEDGE_EXPAND":
        return {"session": session}

    if config.is_demo_mode:
        expansion = _demo_knowledge_expansion(session["problem_text"])
    else:
        system_prompt = (
            "你是中国初中数学教研组长。学生刚在启发下搞懂了一道题，现在请你帮他【由点到面】拓展关联知识点与高频易错点。\n"
            f"{_knowledge_catalog_prompt_snippet()}\n\n"
            "严格输出 JSON：\n"
            "{\n"
            '  "core_point": "年级 · 章节 · 核心知识点名称",\n'
            '  "prerequisite_points": ["做对本题必须牢固的前置知识点1（带公式$...$）", "前置知识点2"],\n'
            '  "related_points": ["由本题延伸出的关联考点/姐妹题型1", "关联考点2", "关联考点3"],\n'
            '  "pitfalls": ["易错点1：具体说明学生为什么掉坑、怎么避坑", "易错点2", "易错点3"],\n'
            '  "exam_patterns": "概括期中/期末/中考围绕该考点的常见变形套路（80字以内）"\n'
            "}"
        )
        user_msg = (
            f"原题：{session['problem_text']}\n"
            + (f"配图描述：{session['geometry_desc']}\n" if session["geometry_desc"] else "")
            + f"学生暴露的薄弱点：{session['detected_error_reason'] or '待加强'}"
        )
        expansion = llm_client.chat_json(system_prompt, [{"role": "user", "content": user_msg}])

    updated = db.update_session(
        session_id,
        stage="KNOWLEDGE_EXPAND",
        knowledge_expansion=expansion,
    )
    return {"session": updated}


def enter_variant_practice(session_id: str, count: int = 3) -> Dict[str, Any]:
    """第 4 步：强制生成 2-3 道梯度变式题闯关（并用 SymPy 验算器做自动校验）。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if session["stage"] not in ("KNOWLEDGE_EXPAND", "VARIANT_PRACTICE"):
        raise ValueError("请先完成前面的讲解与知识点拓展阶段")

    if session["variants"] and session["stage"] == "VARIANT_PRACTICE":
        return {"session": session}

    count = max(2, min(3, count))

    if config.is_demo_mode:
        variants = _demo_variants(session["problem_text"])[:count]
    else:
        system_prompt = (
            f"你是中国初中数学命题专家。请你基于原题和考点，设计 {count} 道【由浅入深、梯度递进】的变式练习题，用来强制检验学生是否真正掌握：\n"
            "- 第 1 关（同型换数巩固）：与原题同结构、只换数字/字母，巩固基础流程；\n"
            "- 第 2 关（条件微变）：稍微改动一个条件或问法，检验是否真正理解原理；\n"
            "- 第 3 关（易错陷阱/综合微变）：专门针对原题的易错坑点设陷阱，练就火眼金睛。\n\n"
            "【数学严谨性要求】：你自己必须先在草稿中把每道变式题彻底算对，确保条件无矛盾、答案唯一且完全正确！\n"
            "【篇幅与作答友好要求】：若原题是包含多个小问的综合压轴大题，每道变式题请聚焦其中 1～2 个最核心的小问（避免每关都出 3 个大问导致篇幅过长或 JSON 截断，也方便学生逐关作答）；每题 analysis 简明清晰，控制在 180 字以内。\n"
            "如果某题是纯代数方程/求值题，请附带 sympy_check 字段以便后端 SymPy 符号引擎二次验算。\n"
            "严格输出 JSON：\n"
            "{\n"
            '  "variants": [\n'
            "    {\n"
            '      "id": 1,\n'
            '      "level": "第 1 关 · 同型换数巩固",\n'
            '      "question": "完整题干（公式用 $...$ LaTeX，尽量不依赖新配图即可独立作答）",\n'
            '      "hint": "学生做错时给的一句启发提示（不直接泄露答案）",\n'
            '      "answer": "精准简洁的标准答案（用 $...$ LaTeX）",\n'
            '      "analysis": "清晰的解题步骤解析（用 $...$ LaTeX）",\n'
            '      "sympy_check": null 或 {"type": "equation", "equation": "如 2*x - 6 = 0", "var": "x", "roots": ["3"]} 或 {"type": "expression", "lhs": "表达式1", "rhs": "答案表达式"}\n'
            "    }\n"
            "  ]\n"
            "}"
        )
        user_msg = (
            f"原题：{session['problem_text']}\n"
            f"核心考点：{session['knowledge_expansion'].get('core_point', '')}\n"
            f"易错点：{json.dumps(session['knowledge_expansion'].get('pitfalls', []), ensure_ascii=False)}"
        )
        res = llm_client.chat_json(system_prompt, [{"role": "user", "content": user_msg}], temperature=0.35)
        raw_list = res.get("variants", [])
        if not isinstance(raw_list, list) or len(raw_list) < 2:
            raise ValueError("变式题生成数量不足，请重试")

        variants = []
        for idx, item in enumerate(raw_list[:count], start=1):
            v = {
                "id": idx,
                "level": item.get("level", f"第 {idx} 关 · 变式训练"),
                "question": item.get("question", ""),
                "hint": item.get("hint", "请仔细审题，回顾刚才总结的易错点。"),
                "answer": item.get("answer", ""),
                "analysis": item.get("analysis", ""),
                "sympy_check": item.get("sympy_check"),
                "verification": verify_variant_answer(item),
                "status": "pending",
                "attempts": 0,
                "student_answer": "",
                "feedback": "",
            }
            variants.append(v)

    updated = db.update_session(
        session_id,
        stage="VARIANT_PRACTICE",
        variants=variants,
        current_variant_index=0,
    )
    return {"session": updated}


def submit_variant_answer(
    session_id: str, variant_index: int, student_answer: str
) -> Dict[str, Any]:
    """批改单道变式题：做对解锁下一关；做错则精准反馈要求订正，全部通关才解锁总结！"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if session["stage"] != "VARIANT_PRACTICE":
        raise ValueError("当前不在变式题练习阶段")

    variants: List[Dict[str, Any]] = list(session["variants"])
    if variant_index < 0 or variant_index >= len(variants):
        raise ValueError("变式题序号越界")

    # 强制按顺序闯关：前面未通关不能跳到后面
    for prev_idx in range(variant_index):
        if variants[prev_idx].get("status") != "passed":
            raise ValueError(f"请先通过第 {prev_idx + 1} 关变式题，再挑战第 {variant_index + 1} 关！")

    student_answer = student_answer.strip()
    if not student_answer:
        raise ValueError("请写出你的答案或解题思路再提交哦！")

    v = variants[variant_index]
    attempts = int(v.get("attempts", 0)) + 1

    if config.is_demo_mode:
        ans_clean = student_answer.replace(" ", "").lower()
        if variant_index == 0:
            is_correct = ("k<4" in ans_clean or "小于4" in ans_clean) and (
                "2" in ans_clean and ("!=" in ans_clean or "≠" in ans_clean or "不等于" in ans_clean)
            )
        elif variant_index == 1:
            is_correct = (
                ("a>=-2" in ans_clean or "a≥-2" in ans_clean or "大于等于-2" in ans_clean)
                and ("-1" in ans_clean and ("!=" in ans_clean or "≠" in ans_clean or "不等于" in ans_clean))
            )
        else:
            is_correct = ("m<=2" in ans_clean or "m≤2" in ans_clean or "小于等于2" in ans_clean) and (
                "≠1" not in ans_clean and "!=1" not in ans_clean
            )

        if is_correct:
            feedback = f"🎯 **答对通关！** 你的答案完全精准！\n\n**规范解析核对**：{v['analysis']}"
        else:
            if attempts == 1:
                feedback = f"🤔 **还差一点点哦，别灰心！**\n💡 提示：{v['hint']}\n请你再检查一下条件，重新提交订正答案吧！"
            else:
                feedback = (
                    f"📌 **我们来一起核对一下这道关的关键**：\n{v['analysis']}\n"
                    f"请你看懂后，亲手把正确答案（{v['answer']}）再输入一遍完成订正通关！"
                )
    else:
        sympy_ref = check_equivalence(student_answer, str(v.get("answer", "")))
        sympy_note = (
            f"\n（SymPy 符号验算参考：{sympy_ref.get('detail')}）"
            if sympy_ref.get("verified")
            else ""
        )
        system_prompt = (
            "你是严谨又善于鼓励学生的初中数学老师，正在批改学生的变式题练习。\n"
            "判分标准：\n"
            "1. 核心答案与数学逻辑完全等价即判对（如 $x=\\frac{1}{2}$ 与 $0.5$、$m<2且m\\neq 1$ 与 $m<2, m!=1$ 均算对）；\n"
            "2. 漏条件（如漏 $a\\neq 0$）、漏解、不等号方向错、算错必须判错！\n"
            "3. 若判错：第 1 次做错时给出针对性纠错提示（不直接给死答案，鼓励自己改对）；第 2 次及以上做错时，清晰讲解推导思路，让学生看懂后亲手重新提交订正。\n"
            "严格输出 JSON：\n"
            "{\n"
            '  "is_correct": true或false,\n'
            '  "feedback": "批改点评（Markdown + $LaTeX$）"\n'
            "}"
        )
        user_msg = (
            f"变式题：{v['question']}\n"
            f"标准答案：{v['answer']}\n"
            f"标准解析：{v['analysis']}\n"
            f"这是学生第 {attempts} 次提交。\n"
            f"学生作答：{student_answer}{sympy_note}"
        )
        res = llm_client.chat_json(system_prompt, [{"role": "user", "content": user_msg}])
        is_correct = bool(res.get("is_correct", False))
        feedback = str(res.get("feedback", ""))

    v["attempts"] = attempts
    v["student_answer"] = student_answer
    v["status"] = "passed" if is_correct else "wrong"
    v["feedback"] = feedback
    variants[variant_index] = v

    all_passed = all(item.get("status") == "passed" for item in variants)
    next_index = (
        min(variant_index + 1, len(variants) - 1) if is_correct else variant_index
    )

    updated = db.update_session(
        session_id,
        variants=variants,
        current_variant_index=next_index,
    )
    return {
        "session": updated,
        "is_correct": is_correct,
        "feedback": feedback,
        "all_passed": all_passed,
    }


def enter_summary_and_archive(session_id: str) -> Dict[str, Any]:
    """第 5 & 6 步：强制校验所有变式题已通关 -> 提炼解题套路 -> 自动打标归档至个人错题库！"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")

    if session["stage"] == "COMPLETED" and session["mistake_id"]:
        mistake = db.get_mistake(session["mistake_id"])
        return {"session": session, "mistake": mistake}

    variants = session.get("variants", [])
    if not variants or not all(v.get("status") == "passed" for v in variants):
        raise ValueError("必须先全部通关变式练习题，才能解锁本题总结与错题归档哦！")

    if config.is_demo_mode:
        summary = _demo_summary(session)
    else:
        system_prompt = (
            "你是中国初中数学教学专家。学生刚刚走完了【启发式讲解 → 知识点拓展 → 3道变式题全部通关】的完整闭环。\n"
            "请你帮他提炼本题的【解题套路总结】，并为这道题打上规范的【错题库分类标签】以便后续周期复习。\n"
            f"{_knowledge_catalog_prompt_snippet()}\n\n"
            "严格输出 JSON：\n"
            "{\n"
            '  "pattern_name": "本题对应的经典题型/模型名称（15字以内）",\n'
            '  "key_steps": ["通法步骤1（简明可复用）", "通法步骤2", "通法步骤3"],\n'
            '  "mnemonic": "一句朗朗上口、考场能直接想起来的解题口诀",\n'
            '  "personal_advice": "结合学生今天做题和变式练习的表现，给一句鼓励与针对性复习建议",\n'
            '  "grade": "必须从标准目录的年级中选择，如：九年级上",\n'
            '  "chapter": "对应章节名，如：一元二次方程",\n'
            '  "knowledge_point": "对应知识点名，如：根的判别式 Δ 与根的个数",\n'
            '  "error_reason": "必须从 6 个标准错因标签中选最贴切的一项",\n'
            '  "difficulty": "基础 或 中等 或 拔高"\n'
            "}"
        )
        variant_perf = [
            f"第{v['id']}关({v['level']})：尝试{v['attempts']}次通过"
            for v in variants
        ]
        user_msg = (
            f"原题：{session['problem_text']}\n"
            f"拓展核心考点：{session['knowledge_expansion'].get('core_point', '')}\n"
            f"讲解阶段暴露错因：{session['detected_error_reason']}\n"
            f"变式题表现：{'；'.join(variant_perf)}"
        )
        summary = llm_client.chat_json(system_prompt, [{"role": "user", "content": user_msg}])

    # 自动写入个人错题库，并设置半个月/艾宾浩斯首次复习时间
    next_review_at = compute_initial_next_review()
    # 初始掌握度：变式题全是一次过给 2 星，有返工订正给 1 星
    total_attempts = sum(int(v.get("attempts", 1)) for v in variants)
    initial_mastery = 2 if total_attempts <= len(variants) else 1

    mistake = db.create_mistake(
        {
            "session_id": session_id,
            "problem_text": session["problem_text"],
            "geometry_desc": session["geometry_desc"],
            "image_url": session["image_url"],
            "grade": summary.get("grade", "九年级上"),
            "chapter": summary.get("chapter", "综合专题"),
            "knowledge_point": summary.get("knowledge_point", "初中数学综合"),
            "error_reason": summary.get("error_reason", "概念/公式混淆"),
            "difficulty": summary.get("difficulty", "中等"),
            "solution_template": f"【{summary.get('pattern_name', '解题套路')}】{summary.get('mnemonic', '')}",
            "pitfalls": session.get("knowledge_expansion", {}).get("pitfalls", []),
            "key_steps": summary.get("key_steps", []),
            "mastery_level": initial_mastery,
            "next_review_at": next_review_at,
        }
    )

    updated = db.update_session(
        session_id,
        stage="COMPLETED",
        summary=summary,
        mistake_id=mistake["id"],
    )
    return {"session": updated, "mistake": mistake}
