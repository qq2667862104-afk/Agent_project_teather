"""初中数学 AI 伴学智能体 · 五阶段确定性状态机（v2）。

严格执行《v2 产品需求与架构设计文档》第三章架构：
- 阶段 0（PRE_CHECK -> CONFIRM_PROBLEM）：轻量预审提取题干 + 判图(has_diagram) + 难度(1~3) -> 学生 3 秒核对微调
- 阶段 1（BLUEPRINT 内部路由）：
    * 有图几何/函数题：裁剪原图 + 确认文本 联合送入原生多模态旗舰 BLUEPRINT_MODEL
    * 无图基础题(难度1)：严格前置分流至低价 TUTOR_MODEL + SymPy 验算（绝不烧旗舰模型）
    * 无图进阶题(难度2~3)：纯文本 BLUEPRINT_MODEL + SymPy 验算
    * 产出【隐藏标准解题蓝图 JSON】，物理隔离存于后端数据库，前端与对话模型均不可窥视全貌
- 阶段 2（HEURISTIC_TUTOR）：分步启发循环（按步投喂 + 独立裁判节点 + 3 级梯度提示 + 绝不妥协防泄题）
- 阶段 3（VARIANT_PRACTICE）：强制单道同构微变式验收（红线：仅 1 题，单题 5 分钟闭环；支持文字或拍照提交；SymPy 防幻觉）
- 阶段 4 & 5（COMPLETED）：<=150 字母题口诀卡片 + 细化错因自动归档 + 写入 2→7→21 天动态间隔复习队列
"""

from __future__ import annotations

import copy
import json
import mimetypes
import random
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend import database as db
from backend.config import BLUEPRINT_HARD_MAX_TOKENS, UPLOAD_DIR, config
from backend.knowledge_base import (
    DEMO_BLUEPRINTS,
    ERROR_REASON_NAMES,
    detect_demo_problem,
    knowledge_catalog_snippet,
    normalize_error_reason,
)
from backend.llm_client import LLMError, llm_client, usage_context
from backend.math_verifier import (
    check_equivalence,
    generate_programmatic_variant,
    run_sympy_check,
    verify_variant_answer,
)


# =========================================================
# 防泄题检测 & 工具函数
# =========================================================

_ANSWER_BEGGING_RE = re.compile(
    r"(直接告诉我答案|直接给答案|直接说答案|别问了.*答案|告诉我最终答案|把答案发我|"
    r"直接写答案|不想想了.*答案|给我完整解答|直接出答案|快告诉我答案|别引导了|直接说结果)",
    re.IGNORECASE,
)

# 固定系统提示前缀（置于 Prompt 最前端，最大化命中厂商 Context Caching 折扣）
_BLUEPRINT_SYS_PREFIX = (
    "你是中国重点中学初中数学教研组长。你的任务是为一道初中数学题生成【隐藏标准解题蓝图 JSON】。\n"
    "该蓝图仅供后端状态机内部调度，严禁面向学生展示。\n"
    "设计要求：\n"
    "1. 将解题拆分为 2~4 个清晰递进的思考步骤（简单题 2 步，中档 3 步，压轴 3~4 步），保证学生 5 分钟内走完；\n"
    "2. 【聚焦学生卡壳点】：如果学生明确说明卡在某一小问（例如“第(3)问没思路”“第2问不会”），请把前面已会小问的简明结论放进 prereq_recap 供 3 秒核对，并将全部 2~4 个 steps 聚焦在学生卡壳的那一小问上，不要强迫重算前面小问！\n"
    "3. 每一步必须提供 3 级梯度提示：hints[0]=方向提示（绝不剧透公式/数字）、hints[1]=涉及定理/模型、hints[2]=关键第一步（仍留最后计算给学生）；\n"
    "4. 【低阻力点选思维卡片】：每一步必须提供 3~4 个 options（1 个正确关键思路/结论 + 2~3 个初中生最易踩坑的典型干扰项，每项 <=32 字，公式用 $...$），学生草稿算完可直接点选，零公式输入阻力；\n"
    "5. key_point 精准写明本步验收所需的最小关键思路或等式，供独立裁判节点判定；\n"
    "6. summary_card 严格控制在 120~150 字以内，条理清晰：母题模型/口诀 + 核心易错点 + 关联知识点；\n"
    "7. 纯代数方程/不等式/求值题必须提供 sympy_check 供后端 SymPy 验算，杜绝算术幻觉。\n\n"
    + knowledge_catalog_snippet()
    + "\n\n严格输出 JSON 结构：\n"
    "{\n"
    '  "prereq_recap": "若学生跳过前置小问直攻后面某问，用1句话写出前置小问已知结论供核对；否则为空串",\n'
    '  "final_answer": "简洁精准的最终答案（$...$ LaTeX）",\n'
    '  "steps": [\n'
    "    {\n"
    '      "goal": "本步核心目标（15字内）",\n'
    '      "question": "给学生的本步启发问题（只推进1个思考点，绝不泄露答案，公式用$...$）",\n'
    '      "hints": ["1级方向提示", "2级定理/模型提示", "3级关键第一步提示"],\n'
    '      "key_point": "本步过关的关键思路或式子（仅裁判可见）",\n'
    '      "options": [\n'
    '        {"label": "本步正确的思路或式子（$...$，简明）", "is_correct": true, "error_reason": ""},\n'
    '        {"label": "典型错解干扰项1（$...$）", "is_correct": false, "error_reason": "标准错因标签"},\n'
    '        {"label": "典型错解干扰项2（$...$）", "is_correct": false, "error_reason": "标准错因标签"}\n'
    "      ]\n"
    "    }\n"
    "  ],\n"
    '  "sympy_check": null 或 {"type":"equation","equation":"...","var":"x","roots":["..."]} 或 {"type":"inequality","expr":"...","var":"m","op":">","bound":"2"} 或 {"type":"expression","lhs":"...","rhs":"..."},\n'
    '  "knowledge": {"grade":"九年级上","chapter":"章节名","knowledge_point":"标准知识点名"},\n'
    '  "mother_model": "一句考场母题口诀（20字以内）",\n'
    '  "summary_card": "150字以内的母题套路总结卡片（含口诀、易错点、关联点）",\n'
    '  "pitfalls": ["易错点1", "易错点2"],\n'
    '  "error_reason": "从标准错因标签中选最常见的一项"\n'
    "}"
)

_JUDGE_SYS_PREFIX = (
    "你是初中数学【独立裁判节点】。你只负责严格判定学生在【当前这一步】是否答出了关键思路，输出结构化 JSON，不要给长篇讲解。\n"
    "判定规则：\n"
    "1. 数学等价即判 passed=true：完全宽容语音口述大白话、手写草稿识图文本与简写形式（例如“a等于1 b等于负2”“x平方减2x减3”“二分之三”“m!=1”与标准公式均等价）；\n"
    "2. 如果学生漏掉关键条件、符号算错、胡乱猜、说“不会/不知道”、或索要答案，必须判 passed=false；\n"
    "3. 若 passed=false，给出本步最贴切的错因（只能从："
    + "、".join(ERROR_REASON_NAMES)
    + " 中选一项，若只是不会则留空字符串），并建议下一步提示梯度 hint_level（1/2/3）。\n"
    "严格输出 JSON：\n"
    '{"passed": true或false, "error_reason": "标准错因或空串", "hint_level": 1或2或3, "diagnosis": "一句话精准指出对在哪里或卡在哪里（35字内）"}'
)

_DIALOGUE_SYS_PREFIX = (
    "你是一位极具耐心、严守启发式教学底线的初中数学私教。\n"
    "【绝对红线】：\n"
    "1. 严禁直接输出完整解答过程或最终答案！哪怕学生说“我不会，直接告诉我答案吧”，也绝不妥协；\n"
    "2. 每次只围绕【当前步骤】推进 1 个思考点，回复精炼亲切（120 字以内），所有数学符号用 $...$ 包裹；\n"
    "3. 只能使用后端本轮投喂给你的提示内容，不得自行剧透后续步骤。"
)


def _is_begging_for_answer(text: str) -> bool:
    return bool(_ANSWER_BEGGING_RE.search(text or ""))


def _normalize_for_match(text: str) -> str:
    s = (text or "").lower().replace(" ", "").replace("$", "")
    s = s.replace("\\neq", "!=").replace("\\ne", "!=").replace("\\le", "<=").replace("\\ge", ">=").replace("\\pm", "±")
    s = s.replace("≠", "!=").replace("≤", "<=").replace("≥", ">=").replace("−", "-").replace("–", "-")
    s = s.replace("（", "(").replace("）", ")").replace("²", "^2").replace("，", ",")
    return s


def _demo_match_accept(answer: str, accept_groups: List[List[str]]) -> bool:
    norm = _normalize_for_match(answer)
    if not norm:
        return False
    for group in accept_groups:
        if not any(_normalize_for_match(tok) in norm for tok in group):
            return False
    return True


def _load_image_from_url(image_url: str) -> Optional[Tuple[bytes, str]]:
    if not image_url or not image_url.startswith("/uploads/"):
        return None
    fname = Path(image_url).name
    path = UPLOAD_DIR / fname
    if not path.exists():
        return None
    mime, _ = mimetypes.guess_type(str(path))
    return path.read_bytes(), (mime or "image/jpeg")


def _check_student_seat(student_id: str) -> Dict[str, Any]:
    """校验学生席位有效性与月度题量上限（防共享账号薅羊毛，锁死单客 API 成本上限）。"""
    student = db.get_student(student_id)
    if not student:
        students = db.list_students()
        if not students:
            db.ensure_default_tenant()
            students = db.list_students()
        student = students[0]

    expire_at = (student.get("expire_at") or "").strip()
    if expire_at:
        try:
            exp_date = datetime.fromisoformat(expire_at[:10]).date()
            if db.effective_now().date() > exp_date:
                raise ValueError(f"学生席位「{student['name']}」已于 {expire_at[:10]} 到期，请联系老师续费后继续使用。")
        except ValueError as exc:
            if "已于" in str(exc):
                raise

    quota = int(student.get("monthly_quota") or config.default_monthly_quota)
    used = db.count_sessions_this_month(student["id"])
    if used >= quota:
        raise ValueError(
            f"学生「{student['name']}」本月伴学额度已用完（{used}/{quota} 题）。"
            "为保障服务质量，请联系老师调整席位额度。"
        )
    return student


def _clamp_summary_card(text: str, max_len: int = 150) -> str:
    cleaned = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip("，、；：") + "…"


def _calc_independent_rate(step_log: List[Dict[str, Any]], variant_attempts: int = 1) -> float:
    if not step_log:
        return 0.5
    scores: List[float] = []
    for item in step_log:
        if item.get("independent"):
            scores.append(1.0)
        else:
            hints = int(item.get("hints_used", 1))
            scores.append(max(0.15, 1.0 - 0.25 * hints))
    # 变式题一次通过加分
    v_score = 1.0 if variant_attempts <= 1 else (0.6 if variant_attempts == 2 else 0.3)
    scores.append(v_score)
    return round(sum(scores) / len(scores), 3)


def sanitize_session_for_client(session: Dict[str, Any]) -> Dict[str, Any]:
    """物理隔离核心：严禁将完整隐藏蓝图（blueprint）下发到客户端！"""
    bp = session.get("blueprint") or {}
    steps = bp.get("steps") or []
    cur = int(session.get("current_step") or 0)
    stage = session.get("stage", "CONFIRM_PROBLEM")

    elapsed_sec = 0
    try:
        start_dt = datetime.fromisoformat(session.get("started_at") or session["created_at"])
        end_dt = datetime.fromisoformat(session["finished_at"]) if session.get("finished_at") else datetime.now()
        elapsed_sec = max(0, int((end_dt - start_dt).total_seconds()))
    except Exception:
        pass

    public = {k: v for k, v in session.items() if k != "blueprint"}
    public["total_steps"] = len(steps)
    public["current_step_goal"] = steps[cur]["goal"] if 0 <= cur < len(steps) else ""
    # 只下发当前步骤的点选思维卡片（彻底剥离 is_correct 与 error_reason，物理防扒包泄题！）
    raw_opts = steps[cur].get("options", []) if 0 <= cur < len(steps) else []
    public["current_step_options"] = [
        {"id": str(o.get("id") or ""), "label": str(o.get("label") or "")}
        for o in raw_opts
        if isinstance(o, dict) and o.get("label")
    ]
    public["all_steps_passed"] = len(steps) > 0 and cur >= len(steps)
    public["sympy_verification"] = bp.get("sympy_verification") or {}
    public["elapsed_seconds"] = elapsed_sec
    public["target_seconds"] = config.single_problem_minutes * 60

    # 变式题在学生通过之前隐藏标准答案和解析，防止前端扒包泄题
    variant = copy.deepcopy(session.get("variant") or {})
    if variant and variant.get("status") != "passed" and int(variant.get("attempts", 0)) < 2:
        variant.pop("answer", None)
        variant.pop("analysis", None)
        variant.pop("demo_accept", None)
    elif variant:
        variant.pop("demo_accept", None)
    public["variant"] = variant

    # 仅在全部完成后展示最终标准答案
    if stage == "COMPLETED":
        public["final_answer"] = bp.get("final_answer", "")
    return public


# =========================================================
# 阶段 0：拍照框选 + 轻量预审（PRE_CHECK_MODEL）
# =========================================================


def precheck_image_and_create_session(
    student_id: str,
    image_bytes: bytes,
    mime_type: str,
    image_url: str,
) -> Dict[str, Any]:
    """阶段 0：接收前端框选裁剪后的单道题图片 -> 轻量预审提取题干/判图/难度 -> 等待学生二次确认。"""
    student = _check_student_seat(student_id)
    if config.is_demo_mode:
        precheck = {
            "problem_text": "已知关于 $x$ 的一元二次方程 $(m-1)x^2 - 2x + 1 = 0$ 有两个不相等的实数根，求实数 $m$ 的取值范围。",
            "has_diagram": False,
            "diagram_brief": "",
            "difficulty": 2,
            "note": "⚠️ 当前未配置大模型 API Key（处于演示模式），无法真实识别上传图片，已加载示例题干供体验。点右上角「⚙️ 设置」填入 Key 即可解锁真实识题！",
            "is_demo_fallback": True,
        }
    else:
        with usage_context(student_id=student["id"]):
            precheck = llm_client.precheck_image(image_bytes, mime_type)
            precheck["is_demo_fallback"] = False

    session = db.create_session(
        {
            "student_id": student["id"],
            "teacher_id": student["teacher_id"],
            "stage": "CONFIRM_PROBLEM",
            "problem_text": precheck["problem_text"],
            "image_url": image_url,
            "has_diagram": bool(precheck["has_diagram"]),
            "difficulty": int(precheck["difficulty"]),
            "precheck_note": precheck["note"],
        }
    )
    return {"session": sanitize_session_for_client(session), "precheck": precheck}


def create_text_session(
    student_id: str,
    problem_text: str,
    has_diagram: bool = False,
    difficulty: int = 2,
) -> Dict[str, Any]:
    """文字输入或点击内置示例题创建会话（进入二次确认页）。"""
    student = _check_student_seat(student_id)
    session = db.create_session(
        {
            "student_id": student["id"],
            "teacher_id": student["teacher_id"],
            "stage": "CONFIRM_PROBLEM",
            "problem_text": problem_text.strip(),
            "image_url": "",
            "has_diagram": bool(has_diagram),
            "difficulty": max(1, min(3, int(difficulty))),
            "precheck_note": "请快速核对题干中的数字与符号，确认后即刻开始分步启发引导。",
        }
    )
    return {"session": sanitize_session_for_client(session)}


# =========================================================
# 阶段 1：蓝图路由（隐藏标准解题蓝图 + 两段式漏斗 + SymPy 验算）
# =========================================================


def _normalize_step_options(raw_options: Any) -> List[Dict[str, Any]]:
    """规范化并随机打乱本步的点选思维卡片（避免正确答案永远排在 A）。"""
    if not isinstance(raw_options, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    for o in raw_options[:4]:
        if not isinstance(o, dict):
            continue
        label = str(o.get("label") or "").strip()
        if not label:
            continue
        cleaned.append(
            {
                "label": label,
                "is_correct": bool(o.get("is_correct", False)),
                "error_reason": normalize_error_reason(str(o.get("error_reason") or "")) if not o.get("is_correct") and o.get("error_reason") else "",
            }
        )
    if len(cleaned) < 2 or not any(o["is_correct"] for o in cleaned):
        return []
    random.shuffle(cleaned)
    letters = ("A", "B", "C", "D")
    for idx, opt in enumerate(cleaned):
        opt["id"] = letters[idx]
    return cleaned


def _build_hidden_blueprint(
    session: Dict[str, Any],
    problem_text: str,
    has_diagram: bool,
    difficulty: int,
    student_stuck_note: str = "",
) -> Tuple[str, Dict[str, Any]]:
    """根据 has_diagram、difficulty 与学生卡壳起点选择最优路由，生成隐藏解题蓝图。"""
    if config.is_demo_mode:
        key = detect_demo_problem(problem_text)
        bp = copy.deepcopy(DEMO_BLUEPRINTS[key])
        bp["sympy_verification"] = {"status": "passed", "note": "演示模式教研蓝图已校验"}
        return "demo", bp

    image_payload = _load_image_from_url(session.get("image_url", "")) if has_diagram else None
    stuck_clause = (
        f"\n【学生自述卡壳点】：{student_stuck_note.strip()}\n"
        "请务必尊重学生起点：若他明确表示卡在后面的某一小问（如第(2)问或第(3)问），"
        "请将前面小问的简明结论写入 prereq_recap，并把所有 steps 聚焦在学生卡壳的那一小问上！"
        if student_stuck_note.strip()
        else ""
    )

    if has_diagram and image_payload is not None:
        # 红线：带图题必须「原图 + 确认后的精准题干」联合送入原生多模态旗舰 BLUEPRINT_MODEL
        route = "multimodal_blueprint"
        slot = "blueprint"
        max_tokens = BLUEPRINT_HARD_MAX_TOKENS if difficulty >= 3 else config.slot("blueprint").max_tokens
        user_msg = (
            f"【已由学生核对的精准题干】\n{problem_text}\n\n"
            f"难度评级：{difficulty}/3。{stuck_clause}\n"
            "请结合上方原图中的几何拓扑位置关系与题干文字深度推演，生成含每步点选思维卡片(options)的隐藏解题蓝图 JSON。"
        )
        bp = llm_client.chat_json(
            slot=slot,
            system_prompt=_BLUEPRINT_SYS_PREFIX,
            messages=[{"role": "user", "content": user_msg}],
            temperature=0.15,
            max_tokens=max_tokens,
            image=image_payload,
        )
    else:
        # 无图代数题：严格前置分流（难度 1 走低价 TUTOR_MODEL，难度 2~3 走 BLUEPRINT_MODEL）+ SymPy 验算
        if difficulty <= 1:
            route = "algebra_fast_sympy"
            slot = "tutor"
            max_tokens = min(3200, max(2000, config.slot("tutor").max_tokens))
        else:
            route = "algebra_deep_sympy"
            slot = "blueprint"
            max_tokens = BLUEPRINT_HARD_MAX_TOKENS if difficulty >= 3 else config.slot("blueprint").max_tokens

        user_msg = (
            f"【已由学生核对的无图代数题】\n{problem_text}\n\n"
            f"难度评级：{difficulty}/3。{stuck_clause}\n"
            "请纯文本严谨推导，务必附带 sympy_check 与每步点选思维卡片(options)，生成隐藏解题蓝图 JSON。"
        )
        bp = llm_client.chat_json(
            slot=slot,
            system_prompt=_BLUEPRINT_SYS_PREFIX,
            messages=[{"role": "user", "content": user_msg}],
            temperature=0.15,
            max_tokens=max_tokens,
        )

    # 规范化蓝图步骤结构
    raw_steps = bp.get("steps") or []
    clean_steps: List[Dict[str, Any]] = []
    for idx, st in enumerate(raw_steps[:4], start=1):
        if not isinstance(st, dict):
            continue
        hints = [str(h).strip() for h in (st.get("hints") or []) if str(h).strip()]
        while len(hints) < 3:
            hints.append(hints[-1] if hints else "再仔细读一遍已知条件，找出关键等量关系。")
        clean_steps.append(
            {
                "goal": str(st.get("goal") or f"第 {idx} 步关键思路").strip(),
                "question": str(st.get("question") or "请先分析题目里的关键条件，写出这一步的思路。").strip(),
                "hints": hints[:3],
                "key_point": str(st.get("key_point") or st.get("goal") or "").strip(),
                "options": _normalize_step_options(st.get("options")),
            }
        )
    if not clean_steps:
        clean_steps = [
            {
                "goal": "分析关键条件并列式求解",
                "question": "先找出题目中的关键已知条件和隐含限制，试着迈出第一步！",
                "hints": [
                    "先圈出题目里的已知量、未知量以及隐含条件。",
                    "联想对应的数学公式或定理，列出关系式。",
                    "把已知数字代入核心公式，试着化简计算第一步。",
                ],
                "key_point": str(bp.get("final_answer") or "得出正确结论"),
            }
        ]
    bp["steps"] = clean_steps

    # 无图代数题运行 SymPy 验算；若 SymPy 提示计算冲突，立即用 SymPy 结果自我纠错一次
    verification = run_sympy_check(bp.get("sympy_check"))
    if not has_diagram and verification.get("status") == "warning":
        fix_msg = (
            f"后端 SymPy 符号验算发现你刚才的蓝图可能存在算术偏差：{verification.get('note')}。\n"
            f"原题：{problem_text}\n原蓝图：{json.dumps(bp, ensure_ascii=False)[:3000]}\n"
            "请以 SymPy 的精确计算结果为准，修正 final_answer、steps 和 sympy_check，重新输出完整 JSON。"
        )
        try:
            bp2 = llm_client.chat_json(
                slot="blueprint" if difficulty >= 2 else "tutor",
                system_prompt=_BLUEPRINT_SYS_PREFIX,
                messages=[{"role": "user", "content": fix_msg}],
                temperature=0.1,
                max_tokens=max_tokens,
            )
            if bp2.get("steps"):
                bp = bp2
                verification = run_sympy_check(bp.get("sympy_check"))
        except LLMError:
            pass

    bp["sympy_verification"] = verification
    bp["error_reason"] = normalize_error_reason(str(bp.get("error_reason") or ""))
    bp["summary_card"] = _clamp_summary_card(str(bp.get("summary_card") or ""), 150)
    return route, bp


def confirm_problem_and_start_tutor(
    session_id: str,
    confirmed_text: str,
    has_diagram: Optional[bool] = None,
    difficulty: Optional[int] = None,
    student_stuck_note: str = "",
) -> Dict[str, Any]:
    """学生确认题干 -> 阶段 1 生成隐藏蓝图 -> 仅投喂第 1 步启发问题进入阶段 2。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    text = confirmed_text.strip()
    if not text:
        raise ValueError("题目内容不能为空")

    use_diagram = session["has_diagram"] if has_diagram is None else bool(has_diagram)
    use_diff = session["difficulty"] if difficulty is None else max(1, min(3, int(difficulty)))

    with usage_context(student_id=session["student_id"], session_id=session_id):
        route, blueprint = _build_hidden_blueprint(session, text, use_diagram, use_diff, student_stuck_note)

    step0 = blueprint["steps"][0]
    recap = str(blueprint.get("prereq_recap") or "").strip()
    if student_stuck_note.strip():
        prefix = f"看到你提到「{student_stuck_note.strip()}」，咱们直接聚焦这个卡壳点，拆成 {len(blueprint['steps'])} 小步来攻克！\n\n"
    else:
        prefix = f"好题！咱们把这道题拆成 {len(blueprint['steps'])} 小步，5 分钟内彻底吃透。\n\n"
    if recap:
        prefix += f"📌 **前置结论速核**：{recap}\n\n"
    opening = f"{prefix}**【第 1/{len(blueprint['steps'])} 步 · {step0['goal']}】**\n{step0['question']}"

    updated = db.update_session(
        session_id,
        stage="HEURISTIC_TUTOR",
        problem_text=text,
        has_diagram=use_diagram,
        difficulty=use_diff,
        route=route,
        blueprint=blueprint,
        current_step=0,
        hint_level=0,
        step_attempts=0,
        step_log=[],
        messages=[{"role": "assistant", "content": opening, "step": 0, "hint_level": 0}],
        detected_error_reason=blueprint.get("error_reason", ""),
        started_at=db.now_iso(),
    )
    return {"session": sanitize_session_for_client(updated)}


# =========================================================
# 阶段 2：分步启发循环（按步投喂 + 独立裁判 + 3 级梯度提示）
# =========================================================


def _judge_step(
    problem_text: str,
    step: Dict[str, Any],
    student_message: str,
    current_hint_level: int,
    request_hint: bool,
) -> Dict[str, Any]:
    """独立裁判节点：输出 {"passed": bool, "error_reason": str, "hint_level": 1|2|3, "diagnosis": str}。"""
    if request_hint or _is_begging_for_answer(student_message):
        next_lv = min(3, current_hint_level + 1)
        return {
            "passed": False,
            "error_reason": "",
            "hint_level": next_lv,
            "diagnosis": "学生请求提示或想直接要答案，不泄题，升级阶梯提示。",
        }

    if config.is_demo_mode:
        accept = step.get("accept") or []
        passed = _demo_match_accept(student_message, accept) if accept else len(student_message.strip()) >= 2
        return {
            "passed": passed,
            "error_reason": "" if passed else "审题漏隐含条件",
            "hint_level": current_hint_level if passed else min(3, current_hint_level + 1),
            "diagnosis": "关键思路准确！" if passed else "还缺少本步的核心条件或数值，给下一级提示引导。",
        }

    sympy_ref = check_equivalence(student_message, str(step.get("key_point", "")))
    sympy_note = f"\nSymPy 等价性参考：{sympy_ref['detail']}" if sympy_ref.get("verified") else ""
    user_prompt = (
        f"原题：{problem_text}\n"
        f"当前步骤目标：{step['goal']}\n"
        f"本步提问：{step['question']}\n"
        f"本步过关标准（key_point）：{step['key_point']}\n"
        f"当前已给提示等级：{current_hint_level}/3\n"
        f"学生本轮回复：{student_message}{sympy_note}"
    )
    res = llm_client.chat_json(
        slot="tutor",
        system_prompt=_JUDGE_SYS_PREFIX,
        messages=[{"role": "user", "content": user_prompt}],
        temperature=0.1,
        max_tokens=300,
    )
    passed = bool(res.get("passed", False))
    raw_lv = int(res.get("hint_level") or (current_hint_level + 1))
    next_lv = max(1, min(3, max(current_hint_level + 1, raw_lv))) if not passed else current_hint_level
    raw_reason = str(res.get("error_reason") or "").strip()
    return {
        "passed": passed,
        "error_reason": normalize_error_reason(raw_reason) if raw_reason else "",
        "hint_level": next_lv,
        "diagnosis": str(res.get("diagnosis") or "").strip(),
    }


def _render_isolated_dialogue(
    problem_text: str,
    steps: List[Dict[str, Any]],
    step_idx: int,
    passed: bool,
    force_advance: bool,
    begging: bool,
    hint_level: int,
    diagnosis: str,
    student_message: str,
) -> str:
    """物理隔离对话节点：每次只拿到【当前这一步】的目标和当前等级的 1 条提示，绝不传入完整蓝图！"""
    total = len(steps)
    cur_step = steps[step_idx]
    next_step = steps[step_idx + 1] if step_idx + 1 < total else None

    if config.is_demo_mode:
        if begging:
            hint = cur_step["hints"][max(0, min(2, hint_level - 1))]
            return (
                f"🛡️ 直接看答案可就白练啦！我陪你一起想出来，绝不让你一个人卡死。\n\n"
                f"💡 **第 {hint_level}/3 级提示**：{hint}\n"
                f"👉 顺着这条线索再试一下这一小步！"
            )
        if passed:
            if next_step:
                return (
                    f"👍 **第 {step_idx + 1} 步过关！**（关键点：{cur_step['key_point']}）\n\n"
                    f"**【第 {step_idx + 2}/{total} 步 · {next_step['goal']}】**\n{next_step['question']}"
                )
            return (
                f"🎉 **全部 {total} 步思路全部打通！**（最后一步：{cur_step['key_point']}）\n\n"
                "趁热打铁，点击下方按钮完成 **1 道同构微变式验收**，5 分钟内彻底拿下这类题！"
            )
        if force_advance:
            if next_step:
                return (
                    f"没关系，这一小步的关键是：**{cur_step['key_point']}**（先记在心里，等会儿变式题里你就能自己用出来！）。\n\n"
                    f"我们进入 **【第 {step_idx + 2}/{total} 步 · {next_step['goal']}】**：\n{next_step['question']}"
                )
            return (
                f"这一步的关键结论是：**{cur_step['key_point']}**。\n"
                "整道题的脉络已经串起来啦！现在做 **1 道微变式题**当场验收一下吧！"
            )
        hint = cur_step["hints"][max(0, min(2, hint_level - 1))]
        return f"🤔 差一点点！（{diagnosis}）\n\n💡 **第 {hint_level}/3 级提示**：{hint}\n👉 再试一次看看？"

    # 真实模型调用：严格按步投喂，绝不传入完整 blueprint 或未解锁步骤
    if begging:
        hint = cur_step["hints"][max(0, min(2, hint_level - 1))]
        task_note = (
            f"学生刚才试图直接索要答案：「{student_message}」。\n"
            f"请你温柔坚定地拒绝直接给答案，并只给出下面这条【第 {hint_level}/3 级提示】：\n{hint}\n"
            f"最后鼓励学生回答本步问题：{cur_step['question']}"
        )
    elif passed and next_step:
        task_note = (
            f"学生刚才的回复「{student_message}」已经答对了第 {step_idx + 1} 步（关键点：{cur_step['key_point']}）。\n"
            f"1. 简短表扬并确认这一步结论；\n"
            f"2. 自然引出【第 {step_idx + 2}/{total} 步 · {next_step['goal']}】，只提出下面这 1 个问题：\n{next_step['question']}"
        )
    elif passed and not next_step:
        task_note = (
            f"学生刚才的回复「{student_message}」答对了最后一步（关键点：{cur_step['key_point']}），整道题所有步骤已全部通关！\n"
            "请简短表扬学生独立想出解法，点明核心结论，并提醒他点击下方按钮完成【1 道同构微变式验收】。"
        )
    elif force_advance and next_step:
        task_note = (
            f"学生在当前步骤已用完 3 级提示，为控制单题 5 分钟节奏，请你温和点破本步这 1 个关键点（{cur_step['key_point']}），"
            f"然后立即切入【第 {step_idx + 2}/{total} 步 · {next_step['goal']}】，只提问：\n{next_step['question']}"
        )
    elif force_advance and not next_step:
        task_note = (
            f"学生在最后一步已用完提示，请温和点破最后这一步（{cur_step['key_point']}），"
            "并鼓励他马上去做【1 道同构微变式验收】亲手把思路练熟。"
        )
    else:
        hint = cur_step["hints"][max(0, min(2, hint_level - 1))]
        task_note = (
            f"当前位于【第 {step_idx + 1}/{total} 步 · {cur_step['goal']}】。\n"
            f"学生回复：「{student_message}」\n"
            f"裁判诊断：{diagnosis}\n"
            f"请简短回应学生错在哪/漏在哪，然后只投喂这条【第 {hint_level}/3 级提示】：\n{hint}\n"
            "严禁透露答案或后续步骤，引导学生再试一次。"
        )

    return llm_client.chat_text(
        slot="tutor",
        system_prompt=_DIALOGUE_SYS_PREFIX,
        messages=[{"role": "user", "content": f"原题：{problem_text}\n\n【本轮教学指令】\n{task_note}"}],
        temperature=0.35,
        max_tokens=450,
    )


def send_tutor_reply(
    session_id: str,
    user_message: str = "",
    request_hint: bool = False,
    selected_option_id: str = "",
    image_url: str = "",
) -> Dict[str, Any]:
    """阶段 2 单轮交互：支持点选思维卡片 / 文字语音口述 / 拍草稿纸 -> 防泄题守卫 -> 独立裁判 -> 隔离对话。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if session["stage"] != "HEURISTIC_TUTOR":
        raise ValueError(f"当前处于阶段 {session['stage']}，无法继续启发对话")

    bp = session.get("blueprint") or {}
    steps: List[Dict[str, Any]] = bp.get("steps") or []
    cur = int(session.get("current_step") or 0)
    if cur >= len(steps):
        return {"session": sanitize_session_for_client(session), "judge": {"passed": True}, "all_steps_passed": True}

    cur_step = steps[cur]
    chosen_opt: Optional[Dict[str, Any]] = None
    if selected_option_id:
        for o in cur_step.get("options") or []:
            if str(o.get("id", "")).upper() == selected_option_id.strip().upper():
                chosen_opt = o
                break
        if not chosen_opt:
            raise ValueError("所选思维卡片无效，请重新选择或直接输入思考")
        actual_msg = f"【选择 {chosen_opt['id']}】{chosen_opt['label']}"
    else:
        actual_msg = user_message.strip() or ("老师，我卡住了，能给一点提示吗？" if request_hint else "")
    if not actual_msg:
        raise ValueError("请点选上方思维卡片、说话/输入你的思考，或点击「给提示」")

    hint_level = int(session.get("hint_level") or 0)
    attempts = int(session.get("step_attempts") or 0)
    begging = (not chosen_opt) and _is_begging_for_answer(actual_msg)
    leak_blocked = int(session.get("leak_blocked_count") or 0) + (1 if begging else 0)

    messages = list(session.get("messages") or [])
    user_entry: Dict[str, Any] = {"role": "user", "content": actual_msg, "step": cur}
    if image_url:
        user_entry["image_url"] = image_url
    messages.append(user_entry)

    with usage_context(student_id=session["student_id"], session_id=session_id):
        if chosen_opt is not None:
            is_right = bool(chosen_opt.get("is_correct", False))
            judge = {
                "passed": is_right,
                "error_reason": "" if is_right else (chosen_opt.get("error_reason") or "概念混淆"),
                "hint_level": hint_level if is_right else min(3, hint_level + 1),
                "diagnosis": "思路卡片选择完全正确！" if is_right else f"选到了典型易错陷阱（{chosen_opt.get('error_reason') or '思路偏差'}），再核对一下关键条件。",
            }
        else:
            judge = _judge_step(session["problem_text"], cur_step, actual_msg, hint_level, request_hint)

        passed = bool(judge["passed"])
        new_attempts = attempts + 1
        new_hint_level = int(judge["hint_level"])
        # 若已给到第 3 级提示且再次尝试仍未答出，由状态机点破当前这一小步并推进，避免死循环超时
        force_advance = (not passed) and (not begging) and (not request_hint) and hint_level >= 3 and new_attempts >= 4

        reply_text = _render_isolated_dialogue(
            problem_text=session["problem_text"],
            steps=steps,
            step_idx=cur,
            passed=passed,
            force_advance=force_advance,
            begging=begging,
            hint_level=new_hint_level,
            diagnosis=judge.get("diagnosis", ""),
            student_message=actual_msg,
        )

    step_log = list(session.get("step_log") or [])
    next_step_idx = cur
    next_hint_level = new_hint_level
    next_attempts = new_attempts

    if passed or force_advance:
        step_log.append(
            {
                "step": cur + 1,
                "goal": cur_step["goal"],
                "passed": passed,
                "independent": passed and hint_level == 0 and attempts == 0,
                "hints_used": hint_level,
                "attempts": new_attempts,
            }
        )
        next_step_idx = cur + 1
        next_hint_level = 0
        next_attempts = 0

    detected_reason = judge.get("error_reason") or session.get("detected_error_reason") or bp.get("error_reason", "")
    messages.append(
        {
            "role": "assistant",
            "content": reply_text,
            "step": cur,
            "hint_level": new_hint_level if not (passed or force_advance) else 0,
            "leak_blocked": begging,
        }
    )

    updated = db.update_session(
        session_id,
        current_step=next_step_idx,
        hint_level=next_hint_level,
        step_attempts=next_attempts,
        step_log=step_log,
        messages=messages,
        detected_error_reason=detected_reason,
        leak_blocked_count=leak_blocked,
    )
    return {
        "session": sanitize_session_for_client(updated),
        "judge": {
            "passed": passed,
            "hint_level": new_hint_level,
            "leak_blocked": begging,
            "advanced": passed or force_advance,
        },
        "all_steps_passed": next_step_idx >= len(steps),
    }


def send_tutor_photo(
    session_id: str,
    image_bytes: bytes,
    mime_type: str,
    image_url: str,
) -> Dict[str, Any]:
    """阶段 2 拍草稿纸提交本步推导 -> PRE_CHECK_MODEL 识手写草稿 -> 进入标准裁判与引导。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if session["stage"] != "HEURISTIC_TUTOR":
        raise ValueError("当前不在分步启发阶段")
    bp = session.get("blueprint") or {}
    steps = bp.get("steps") or []
    cur = int(session.get("current_step") or 0)
    cur_goal = steps[cur]["goal"] if 0 <= cur < len(steps) else ""

    if config.is_demo_mode:
        recognized = str(steps[cur].get("key_point") or "已识别演示草稿") if 0 <= cur < len(steps) else "已识别草稿"
    else:
        with usage_context(student_id=session["student_id"], session_id=session_id):
            recognized = llm_client.read_scratch_image(image_bytes, mime_type, step_goal=cur_goal)

    result = send_tutor_reply(
        session_id,
        user_message=f"📷【草稿纸识别】{recognized}",
        image_url=image_url,
    )
    result["recognized_text"] = recognized
    return result


# =========================================================
# 阶段 3：单道微变式验收（红线：仅 1 题 + 防幻觉 + 支持拍照/文字提交）
# =========================================================


def enter_variant_practice(session_id: str) -> Dict[str, Any]:
    """阶段 3：生成/匹配严格 1 道高度同构微变式题（5 分钟闭环）。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")

    bp = session.get("blueprint") or {}
    steps = bp.get("steps") or []
    if int(session.get("current_step") or 0) < len(steps):
        raise ValueError("请先完成所有启发引导步骤，再进行微变式验收！")

    if session.get("variant") and session["stage"] == "VARIANT_PRACTICE":
        return {"session": sanitize_session_for_client(session)}

    variant: Optional[Dict[str, Any]] = None
    tpl_key = bp.get("variant_template")
    if tpl_key:
        variant = generate_programmatic_variant(tpl_key)

    if variant is None and config.is_demo_mode:
        variant = generate_programmatic_variant(detect_demo_problem(session["problem_text"]))

    if variant is None:
        with usage_context(student_id=session["student_id"], session_id=session_id):
            variant = _generate_llm_micro_variant(session, bp)

    variant["status"] = "pending"
    variant["attempts"] = 0
    variant["student_answer"] = ""
    variant["student_image_url"] = ""
    variant["feedback"] = ""

    updated = db.update_session(session_id, stage="VARIANT_PRACTICE", variant=variant)
    return {"session": sanitize_session_for_client(updated)}


def _generate_llm_micro_variant(session: Dict[str, Any], bp: Dict[str, Any]) -> Dict[str, Any]:
    """生成单道防幻觉微变式：代数题带 SymPy 校验；几何题改设问角度不凭空盲编。"""
    has_diagram = bool(session.get("has_diagram"))
    if has_diagram:
        rule = (
            "原题带几何/函数配图：请【沿用原题相同的图形结构与核心条件】，仅微调已知数值或改变设问角度，"
            "确保学生无需新画复杂图形也能独立作答，严禁凭空编造矛盾或无解的几何题！"
        )
    else:
        rule = (
            "原题为无图代数题：请仅微调参数/系数生成【1 道】高度同构微变式，确保结果数字整洁且唯一有解，"
            "并务必提供 sympy_check 供后端 SymPy 校验！"
        )
    sys_prompt = (
        "你是初中数学命题专家。请基于原题生成【严格 1 道】高度同构的微变式题（供学生 1~2 分钟当场验收）。\n"
        f"{rule}\n"
        "严格输出 JSON：\n"
        "{\n"
        '  "title": "微变式标题（15字内）",\n'
        '  "question": "完整题干（$...$ LaTeX，简明扼要）",\n'
        '  "hint": "学生做错时的 1 句提示（不泄露答案）",\n'
        '  "answer": "精准标准答案（$...$ LaTeX）",\n'
        '  "analysis": "精炼解析（120字以内，$...$ LaTeX）",\n'
        '  "sympy_check": null 或 {"type":"equation|inequality|expression", ...}\n'
        "}"
    )
    user_msg = (
        f"原题：{session['problem_text']}\n"
        f"知识点：{json.dumps(bp.get('knowledge') or {}, ensure_ascii=False)}\n"
        f"易错点：{json.dumps(bp.get('pitfalls') or [], ensure_ascii=False)}"
    )
    item = llm_client.chat_json("tutor", sys_prompt, [{"role": "user", "content": user_msg}], temperature=0.3, max_tokens=1200)
    ver = verify_variant_answer(item)
    if not has_diagram and ver.get("status") == "warning":
        # SymPy 发现算术隐患，要求模型立即修正一次
        fix_msg = f"后端 SymPy 验算发现变式题答案存在偏差：{ver.get('note')}。请修正数字或答案，确保完全有解且整洁，重新输出 JSON。"
        try:
            item2 = llm_client.chat_json(
                "tutor",
                sys_prompt,
                [{"role": "user", "content": user_msg}, {"role": "assistant", "content": json.dumps(item, ensure_ascii=False)}, {"role": "user", "content": fix_msg}],
                temperature=0.15,
                max_tokens=1200,
            )
            if item2.get("question"):
                item = item2
                ver = verify_variant_answer(item)
        except LLMError:
            pass

    return {
        "source": "llm_sympy" if ver.get("status") == "passed" else "llm_verified",
        "title": str(item.get("title") or "同构微变式验收"),
        "question": str(item.get("question") or ""),
        "hint": str(item.get("hint") or "回顾刚才那道原题的关键隐含条件再算一遍。"),
        "answer": str(item.get("answer") or ""),
        "analysis": str(item.get("analysis") or ""),
        "sympy_check": item.get("sympy_check"),
        "verification": ver,
    }


def submit_variant_answer(
    session_id: str,
    student_answer: str,
    student_image_url: str = "",
) -> Dict[str, Any]:
    """批改单道微变式（支持文字输入或拍照识别后的作答）。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if session["stage"] != "VARIANT_PRACTICE":
        raise ValueError("当前不在微变式验收阶段")

    variant = dict(session.get("variant") or {})
    if not variant:
        raise ValueError("微变式尚未生成")

    ans = student_answer.strip()
    if not ans:
        raise ValueError("请写出你的答案或拍照提交作答！")

    attempts = int(variant.get("attempts") or 0) + 1
    if config.is_demo_mode:
        accept = variant.get("demo_accept") or []
        is_correct = _demo_match_accept(ans, accept) if accept else bool(ans)
        if is_correct:
            feedback = f"🎯 **一次拿下！变式验收通过！**\n\n**核对解析**：{variant.get('analysis', '')}"
        elif attempts == 1:
            feedback = f"🤔 **还差一点点！**\n💡 提示：{variant.get('hint', '')}\n再检查一下条件，重新提交订正吧！"
        else:
            feedback = (
                f"📌 **一起核对解析**：{variant.get('analysis', '')}\n"
                f"标准答案是：{variant.get('answer', '')}。看懂后亲手把正确答案再输一遍即可完成归档！"
            )
    else:
        with usage_context(student_id=session["student_id"], session_id=session_id):
            sympy_ref = check_equivalence(ans, str(variant.get("answer", "")))
            sympy_note = f"\n（SymPy 符号验算参考：{sympy_ref['detail']}）" if sympy_ref.get("verified") else ""
            sys_prompt = (
                "你是初中数学裁判老师，正在批改学生的【单道同构微变式】作答。\n"
                "1. 数学等价即判 is_correct=true；漏条件、漏解、符号错必须判 false；\n"
                "2. 第 1 次做错时只给针对性纠错提示，绝不直接剧透答案；第 2 次及以上做错时给出清晰解析，让学生看懂后订正。\n"
                '严格输出 JSON：{"is_correct": true或false, "feedback": "简洁批改评语（$...$ LaTeX，100字内）"}'
            )
            user_msg = (
                f"变式题：{variant['question']}\n标准答案：{variant['answer']}\n标准解析：{variant['analysis']}\n"
                f"第 {attempts} 次提交，学生作答：{ans}{sympy_note}"
            )
            res = llm_client.chat_json("tutor", sys_prompt, [{"role": "user", "content": user_msg}], temperature=0.1, max_tokens=400)
            is_correct = bool(res.get("is_correct", False))
            feedback = str(res.get("feedback", ""))

    variant["attempts"] = attempts
    variant["student_answer"] = ans
    if student_image_url:
        variant["student_image_url"] = student_image_url
    variant["status"] = "passed" if is_correct else "wrong"
    variant["feedback"] = feedback

    updated = db.update_session(session_id, variant=variant)
    return {
        "session": sanitize_session_for_client(updated),
        "is_correct": is_correct,
        "feedback": feedback,
    }


def submit_variant_photo(
    session_id: str,
    image_bytes: bytes,
    mime_type: str,
    image_url: str,
) -> Dict[str, Any]:
    """学生拍照提交微变式手写作答 -> PRE_CHECK_MODEL 识字 -> 进入标准批改。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")
    if config.is_demo_mode:
        variant = session.get("variant") or {}
        recognized = str(variant.get("answer") or "已识别演示手写作答")
    else:
        with usage_context(student_id=session["student_id"], session_id=session_id):
            res = llm_client.precheck_image(image_bytes, mime_type)
            recognized = res["problem_text"]
    result = submit_variant_answer(session_id, recognized, student_image_url=image_url)
    result["recognized_answer"] = recognized
    return result


# =========================================================
# 阶段 4 & 5：母题套路卡片（<=150字）+ 自动归档错题库 + 写入 2→7→21 复习队列
# =========================================================


def enter_summary_and_archive(session_id: str) -> Dict[str, Any]:
    """变式验收通过后：生成 <=150 字母题卡片 -> 自动写入 error_questions & review_schedules。"""
    session = db.get_session(session_id)
    if not session:
        raise ValueError("学习会话不存在")

    if session["stage"] == "COMPLETED" and session.get("question_id"):
        q = db.get_error_question(session["question_id"])
        sched = db.get_schedule_by_question(session["question_id"])
        return {"session": sanitize_session_for_client(session), "question": q, "schedule": sched}

    variant = session.get("variant") or {}
    if variant.get("status") != "passed":
        raise ValueError("请先通过这 1 道同构微变式验收，再归档生成母题口诀卡片！")

    bp = session.get("blueprint") or {}
    kn = bp.get("knowledge") or {}
    grade = str(kn.get("grade") or "九年级上")
    chapter = str(kn.get("chapter") or "综合专题")
    kp = str(kn.get("knowledge_point") or "初中数学综合")
    reason = normalize_error_reason(session.get("detected_error_reason") or bp.get("error_reason") or "概念混淆")
    mother_model = str(bp.get("mother_model") or "抓核心条件，分步验结论").strip()
    summary_card = _clamp_summary_card(str(bp.get("summary_card") or ""), 150)
    pitfalls = [str(p) for p in (bp.get("pitfalls") or [])][:3]

    if not summary_card:
        pit_str = "；".join(pitfalls) if pitfalls else "注意审题与隐含条件"
        summary_card = _clamp_summary_card(
            f"【母题口诀】{mother_model}\n【易错点】{pit_str}\n【关联考点】{grade}·{chapter}·{kp}",
            150,
        )

    step_log = session.get("step_log") or []
    var_attempts = int(variant.get("attempts") or 1)
    indep_rate = _calc_independent_rate(step_log, var_attempts)
    # 初始掌握度：全自主过关给 2 星，其余给 1 星，后续靠 2→7→21 天复习逐步升至 5 星
    initial_mastery = 2 if indep_rate >= 0.85 else 1
    first_interval = config.review_intervals[0]  # 默认 2 天

    question = db.create_error_question(
        {
            "student_id": session["student_id"],
            "teacher_id": session["teacher_id"],
            "session_id": session_id,
            "original_image_url": session.get("image_url", ""),
            "confirmed_text": session["problem_text"],
            "has_diagram": bool(session.get("has_diagram")),
            "difficulty": int(session.get("difficulty") or 2),
            "blueprint": bp,
            "knowledge_tags": [grade, chapter, kp],
            "grade": grade,
            "chapter": chapter,
            "knowledge_point": kp,
            "error_reason_tag": reason,
            "summary_card": summary_card,
            "mother_model": mother_model,
            "pitfalls": pitfalls,
            "variant": {
                "question": variant.get("question", ""),
                "answer": variant.get("answer", ""),
                "analysis": variant.get("analysis", ""),
            },
            "final_answer": str(bp.get("final_answer") or ""),
            "independent_rate": indep_rate,
            "mastery_level": initial_mastery,
            "wrong_count": 0 if var_attempts <= 1 else 1,
        }
    )
    schedule = db.create_schedule(question["id"], session["student_id"], interval_days=first_interval)

    summary_payload = {
        "mother_model": mother_model,
        "summary_card": summary_card,
        "pitfalls": pitfalls,
        "grade": grade,
        "chapter": chapter,
        "knowledge_point": kp,
        "error_reason_tag": reason,
        "difficulty": int(session.get("difficulty") or 2),
        "independent_rate": indep_rate,
        "final_answer": str(bp.get("final_answer") or ""),
        "next_review_date": schedule["next_review_date"],
        "interval_days": first_interval,
    }
    updated = db.update_session(
        session_id,
        stage="COMPLETED",
        summary=summary_payload,
        question_id=question["id"],
        finished_at=db.now_iso(),
    )
    return {
        "session": sanitize_session_for_client(updated),
        "question": question,
        "schedule": schedule,
    }
