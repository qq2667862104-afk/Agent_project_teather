"""每周专属错题巩固卷（A4 可打印 PDF / HTML + 末页解析 + 老师自定义抬头）（v2）。

核心付费抓手（《v2 文档》2.2 & 2.3）：
- 自动抽取【到期历史间隔复习错题】+【本周新收录错题】（优先顽固漏洞与低掌握度，默认 6 题刚好排版为 1~2 页清爽 A4）。
- 顶部印制老师自定义抬头（如《王老师专属 · 初中数学本周突破卷》）。
- 支持两种输出：
  1. A4 打印排版页（含 KaTeX 矢量公式 + 裁剪原图 + 末页独立解析与母题口诀 + 扫码/在线核对入口），浏览器一键打印或另存为 PDF；
  2. 若本机安装 Edge / Chrome，可直接后端无头导出二进制 `.pdf` 文件一键下载！
"""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend import database as db
from backend.review_scheduler import _enrich_question, get_effective_now


def select_weekly_questions(
    student_id: str,
    limit: int = 6,
    include_all_fallback: bool = True,
) -> Dict[str, Any]:
    """抽取本周专属巩固卷题目：到期复习题优先 -> 本周新错题 -> 若仍不足且允许则补最顽固错题。"""
    student = db.get_student(student_id)
    if not student:
        raise ValueError("学生不存在")
    teacher = db.get_teacher(student["teacher_id"]) or db.default_teacher()

    now = get_effective_now()
    week_since = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    all_q = [_enrich_question(q, now) for q in db.list_error_questions(student_id)]

    chosen: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def _add(items: List[Dict[str, Any]], tag: str) -> None:
        for item in items:
            if len(chosen) >= limit:
                break
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            copy_item = dict(item)
            copy_item["paper_source"] = tag
            chosen.append(copy_item)

    due_q = sorted(
        [q for q in all_q if q["is_due"]],
        key=lambda x: (-int(x.get("wrong_count") or 0), int(x.get("mastery_level") or 1)),
    )
    week_q = sorted(
        [q for q in all_q if (q.get("created_at") or "") >= week_since],
        key=lambda x: (int(x.get("mastery_level") or 1), -int(x.get("difficulty") or 2)),
    )
    _add(due_q, "到期间隔复习")
    _add(week_q, "本周新错题")
    if include_all_fallback and len(chosen) < limit:
        rest = sorted(all_q, key=lambda x: (int(x.get("mastery_level") or 1), -int(x.get("wrong_count") or 0)))
        _add(rest, "历史薄弱巩固")

    iso_year, iso_week, _ = now.isocalendar()
    week_label = f"{iso_year}-W{iso_week:02d}"
    return {
        "teacher": teacher,
        "student": student,
        "week_label": week_label,
        "generated_date": now.strftime("%Y-%m-%d"),
        "questions": chosen,
    }


def mark_questions_exported(student_id: str, week_label: str, questions: List[Dict[str, Any]]) -> None:
    """将已导出的待复习题标记为 exported_pdf，并记录导出流水。"""
    qids = [q["id"] for q in questions]
    if not qids:
        return
    db.add_paper_export(student_id, week_label, qids)
    for q in questions:
        sched_id = q.get("schedule_id")
        if sched_id and q.get("schedule_status") == "pending" and q.get("is_due"):
            db.update_schedule(sched_id, status="exported_pdf")


def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def _difficulty_stars(d: int) -> str:
    return {1: "基础 ★", 2: "中档 ★★", 3: "压轴 ★★★"}.get(int(d or 2), "中档 ★★")


def render_weekly_paper_html(
    student_id: str,
    base_url: str = "",
    limit: int = 6,
    include_answers: bool = True,
    mark_exported: bool = True,
) -> str:
    """渲染 A4 可打印错题巩固卷（支持 KaTeX 公式、裁剪配图、自定义老师抬头、末页独立解析）。"""
    pack = select_weekly_questions(student_id, limit=limit)
    teacher = pack["teacher"]
    student = pack["student"]
    questions = pack["questions"]
    if mark_exported and questions:
        mark_questions_exported(student_id, pack["week_label"], questions)

    brand_title = teacher.get("brand_title") or f"{teacher['name']}专属 · 初中数学本周突破卷"
    base_prefix = base_url.rstrip("/")

    # 构建题目区块（A4 试卷正面）
    q_blocks: List[str] = []
    a_blocks: List[str] = []
    for idx, q in enumerate(questions, start=1):
        img_html = ""
        if q.get("has_diagram") and q.get("original_image_url"):
            img_src = f"{base_prefix}{q['original_image_url']}" if base_prefix else q["original_image_url"]
            img_html = f'<div class="q-img-wrap"><img src="{_esc(img_src)}" alt="题图" /></div>'

        q_blocks.append(
            f"""
            <article class="q-item">
              <div class="q-meta">
                <span class="q-num">第 {idx} 题</span>
                <span class="q-chip">{_esc(q.get('paper_source') or '本周错题')}</span>
                <span class="q-chip">{_esc(q.get('knowledge_point') or '综合')}</span>
                <span class="q-chip warn">原错因：{_esc(q.get('error_reason_tag') or '待复盘')}</span>
                <span class="q-diff">{_difficulty_stars(q.get('difficulty', 2))}</span>
              </div>
              <div class="q-body math-content">{_esc(q.get('confirmed_text') or '')}</div>
              {img_html}
              <div class="work-space">
                <span class="work-hint">解：</span>
                <div class="self-check">□ 一次做对（升级间隔）　□ 仍卡壳（2天后回炉）</div>
              </div>
            </article>
            """
        )

        pitfalls = q.get("pitfalls") or []
        pit_html = (
            f"<div class='ans-pit'><strong>⚠️ 易错提醒：</strong>{_esc('；'.join(pitfalls))}</div>"
            if pitfalls
            else ""
        )
        summary_html = _esc(q.get("summary_card") or "").replace("\n", "<br/>")
        a_blocks.append(
            f"""
            <div class="ans-item">
              <div class="ans-head">
                <strong>第 {idx} 题 · {_esc(q.get('knowledge_point') or '')}</strong>
                <span>母题口诀：{_esc(q.get('mother_model') or '抓核心条件')}</span>
              </div>
              <div class="ans-final math-content"><strong>参考答案：</strong>{_esc(q.get('final_answer') or '见母题解析')}</div>
              <div class="ans-card math-content">{summary_html}</div>
              {pit_html}
            </div>
            """
        )

    if not q_blocks:
        q_blocks.append(
            "<div class='empty-paper'>暂无可导出的错题。请先在学生端完成 1 道题目的伴学闭环，系统将自动归档并排入周末巩固卷！</div>"
        )

    answers_section = ""
    if include_answers and a_blocks:
        answers_section = f"""
        <section class="page-break answer-sheet" id="answer-sheet">
          <div class="sheet-header compact">
            <h2>{_esc(brand_title)} · 家长核对解析页（可撕下留存）</h2>
            <p class="sub">学生：{_esc(student['name'])}（{_esc(student['grade'])}）｜ 周期：{_esc(pack['week_label'])} ｜ 请家长核对后在系统「定期复习」中点击【做对 / 再错】更新遗忘曲线</p>
          </div>
          {''.join(a_blocks)}
        </section>
        """

    parent_token = student.get("parent_token") or ""
    if parent_token:
        online_url = f"{base_prefix}/p/{parent_token}" if base_prefix else f"/p/{parent_token}"
        pdf_href = f"/api/public/parent/{parent_token}/paper/pdf"
    else:
        online_url = f"{base_prefix}/?tab=parent&student={student_id}" if base_prefix else f"/?tab=parent&student={student_id}"
        pdf_href = f"/api/papers/{student_id}/weekly/pdf"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>{_esc(brand_title)} - {_esc(student['name'])}</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" />
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"></script>
  <style>
    @page {{ size: A4; margin: 12mm 14mm; }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
      color: #111827;
      background: #e5e7eb;
      margin: 0;
      padding: 0;
      line-height: 1.55;
    }}
    .print-bar {{
      position: sticky; top: 0; z-index: 50;
      background: #0f172a; color: #fff;
      padding: 10px 20px; display: flex; justify-content: space-between; align-items: center; gap: 12px;
      flex-wrap: wrap;
    }}
    .print-bar button, .print-bar a {{
      background: #2563eb; color: #fff; border: none; border-radius: 8px;
      padding: 7px 14px; font-size: 13px; font-weight: 600; cursor: pointer; text-decoration: none;
    }}
    .print-bar button.sec {{ background: #334155; }}
    .sheet {{
      width: 210mm; min-height: 297mm; margin: 16px auto; background: #fff;
      padding: 14mm 15mm; box-shadow: 0 8px 30px rgba(15, 23, 42, .12);
    }}
    .sheet-header {{
      border-bottom: 2px solid #1e293b; padding-bottom: 10px; margin-bottom: 14px;
      display: flex; justify-content: space-between; align-items: flex-end; gap: 12px;
    }}
    .sheet-header.compact {{ display: block; }}
    .sheet-header h1 {{ margin: 0 0 6px; font-size: 20px; letter-spacing: .5px; }}
    .sheet-header h2 {{ margin: 0 0 4px; font-size: 17px; }}
    .meta-line {{ font-size: 12px; color: #334155; display: flex; gap: 16px; flex-wrap: wrap; }}
    .meta-line span {{ border-bottom: 1px solid #94a3b8; padding-bottom: 1px; }}
    .qr-box {{
      border: 1px solid #cbd5e1; border-radius: 8px; padding: 6px 10px;
      text-align: center; font-size: 10px; color: #475569; min-width: 118px;
    }}
    .qr-badge {{
      font-weight: 700; font-size: 11px; color: #1d4ed8; margin-bottom: 2px;
    }}
    .q-item {{
      border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px 12px; margin-bottom: 12px;
      break-inside: avoid; page-break-inside: avoid;
    }}
    .q-meta {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 6px; font-size: 11px; }}
    .q-num {{ background: #1e293b; color: #fff; padding: 1px 8px; border-radius: 999px; font-weight: 700; }}
    .q-chip {{ background: #f1f5f9; color: #334155; padding: 1px 7px; border-radius: 6px; }}
    .q-chip.warn {{ background: #fef3c7; color: #92400e; }}
    .q-diff {{ margin-left: auto; color: #64748b; font-weight: 600; }}
    .q-body {{ font-size: 13.5px; margin-bottom: 8px; }}
    .q-img-wrap {{ text-align: center; margin: 6px 0 8px; }}
    .q-img-wrap img {{ max-height: 150px; max-width: 85%; border: 1px solid #e2e8f0; border-radius: 4px; }}
    .work-space {{
      min-height: 78px; border-top: 1px dashed #cbd5e1; padding-top: 6px;
      display: flex; flex-direction: column; justify-content: space-between;
    }}
    .work-hint {{ font-size: 12px; color: #64748b; }}
    .self-check {{ text-align: right; font-size: 11px; color: #475569; margin-top: 42px; }}
    .page-break {{ page-break-before: always; break-before: page; margin-top: 20px; }}
    .ans-item {{
      border-left: 3px solid #2563eb; background: #f8fafc; padding: 8px 12px; margin-bottom: 10px;
      border-radius: 0 6px 6px 0; break-inside: avoid; font-size: 12.5px;
    }}
    .ans-head {{ display: flex; justify-content: space-between; gap: 8px; margin-bottom: 4px; color: #1e3a8a; font-size: 12px; flex-wrap: wrap; }}
    .ans-final {{ margin-bottom: 4px; color: #065f46; }}
    .ans-pit {{ margin-top: 4px; color: #92400e; font-size: 12px; }}
    .sub {{ font-size: 12px; color: #475569; margin: 0; }}
    .empty-paper {{ text-align: center; padding: 48px 20px; color: #64748b; border: 1px dashed #cbd5e1; border-radius: 10px; }}
    .sheet-footer {{
      margin-top: 14px; padding-top: 8px; border-top: 1px solid #e2e8f0;
      display: flex; justify-content: space-between; font-size: 11px; color: #64748b;
    }}
    @media print {{
      body {{ background: #fff; }}
      .print-bar {{ display: none !important; }}
      .sheet {{ width: auto; min-height: auto; margin: 0; padding: 0; box-shadow: none; }}
    }}
  </style>
</head>
<body>
  <div class="print-bar">
    <div>📄 <strong>{_esc(brand_title)}</strong>（{_esc(student['name'])} · 共 {len(questions)} 题 · A4 排版就绪）</div>
    <div style="display:flex; gap:8px;">
      <button class="sec" onclick="toggleAnswers()">显示/隐藏末页解析</button>
      <a href="{_esc(pdf_href)}" target="_blank">⬇️ 直接下载 PDF</a>
      <button onclick="window.print()">🖨️ 打印 / 另存为 A4 PDF</button>
    </div>
  </div>

  <main class="sheet">
    <header class="sheet-header">
      <div>
        <h1>{_esc(brand_title)}</h1>
        <div class="meta-line">
          <span>姓名：{_esc(student['name'])}</span>
          <span>年级：{_esc(student['grade'])}</span>
          <span>周期：{_esc(pack['week_label'])}</span>
          <span>日期：{_esc(pack['generated_date'])}</span>
          <span>用时：______ 分钟</span>
          <span>家长签字：__________</span>
        </div>
      </div>
      <div class="qr-box">
        <div class="qr-badge">在线核对 & 记分</div>
        <div>共 {len(questions)} 题 · 建议 25 分钟</div>
        <div style="word-break:break-all; font-size:9px; margin-top:2px;">{_esc(online_url)}</div>
      </div>
    </header>

    <section class="questions">
      {''.join(q_blocks)}
    </section>

    <footer class="sheet-footer">
      <span>{_esc(teacher['name'])} · 数智伴学 AI 错题闭环系统</span>
      <span>遗忘曲线策略：2天 → 7天 → 21天（再错重置2天）</span>
    </footer>

    {answers_section}
  </main>

  <script>
    function toggleAnswers() {{
      const el = document.getElementById('answer-sheet');
      if (el) el.style.display = el.style.display === 'none' ? '' : 'none';
    }}
    window.addEventListener('DOMContentLoaded', () => {{
      if (typeof renderMathInElement === 'function') {{
        renderMathInElement(document.body, {{
          delimiters: [
            {{ left: '$$', right: '$$', display: true }},
            {{ left: '$', right: '$', display: false }}
          ],
          throwOnError: false
        }});
      }}
    }});
  </script>
</body>
</html>"""


def _find_headless_browser() -> Optional[str]:
    candidates = [
        shutil.which("msedge"),
        shutil.which("chrome"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def render_weekly_paper_pdf(student_id: str, base_url: str = "", limit: int = 6) -> Optional[bytes]:
    """若本机存在 Edge/Chrome，直接将 A4 KaTeX 巩固卷无头渲染为真实二进制 PDF 文件。"""
    browser = _find_headless_browser()
    if not browser:
        return None
    html_content = render_weekly_paper_html(
        student_id=student_id,
        base_url=base_url,
        limit=limit,
        include_answers=True,
        mark_exported=True,
    )
    with tempfile.TemporaryDirectory() as tmp:
        html_path = Path(tmp) / "weekly_paper.html"
        pdf_path = Path(tmp) / "weekly_paper.pdf"
        html_path.write_text(html_content, encoding="utf-8")
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--print-to-pdf-no-header",
            f"--print-to-pdf={pdf_path}",
            html_path.as_uri(),
        ]
        try:
            subprocess.run(cmd, check=True, timeout=25, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if pdf_path.exists() and pdf_path.stat().st_size > 500:
                return pdf_path.read_bytes()
        except Exception:
            return None
    return None
