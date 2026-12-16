"""SQLite 数据层（v2）：多租户预留（teacher_id / student_id）+ 错题库 + 间隔复习调度 + 成本用量。

表结构严格对齐《v2 产品需求与架构设计文档》第五章：
- teachers          老师/主理人（贴牌抬头、未来 B2B2C 分润）
- students          学生席位（月度额度、有效期，按席位计费与风控隔离）
- sessions          单题辅导会话（含【隐藏蓝图】，绝不完整下发前端/对话模型）
- error_questions   错题库核心表
- review_schedules  动态间隔复习调度（2 → 7 → 21 天，再错重置 2 天）
- review_logs       复习轨迹
- usage_logs        模型调用用量（成本核算 / 防薅羊毛）
- diagnoses         老师月度真人诊断
- paper_exports     每周巩固卷导出记录
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Dict, Iterator, List, Optional

from backend.auth import generate_parent_token, hash_password
from backend.config import DB_PATH, config
from backend.knowledge_base import normalize_error_reason

JSON_FIELDS = {
    "sessions": {
        "blueprint": "blueprint_json",
        "messages": "messages_json",
        "step_log": "step_log_json",
        "variant": "variant_json",
        "summary": "summary_json",
    },
    "error_questions": {
        "blueprint": "blueprint_json",
        "knowledge_tags": "knowledge_tags_json",
        "pitfalls": "pitfalls_json",
        "variant": "variant_json",
    },
    "paper_exports": {"question_ids": "question_ids_json"},
}


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def effective_now() -> datetime:
    """叠加“时光机”偏移后的当前时间，方便测试 2/7/21 天后的到期复习。"""
    return datetime.now() + timedelta(days=int(config.simulated_day_offset or 0))


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS admins (
    id              TEXT PRIMARY KEY,
    username        TEXT UNIQUE NOT NULL,
    name            TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS teachers (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    brand_title     TEXT DEFAULT '',
    phone           TEXT DEFAULT '',
    password_hash   TEXT DEFAULT '',
    is_active       INTEGER DEFAULT 1,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS students (
    id              TEXT PRIMARY KEY,
    teacher_id      TEXT REFERENCES teachers(id),
    name            TEXT NOT NULL,
    grade           TEXT DEFAULT '初二',
    phone           TEXT DEFAULT '',
    password_hash   TEXT DEFAULT '',
    parent_token    TEXT DEFAULT '',
    is_active       INTEGER DEFAULT 1,
    parent_contact  TEXT DEFAULT '',
    parent_webhook  TEXT DEFAULT '',
    monthly_quota   INTEGER DEFAULT 150,
    expire_at       TEXT DEFAULT '',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id                    TEXT PRIMARY KEY,
    student_id            TEXT REFERENCES students(id),
    teacher_id            TEXT DEFAULT '',
    stage                 TEXT NOT NULL,
    problem_text          TEXT DEFAULT '',
    image_url             TEXT DEFAULT '',
    has_diagram           INTEGER DEFAULT 0,
    difficulty            INTEGER DEFAULT 2,
    precheck_note         TEXT DEFAULT '',
    route                 TEXT DEFAULT '',
    blueprint_json        TEXT DEFAULT '{}',
    current_step          INTEGER DEFAULT 0,
    hint_level            INTEGER DEFAULT 0,
    step_attempts         INTEGER DEFAULT 0,
    step_log_json         TEXT DEFAULT '[]',
    messages_json         TEXT DEFAULT '[]',
    variant_json          TEXT DEFAULT '{}',
    summary_json          TEXT DEFAULT '{}',
    detected_error_reason TEXT DEFAULT '',
    leak_blocked_count    INTEGER DEFAULT 0,
    question_id           TEXT DEFAULT '',
    started_at            TEXT DEFAULT '',
    finished_at           TEXT DEFAULT '',
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS error_questions (
    id                  TEXT PRIMARY KEY,
    student_id          TEXT REFERENCES students(id),
    teacher_id          TEXT DEFAULT '',
    session_id          TEXT DEFAULT '',
    original_image_url  TEXT DEFAULT '',
    confirmed_text      TEXT NOT NULL,
    has_diagram         INTEGER DEFAULT 0,
    difficulty          INTEGER DEFAULT 2,
    blueprint_json      TEXT DEFAULT '{}',
    knowledge_tags_json TEXT DEFAULT '[]',
    grade               TEXT DEFAULT '',
    chapter             TEXT DEFAULT '',
    knowledge_point     TEXT DEFAULT '',
    error_reason_tag    TEXT DEFAULT '',
    summary_card        TEXT DEFAULT '',
    mother_model        TEXT DEFAULT '',
    pitfalls_json       TEXT DEFAULT '[]',
    variant_json        TEXT DEFAULT '{}',
    final_answer        TEXT DEFAULT '',
    independent_rate    REAL DEFAULT 0,
    mastery_level       INTEGER DEFAULT 1,
    wrong_count         INTEGER DEFAULT 0,
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_schedules (
    id                  TEXT PRIMARY KEY,
    question_id         TEXT REFERENCES error_questions(id) ON DELETE CASCADE,
    student_id          TEXT REFERENCES students(id),
    review_count        INTEGER DEFAULT 0,
    interval_days       INTEGER DEFAULT 2,
    next_review_date    TEXT NOT NULL,
    status              TEXT DEFAULT 'pending',
    last_result         TEXT DEFAULT '',
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_logs (
    id                  TEXT PRIMARY KEY,
    question_id         TEXT REFERENCES error_questions(id) ON DELETE CASCADE,
    student_id          TEXT DEFAULT '',
    source              TEXT DEFAULT 'app',
    mode                TEXT DEFAULT 'original',
    question_text       TEXT DEFAULT '',
    student_answer      TEXT DEFAULT '',
    is_correct          INTEGER NOT NULL,
    feedback            TEXT DEFAULT '',
    old_interval        INTEGER DEFAULT 0,
    new_interval        INTEGER DEFAULT 0,
    old_mastery         INTEGER DEFAULT 1,
    new_mastery         INTEGER DEFAULT 1,
    reviewed_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_logs (
    id                  TEXT PRIMARY KEY,
    student_id          TEXT DEFAULT '',
    session_id          TEXT DEFAULT '',
    slot                TEXT NOT NULL,
    model               TEXT DEFAULT '',
    prompt_tokens       INTEGER DEFAULT 0,
    completion_tokens   INTEGER DEFAULT 0,
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS diagnoses (
    id                  TEXT PRIMARY KEY,
    teacher_id          TEXT DEFAULT '',
    student_id          TEXT REFERENCES students(id),
    month               TEXT NOT NULL,
    content             TEXT DEFAULT '',
    audio_url           TEXT DEFAULT '',
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_exports (
    id                  TEXT PRIMARY KEY,
    student_id          TEXT DEFAULT '',
    week_label          TEXT DEFAULT '',
    question_ids_json   TEXT DEFAULT '[]',
    created_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_eq_student ON error_questions(student_id);
CREATE INDEX IF NOT EXISTS idx_rs_student ON review_schedules(student_id, next_review_date);
CREATE INDEX IF NOT EXISTS idx_sess_student ON sessions(student_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_usage_student ON usage_logs(student_id, created_at);
"""


def _table_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    )


def _ensure_auth_columns(conn: sqlite3.Connection) -> None:
    """平滑升级旧版 v2.0 数据库：补齐密码、手机号、家长专属链接与启停字段。"""
    t_cols = set(_table_columns(conn, "teachers"))
    if "password_hash" not in t_cols:
        conn.execute("ALTER TABLE teachers ADD COLUMN password_hash TEXT DEFAULT ''")
    if "is_active" not in t_cols:
        conn.execute("ALTER TABLE teachers ADD COLUMN is_active INTEGER DEFAULT 1")

    s_cols = set(_table_columns(conn, "students"))
    if "phone" not in s_cols:
        conn.execute("ALTER TABLE students ADD COLUMN phone TEXT DEFAULT ''")
    if "password_hash" not in s_cols:
        conn.execute("ALTER TABLE students ADD COLUMN password_hash TEXT DEFAULT ''")
    if "parent_token" not in s_cols:
        conn.execute("ALTER TABLE students ADD COLUMN parent_token TEXT DEFAULT ''")
    if "is_active" not in s_cols:
        conn.execute("ALTER TABLE students ADD COLUMN is_active INTEGER DEFAULT 1")


def init_db() -> None:
    """初始化 v2 表结构，并自动迁移 v1 / v2.0 数据。"""
    with get_conn() as conn:
        if _table_exists(conn, "sessions") and "student_id" not in _table_columns(conn, "sessions"):
            conn.execute("ALTER TABLE sessions RENAME TO sessions_v1_legacy")
        if _table_exists(conn, "review_logs") and "question_id" not in _table_columns(conn, "review_logs"):
            conn.execute("ALTER TABLE review_logs RENAME TO review_logs_v1_legacy")
        conn.executescript(SCHEMA_SQL)
        _ensure_auth_columns(conn)
    ensure_default_tenant()
    _migrate_v1_mistakes()


def ensure_default_tenant() -> None:
    """初始化默认管理员、默认老师（13900000001 / teacher123）与默认学生（13800000001 / student123）。"""
    admin_user = os.getenv("ADMIN_USERNAME", "admin").strip() or "admin"
    admin_pwd = os.getenv("ADMIN_PASSWORD", "admin123").strip() or "admin123"
    with get_conn() as conn:
        if not conn.execute("SELECT id FROM admins LIMIT 1").fetchone():
            conn.execute(
                "INSERT INTO admins (id, username, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (new_id(), admin_user, "平台主理人（管理员）", hash_password(admin_pwd), now_iso()),
            )

        t = conn.execute("SELECT id, phone, password_hash FROM teachers ORDER BY created_at LIMIT 1").fetchone()
        if t:
            teacher_id = t["id"]
            if not (t["phone"] or "").strip():
                conn.execute("UPDATE teachers SET phone = ? WHERE id = ?", ("13900000001", teacher_id))
            if not (t["password_hash"] or "").strip():
                conn.execute("UPDATE teachers SET password_hash = ? WHERE id = ?", (hash_password("teacher123"), teacher_id))
        else:
            teacher_id = new_id()
            conn.execute(
                "INSERT INTO teachers (id, name, brand_title, phone, password_hash, is_active, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)",
                (teacher_id, "王老师", "王老师专属 · 初中数学本周突破卷", "13900000001", hash_password("teacher123"), now_iso()),
            )

        students = conn.execute("SELECT id, phone, password_hash, parent_token FROM students ORDER BY created_at").fetchall()
        if not students:
            expire = (datetime.now() + timedelta(days=365)).date().isoformat()
            conn.execute(
                """INSERT INTO students (id, teacher_id, name, grade, phone, password_hash, parent_token, is_active,
                   parent_contact, parent_webhook, monthly_quota, expire_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)""",
                (
                    new_id(),
                    teacher_id,
                    "小明（示例学生）",
                    "初三",
                    "13800000001",
                    hash_password("student123"),
                    generate_parent_token(),
                    "",
                    "",
                    config.default_monthly_quota,
                    expire,
                    now_iso(),
                ),
            )
        else:
            for idx, s in enumerate(students, start=1):
                if not (s["phone"] or "").strip():
                    conn.execute("UPDATE students SET phone = ? WHERE id = ?", (f"138000000{idx:02d}", s["id"]))
                if not (s["password_hash"] or "").strip():
                    conn.execute("UPDATE students SET password_hash = ? WHERE id = ?", (hash_password("student123"), s["id"]))
                if not (s["parent_token"] or "").strip():
                    conn.execute("UPDATE students SET parent_token = ? WHERE id = ?", (generate_parent_token(), s["id"]))


def _migrate_v1_mistakes() -> None:
    with get_conn() as conn:
        if not _table_exists(conn, "mistakes"):
            return
        if conn.execute("SELECT COUNT(*) FROM error_questions").fetchone()[0] > 0:
            return
        student = conn.execute("SELECT id, teacher_id FROM students ORDER BY created_at LIMIT 1").fetchone()
        rows = conn.execute("SELECT * FROM mistakes").fetchall()
        for r in rows:
            qid = new_id()
            mastery = max(1, min(5, int(r["mastery_level"] or 1)))
            conn.execute(
                """INSERT INTO error_questions (id, student_id, teacher_id, session_id, original_image_url,
                   confirmed_text, has_diagram, difficulty, knowledge_tags_json, grade, chapter, knowledge_point,
                   error_reason_tag, summary_card, mother_model, pitfalls_json, mastery_level, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    qid,
                    student["id"],
                    student["teacher_id"],
                    r["session_id"] or "",
                    r["image_url"] or "",
                    r["problem_text"],
                    1 if (r["geometry_desc"] or "") else 0,
                    {"基础": 1, "中等": 2, "拔高": 3}.get(r["difficulty"] or "中等", 2),
                    json.dumps([r["knowledge_point"]], ensure_ascii=False),
                    r["grade"] or "",
                    r["chapter"] or "",
                    r["knowledge_point"] or "",
                    normalize_error_reason(r["error_reason"] or ""),
                    (r["solution_template"] or "")[:150],
                    "",
                    r["pitfalls_json"] or "[]",
                    mastery,
                    r["created_at"],
                ),
            )
            due = (r["next_review_at"] or now_iso())[:10]
            conn.execute(
                """INSERT INTO review_schedules (id, question_id, student_id, review_count, interval_days,
                   next_review_date, status, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (new_id(), qid, student["id"], int(r["review_count"] or 0), 2, due, "pending", now_iso()),
            )


# =========================================================
# 通用行转换
# =========================================================


def _row_to_dict(table: str, row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    data = dict(row)
    for key, col in JSON_FIELDS.get(table, {}).items():
        if col in data:
            raw = data.pop(col)
            empty: Any = {} if key in ("blueprint", "variant", "summary") else []
            try:
                data[key] = json.loads(raw) if raw else empty
            except Exception:
                data[key] = empty
    for flag in ("has_diagram", "is_correct", "is_active"):
        if flag in data and data[flag] is not None:
            data[flag] = bool(data[flag])
    return data


def _insert(table: str, data: Dict[str, Any]) -> None:
    cols, vals = [], []
    json_map = JSON_FIELDS.get(table, {})
    for key, val in data.items():
        if key in json_map:
            cols.append(json_map[key])
            vals.append(json.dumps(val, ensure_ascii=False))
        else:
            cols.append(key)
            vals.append(int(val) if isinstance(val, bool) else val)
    placeholders = ", ".join("?" for _ in cols)
    with get_conn() as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})", vals)


def _update(table: str, row_id: str, data: Dict[str, Any]) -> None:
    if not data:
        return
    sets, vals = [], []
    json_map = JSON_FIELDS.get(table, {})
    for key, val in data.items():
        if key in json_map:
            sets.append(f"{json_map[key]} = ?")
            vals.append(json.dumps(val, ensure_ascii=False))
        else:
            sets.append(f"{key} = ?")
            vals.append(int(val) if isinstance(val, bool) else val)
    vals.append(row_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE id = ?", vals)


def _get(table: str, row_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        return _row_to_dict(table, row)


def _query(table: str, sql: str, params: tuple | list = ()) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_dict(table, r) for r in rows]  # type: ignore[misc]


# =========================================================
# 管理员 / 老师 / 学生席位（多角色账号）
# =========================================================


def get_admin(admin_id: str) -> Optional[Dict[str, Any]]:
    return _get("admins", admin_id)


def get_admin_by_username(username: str) -> Optional[Dict[str, Any]]:
    rows = _query("admins", "SELECT * FROM admins WHERE username = ?", (username.strip(),))
    return rows[0] if rows else None


def update_admin_password(admin_id: str, new_password: str) -> None:
    _update("admins", admin_id, {"password_hash": hash_password(new_password)})


def list_teachers() -> List[Dict[str, Any]]:
    return _query("teachers", "SELECT * FROM teachers ORDER BY created_at")


def get_teacher(teacher_id: str) -> Optional[Dict[str, Any]]:
    return _get("teachers", teacher_id)


def get_teacher_by_phone(phone: str) -> Optional[Dict[str, Any]]:
    rows = _query("teachers", "SELECT * FROM teachers WHERE phone = ?", (phone.strip(),))
    return rows[0] if rows else None


def default_teacher() -> Dict[str, Any]:
    return list_teachers()[0]


def create_teacher(data: Dict[str, Any]) -> Dict[str, Any]:
    phone = (data.get("phone") or "").strip()
    if not phone:
        raise ValueError("老师登录手机号不能为空")
    if get_teacher_by_phone(phone):
        raise ValueError(f"手机号 {phone} 已注册为老师账号")
    pwd = (data.get("password") or "").strip() or "teacher123"
    tid = new_id()
    name = (data.get("name") or "新老师").strip()
    _insert(
        "teachers",
        {
            "id": tid,
            "name": name,
            "brand_title": (data.get("brand_title") or f"{name}专属 · 初中数学本周突破卷").strip(),
            "phone": phone,
            "password_hash": hash_password(pwd),
            "is_active": 1,
            "created_at": now_iso(),
        },
    )
    return get_teacher(tid)  # type: ignore[return-value]


def update_teacher(teacher_id: str, **fields: Any) -> Dict[str, Any]:
    allowed: Dict[str, Any] = {}
    for k in ("name", "brand_title", "phone", "is_active"):
        if k in fields and fields[k] is not None:
            allowed[k] = fields[k]
    if allowed.get("phone"):
        existing = get_teacher_by_phone(str(allowed["phone"]))
        if existing and existing["id"] != teacher_id:
            raise ValueError(f"手机号 {allowed['phone']} 已被其他老师占用")
    if fields.get("password"):
        allowed["password_hash"] = hash_password(str(fields["password"]).strip())
    _update("teachers", teacher_id, allowed)
    return get_teacher(teacher_id)  # type: ignore[return-value]


def list_students(teacher_id: str = "") -> List[Dict[str, Any]]:
    if teacher_id:
        return _query("students", "SELECT * FROM students WHERE teacher_id = ? ORDER BY created_at", (teacher_id,))
    return _query("students", "SELECT * FROM students ORDER BY created_at")


def get_student(student_id: str) -> Optional[Dict[str, Any]]:
    return _get("students", student_id)


def get_student_by_phone(phone: str) -> Optional[Dict[str, Any]]:
    rows = _query("students", "SELECT * FROM students WHERE phone = ?", (phone.strip(),))
    return rows[0] if rows else None


def get_student_by_parent_token(token: str) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    rows = _query("students", "SELECT * FROM students WHERE parent_token = ?", (token.strip(),))
    return rows[0] if rows else None


def create_student(data: Dict[str, Any]) -> Dict[str, Any]:
    phone = (data.get("phone") or "").strip()
    if not phone:
        raise ValueError("学生登录手机号不能为空")
    if get_student_by_phone(phone):
        raise ValueError(f"手机号 {phone} 已存在学生账号，请勿重复开通")
    pwd = (data.get("password") or "").strip() or "student123"
    sid = new_id()
    expire = data.get("expire_at") or (datetime.now() + timedelta(days=31)).date().isoformat()
    _insert(
        "students",
        {
            "id": sid,
            "teacher_id": data.get("teacher_id") or default_teacher()["id"],
            "name": (data.get("name") or "新学生").strip(),
            "grade": data.get("grade") or "初二",
            "phone": phone,
            "password_hash": hash_password(pwd),
            "parent_token": generate_parent_token(),
            "is_active": 1,
            "parent_contact": data.get("parent_contact") or "",
            "parent_webhook": data.get("parent_webhook") or "",
            "monthly_quota": int(data.get("monthly_quota") or config.default_monthly_quota),
            "expire_at": expire,
            "created_at": now_iso(),
        },
    )
    return get_student(sid)  # type: ignore[return-value]


def update_student(student_id: str, **fields: Any) -> Dict[str, Any]:
    keys = ("name", "grade", "phone", "parent_contact", "parent_webhook", "monthly_quota", "expire_at", "is_active")
    allowed = {k: v for k, v in fields.items() if k in keys and v is not None}
    if allowed.get("phone"):
        existing = get_student_by_phone(str(allowed["phone"]))
        if existing and existing["id"] != student_id:
            raise ValueError(f"手机号 {allowed['phone']} 已被其他学生占用")
    if fields.get("password"):
        allowed["password_hash"] = hash_password(str(fields["password"]).strip())
    if fields.get("rotate_parent_token"):
        allowed["parent_token"] = generate_parent_token()
    _update("students", student_id, allowed)
    return get_student(student_id)  # type: ignore[return-value]


def count_sessions_this_month(student_id: str) -> int:
    month_prefix = datetime.now().strftime("%Y-%m")
    with get_conn() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE student_id = ? AND substr(created_at, 1, 7) = ? AND stage != 'CANCELLED'",
                (student_id, month_prefix),
            ).fetchone()[0]
        )


# =========================================================
# 会话
# =========================================================


def create_session(data: Dict[str, Any]) -> Dict[str, Any]:
    sid = new_id()
    now = now_iso()
    payload = {"id": sid, "created_at": now, "updated_at": now, "started_at": now}
    payload.update(data)
    _insert("sessions", payload)
    return get_session(sid)  # type: ignore[return-value]


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    return _get("sessions", session_id)


def update_session(session_id: str, **fields: Any) -> Dict[str, Any]:
    fields["updated_at"] = now_iso()
    _update("sessions", session_id, fields)
    return get_session(session_id)  # type: ignore[return-value]


def list_recent_sessions(student_id: str, limit: int = 8) -> List[Dict[str, Any]]:
    return _query(
        "sessions",
        "SELECT * FROM sessions WHERE student_id = ? ORDER BY updated_at DESC LIMIT ?",
        (student_id, limit),
    )


def list_sessions_between(student_id: str, start_iso: str, end_iso: str) -> List[Dict[str, Any]]:
    return _query(
        "sessions",
        "SELECT * FROM sessions WHERE student_id = ? AND created_at >= ? AND created_at < ? ORDER BY created_at",
        (student_id, start_iso, end_iso),
    )


# =========================================================
# 错题库 + 复习调度
# =========================================================


def create_error_question(data: Dict[str, Any]) -> Dict[str, Any]:
    qid = new_id()
    payload = {"id": qid, "created_at": now_iso()}
    payload.update(data)
    _insert("error_questions", payload)
    return get_error_question(qid)  # type: ignore[return-value]


def get_error_question(question_id: str) -> Optional[Dict[str, Any]]:
    return _get("error_questions", question_id)


def update_error_question(question_id: str, **fields: Any) -> Dict[str, Any]:
    _update("error_questions", question_id, fields)
    return get_error_question(question_id)  # type: ignore[return-value]


def delete_error_question(question_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM review_logs WHERE question_id = ?", (question_id,))
        conn.execute("DELETE FROM review_schedules WHERE question_id = ?", (question_id,))
        conn.execute("DELETE FROM error_questions WHERE id = ?", (question_id,))


def list_error_questions(
    student_id: str,
    grade: str = "",
    knowledge_point: str = "",
    error_reason: str = "",
    search: str = "",
) -> List[Dict[str, Any]]:
    clauses = ["q.student_id = ?"]
    params: List[Any] = [student_id]
    if grade:
        clauses.append("q.grade = ?")
        params.append(grade)
    if knowledge_point:
        clauses.append("q.knowledge_point LIKE ?")
        params.append(f"%{knowledge_point}%")
    if error_reason:
        clauses.append("q.error_reason_tag = ?")
        params.append(error_reason)
    if search:
        clauses.append("(q.confirmed_text LIKE ? OR q.knowledge_point LIKE ? OR q.summary_card LIKE ?)")
        params.extend([f"%{search}%"] * 3)
    sql = f"""
        SELECT q.*, s.id AS schedule_id, s.review_count, s.interval_days, s.next_review_date,
               s.status AS schedule_status, s.last_result
        FROM error_questions q LEFT JOIN review_schedules s ON s.question_id = q.id
        WHERE {' AND '.join(clauses)}
        ORDER BY q.created_at DESC
    """
    return _query("error_questions", sql, params)


def create_schedule(question_id: str, student_id: str, interval_days: int) -> Dict[str, Any]:
    sid = new_id()
    due = (effective_now() + timedelta(days=interval_days)).date().isoformat()
    _insert(
        "review_schedules",
        {
            "id": sid,
            "question_id": question_id,
            "student_id": student_id,
            "review_count": 0,
            "interval_days": interval_days,
            "next_review_date": due,
            "status": "pending",
            "last_result": "",
            "updated_at": now_iso(),
        },
    )
    return _get("review_schedules", sid)  # type: ignore[return-value]


def get_schedule_by_question(question_id: str) -> Optional[Dict[str, Any]]:
    rows = _query("review_schedules", "SELECT * FROM review_schedules WHERE question_id = ?", (question_id,))
    return rows[0] if rows else None


def update_schedule(schedule_id: str, **fields: Any) -> None:
    fields["updated_at"] = now_iso()
    _update("review_schedules", schedule_id, fields)


def add_review_log(data: Dict[str, Any]) -> None:
    payload = {"id": new_id(), "reviewed_at": now_iso()}
    payload.update(data)
    _insert("review_logs", payload)


def list_review_logs(student_id: str, limit: int = 30, since_iso: str = "") -> List[Dict[str, Any]]:
    if since_iso:
        return _query(
            "review_logs",
            "SELECT * FROM review_logs WHERE student_id = ? AND reviewed_at >= ? ORDER BY reviewed_at DESC LIMIT ?",
            (student_id, since_iso, limit),
        )
    return _query(
        "review_logs",
        "SELECT * FROM review_logs WHERE student_id = ? ORDER BY reviewed_at DESC LIMIT ?",
        (student_id, limit),
    )


# =========================================================
# 用量 / 诊断 / 导出
# =========================================================


def add_usage_log(student_id: str, session_id: str, slot: str, model: str, prompt_tokens: int, completion_tokens: int) -> None:
    _insert(
        "usage_logs",
        {
            "id": new_id(),
            "student_id": student_id or "",
            "session_id": session_id or "",
            "slot": slot,
            "model": model,
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "created_at": now_iso(),
        },
    )


def usage_summary(student_id: str, month_prefix: str = "") -> List[Dict[str, Any]]:
    month_prefix = month_prefix or datetime.now().strftime("%Y-%m")
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT slot, model, COUNT(*) AS calls, SUM(prompt_tokens) AS prompt_tokens,
                      SUM(completion_tokens) AS completion_tokens
               FROM usage_logs WHERE student_id = ? AND substr(created_at, 1, 7) = ?
               GROUP BY slot, model""",
            (student_id, month_prefix),
        ).fetchall()
        return [dict(r) for r in rows]


def add_diagnosis(data: Dict[str, Any]) -> Dict[str, Any]:
    did = new_id()
    payload = {"id": did, "created_at": now_iso()}
    payload.update(data)
    _insert("diagnoses", payload)
    return _get("diagnoses", did)  # type: ignore[return-value]


def list_diagnoses(student_id: str, limit: int = 6) -> List[Dict[str, Any]]:
    return _query(
        "diagnoses",
        "SELECT * FROM diagnoses WHERE student_id = ? ORDER BY created_at DESC LIMIT ?",
        (student_id, limit),
    )


def add_paper_export(student_id: str, week_label: str, question_ids: List[str]) -> None:
    _insert(
        "paper_exports",
        {
            "id": new_id(),
            "student_id": student_id,
            "week_label": week_label,
            "question_ids": question_ids,
            "created_at": now_iso(),
        },
    )
