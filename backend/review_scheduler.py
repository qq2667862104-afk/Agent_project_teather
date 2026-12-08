"""错题定期复习调度引擎（半月/月度复习 + 智能遗忘曲线 + 查漏补缺分析）。"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List

from backend import database as db
from backend.config import config
from backend.llm_client import llm_client
from backend.math_verifier import check_equivalence

# 复习间隔阶梯（天）
STRATEGY_INTERVALS: Dict[str, List[int]] = {
    # 半月/月度复习模式：第15天首次复习 -> 答对30天 -> 60天 -> 90天（答错则7天后再测）
    "half_month": [15, 30, 60, 90],
    # 艾宾浩斯智能模式：3天 -> 7天 -> 15天 -> 30天 -> 60天
    "ebbinghaus": [3, 7, 15, 30, 60],
}


def get_effective_now() -> datetime:
    """获取当前有效时间（叠加模拟偏移天数，方便测试半月/一月后的自动推送）。"""
    return datetime.now() + timedelta(days=int(config.simulated_day_offset or 0))


def compute_initial_next_review(strategy: str | None = None) -> str:
    """错题刚归档时，计算第一次到期复习时间。"""
    st = strategy or config.review_strategy
    intervals = STRATEGY_INTERVALS.get(st, STRATEGY_INTERVALS["half_month"])
    first_days = intervals[0]
    due = get_effective_now() + timedelta(days=first_days)
    return due.isoformat(timespec="seconds")


def compute_next_review_after_attempt(
    current_mastery: int,
    correct_streak: int,
    is_correct: bool,
    strategy: str | None = None,
) -> Dict[str, Any]:
    """根据复习答题结果，动态更新掌握度（0~5）与下一轮复习日期。"""
    st = strategy or config.review_strategy
    intervals = STRATEGY_INTERVALS.get(st, STRATEGY_INTERVALS["half_month"])

    if is_correct:
        new_streak = correct_streak + 1
        new_mastery = min(5, current_mastery + 1)
        idx = min(new_streak, len(intervals) - 1)
        next_days = intervals[idx]
    else:
        new_streak = 0
        new_mastery = max(0, current_mastery - 1)
        # 答错后缩短周期，强制短期回炉查漏补缺
        next_days = 7 if st == "half_month" else 3

    due_dt = get_effective_now() + timedelta(days=next_days)
    return {
        "new_mastery": new_mastery,
        "new_streak": new_streak,
        "next_interval_days": next_days,
        "next_review_at": due_dt.isoformat(timespec="seconds"),
    }


def _enrich_mistake_due_status(m: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    """为错题补充距复习天数与是否到期状态。"""
    try:
        due_dt = datetime.fromisoformat(m["next_review_at"])
    except Exception:
        due_dt = now
    delta_days = (due_dt.date() - now.date()).days
    enriched = dict(m)
    enriched["is_due"] = due_dt <= now
    enriched["days_until_review"] = delta_days
    if delta_days < 0:
        enriched["due_label"] = f"已逾期 {abs(delta_days)} 天"
    elif delta_days == 0:
        enriched["due_label"] = "今日到期复习"
    else:
        enriched["due_label"] = f"{delta_days} 天后复习"
    return enriched


def get_due_mistakes() -> List[Dict[str, Any]]:
    """扫描所有到期的错题，按掌握度从低到高、到期最早优先排序。"""
    now = get_effective_now()
    all_items = db.list_mistakes()
    due_list: List[Dict[str, Any]] = []
    for item in all_items:
        enriched = _enrich_mistake_due_status(item, now)
        if enriched["is_due"]:
            due_list.append(enriched)
    due_list.sort(key=lambda x: (x["mastery_level"], x["next_review_at"]))
    return due_list


def get_dashboard_analytics() -> Dict[str, Any]:
    """生成错题本统计与查漏补缺薄弱点报告。"""
    now = get_effective_now()
    all_items = [_enrich_mistake_due_status(m, now) for m in db.list_mistakes()]
    due_items = [m for m in all_items if m["is_due"]]
    mastered_items = [m for m in all_items if m["mastery_level"] >= 4]

    kp_counter: Counter[str] = Counter()
    kp_mastery_sum: Dict[str, int] = {}
    reason_counter: Counter[str] = Counter()
    grade_counter: Counter[str] = Counter()

    for m in all_items:
        kp = m["knowledge_point"]
        kp_counter[kp] += 1
        kp_mastery_sum[kp] = kp_mastery_sum.get(kp, 0) + int(m["mastery_level"])
        reason_counter[m["error_reason"]] += 1
        grade_counter[m["grade"]] += 1

    weak_points = []
    for kp, cnt in kp_counter.items():
        avg_m = round(kp_mastery_sum[kp] / cnt, 1)
        weak_points.append(
            {"knowledge_point": kp, "count": cnt, "avg_mastery": avg_m}
        )
    # 掌握度最低且错题数最多的排最前
    weak_points.sort(key=lambda x: (x["avg_mastery"], -x["count"]))

    return {
        "effective_date": now.strftime("%Y-%m-%d"),
        "simulated_day_offset": config.simulated_day_offset,
        "review_strategy": config.review_strategy,
        "total_mistakes": len(all_items),
        "due_count": len(due_items),
        "mastered_count": len(mastered_items),
        "weak_points": weak_points[:8],
        "error_reasons": [
            {"reason": r, "count": c} for r, c in reason_counter.most_common()
        ],
        "grades": [{"grade": g, "count": c} for g, c in grade_counter.most_common()],
        "due_mistakes": due_items,
    }


def generate_review_task(mistake_id: str, mode: str = "original") -> Dict[str, Any]:
    """为某道到期错题生成本次复习题目（原题重做 或 AI 现场新出变式题）。"""
    mistake = db.get_mistake(mistake_id)
    if not mistake:
        raise ValueError("错题不存在")

    if mode == "original":
        return {
            "mistake_id": mistake_id,
            "mode": "original",
            "question_text": mistake["problem_text"],
            "geometry_desc": mistake["geometry_desc"],
            "expected_answer": "",
            "hint": f"回忆一下「{mistake['knowledge_point']}」的解题套路，特别留意：{mistake['error_reason']}！",
        }

    # mode == "fresh_variant"
    if config.is_demo_mode:
        return {
            "mistake_id": mistake_id,
            "mode": "fresh_variant",
            "question_text": (
                f"【周期复习 · 新变式题】围绕考点「{mistake['knowledge_point']}」：\n"
                "已知关于 $x$ 的一元二次方程 $(k+2)x^2 - 4x + 1 = 0$ 有两个不相等的实数根，求实数 $k$ 的取值范围。"
            ),
            "geometry_desc": "",
            "expected_answer": "$k < 2$ 且 $k \\neq -2$",
            "hint": "别忘了两个条件同时成立：二次项系数不为 0，且判别式 $\\Delta > 0$！",
        }

    system_prompt = (
        "你是中国初中数学金牌教研员。学生半个月/一个月前来复习一道历史错题，"
        "请你根据原题和知识点，重新命制一道【数字与条件都变化、但核心考点和易错点完全一致】的新变式题，检验学生是否真正掌握。\n"
        "严格输出 JSON：\n"
        "{\n"
        '  "question_text": "新变式题题干（使用 $...$ LaTeX 格式）",\n'
        '  "expected_answer": "简洁明确的标准答案（使用 $...$ LaTeX 格式）",\n'
        '  "hint": "不泄露答案的一句话思维提示"\n'
        "}"
    )
    user_content = (
        f"原题：{mistake['problem_text']}\n"
        f"知识点：{mistake['grade']} - {mistake['chapter']} - {mistake['knowledge_point']}\n"
        f"历史错因：{mistake['error_reason']}\n"
        f"解题套路：{mistake['solution_template']}"
    )
    res = llm_client.chat_json(system_prompt, [{"role": "user", "content": user_content}])
    return {
        "mistake_id": mistake_id,
        "mode": "fresh_variant",
        "question_text": res.get("question_text", mistake["problem_text"]),
        "geometry_desc": "",
        "expected_answer": res.get("expected_answer", ""),
        "hint": res.get("hint", "请仔细审题，注意隐含条件与分类讨论。"),
    }


def grade_review_submission(
    mistake_id: str,
    mode: str,
    question_text: str,
    student_answer: str,
    expected_answer: str = "",
) -> Dict[str, Any]:
    """批改复习作答，更新错题掌握度与下一次复习时间，并写入复习日志。"""
    mistake = db.get_mistake(mistake_id)
    if not mistake:
        raise ValueError("错题不存在")

    is_correct = False
    ai_feedback = ""
    reference_solution = ""

    if config.is_demo_mode:
        ans = student_answer.replace(" ", "").lower()
        # 演示模式下做智能关键词判定
        if mode == "fresh_variant" and "k+2" in question_text:
            is_correct = ("k<2" in ans or "小于2" in ans) and (
                "-2" in ans and ("!=" in ans or "≠" in ans or "不等于" in ans)
            )
            reference_solution = (
                "① 由一元二次方程定义得 $k+2 \\neq 0 \\Rightarrow k \\neq -2$；"
                "② 由 $\\Delta = (-4)^2 - 4(k+2)\\cdot 1 = 16 - 4k - 8 = 8 - 4k > 0 \\Rightarrow k < 2$。"
                "综上：$k < 2$ 且 $k \\neq -2$。"
            )
        else:
            is_correct = any(
                token in ans
                for token in (
                    "m<2且m≠1",
                    "m<2且m!=1",
                    "无解",
                    "增根",
                    "±4/3",
                    "4/3",
                    "2或8",
                    "8或2",
                    "正确",
                )
            )
            reference_solution = mistake["solution_template"] or "结合考点套路分步检查隐含条件与计算符号。"

        if is_correct:
            ai_feedback = (
                "太棒了！这次复习你精准避开了以前的坑，思路非常清晰！掌握度 +1 颗星，已为你拉长下一轮复习间隔。"
            )
        else:
            ai_feedback = (
                f"这次还差一点点！请重点核对【{mistake['error_reason']}】这个老毛病。\n"
                f"标准思路回顾：{reference_solution}\n"
                "系统已调低本题掌握度，并缩短了下次复习间隔，帮你尽快彻底攻克！"
            )
    else:
        sympy_hint = ""
        if expected_answer:
            eq_check = check_equivalence(student_answer, expected_answer)
            if eq_check.get("verified"):
                sympy_hint = f"\n（SymPy 符号验算参考：{eq_check.get('detail')}）"

        system_prompt = (
            "你是严谨且鼓励学生的初中数学老师，正在批改学生的错题周期复习作答。\n"
            "请准确判断学生最终结论和关键逻辑是否正确（不要因格式小差异误判，但漏条件、漏解、符号错必须判错）。\n"
            "严格输出 JSON：\n"
            "{\n"
            '  "is_correct": true或false,\n'
            '  "feedback": "具体的点评与鼓励或纠错（使用 $...$ LaTeX 表示公式）",\n'
            '  "reference_solution": "简明扼要的标准解答步骤（使用 $...$ LaTeX）"\n'
            "}"
        )
        user_msg = (
            f"复习题目：{question_text}\n"
            f"参考答案（如有）：{expected_answer or '请自行严谨推导标准答案'}\n"
            f"关联知识点：{mistake['knowledge_point']}\n"
            f"历史错因：{mistake['error_reason']}\n"
            f"学生本次作答：{student_answer}{sympy_hint}"
        )
        res = llm_client.chat_json(system_prompt, [{"role": "user", "content": user_msg}])
        is_correct = bool(res.get("is_correct", False))
        ai_feedback = str(res.get("feedback", ""))
        reference_solution = str(res.get("reference_solution", ""))

    old_mastery = int(mistake["mastery_level"])
    schedule = compute_next_review_after_attempt(
        current_mastery=old_mastery,
        correct_streak=int(mistake["correct_streak"]),
        is_correct=is_correct,
    )
    now_iso = get_effective_now().isoformat(timespec="seconds")

    updated = db.update_mistake(
        mistake_id,
        mastery_level=schedule["new_mastery"],
        review_count=int(mistake["review_count"]) + 1,
        correct_streak=schedule["new_streak"],
        last_reviewed_at=now_iso,
        next_review_at=schedule["next_review_at"],
    )
    db.add_review_log(
        mistake_id=mistake_id,
        review_mode=mode,
        question_text=question_text,
        student_answer=student_answer,
        is_correct=is_correct,
        ai_feedback=ai_feedback,
        old_mastery=old_mastery,
        new_mastery=schedule["new_mastery"],
        reviewed_at=now_iso,
    )

    return {
        "is_correct": is_correct,
        "feedback": ai_feedback,
        "reference_solution": reference_solution,
        "old_mastery": old_mastery,
        "new_mastery": schedule["new_mastery"],
        "next_interval_days": schedule["next_interval_days"],
        "next_review_at": schedule["next_review_at"],
        "mistake": _enrich_mistake_due_status(updated, get_effective_now()),
    }
