"""动态间隔复习调度引擎 + 家长可视化周报 + 老师 3 分钟课前备课看板 + 到期提醒（v2）。

核心机制：
1. 遗忘曲线分级间隔：默认 2天 → 7天 → 21天；答错立即重置为 2 天（status: pending / exported_pdf / mastered）。
2. 家长可视化周报：本周攻克题数、独立思考率、高频薄弱知识点、反复出错“顽固漏洞”清单、老师月度诊断。
3. 老师 3 分钟课前备课看板：按学生展示本周卡壳 Top 3 知识点、最顽固 Top 3 错题、席位配额与 API 成本估算。
4. 到期复习主动提醒：支持一键生成家长微信提醒话术，并支持推送至配置好的企业微信/钉钉/自定义 Webhook。
"""

from __future__ import annotations

import json
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from backend import auth
from backend import database as db
from backend.config import config
from backend.llm_client import llm_client, usage_context
from backend.math_verifier import check_equivalence


# 粗略成本估算单价（元 / 百万 Token，按国产混搭方案参考价）
_SLOT_RATE_RMB_PER_M = {
    "pre_check": (0.8, 2.0),
    "blueprint": (4.0, 12.0),
    "tutor": (0.5, 1.5),
}


def get_effective_now() -> datetime:
    return db.effective_now()


def _enrich_question(q: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    """补充到期天数、是否到期、是否顽固漏洞等前端展示字段，并脱敏隐藏蓝图。"""
    item = {k: v for k, v in q.items() if k != "blueprint"}
    due_str = item.get("next_review_date") or now.date().isoformat()
    try:
        due_date = datetime.fromisoformat(due_str[:10]).date()
    except Exception:
        due_date = now.date()
    delta_days = (due_date - now.date()).days
    status = item.get("schedule_status") or "pending"
    is_due = (due_date <= now.date()) and status != "mastered"

    item["is_due"] = is_due
    item["days_until_review"] = delta_days
    if status == "mastered":
        item["due_label"] = "已稳固掌握"
    elif delta_days < 0:
        item["due_label"] = f"已逾期 {abs(delta_days)} 天"
    elif delta_days == 0:
        item["due_label"] = "今日到期复习"
    else:
        item["due_label"] = f"{delta_days} 天后复习"
    item["is_stubborn"] = int(item.get("wrong_count") or 0) >= 1 or int(item.get("mastery_level") or 1) <= 1
    return item


def compute_next_schedule(
    current_interval: int,
    current_mastery: int,
    is_correct: bool,
) -> Dict[str, Any]:
    """2天 → 7天 → 21天 动态调度；再错重置为 2 天。"""
    intervals = config.review_intervals  # [2, 7, 21]
    reset_days = config.review_reset_days  # 2

    if is_correct:
        new_mastery = min(5, current_mastery + 1)
        next_interval = intervals[-1]
        for iv in intervals:
            if iv > current_interval:
                next_interval = iv
                break
        # 若已完成最后一个阶梯（21天）且掌握度 >= 4，标记为 mastered
        mastered = current_interval >= intervals[-1] and new_mastery >= 4
        new_status = "mastered" if mastered else "pending"
    else:
        new_mastery = max(1, current_mastery - 1)
        next_interval = reset_days
        new_status = "pending"

    due_date = (get_effective_now() + timedelta(days=next_interval)).date().isoformat()
    return {
        "new_mastery": new_mastery,
        "next_interval_days": next_interval,
        "next_review_date": due_date,
        "status": new_status,
    }


def get_student_analytics(student_id: str) -> Dict[str, Any]:
    """学生个人错题库与到期复习总览。"""
    now = get_effective_now()
    raw_items = db.list_error_questions(student_id)
    all_items = [_enrich_question(q, now) for q in raw_items]
    due_items = [q for q in all_items if q["is_due"]]
    due_items.sort(key=lambda x: (x["mastery_level"], x.get("next_review_date") or ""))
    mastered_items = [q for q in all_items if q["mastery_level"] >= 4 or q.get("schedule_status") == "mastered"]

    kp_counter: Counter[str] = Counter()
    kp_mastery_sum: Dict[str, int] = {}
    reason_counter: Counter[str] = Counter()
    for q in all_items:
        kp = q.get("knowledge_point") or "未分类"
        kp_counter[kp] += 1
        kp_mastery_sum[kp] = kp_mastery_sum.get(kp, 0) + int(q.get("mastery_level") or 1)
        reason_counter[q.get("error_reason_tag") or "概念混淆"] += 1

    weak_points = [
        {"knowledge_point": kp, "count": cnt, "avg_mastery": round(kp_mastery_sum[kp] / cnt, 1)}
        for kp, cnt in kp_counter.items()
    ]
    weak_points.sort(key=lambda x: (x["avg_mastery"], -x["count"]))

    student = db.get_student(student_id)
    used_month = db.count_sessions_this_month(student_id)
    quota = int((student or {}).get("monthly_quota") or config.default_monthly_quota)

    return {
        "student_id": student_id,
        "effective_date": now.strftime("%Y-%m-%d"),
        "simulated_day_offset": config.simulated_day_offset,
        "review_strategy": config.review_strategy,
        "intervals": config.review_intervals,
        "total_mistakes": len(all_items),
        "due_count": len(due_items),
        "mastered_count": len(mastered_items),
        "monthly_used": used_month,
        "monthly_quota": quota,
        "weak_points": weak_points[:8],
        "error_reasons": [{"reason": r, "count": c} for r, c in reason_counter.most_common()],
        "due_mistakes": due_items,
    }


def generate_review_task(question_id: str, mode: str = "original") -> Dict[str, Any]:
    """为到期错题生成复习任务：原题重做 或 微变式重测。"""
    q = db.get_error_question(question_id)
    if not q:
        raise ValueError("错题不存在")

    if mode == "original":
        return {
            "question_id": question_id,
            "mode": "original",
            "question_text": q["confirmed_text"],
            "image_url": q.get("original_image_url", ""),
            "expected_answer": q.get("final_answer", ""),
            "hint": f"回忆口诀「{q.get('mother_model') or q.get('knowledge_point')}」，警惕历史错因：{q.get('error_reason_tag')}。",
        }

    # 若归档时已带有变式题且处于演示模式，或直接用模型生成新微变式
    saved_v = q.get("variant") or {}
    if config.is_demo_mode:
        if saved_v.get("question"):
            return {
                "question_id": question_id,
                "mode": "fresh_variant",
                "question_text": saved_v["question"],
                "image_url": "",
                "expected_answer": saved_v.get("answer", ""),
                "hint": f"母题口诀：{q.get('mother_model') or '抓住核心隐含条件'}。",
            }
        return {
            "question_id": question_id,
            "mode": "fresh_variant",
            "question_text": "已知关于 $x$ 的一元二次方程 $(k+2)x^2 - 4x + 1 = 0$ 有两个不相等的实数根，求实数 $k$ 的取值范围。",
            "image_url": "",
            "expected_answer": "$k < 2$ 且 $k \\neq -2$",
            "hint": "二次项系数不为 0 且判别式 $\\Delta > 0$！",
        }

    with usage_context(student_id=q.get("student_id", "")):
        sys_prompt = (
            "你是初中数学教研员。请针对历史错题命制【1 道】同构微变式复习题（数字整洁、唯一有解）。\n"
            '严格输出 JSON：{"question_text": "题干($...$)", "expected_answer": "标准答案($...$)", "hint": "不泄题的一句话提示"}'
        )
        user_msg = (
            f"原题：{q['confirmed_text']}\n知识点：{q['knowledge_point']}\n"
            f"历史错因：{q['error_reason_tag']}\n母题口诀：{q['mother_model']}"
        )
        res = llm_client.chat_json("tutor", sys_prompt, [{"role": "user", "content": user_msg}], temperature=0.3, max_tokens=900)
    return {
        "question_id": question_id,
        "mode": "fresh_variant",
        "question_text": str(res.get("question_text") or q["confirmed_text"]),
        "image_url": "",
        "expected_answer": str(res.get("expected_answer") or ""),
        "hint": str(res.get("hint") or "注意隐含条件与分类讨论。"),
    }


def grade_review_submission(
    question_id: str,
    mode: str,
    question_text: str,
    student_answer: str,
    expected_answer: str = "",
    source: str = "app",
    manual_result: Optional[bool] = None,
) -> Dict[str, Any]:
    """批改复习作答（或记录家长打印巩固卷的线下核对结果），更新 2→7→21 调度与掌握度。"""
    q = db.get_error_question(question_id)
    if not q:
        raise ValueError("错题不存在")
    sched = db.get_schedule_by_question(question_id)
    if not sched:
        sched = db.create_schedule(question_id, q["student_id"], interval_days=config.review_intervals[0])

    reference_solution = q.get("summary_card") or q.get("final_answer") or ""
    if manual_result is not None:
        is_correct = bool(manual_result)
        feedback = (
            "✅ 已登记为【巩固卷重做正确】，复习间隔已升级！"
            if is_correct
            else "📌 已登记为【仍未掌握】，复习间隔已重置为 2 天，系统将自动安排短期回炉！"
        )
    elif config.is_demo_mode:
        ans = student_answer.replace(" ", "").lower().replace("≠", "!=").replace("≤", "<=").replace("≥", ">=")
        exp = (expected_answer or q.get("final_answer") or "").replace("$", "").replace(" ", "").lower().replace("\\neq", "!=").replace("\\le", "<=").replace("\\ge", ">=")
        is_correct = bool(ans) and (
            (exp and exp in ans)
            or any(tok in ans for tok in ("m<2", "k<2", "k<4", "x=-1", "4/3", "8", "2"))
        )
        feedback = (
            "🎉 复习过关！避开了上次的易错坑，间隔已自动拉长！"
            if is_correct
            else f"📌 还没完全稳住！重点复盘错因【{q.get('error_reason_tag')}】，已重置为 2 天后再次回炉。"
        )
    else:
        with usage_context(student_id=q.get("student_id", "")):
            sympy_note = ""
            ref_ans = expected_answer or q.get("final_answer") or ""
            if ref_ans:
                eq = check_equivalence(student_answer, ref_ans)
                if eq.get("verified"):
                    sympy_note = f"\n（SymPy 等价性参考：{eq['detail']}）"
            sys_prompt = (
                "你是严谨的初中数学老师，批改学生的间隔复习作答。数学等价即判对，漏条件/漏解/符号错判错。\n"
                '严格输出 JSON：{"is_correct": true或false, "feedback": "点评（$...$）", "reference_solution": "简明解析（$...$）"}'
            )
            user_msg = (
                f"题目：{question_text}\n参考答案：{ref_ans or '请严谨推导'}\n"
                f"历史错因：{q.get('error_reason_tag')}\n学生作答：{student_answer}{sympy_note}"
            )
            res = llm_client.chat_json("tutor", sys_prompt, [{"role": "user", "content": user_msg}], temperature=0.1, max_tokens=500)
            is_correct = bool(res.get("is_correct", False))
            feedback = str(res.get("feedback", ""))
            reference_solution = str(res.get("reference_solution") or reference_solution)

    old_mastery = int(q.get("mastery_level") or 1)
    old_interval = int(sched.get("interval_days") or 2)
    next_plan = compute_next_schedule(old_interval, old_mastery, is_correct)

    new_wrong = int(q.get("wrong_count") or 0) + (0 if is_correct else 1)
    db.update_error_question(question_id, mastery_level=next_plan["new_mastery"], wrong_count=new_wrong)
    db.update_schedule(
        sched["id"],
        review_count=int(sched.get("review_count") or 0) + 1,
        interval_days=next_plan["next_interval_days"],
        next_review_date=next_plan["next_review_date"],
        status=next_plan["status"],
        last_result="correct" if is_correct else "wrong",
    )
    db.add_review_log(
        {
            "question_id": question_id,
            "student_id": q["student_id"],
            "source": source,
            "mode": mode,
            "question_text": question_text,
            "student_answer": student_answer or ("线下巩固卷-正确" if is_correct else "线下巩固卷-再错"),
            "is_correct": is_correct,
            "feedback": feedback,
            "old_interval": old_interval,
            "new_interval": next_plan["next_interval_days"],
            "old_mastery": old_mastery,
            "new_mastery": next_plan["new_mastery"],
        }
    )

    return {
        "is_correct": is_correct,
        "feedback": feedback,
        "reference_solution": reference_solution,
        "old_mastery": old_mastery,
        "new_mastery": next_plan["new_mastery"],
        "old_interval": old_interval,
        "next_interval_days": next_plan["next_interval_days"],
        "next_review_date": next_plan["next_review_date"],
        "status": next_plan["status"],
    }


# =========================================================
# 家长端：可视化学习周报 + 到期复习主动提醒
# =========================================================


def _estimate_cost_rmb(usage_rows: List[Dict[str, Any]]) -> float:
    total = 0.0
    for row in usage_rows:
        in_r, out_r = _SLOT_RATE_RMB_PER_M.get(row.get("slot", "tutor"), (1.0, 3.0))
        total += (int(row.get("prompt_tokens") or 0) / 1_000_000) * in_r
        total += (int(row.get("completion_tokens") or 0) / 1_000_000) * out_r
    return round(total, 2)


def get_parent_weekly_report(student_id: str, days: int = 7) -> Dict[str, Any]:
    """生成家长端可视化学习周报：本周攻克题数、独立思考率、薄弱点、顽固漏洞、月度诊断。"""
    student = db.get_student(student_id)
    if not student:
        raise ValueError("学生不存在")
    teacher = db.get_teacher(student["teacher_id"]) or db.default_teacher()

    now = get_effective_now()
    # 周报窗口用真实时间近 N 天（同时纳入到期队列使用有效日期）
    real_now = datetime.now()
    since_iso = (real_now - timedelta(days=days)).isoformat(timespec="seconds")
    week_end_iso = (real_now + timedelta(days=1)).isoformat(timespec="seconds")

    all_q = [_enrich_question(q, now) for q in db.list_error_questions(student_id)]
    week_q = [q for q in all_q if (q.get("created_at") or "") >= since_iso]
    week_sessions = db.list_sessions_between(student_id, since_iso, week_end_iso)
    completed_sessions = [s for s in week_sessions if s.get("stage") == "COMPLETED"]
    week_reviews = db.list_review_logs(student_id, limit=100, since_iso=since_iso)

    # 独立思考率：取本周已入库题的 independent_rate 平均；若本周为空则回退全部错题均值
    rate_source = week_q or all_q
    independent_rate = (
        round(sum(float(q.get("independent_rate") or 0.6) for q in rate_source) / len(rate_source) * 100, 1)
        if rate_source
        else 0.0
    )

    # 平均单题用时（秒），验证 5 分钟闭环体验
    durations = []
    for s in completed_sessions:
        try:
            d = (datetime.fromisoformat(s["finished_at"]) - datetime.fromisoformat(s["started_at"])).total_seconds()
            if 5 <= d <= 3600:
                durations.append(d)
        except Exception:
            pass
    avg_minutes = round((sum(durations) / len(durations)) / 60, 1) if durations else 0.0
    leak_blocked_total = sum(int(s.get("leak_blocked_count") or 0) for s in week_sessions)

    # 高频薄弱知识点 & 错因分布
    kp_counter: Counter[str] = Counter()
    reason_counter: Counter[str] = Counter()
    for q in (week_q or all_q):
        kp_counter[q.get("knowledge_point") or "未分类"] += 1
        reason_counter[q.get("error_reason_tag") or "概念混淆"] += 1

    # 顽固漏洞：反复出错（wrong_count >= 1）或掌握度 <= 2 的题，按 wrong_count 降序、掌握度升序
    stubborn = [q for q in all_q if int(q.get("wrong_count") or 0) >= 1 or int(q.get("mastery_level") or 1) <= 2]
    stubborn.sort(key=lambda x: (-int(x.get("wrong_count") or 0), int(x.get("mastery_level") or 1), x.get("created_at") or ""))

    due_items = [q for q in all_q if q["is_due"]]
    diagnoses = db.list_diagnoses(student_id, limit=6)

    # 生成一段可直接发给家长的微信周报/提醒文案
    top_kp_text = "、".join(k for k, _ in kp_counter.most_common(3)) or "暂无"
    wechat_msg = (
        f"【{teacher.get('brand_title') or teacher['name']} · 学习周报】\n"
        f"学生：{student['name']}（{student['grade']}）\n"
        f"📅 周期：近 {days} 天（截至 {now.strftime('%Y-%m-%d')}）\n"
        f"✅ 本周攻克错题：{len(week_q)} 道（累计错题库 {len(all_q)} 道）\n"
        f"🧠 独立思考率：{independent_rate}%（成功拦截直接要答案 {leak_blocked_total} 次，绝不抄答案！）\n"
        f"🎯 高频薄弱点：{top_kp_text}\n"
        f"🔔 当前到期应复习：{len(due_items)} 道（已就绪可打印 A4 周末巩固卷）"
    )

    return {
        "teacher": auth.sanitize_user_record(teacher),
        "student": auth.sanitize_user_record(student),
        "period_days": days,
        "effective_date": now.strftime("%Y-%m-%d"),
        "conquered_this_week": len(week_q),
        "total_questions": len(all_q),
        "reviews_this_week": len(week_reviews),
        "review_pass_rate": round(
            (sum(1 for r in week_reviews if r["is_correct"]) / len(week_reviews) * 100), 1
        )
        if week_reviews
        else 0.0,
        "independent_rate": independent_rate,
        "avg_minutes_per_problem": avg_minutes,
        "leak_blocked_total": leak_blocked_total,
        "due_count": len(due_items),
        "weak_knowledge_points": [{"knowledge_point": k, "count": c} for k, c in kp_counter.most_common(5)],
        "error_reasons": [{"reason": r, "count": c} for r, c in reason_counter.most_common(6)],
        "stubborn_questions": stubborn[:5],
        "due_questions": due_items[:8],
        "diagnoses": diagnoses,
        "wechat_summary_text": wechat_msg,
    }


def push_due_reminder(student_id: str) -> Dict[str, Any]:
    """主动向家长 Webhook（企微/钉钉/自定义）推送到期复习与周报提醒；未配 Webhook 时返回微信可复制文案。"""
    report = get_parent_weekly_report(student_id)
    student = report["student"]
    webhook = (student.get("parent_webhook") or config.notify_webhook_url or "").strip()
    text = report["wechat_summary_text"]

    if not webhook:
        return {
            "pushed": False,
            "channel": "copy_only",
            "message": "未配置家长端 Webhook，已生成微信提醒文案，可直接一键复制发送给家长。",
            "text": text,
        }

    # 兼容企业微信 / 钉钉通用文本机器人格式
    payload = json.dumps({"msgtype": "text", "text": {"content": text}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(webhook, data=payload, headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            code = resp.status
        return {"pushed": True, "channel": "webhook", "status_code": code, "message": "已成功推送至家长提醒通道！", "text": text}
    except Exception as exc:
        return {"pushed": False, "channel": "webhook", "message": f"Webhook 推送失败：{exc}（仍可复制下方文案手动发微信）", "text": text}


# =========================================================
# 老师端：3 分钟课前备课看板 + 单学生席位配额 & 成本监控
# =========================================================


def get_teacher_prep_board(teacher_id: str = "") -> Dict[str, Any]:
    """按学生维度展示本周卡壳 Top 3 知识点、最顽固 3 道错题、席位配额与 API 成本核算。"""
    teacher = db.get_teacher(teacher_id) if teacher_id else db.default_teacher()
    if not teacher:
        teacher = db.default_teacher()
    students = db.list_students(teacher["id"])
    now = get_effective_now()
    since_iso = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")

    cards: List[Dict[str, Any]] = []
    total_cost_rmb = 0.0
    for s in students:
        all_q = [_enrich_question(q, now) for q in db.list_error_questions(s["id"])]
        week_q = [q for q in all_q if (q.get("created_at") or "") >= since_iso]
        due_q = [q for q in all_q if q["is_due"]]

        kp_counter = Counter((q.get("knowledge_point") or "未分类") for q in (week_q or all_q))
        reason_counter = Counter((q.get("error_reason_tag") or "概念混淆") for q in (week_q or all_q))

        stubborn = sorted(
            all_q,
            key=lambda x: (-int(x.get("wrong_count") or 0), int(x.get("mastery_level") or 1), -int(x.get("difficulty") or 2)),
        )[:3]

        used = db.count_sessions_this_month(s["id"])
        quota = int(s.get("monthly_quota") or config.default_monthly_quota)
        usage_rows = db.usage_summary(s["id"])
        cost_rmb = _estimate_cost_rmb(usage_rows)
        total_cost_rmb += cost_rmb

        cards.append(
            {
                "student": auth.sanitize_user_record(s),
                "weekly_count": len(week_q),
                "total_mistakes": len(all_q),
                "due_count": len(due_q),
                "monthly_used": used,
                "monthly_quota": quota,
                "quota_percent": min(100, round(used / max(1, quota) * 100, 1)),
                "top3_knowledge_points": [{"knowledge_point": k, "count": c} for k, c in kp_counter.most_common(3)],
                "top_error_reason": reason_counter.most_common(1)[0][0] if reason_counter else "暂无",
                "top3_stubborn": stubborn,
                "usage_breakdown": usage_rows,
                "estimated_cost_rmb": cost_rmb,
                "latest_diagnosis": (db.list_diagnoses(s["id"], limit=1) or [None])[0],
            }
        )

    return {
        "teacher": auth.sanitize_user_record(teacher),
        "effective_date": now.strftime("%Y-%m-%d"),
        "student_count": len(students),
        "total_estimated_cost_rmb": round(total_cost_rmb, 2),
        "students": cards,
    }


def get_admin_platform_overview() -> Dict[str, Any]:
    """设计者/超级管理员全平台大盘：所有老师账号、学生席位、月度用量与 API 成本汇总。"""
    teachers = db.list_teachers()
    all_students = db.list_students()
    now = get_effective_now()

    teacher_rows: List[Dict[str, Any]] = []
    platform_cost = 0.0
    platform_month_sessions = 0
    platform_mistakes = 0

    for t in teachers:
        t_students = [s for s in all_students if s.get("teacher_id") == t["id"]]
        t_cost = 0.0
        t_sessions = 0
        t_mistakes = 0
        for s in t_students:
            t_sessions += db.count_sessions_this_month(s["id"])
            t_mistakes += len(db.list_error_questions(s["id"]))
            t_cost += _estimate_cost_rmb(db.usage_summary(s["id"]))
        platform_cost += t_cost
        platform_month_sessions += t_sessions
        platform_mistakes += t_mistakes
        teacher_rows.append(
            {
                "teacher": auth.sanitize_user_record(t),
                "student_count": len(t_students),
                "active_students": sum(1 for s in t_students if s.get("is_active", True)),
                "monthly_sessions": t_sessions,
                "total_mistakes": t_mistakes,
                "estimated_cost_rmb": round(t_cost, 2),
            }
        )

    return {
        "effective_date": now.strftime("%Y-%m-%d"),
        "simulated_day_offset": config.simulated_day_offset,
        "teacher_count": len(teachers),
        "student_count": len(all_students),
        "monthly_sessions": platform_month_sessions,
        "total_mistakes": platform_mistakes,
        "platform_estimated_cost_rmb": round(platform_cost, 2),
        "teachers": teacher_rows,
        "students": [auth.sanitize_user_record(s) for s in all_students],
    }
