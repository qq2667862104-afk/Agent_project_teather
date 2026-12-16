"""FastAPI 主入口（v2.1）：多角色登录鉴权（学生手机号密码 / 老师端 / 管理员端 / 家长免登专属链接）+ 五阶段伴学状态机。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend import agent_engine as engine
from backend import auth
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


def _save_upload(content: bytes, filename: str, allowed_exts: tuple[str, ...], default_ext: str) -> str:
    ext = Path(filename or f"file{default_ext}").suffix.lower()
    if ext not in allowed_exts:
        ext = default_ext
    fname = f"{uuid.uuid4().hex[:14]}{ext}"
    (UPLOAD_DIR / fname).write_bytes(content)
    return f"/uploads/{fname}"


def _resolve_target_student(user: Dict[str, Any], requested_student_id: str = "") -> Dict[str, Any]:
    """根据当前登录角色解析可访问的目标学生（学生端强制锁死本人）。"""
    if user["role"] == "student":
        return auth.assert_student_access(user, user["id"])
    if requested_student_id:
        return auth.assert_student_access(user, requested_student_id)
    if user["role"] == "teacher":
        stus = db.list_students(user["id"])
        if not stus:
            raise HTTPException(status_code=404, detail="你名下还没有学生席位，请先开通学生席位")
        return stus[0]
    stus = db.list_students()
    if not stus:
        db.ensure_default_tenant()
        stus = db.list_students()
    return stus[0]


def _resolve_parent_student(parent_token: str) -> Dict[str, Any]:
    stu = db.get_student_by_parent_token(parent_token)
    if not stu:
        raise HTTPException(status_code=404, detail="家长专属链接无效或已重置，请联系老师获取最新链接")
    if not stu.get("is_active", True):
        raise HTTPException(status_code=403, detail="该学生席位已停用，请联系老师确认")
    return stu


# =========================================================
# 请求模型
# =========================================================


class LoginRequest(BaseModel):
    role: str  # student | teacher | admin
    account: str  # 学生/老师填手机号，管理员填账号名
    password: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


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
    selected_option_id: str = ""


class VariantSubmitRequest(BaseModel):
    student_answer: str


class ReviewTaskRequest(BaseModel):
    mode: str = "original"


class ReviewSubmitRequest(BaseModel):
    mode: str = "original"
    question_text: str = ""
    student_answer: str = ""
    expected_answer: str = ""
    source: str = "app"
    manual_result: Optional[bool] = None


class ParentCheckoffRequest(BaseModel):
    is_correct: bool


class TimeSimulateRequest(BaseModel):
    add_days: Optional[int] = None
    reset: bool = False


class TeacherCreateRequest(BaseModel):
    name: str
    phone: str
    password: str = "teacher123"
    brand_title: str = ""


class TeacherUpdateRequest(BaseModel):
    name: Optional[str] = None
    brand_title: Optional[str] = None
    phone: Optional[str] = None
    password: Optional[str] = None
    is_active: Optional[bool] = None


class StudentCreateRequest(BaseModel):
    teacher_id: str = ""
    name: str
    grade: str = "初二"
    phone: str
    password: str = "student123"
    parent_contact: str = ""
    parent_webhook: str = ""
    monthly_quota: int = 150
    expire_at: str = ""


class StudentUpdateRequest(BaseModel):
    name: Optional[str] = None
    grade: Optional[str] = None
    phone: Optional[str] = None
    password: Optional[str] = None
    parent_contact: Optional[str] = None
    parent_webhook: Optional[str] = None
    monthly_quota: Optional[int] = None
    expire_at: Optional[str] = None
    is_active: Optional[bool] = None
    rotate_parent_token: Optional[bool] = None


# =========================================================
# 页面入口（主 SPA + 家长免登专属页）
# =========================================================


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/p/{parent_token}")
def serve_parent_portal(parent_token: str) -> FileResponse:
    # 前端根据 pathname `/p/{token}` 自动进入纯净的家长免登专属视图
    return FileResponse(str(FRONTEND_DIR / "index.html"))


# =========================================================
# 多角色认证接口（登录 / 登出 / 当前身份 / 修改密码）
# =========================================================


@app.get("/api/auth/me")
def get_auth_me(request: Request) -> Dict[str, Any]:
    user = auth.resolve_user_from_request(request)
    return {
        "authenticated": bool(user),
        "user": user,
        "version": APP_VERSION,
        "is_demo_mode": config.is_demo_mode,
    }


@app.post("/api/auth/login")
def login(req: LoginRequest, response: Response) -> Dict[str, Any]:
    role = (req.role or "").strip().lower()
    account = (req.account or "").strip()
    pwd = (req.password or "").strip()
    if not account or not pwd:
        raise HTTPException(status_code=400, detail="请输入账号/手机号和密码")

    user_info: Dict[str, Any]
    if role == "student":
        stu = db.get_student_by_phone(account)
        if not stu or not auth.verify_password(pwd, stu.get("password_hash", "")):
            raise HTTPException(status_code=401, detail="手机号或密码错误")
        if not stu.get("is_active", True):
            raise HTTPException(status_code=403, detail="该学生账号已停用，请联系老师")
        t = db.get_teacher(stu.get("teacher_id", "")) or {}
        token = auth.issue_session_token("student", stu["id"], stu.get("teacher_id", ""))
        user_info = {
            "role": "student",
            "id": stu["id"],
            "name": stu["name"],
            "grade": stu.get("grade", ""),
            "phone": stu.get("phone", ""),
            "teacher_id": stu.get("teacher_id", ""),
            "brand_title": t.get("brand_title", ""),
        }
    elif role == "teacher":
        t = db.get_teacher_by_phone(account)
        if not t or not auth.verify_password(pwd, t.get("password_hash", "")):
            raise HTTPException(status_code=401, detail="老师手机号或密码错误")
        if not t.get("is_active", True):
            raise HTTPException(status_code=403, detail="该老师账号已被停用，请联系平台管理员")
        token = auth.issue_session_token("teacher", t["id"], t["id"])
        user_info = {
            "role": "teacher",
            "id": t["id"],
            "name": t["name"],
            "phone": t.get("phone", ""),
            "brand_title": t.get("brand_title", ""),
            "teacher_id": t["id"],
        }
    elif role == "admin":
        adm = db.get_admin_by_username(account)
        if not adm or not auth.verify_password(pwd, adm.get("password_hash", "")):
            raise HTTPException(status_code=401, detail="管理员账号或密码错误")
        token = auth.issue_session_token("admin", adm["id"], "")
        user_info = {
            "role": "admin",
            "id": adm["id"],
            "username": adm["username"],
            "name": adm["name"],
            "teacher_id": "",
        }
    else:
        raise HTTPException(status_code=400, detail="不支持的登录角色")

    response.set_cookie(
        key=auth.COOKIE_NAME,
        value=token,
        max_age=auth.TOKEN_TTL_SECONDS,
        httponly=True,
        samesite="lax",
    )
    return {"ok": True, "user": user_info, "token": token}


@app.post("/api/auth/logout")
def logout(response: Response) -> Dict[str, Any]:
    response.delete_cookie(auth.COOKIE_NAME)
    return {"ok": True}


@app.post("/api/auth/change-password")
def change_password(req: ChangePasswordRequest, user: Dict[str, Any] = Depends(auth.require_user)) -> Dict[str, Any]:
    new_pwd = req.new_password.strip()
    if len(new_pwd) < 6:
        raise HTTPException(status_code=400, detail="新密码长度不能少于 6 位")
    role = user["role"]
    if role == "student":
        rec = db.get_student(user["id"])
        if not rec or not auth.verify_password(req.old_password, rec.get("password_hash", "")):
            raise HTTPException(status_code=400, detail="原密码不正确")
        db.update_student(user["id"], password=new_pwd)
    elif role == "teacher":
        rec = db.get_teacher(user["id"])
        if not rec or not auth.verify_password(req.old_password, rec.get("password_hash", "")):
            raise HTTPException(status_code=400, detail="原密码不正确")
        db.update_teacher(user["id"], password=new_pwd)
    elif role == "admin":
        rec = db.get_admin(user["id"])
        if not rec or not auth.verify_password(req.old_password, rec.get("password_hash", "")):
            raise HTTPException(status_code=400, detail="原密码不正确")
        db.update_admin_password(user["id"], new_pwd)
    return {"ok": True}


# =========================================================
# 按角色隔离的初始化接口（Bootstrap）
# =========================================================


@app.get("/api/bootstrap")
def get_bootstrap(
    request: Request,
    student_id: str = "",
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    base_url = str(request.base_url).rstrip("/")
    role = user["role"]

    if role == "student":
        stu = db.get_student(user["id"])
        assert stu is not None
        teacher = auth.sanitize_user_record(db.get_teacher(stu["teacher_id"]))
        recent = [engine.sanitize_session_for_client(s) for s in db.list_recent_sessions(stu["id"], limit=8)]
        return {
            "version": APP_VERSION,
            "user": user,
            "is_demo_mode": config.is_demo_mode,
            "teacher": teacher,
            "students": [auth.sanitize_user_record(stu)],
            "active_student_id": stu["id"],
            "sample_problems": SAMPLE_PROBLEMS,
            "error_reason_tags": ERROR_REASON_TAGS,
            "recent_sessions": recent,
            "analytics": scheduler.get_student_analytics(stu["id"]),
        }

    if role == "teacher":
        teacher = auth.sanitize_user_record(db.get_teacher(user["id"]))
        raw_stus = db.list_students(user["id"])
        stus = []
        for s in raw_stus:
            clean = auth.sanitize_user_record(s) or {}
            clean["parent_link"] = f"{base_url}/p/{clean.get('parent_token', '')}" if clean.get("parent_token") else ""
            stus.append(clean)
        active_sid = ""
        if student_id and any(s["id"] == student_id for s in stus):
            active_sid = student_id
        elif stus:
            active_sid = stus[0]["id"]
        return {
            "version": APP_VERSION,
            "user": user,
            "is_demo_mode": config.is_demo_mode,
            "teacher": teacher,
            "students": stus,
            "active_student_id": active_sid,
            "sample_problems": SAMPLE_PROBLEMS,
            "error_reason_tags": ERROR_REASON_TAGS,
            "recent_sessions": [engine.sanitize_session_for_client(s) for s in db.list_recent_sessions(active_sid, limit=8)]
            if active_sid
            else [],
            "analytics": scheduler.get_student_analytics(active_sid) if active_sid else None,
        }

    # admin：设计者/平台管理员，完整配置与全局视野
    teachers = [auth.sanitize_user_record(t) for t in db.list_teachers()]
    raw_stus = db.list_students()
    stus = []
    for s in raw_stus:
        clean = auth.sanitize_user_record(s) or {}
        clean["parent_link"] = f"{base_url}/p/{clean.get('parent_token', '')}" if clean.get("parent_token") else ""
        stus.append(clean)
    active_sid = student_id if any(s["id"] == student_id for s in stus) else (stus[0]["id"] if stus else "")
    return {
        "version": APP_VERSION,
        "user": user,
        "is_demo_mode": config.is_demo_mode,
        "config": config.to_public_dict(),
        "teacher": teachers[0] if teachers else None,
        "teachers": teachers,
        "students": stus,
        "active_student_id": active_sid,
        "sample_problems": SAMPLE_PROBLEMS,
        "knowledge_tree": KNOWLEDGE_TREE,
        "error_reason_tags": ERROR_REASON_TAGS,
        "recent_sessions": [engine.sanitize_session_for_client(s) for s in db.list_recent_sessions(active_sid, limit=8)]
        if active_sid
        else [],
        "analytics": scheduler.get_student_analytics(active_sid) if active_sid else None,
    }


# =========================================================
# 管理员专属接口：三插槽模型配置 / 老师账号管理 / 全平台大盘 / 时光机
# =========================================================


@app.get("/api/settings")
def get_settings(user: Dict[str, Any] = Depends(auth.require_roles("admin"))) -> Dict[str, Any]:
    return config.to_public_dict()


@app.post("/api/settings")
def update_settings(payload: Dict[str, Any], user: Dict[str, Any] = Depends(auth.require_roles("admin"))) -> Dict[str, Any]:
    config.save_runtime_override(payload)
    return config.to_public_dict()


@app.post("/api/settings/test")
def test_llm_settings(user: Dict[str, Any] = Depends(auth.require_roles("admin"))) -> Dict[str, Any]:
    if config.is_demo_mode:
        return {
            "ok": True,
            "demo": True,
            "reply": "当前处于内置免费演示模式，可零成本体验完整五阶段防泄题闭环！",
            "slots": {},
        }
    return llm_client.test_connection()


@app.get("/api/admin/overview")
def admin_overview(user: Dict[str, Any] = Depends(auth.require_roles("admin"))) -> Dict[str, Any]:
    return scheduler.get_admin_platform_overview()


@app.post("/api/admin/teachers")
def admin_create_teacher(req: TeacherCreateRequest, user: Dict[str, Any] = Depends(auth.require_roles("admin"))) -> Dict[str, Any]:
    try:
        t = db.create_teacher(req.model_dump())
        return auth.sanitize_user_record(t) or {}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/admin/teachers/{teacher_id}")
def admin_update_teacher(
    teacher_id: str,
    req: TeacherUpdateRequest,
    user: Dict[str, Any] = Depends(auth.require_roles("admin")),
) -> Dict[str, Any]:
    if not db.get_teacher(teacher_id):
        raise HTTPException(status_code=404, detail="老师账号不存在")
    try:
        t = db.update_teacher(teacher_id, **req.model_dump(exclude_none=True))
        return auth.sanitize_user_record(t) or {}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/reviews/simulate-time")
def simulate_time_travel(
    req: TimeSimulateRequest,
    student_id: str = "",
    user: Dict[str, Any] = Depends(auth.require_roles("admin")),
) -> Dict[str, Any]:
    """时光机调试工具（仅管理员可用，学生端与外部老师不可见）。"""
    stu = _resolve_target_student(user, student_id)
    new_offset = 0 if req.reset else int(config.simulated_day_offset or 0) + int(req.add_days or 2)
    config.save_runtime_override({"simulated_day_offset": new_offset})
    return {
        "simulated_day_offset": new_offset,
        "analytics": scheduler.get_student_analytics(stu["id"]),
    }


# =========================================================
# 学生伴学五阶段状态机接口（严格按 student_id 隔离）
# =========================================================


@app.post("/api/sessions/upload")
async def upload_problem_image(
    file: UploadFile = File(...),
    student_id: str = Form(default=""),
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    stu = _resolve_target_student(user, student_id)
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传图片为空")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="图片不能超过 10MB")
    image_url = _save_upload(content, file.filename or "crop.jpg", (".jpg", ".jpeg", ".png", ".webp", ".bmp"), ".jpg")
    mime_type = file.content_type or "image/jpeg"
    try:
        return engine.precheck_image_and_create_session(stu["id"], content, mime_type, image_url)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/text")
def create_text_session(req: TextSessionRequest, user: Dict[str, Any] = Depends(auth.require_user)) -> Dict[str, Any]:
    if not req.problem_text.strip():
        raise HTTPException(status_code=400, detail="请输入题目内容")
    stu = _resolve_target_student(user, req.student_id)
    try:
        return engine.create_text_session(stu["id"], req.problem_text, req.has_diagram, req.difficulty)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _require_session_owner(session_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="学习会话不存在")
    auth.assert_student_access(user, session["student_id"])
    return session


@app.get("/api/sessions/{session_id}")
def get_session_detail(session_id: str, user: Dict[str, Any] = Depends(auth.require_user)) -> Dict[str, Any]:
    session = _require_session_owner(session_id, user)
    q = db.get_error_question(session["question_id"]) if session.get("question_id") else None
    if q:
        q = {k: v for k, v in q.items() if k != "blueprint"}
    return {"session": engine.sanitize_session_for_client(session), "question": q}


@app.post("/api/sessions/{session_id}/confirm")
def confirm_problem(
    session_id: str,
    req: ConfirmProblemRequest,
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    _require_session_owner(session_id, user)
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
def tutor_chat(
    session_id: str,
    req: TutorChatRequest,
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    _require_session_owner(session_id, user)
    try:
        return engine.send_tutor_reply(session_id, req.message, req.request_hint, req.selected_option_id)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/tutor/photo")
async def tutor_chat_photo(
    session_id: str,
    file: UploadFile = File(...),
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    """阶段 2：拍草稿纸 / 粘贴手写推导截图提交当前步骤。"""
    _require_session_owner(session_id, user)
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传草稿图片为空")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="图片不能超过 10MB")
    image_url = _save_upload(content, file.filename or "scratch.jpg", (".jpg", ".jpeg", ".png", ".webp"), ".jpg")
    mime_type = file.content_type or "image/jpeg"
    try:
        return engine.send_tutor_photo(session_id, content, mime_type, image_url)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variant")
def start_micro_variant(session_id: str, user: Dict[str, Any] = Depends(auth.require_user)) -> Dict[str, Any]:
    _require_session_owner(session_id, user)
    try:
        return engine.enter_variant_practice(session_id)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variant/submit")
def submit_micro_variant(
    session_id: str,
    req: VariantSubmitRequest,
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    _require_session_owner(session_id, user)
    try:
        return engine.submit_variant_answer(session_id, req.student_answer)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/variant/photo")
async def submit_micro_variant_photo(
    session_id: str,
    file: UploadFile = File(...),
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    _require_session_owner(session_id, user)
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
def summarize_and_archive(session_id: str, user: Dict[str, Any] = Depends(auth.require_user)) -> Dict[str, Any]:
    _require_session_owner(session_id, user)
    try:
        res = engine.enter_summary_and_archive(session_id)
        if res.get("question"):
            res["question"] = {k: v for k, v in res["question"].items() if k != "blueprint"}
        return res
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# =========================================================
# 错题库 & 动态间隔复习接口（按学生隔离）
# =========================================================


@app.get("/api/questions")
def list_questions(
    student_id: str = "",
    grade: str = "",
    error_reason: str = "",
    search: str = "",
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    stu = _resolve_target_student(user, student_id)
    now = scheduler.get_effective_now()
    items = [
        scheduler._enrich_question(q, now)
        for q in db.list_error_questions(stu["id"], grade=grade, error_reason=error_reason, search=search)
    ]
    return {"items": items, "analytics": scheduler.get_student_analytics(stu["id"])}


@app.delete("/api/questions/{question_id}")
def delete_question(question_id: str, user: Dict[str, Any] = Depends(auth.require_user)) -> Dict[str, Any]:
    q = db.get_error_question(question_id)
    if not q:
        raise HTTPException(status_code=404, detail="错题不存在")
    auth.assert_student_access(user, q["student_id"])
    db.delete_error_question(question_id)
    return {"ok": True}


@app.get("/api/reviews/due")
def get_due_reviews(student_id: str = "", user: Dict[str, Any] = Depends(auth.require_user)) -> Dict[str, Any]:
    stu = _resolve_target_student(user, student_id)
    return {
        "analytics": scheduler.get_student_analytics(stu["id"]),
        "logs": db.list_review_logs(stu["id"], limit=25),
    }


@app.post("/api/reviews/{question_id}/task")
def create_review_task(
    question_id: str,
    req: ReviewTaskRequest,
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    q = db.get_error_question(question_id)
    if not q:
        raise HTTPException(status_code=404, detail="错题不存在")
    auth.assert_student_access(user, q["student_id"])
    try:
        return scheduler.generate_review_task(question_id, mode=req.mode)
    except (ValueError, LLMError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/reviews/{question_id}/submit")
def submit_review(
    question_id: str,
    req: ReviewSubmitRequest,
    user: Dict[str, Any] = Depends(auth.require_user),
) -> Dict[str, Any]:
    q = db.get_error_question(question_id)
    if not q:
        raise HTTPException(status_code=404, detail="错题不存在")
    auth.assert_student_access(user, q["student_id"])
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


# =========================================================
# 家长端免登专属链接接口（凭 parent_token 访问，严格限定单名学生）
# =========================================================


@app.get("/api/public/parent/{parent_token}/report")
def public_parent_report(parent_token: str, days: int = 7) -> Dict[str, Any]:
    stu = _resolve_parent_student(parent_token)
    return {
        "report": scheduler.get_parent_weekly_report(stu["id"], days=days),
        "paper": papers.select_weekly_questions(stu["id"], limit=6),
    }


@app.post("/api/public/parent/{parent_token}/checkoff/{question_id}")
def public_parent_checkoff(parent_token: str, question_id: str, req: ParentCheckoffRequest) -> Dict[str, Any]:
    stu = _resolve_parent_student(parent_token)
    q = db.get_error_question(question_id)
    if not q or q["student_id"] != stu["id"]:
        raise HTTPException(status_code=404, detail="错题不存在")
    return scheduler.grade_review_submission(
        question_id=question_id,
        mode="original",
        question_text=q["confirmed_text"],
        student_answer="",
        source="paper",
        manual_result=req.is_correct,
    )


@app.get("/api/public/parent/{parent_token}/paper/print", response_class=HTMLResponse)
def public_parent_paper_print(parent_token: str, request: Request, limit: int = 6, answers: bool = True) -> HTMLResponse:
    stu = _resolve_parent_student(parent_token)
    base_url = str(request.base_url).rstrip("/")
    return HTMLResponse(
        papers.render_weekly_paper_html(stu["id"], base_url=base_url, limit=limit, include_answers=answers, mark_exported=True)
    )


@app.get("/api/public/parent/{parent_token}/paper/pdf")
def public_parent_paper_pdf(parent_token: str, request: Request, limit: int = 6) -> Response:
    stu = _resolve_parent_student(parent_token)
    base_url = str(request.base_url).rstrip("/")
    pack = papers.select_weekly_questions(stu["id"], limit=limit)
    pdf_bytes = papers.render_weekly_paper_pdf(stu["id"], base_url=base_url, limit=limit)
    if pdf_bytes is None:
        return RedirectResponse(url=f"/api/public/parent/{parent_token}/paper/print?limit={limit}")
    filename = f"{pack['teacher'].get('name', '老师')}_突破卷_{pack['student']['name']}_{pack['week_label']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


# =========================================================
# 老师 / 管理员查看家长周报 & 巩固卷接口（鉴权隔离）
# =========================================================


@app.get("/api/parent/{student_id}/weekly-report")
def get_parent_report(
    student_id: str,
    days: int = 7,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    stu = auth.assert_student_access(user, student_id)
    return scheduler.get_parent_weekly_report(stu["id"], days=days)


@app.post("/api/parent/{student_id}/remind")
def push_parent_reminder(
    student_id: str,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    stu = auth.assert_student_access(user, student_id)
    return scheduler.push_due_reminder(stu["id"])


@app.get("/api/papers/{student_id}/weekly/preview")
def preview_weekly_paper(
    student_id: str,
    limit: int = 6,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    stu = auth.assert_student_access(user, student_id)
    return papers.select_weekly_questions(stu["id"], limit=limit)


@app.get("/api/papers/{student_id}/weekly/print", response_class=HTMLResponse)
def print_weekly_paper(
    student_id: str,
    request: Request,
    limit: int = 6,
    answers: bool = True,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> HTMLResponse:
    stu = auth.assert_student_access(user, student_id)
    base_url = str(request.base_url).rstrip("/")
    return HTMLResponse(
        papers.render_weekly_paper_html(stu["id"], base_url=base_url, limit=limit, include_answers=answers, mark_exported=True)
    )


@app.get("/api/papers/{student_id}/weekly/pdf")
def download_weekly_paper_pdf(
    student_id: str,
    request: Request,
    limit: int = 6,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Response:
    stu = auth.assert_student_access(user, student_id)
    base_url = str(request.base_url).rstrip("/")
    pack = papers.select_weekly_questions(stu["id"], limit=limit)
    pdf_bytes = papers.render_weekly_paper_pdf(stu["id"], base_url=base_url, limit=limit)
    if pdf_bytes is None:
        return RedirectResponse(url=f"/api/papers/{stu['id']}/weekly/print?limit={limit}")
    filename = f"{pack['teacher'].get('name', '老师')}_突破卷_{pack['student']['name']}_{pack['week_label']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


# =========================================================
# 老师端接口（严格隔离 teacher_id，不暴露底层 API 成本底价）
# =========================================================


@app.get("/api/teacher/board")
def get_teacher_board(
    request: Request,
    teacher_id: str = "",
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    target_tid = user["id"] if user["role"] == "teacher" else (teacher_id or db.default_teacher()["id"])
    board = scheduler.get_teacher_prep_board(target_tid)
    base_url = str(request.base_url).rstrip("/")
    for card in board["students"]:
        pt = card["student"].get("parent_token") or ""
        card["parent_link"] = f"{base_url}/p/{pt}" if pt else ""
        if user["role"] != "admin":
            # 合作家教老师不暴露平台底层 API 成本底价
            card.pop("estimated_cost_rmb", None)
            card.pop("usage_breakdown", None)
    if user["role"] != "admin":
        board.pop("total_estimated_cost_rmb", None)
    return board


@app.put("/api/teacher/{teacher_id}")
def update_teacher_profile(
    teacher_id: str,
    req: TeacherUpdateRequest,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    if user["role"] == "teacher" and teacher_id != user["id"]:
        raise HTTPException(status_code=403, detail="只能修改自己的老师档案")
    if not db.get_teacher(teacher_id):
        raise HTTPException(status_code=404, detail="老师档案不存在")
    fields = req.model_dump(exclude_none=True)
    if user["role"] != "admin":
        fields.pop("is_active", None)
    try:
        return auth.sanitize_user_record(db.update_teacher(teacher_id, **fields)) or {}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/students")
def list_students_api(
    teacher_id: str = "",
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    tid = user["id"] if user["role"] == "teacher" else teacher_id
    return {"students": [auth.sanitize_user_record(s) for s in db.list_students(tid)]}


@app.post("/api/students")
def create_student_api(
    req: StudentCreateRequest,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="学生姓名不能为空")
    payload = req.model_dump()
    if user["role"] == "teacher":
        payload["teacher_id"] = user["id"]
    try:
        stu = db.create_student(payload)
        return auth.sanitize_user_record(stu) or {}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/students/{student_id}")
def update_student_api(
    student_id: str,
    req: StudentUpdateRequest,
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    auth.assert_student_access(user, student_id)
    try:
        stu = db.update_student(student_id, **req.model_dump(exclude_none=True))
        return auth.sanitize_user_record(stu) or {}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/teacher/diagnoses")
async def create_monthly_diagnosis(
    student_id: str = Form(...),
    month: str = Form(...),
    content: str = Form(default=""),
    audio: Optional[UploadFile] = File(default=None),
    user: Dict[str, Any] = Depends(auth.require_roles("teacher", "admin")),
) -> Dict[str, Any]:
    stu = auth.assert_student_access(user, student_id)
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
            "teacher_id": stu["teacher_id"],
            "student_id": stu["id"],
            "month": month.strip(),
            "content": content.strip(),
            "audio_url": audio_url,
        }
    )
