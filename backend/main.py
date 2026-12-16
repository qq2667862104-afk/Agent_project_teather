"""FastAPI 主入口（v2.0）：五阶段伴学状态机 + 家长周报与 A4 巩固卷 PDF + 老师备课看板与席位管理。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend import agent_engine as engine
from backend import database as db
from backend import paper_generator as papers
from backend import review_scheduler as scheduler
from backend.config import APP_VERSION, BASE_DIR, UPLOAD_DIR, config
from backend.knowledge_base import ERROR_REASON_TAGS, KNOWLEDGE_TREE, SAMPLE_PROBLEMS
from backend.llm_client import LLMError, llm_client

FRONTEND_DIR = BASE_DIR / "frontend"

app = FastAPI(title="数智伴学 · 初中数学 AI 伴学智能体 v2", version=APP_VERSION)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup() -> None:
    db.init_db()


app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _resolve_student_id(student_id: str = "") -> str:
    if student_id and db.get_student(student_id):
        return student_id
    students = db.list_students()
    if not students:
        db.ensure_default_tenant()
        students = db.list_students()
    return students[0]["id"]


def _save_upload(content: bytes, filename: str, allowed_exts: tuple[str, ...], default_ext: str) -> str:
    ext = Path(filename or f"file{default_ext}").suffix.lower()
    if ext not in allowed_exts:
        ext = default_ext
    fname = f"{uuid.uuid4().hex[:14]}{ext}"
    (UPLOAD_DIR / fname).write_bytes(content)
    return f"/uploads/{fname}"


# =========================================================
# 请求模型
# =========================================================


class TextSessionRequest(BaseModel):
    student_id: str = ""
    problem_text: str
    has_diagram: bool = False
    difficulty: int = 2


class ConfirmProblemRequest(BaseModel):
    problem_text: str
    has_diagram: Optional[bool] = None
    difficulty: Optional[int] = None
    student_stuck_note: str = ""


class TutorChatRequest(BaseModel):
    message: str = ""
    request_hint: bool = False


class VariantSubmitRequest(BaseModel):
    student_answer: str


class ReviewTaskRequest(BaseModel):
    mode: str = "original"  # original | fresh_variant


class ReviewSubmitRequest(BaseModel):
    mode: str = "original"
    question_text: str = ""
    student_answer: str = ""
    expected_answer: str = ""
    source: str = "app"  # app | paper
    manual_result: Optional[bool] = None


class TimeSimulateRequest(BaseModel):
    add_days: Optional[int] = None
    reset: bool = False


class TeacherUpdateRequest(BaseModel):
    name: Optional[str] = None
    brand_title: Optional[str] = None
    phone: Optional[str] = None


class StudentCreateRequest(BaseModel):
    teacher_id: str = ""
    name: str
    grade: str = "初二"
    parent_contact: str = ""
    parent_webhook: str = ""
    monthly_quota: int = 150
    expire_at: str = ""


class StudentUpdateRequest(BaseModel):
    name: Optional[str] = None
    grade: Optional[str] = None
    parent_contact: Optional[str] = None
    parent_webhook: Optional[str] = None
    monthly_quota: Optional[int] = None
    expire_at: Optional[str] = None


# =========================================================
# 首页 & 配置接口
# =========================================================


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/api/bootstrap")
def get_bootstrap(student_id: str = "") -> Dict[str, Any]:
    db.ensure_default_tenant()
    teacher = db.default_teacher()
    students = db.list_students(teacher["id"])
    active_sid = _resolve_student_id(student_id)
    recent_raw = db.list_recent_sessions(active_sid, limit=8)
    recent = [engine.sanitize_session_for_client(s) for s in recent_raw]
    return {
        "version": APP_VERSION,
        "config": config.to_public_dict(),
        "teacher": teacher,
        "students": students,
        "active_student_id": active_sid,
        "sample_problems": SAMPLE_PROBLEMS,
        "knowledge_tree": KNOWLEDGE_TREE,
        "error_reason_tags": ERROR_REASON_TAGS,
        "recent_sessions": recent,
        "analytics": scheduler.get_student_analytics(active_sid),
    }


@app.get("/api/settings")
def get_settings() -> Dict[str, Any]:
    return config.to_public_dict()


@app.post("/api/settings")
def update_settings(payload: Dict[str, Any]) -> Dict[str, Any]:
    config.save_runtime_override(payload)
    return config.to_public_dict()


@app.post("/api/settings/test")
def test_llm_settings() -> Dict[str, Any]:
    if config.is_demo_mode:
        return {
            "ok": True,
            "demo": True,
            "reply": "当前处于内置免费演示模式，可零成本体验完整五阶段防泄题闭环！",
            "slots": {},
        }
    return llm_client.test_connection()


# =========================================================
# 五阶段学习状态机接口（学生端）
# =========================================================


@app.post("/api/sessions/upload")
async def upload_problem_image(
    file: UploadFile = File(...),
    student_id: str = Form(default=""),
) -> Dict[str, Any]:
    """阶段 0：接收前端框选裁剪后的单道题照片 -> PRE_CHECK_MODEL 轻量预审。"""
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传图片为空")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="图片不能超过 10MB")

    image_url = _save_upload(content, file.filename or "crop.jpg", (".jpg", ".jpeg", ".png", ".webp", ".bmp"), ".jpg")
    mime_type = file.content_type or "image/jpeg"
    sid = _resolve_student_id(student_id)
    try:
        return engine.precheck_image_and_create_session(sid, content, mime_type, image_url)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/text")
def create_text_session(req: TextSessionRequest) -> Dict[str, Any]:
    if not req.problem_text.strip():
        raise HTTPException(status_code=400, detail="请输入题目内容")
    sid = _resolve_student_id(req.student_id)
    try:
        return engine.create_text_session(sid, req.problem_text, req.has_diagram, req.difficulty)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/sessions/{session_id}")
def get_session_detail(session_id: str) -> Dict[str, Any]:
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="学习会话不存在")
    q = db.get_error_question(session["question_id"]) if session.get("question_id") else None
    if q:
        q = {k: v for k, v in q.items() if k != "blueprint"}
    return {"session": engine.sanitize_session_for_client(session), "question": q}


@app.post("/api/sessions/{session_id}/confirm")
def confirm_problem(session_id: str, req: ConfirmProblemRequest) -> Dict[str, Any]:
    """学生二次确认题干 -> 阶段 1 路由生成隐藏蓝图 -> 进入阶段 2 第 1 步启发。"""
    try:
        return engine.confirm_problem_and_start_tutor(
            session_id=session_id,
            confirmed_text=req.problem_text,
            has_diagram=req.has_diagram,
            difficulty=req.difficulty,
            student_stuck_note=req.student_stuck_note,
        )
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/tutor")
def tutor_chat(session_id: str, req: TutorChatRequest) -> Dict[str, Any]:
    """阶段 2：分步启发循环（按步投喂 + 独立裁判 + 3 级梯度提示 + 防泄题）。"""
    try:
        return engine.send_tutor_reply(session_id, req.message, req.request_hint)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variant")
def start_micro_variant(session_id: str) -> Dict[str, Any]:
    """阶段 3：生成严格 1 道同构微变式验收题。"""
    try:
        return engine.enter_variant_practice(session_id)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variant/submit")
def submit_micro_variant(session_id: str, req: VariantSubmitRequest) -> Dict[str, Any]:
    """阶段 3：文字提交微变式答案。"""
    try:
        return engine.submit_variant_answer(session_id, req.student_answer)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variant/photo")
async def submit_micro_variant_photo(session_id: str, file: UploadFile = File(...)) -> Dict[str, Any]:
    """阶段 3：拍照提交微变式手写作答。"""
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传作答图片为空")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="图片不能超过 10MB")
    image_url = _save_upload(content, file.filename or "ans.jpg", (".jpg", ".jpeg", ".png", ".webp"), ".jpg")
    mime_type = file.content_type or "image/jpeg"
    try:
        return engine.submit_variant_photo(session_id, content, mime_type, image_url)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/summarize")
def summarize_and_archive(session_id: str) -> Dict[str, Any]:
    """阶段 4 & 5：输出 <=150 字母题口诀卡片 -> 自动入错题库并排入 2→7→21 复习队列。"""
    try:
        res = engine.enter_summary_and_archive(session_id)
        if res.get("question"):
            res["question"] = {k: v for k, v in res["question"].items() if k != "blueprint"}
        return res
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# =========================================================
# 错题库 & 动态间隔复习接口（2 → 7 → 21 天）
# =========================================================


@app.get("/api/questions")
def list_questions(
    student_id: str = "",
    grade: str = "",
    error_reason: str = "",
    search: str = "",
) -> Dict[str, Any]:
    sid = _resolve_student_id(student_id)
    now = scheduler.get_effective_now()
    items = [
        scheduler._enrich_question(q, now)
        for q in db.list_error_questions(sid, grade=grade, error_reason=error_reason, search=search)
    ]
    return {"items": items, "analytics": scheduler.get_student_analytics(sid)}


@app.delete("/api/questions/{question_id}")
def delete_question(question_id: str) -> Dict[str, Any]:
    db.delete_error_question(question_id)
    return {"ok": True}


@app.get("/api/reviews/due")
def get_due_reviews(student_id: str = "") -> Dict[str, Any]:
    sid = _resolve_student_id(student_id)
    return {
        "analytics": scheduler.get_student_analytics(sid),
        "logs": db.list_review_logs(sid, limit=25),
    }


@app.post("/api/reviews/{question_id}/task")
def create_review_task(question_id: str, req: ReviewTaskRequest) -> Dict[str, Any]:
    try:
        return scheduler.generate_review_task(question_id, mode=req.mode)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/reviews/{question_id}/submit")
def submit_review(question_id: str, req: ReviewSubmitRequest) -> Dict[str, Any]:
    try:
        return scheduler.grade_review_submission(
            question_id=question_id,
            mode=req.mode,
            question_text=req.question_text,
            student_answer=req.student_answer,
            expected_answer=req.expected_answer,
            source=req.source,
            manual_result=req.manual_result,
        )
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/reviews/simulate-time")
def simulate_time_travel(req: TimeSimulateRequest, student_id: str = "") -> Dict[str, Any]:
    sid = _resolve_student_id(student_id)
    new_offset = 0 if req.reset else int(config.simulated_day_offset or 0) + int(req.add_days or 2)
    config.save_runtime_override({"simulated_day_offset": new_offset})
    return {
        "simulated_day_offset": new_offset,
        "analytics": scheduler.get_student_analytics(sid),
    }


# =========================================================
# 家长端：可视化周报 + 到期提醒 + 每周专属 A4 巩固卷（PDF/打印）
# =========================================================


@app.get("/api/parent/{student_id}/weekly-report")
def get_parent_report(student_id: str, days: int = 7) -> Dict[str, Any]:
    try:
        return scheduler.get_parent_weekly_report(_resolve_student_id(student_id), days=days)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/parent/{student_id}/remind")
def push_parent_reminder(student_id: str) -> Dict[str, Any]:
    try:
        return scheduler.push_due_reminder(_resolve_student_id(student_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/papers/{student_id}/weekly/preview")
def preview_weekly_paper(student_id: str, limit: int = 6) -> Dict[str, Any]:
    try:
        return papers.select_weekly_questions(_resolve_student_id(student_id), limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/papers/{student_id}/weekly/print", response_class=HTMLResponse)
def print_weekly_paper(
    student_id: str,
    request: Request,
    limit: int = 6,
    answers: bool = True,
    mark_exported: bool = True,
) -> HTMLResponse:
    sid = _resolve_student_id(student_id)
    base_url = str(request.base_url).rstrip("/")
    html_str = papers.render_weekly_paper_html(
        student_id=sid,
        base_url=base_url,
        limit=limit,
        include_answers=answers,
        mark_exported=mark_exported,
    )
    return HTMLResponse(content=html_str)


@app.get("/api/papers/{student_id}/weekly/pdf")
def download_weekly_paper_pdf(student_id: str, request: Request, limit: int = 6) -> Response:
    sid = _resolve_student_id(student_id)
    base_url = str(request.base_url).rstrip("/")
    pack = papers.select_weekly_questions(sid, limit=limit)
    pdf_bytes = papers.render_weekly_paper_pdf(sid, base_url=base_url, limit=limit)
    if pdf_bytes is None:
        return RedirectResponse(url=f"/api/papers/{sid}/weekly/print?limit={limit}")
    filename = f"{pack['teacher'].get('name', '老师')}_突破卷_{pack['student']['name']}_{pack['week_label']}.pdf"
    encoded = quote(filename)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
    )


# =========================================================
# 老师 / 主理人端：自定义贴牌抬头 + 3 分钟课前备课看板 + 学生席位管理 + 月度真人诊断
# =========================================================


@app.get("/api/teacher/board")
def get_teacher_board(teacher_id: str = "") -> Dict[str, Any]:
    return scheduler.get_teacher_prep_board(teacher_id)


@app.put("/api/teacher/{teacher_id}")
def update_teacher_profile(teacher_id: str, req: TeacherUpdateRequest) -> Dict[str, Any]:
    t = db.get_teacher(teacher_id)
    if not t:
        raise HTTPException(status_code=404, detail="老师档案不存在")
    return db.update_teacher(teacher_id, name=req.name, brand_title=req.brand_title, phone=req.phone)


@app.get("/api/students")
def list_students_api(teacher_id: str = "") -> Dict[str, Any]:
    return {"students": db.list_students(teacher_id)}


@app.post("/api/students")
def create_student_api(req: StudentCreateRequest) -> Dict[str, Any]:
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="学生姓名不能为空")
    return db.create_student(req.model_dump())


@app.put("/api/students/{student_id}")
def update_student_api(student_id: str, req: StudentUpdateRequest) -> Dict[str, Any]:
    if not db.get_student(student_id):
        raise HTTPException(status_code=404, detail="学生席位不存在")
    return db.update_student(student_id, **req.model_dump(exclude_none=True))


@app.post("/api/teacher/diagnoses")
async def create_monthly_diagnosis(
    student_id: str = Form(...),
    month: str = Form(...),
    content: str = Form(default=""),
    audio: Optional[UploadFile] = File(default=None),
) -> Dict[str, Any]:
    """老师发布月底 3~5 分钟真人语音/文字诊断报告（展示在家长端）。"""
    student = db.get_student(student_id)
    if not student:
        raise HTTPException(status_code=404, detail="学生不存在")
    audio_url = ""
    if audio and audio.filename:
        audio_bytes = await audio.read()
        if len(audio_bytes) > 20 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="语音文件不能超过 20MB")
        if audio_bytes:
            audio_url = _save_upload(
                audio_bytes,
                audio.filename,
                (".mp3", ".m4a", ".wav", ".ogg", ".webm", ".aac"),
                ".mp3",
            )
    if not content.strip() and not audio_url:
        raise HTTPException(status_code=400, detail="请填写诊断文字或上传真人语音")
    return db.add_diagnosis(
        {
            "teacher_id": student["teacher_id"],
            "student_id": student_id,
            "month": month.strip(),
            "content": content.strip(),
            "audio_url": audio_url,
        }
    )
