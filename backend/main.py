"""FastAPI 主入口：提供智能体全链路 REST API 并托管 Web 前端。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import agent_engine as engine
from backend import database as db
from backend import review_scheduler as scheduler
from backend.config import BASE_DIR, UPLOAD_DIR, config
from backend.knowledge_base import ERROR_REASON_TAGS, KNOWLEDGE_TREE, SAMPLE_PROBLEMS
from backend.llm_client import LLMError, llm_client

FRONTEND_DIR = BASE_DIR / "frontend"

app = FastAPI(title="数智伴学 · 初中数学 AI 智能体", version="1.0.0")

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


# 静态资源挂载（上传的题目照片 & 前端文件）
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


# =========================
# 请求体模型
# =========================


class TextSessionRequest(BaseModel):
    problem_text: str
    geometry_desc: str = ""


class ConfirmProblemRequest(BaseModel):
    problem_text: str
    geometry_desc: str = ""
    student_stuck_note: str = ""


class TutorChatRequest(BaseModel):
    message: str = ""
    request_hint: bool = False


class VariantStartRequest(BaseModel):
    count: int = Field(default=3, ge=2, le=3)


class VariantSubmitRequest(BaseModel):
    variant_index: int
    student_answer: str


class ReviewTaskRequest(BaseModel):
    mode: str = "original"  # original | fresh_variant


class ReviewSubmitRequest(BaseModel):
    mode: str = "original"
    question_text: str
    student_answer: str
    expected_answer: str = ""


class SettingsUpdateRequest(BaseModel):
    provider: Optional[str] = None
    text_api_key: Optional[str] = None
    text_base_url: Optional[str] = None
    text_model: Optional[str] = None
    vision_api_key: Optional[str] = None
    vision_base_url: Optional[str] = None
    vision_model: Optional[str] = None
    review_strategy: Optional[str] = None
    simulated_day_offset: Optional[int] = None


class TimeSimulateRequest(BaseModel):
    add_days: Optional[int] = None
    reset: bool = False


# =========================
# 基础与配置接口
# =========================


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/api/bootstrap")
def get_bootstrap() -> Dict[str, Any]:
    """首页初始化数据：配置状态、示例题、知识树、最近会话、到期复习提醒。"""
    return {
        "config": config.to_public_dict(),
        "sample_problems": SAMPLE_PROBLEMS,
        "knowledge_tree": KNOWLEDGE_TREE,
        "error_reason_tags": ERROR_REASON_TAGS,
        "recent_sessions": db.list_recent_sessions(limit=8),
        "analytics": scheduler.get_dashboard_analytics(),
    }


@app.get("/api/settings")
def get_settings() -> Dict[str, Any]:
    return config.to_public_dict()


@app.post("/api/settings")
def update_settings(req: SettingsUpdateRequest) -> Dict[str, Any]:
    updates = req.model_dump(exclude_none=True)
    # 若前端传入空字符串代表不覆盖原有 Key；若传 "__CLEAR__" 则清空回到演示模式
    for k in ("text_api_key", "vision_api_key"):
        if k in updates:
            if updates[k] == "":
                del updates[k]
            elif updates[k] == "__CLEAR__":
                updates[k] = ""
    config.save_runtime_override(updates)
    return config.to_public_dict()


@app.post("/api/settings/test")
def test_llm_settings() -> Dict[str, Any]:
    if config.is_demo_mode:
        return {"ok": True, "demo": True, "reply": "当前处于内置免费演示模式，可立即体验完整流程！"}
    try:
        return llm_client.test_connection()
    except LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# =========================
# 学习闭环状态机接口
# =========================


@app.post("/api/sessions/upload")
async def upload_problem_image(file: UploadFile = File(...)) -> Dict[str, Any]:
    """第 1 步：拍照/上传图片 -> 视觉大模型识别题目。"""
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传的图片为空")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="图片大小不能超过 10MB")

    ext = Path(file.filename or "problem.jpg").suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        ext = ".jpg"
    fname = f"{uuid.uuid4().hex[:12]}{ext}"
    save_path = UPLOAD_DIR / fname
    save_path.write_bytes(content)

    mime_type = file.content_type or "image/jpeg"
    try:
        return engine.recognize_image_and_create_session(
            image_bytes=content,
            mime_type=mime_type,
            image_url=f"/uploads/{fname}",
        )
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/sessions/text")
def create_text_session(req: TextSessionRequest) -> Dict[str, Any]:
    if not req.problem_text.strip():
        raise HTTPException(status_code=400, detail="请输入题目内容")
    return engine.create_text_session(req.problem_text, req.geometry_desc)


@app.get("/api/sessions/{session_id}")
def get_session_detail(session_id: str) -> Dict[str, Any]:
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="学习会话不存在")
    mistake = db.get_mistake(session["mistake_id"]) if session.get("mistake_id") else None
    return {"session": session, "mistake": mistake}


@app.post("/api/sessions/{session_id}/confirm")
def confirm_problem(session_id: str, req: ConfirmProblemRequest) -> Dict[str, Any]:
    """确认题干无误 -> 启动苏格拉底启发式讲解。"""
    try:
        return engine.confirm_problem_and_start_tutor(
            session_id=session_id,
            problem_text=req.problem_text,
            geometry_desc=req.geometry_desc,
            student_stuck_note=req.student_stuck_note,
        )
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/tutor")
def tutor_chat(session_id: str, req: TutorChatRequest) -> Dict[str, Any]:
    """第 2 步：启发式讲解互动。"""
    try:
        return engine.send_tutor_reply(
            session_id=session_id,
            user_message=req.message,
            request_hint=req.request_hint,
        )
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/expand")
def expand_knowledge(session_id: str) -> Dict[str, Any]:
    """第 3 步：拓展关联知识点 + 高频易错点。"""
    try:
        return engine.enter_knowledge_expand(session_id)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variants")
def start_variants(session_id: str, req: VariantStartRequest) -> Dict[str, Any]:
    """第 4 步：生成强制闯关变式题（2-3题）。"""
    try:
        return engine.enter_variant_practice(session_id, count=req.count)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variants/submit")
def submit_variant(session_id: str, req: VariantSubmitRequest) -> Dict[str, Any]:
    """批改单道变式题作答。"""
    try:
        return engine.submit_variant_answer(
            session_id=session_id,
            variant_index=req.variant_index,
            student_answer=req.student_answer,
        )
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/summarize")
def summarize_and_archive(session_id: str) -> Dict[str, Any]:
    """第 5 & 6 步：全部变式通关后，提炼解题套路并自动归档至个人错题库。"""
    try:
        return engine.enter_summary_and_archive(session_id)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# =========================
# 个人错题本 & 定期复习接口
# =========================


@app.get("/api/mistakes")
def get_mistakes(
    grade: str = "",
    knowledge_point: str = "",
    error_reason: str = "",
    search: str = "",
) -> Dict[str, Any]:
    now = scheduler.get_effective_now()
    items = [
        scheduler._enrich_mistake_due_status(m, now)
        for m in db.list_mistakes(
            grade=grade,
            knowledge_point=knowledge_point,
            error_reason=error_reason,
            search=search,
        )
    ]
    return {"items": items, "analytics": scheduler.get_dashboard_analytics()}


@app.delete("/api/mistakes/{mistake_id}")
def remove_mistake(mistake_id: str) -> Dict[str, Any]:
    db.delete_mistake(mistake_id)
    return {"ok": True}


@app.get("/api/reviews/due")
def get_due_reviews() -> Dict[str, Any]:
    return {
        "analytics": scheduler.get_dashboard_analytics(),
        "logs": db.list_review_logs(limit=20),
    }


@app.post("/api/reviews/{mistake_id}/task")
def start_review_task(mistake_id: str, req: ReviewTaskRequest) -> Dict[str, Any]:
    """为到期错题生成复习任务（原题重做 / AI 新变式题）。"""
    try:
        return scheduler.generate_review_task(mistake_id, mode=req.mode)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/reviews/{mistake_id}/submit")
def submit_review(mistake_id: str, req: ReviewSubmitRequest) -> Dict[str, Any]:
    """提交复习答案，更新掌握度并安排下一轮复习。"""
    try:
        return scheduler.grade_review_submission(
            mistake_id=mistake_id,
            mode=req.mode,
            question_text=req.question_text,
            student_answer=req.student_answer,
            expected_answer=req.expected_answer,
        )
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/reviews/simulate-time")
def simulate_time_travel(req: TimeSimulateRequest) -> Dict[str, Any]:
    """时光机测试接口：支持快进 +15 天 / +30 天，立即触发到期错题主动推送！"""
    if req.reset:
        new_offset = 0
    else:
        new_offset = int(config.simulated_day_offset or 0) + int(req.add_days or 15)
    config.save_runtime_override({"simulated_day_offset": new_offset})
    return {
        "simulated_day_offset": new_offset,
        "analytics": scheduler.get_dashboard_analytics(),
    }
