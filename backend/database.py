"""SQLite 数据库层：管理学习会话、个人错题库、以及定期复习记录。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

from backend.config import DB_PATH


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """初始化数据库表结构。"""
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                stage TEXT NOT NULL,
                problem_text TEXT NOT NULL,
                geometry_desc TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                student_stuck_note TEXT DEFAULT '',
                tutor_messages_json TEXT DEFAULT '[]',
                heuristic_round INTEGER DEFAULT 0,
                detected_error_reason TEXT DEFAULT '',
                knowledge_expansion_json TEXT DEFAULT '{}',
                variants_json TEXT DEFAULT '[]',
                current_variant_index INTEGER DEFAULT 0,
                summary_json TEXT DEFAULT '{}',
                mistake_id TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mistakes (
                id TEXT PRIMARY KEY,
                session_id TEXT DEFAULT '',
                problem_text TEXT NOT NULL,
                geometry_desc TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                grade TEXT NOT NULL,
                chapter TEXT NOT NULL,
                knowledge_point TEXT NOT NULL,
                error_reason TEXT NOT NULL,
                difficulty TEXT DEFAULT '中等',
                solution_template TEXT DEFAULT '',
                pitfalls_json TEXT DEFAULT '[]',
                key_steps_json TEXT DEFAULT '[]',
                mastery_level INTEGER DEFAULT 1,
                review_count INTEGER DEFAULT 0,
                correct_streak INTEGER DEFAULT 0,
                last_reviewed_at TEXT DEFAULT '',
                next_review_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS review_logs (
                id TEXT PRIMARY KEY,
                mistake_id TEXT NOT NULL,
                review_mode TEXT NOT NULL,
                question_text TEXT NOT NULL,
                student_answer TEXT NOT NULL,
                is_correct INTEGER NOT NULL,
                ai_feedback TEXT NOT NULL,
                old_mastery INTEGER NOT NULL,
                new_mastery INTEGER NOT NULL,
                reviewed_at TEXT NOT NULL,
                FOREIGN KEY (mistake_id) REFERENCES mistakes(id) ON DELETE CASCADE
            );
            """
        )


# =========================
# Session CRUD
# =========================


def create_session(
    problem_text: str,
    geometry_desc: str = "",
    image_url: str = "",
    stage: str = "CONFIRM_PROBLEM",
) -> Dict[str, Any]:
    session_id = str(uuid.uuid4())[:12]
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO sessions (
                id, stage, problem_text, geometry_desc, image_url,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, stage, problem_text, geometry_desc, image_url, now, now),
        )
    return get_session(session_id)  # type: ignore[return-value]


def _row_to_session(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "stage": row["stage"],
        "problem_text": row["problem_text"],
        "geometry_desc": row["geometry_desc"],
        "image_url": row["image_url"],
        "student_stuck_note": row["student_stuck_note"],
        "tutor_messages": json.loads(row["tutor_messages_json"] or "[]"),
        "heuristic_round": row["heuristic_round"],
        "detected_error_reason": row["detected_error_reason"],
        "knowledge_expansion": json.loads(row["knowledge_expansion_json"] or "{}"),
        "variants": json.loads(row["variants_json"] or "[]"),
        "current_variant_index": row["current_variant_index"],
        "summary": json.loads(row["summary_json"] or "{}"),
        "mistake_id": row["mistake_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return _row_to_session(row) if row else None


def list_recent_sessions(limit: int = 12) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_row_to_session(r) for r in rows]


def update_session(session_id: str, **kwargs: Any) -> Dict[str, Any]:
    json_fields = {
        "tutor_messages": "tutor_messages_json",
        "knowledge_expansion": "knowledge_expansion_json",
        "variants": "variants_json",
        "summary": "summary_json",
    }
    sets: List[str] = ["updated_at = ?"]
    values: List[Any] = [_now_iso()]

    for key, val in kwargs.items():
        if key in json_fields:
            sets.append(f"{json_fields[key]} = ?")
            values.append(json.dumps(val, ensure_ascii=False))
        else:
            sets.append(f"{key} = ?")
            values.append(val)

    values.append(session_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", values)
    return get_session(session_id)  # type: ignore[return-value]


# =========================
# Mistake Book CRUD
# =========================


def _row_to_mistake(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "problem_text": row["problem_text"],
        "geometry_desc": row["geometry_desc"],
        "image_url": row["image_url"],
        "grade": row["grade"],
        "chapter": row["chapter"],
        "knowledge_point": row["knowledge_point"],
        "error_reason": row["error_reason"],
        "difficulty": row["difficulty"],
        "solution_template": row["solution_template"],
        "pitfalls": json.loads(row["pitfalls_json"] or "[]"),
        "key_steps": json.loads(row["key_steps_json"] or "[]"),
        "mastery_level": row["mastery_level"],
        "review_count": row["review_count"],
        "correct_streak": row["correct_streak"],
        "last_reviewed_at": row["last_reviewed_at"],
        "next_review_at": row["next_review_at"],
        "created_at": row["created_at"],
    }


def create_mistake(data: Dict[str, Any]) -> Dict[str, Any]:
    mistake_id = str(uuid.uuid4())[:12]
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO mistakes (
                id, session_id, problem_text, geometry_desc, image_url,
                grade, chapter, knowledge_point, error_reason, difficulty,
                solution_template, pitfalls_json, key_steps_json,
                mastery_level, review_count, correct_streak,
                last_reviewed_at, next_review_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mistake_id,
                data.get("session_id", ""),
                data["problem_text"],
                data.get("geometry_desc", ""),
                data.get("image_url", ""),
                data.get("grade", "未分类"),
                data.get("chapter", "综合"),
                data.get("knowledge_point", "初中数学综合"),
                data.get("error_reason", "概念/公式混淆"),
                data.get("difficulty", "中等"),
                data.get("solution_template", ""),
                json.dumps(data.get("pitfalls", []), ensure_ascii=False),
                json.dumps(data.get("key_steps", []), ensure_ascii=False),
                int(data.get("mastery_level", 1)),
                0,
                0,
                "",
                data["next_review_at"],
                now,
            ),
        )
    return get_mistake(mistake_id)  # type: ignore[return-value]


def get_mistake(mistake_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM mistakes WHERE id = ?", (mistake_id,)).fetchone()
        return _row_to_mistake(row) if row else None


def list_mistakes(
    grade: str = "",
    knowledge_point: str = "",
    error_reason: str = "",
    search: str = "",
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if grade:
        clauses.append("grade = ?")
        params.append(grade)
    if knowledge_point:
        clauses.append("knowledge_point LIKE ?")
        params.append(f"%{knowledge_point}%")
    if error_reason:
        clauses.append("error_reason = ?")
        params.append(error_reason)
    if search:
        clauses.append("(problem_text LIKE ? OR knowledge_point LIKE ? OR solution_template LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM mistakes {where_sql} ORDER BY created_at DESC",
            params,
        ).fetchall()
        return [_row_to_mistake(r) for r in rows]


def update_mistake(mistake_id: str, **kwargs: Any) -> Dict[str, Any]:
    sets: List[str] = []
    values: List[Any] = []
    for key, val in kwargs.items():
        if key == "pitfalls":
            sets.append("pitfalls_json = ?")
            values.append(json.dumps(val, ensure_ascii=False))
        elif key == "key_steps":
            sets.append("key_steps_json = ?")
            values.append(json.dumps(val, ensure_ascii=False))
        else:
            sets.append(f"{key} = ?")
            values.append(val)
    values.append(mistake_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE mistakes SET {', '.join(sets)} WHERE id = ?", values)
    return get_mistake(mistake_id)  # type: ignore[return-value]


def delete_mistake(mistake_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM review_logs WHERE mistake_id = ?", (mistake_id,))
        conn.execute("DELETE FROM mistakes WHERE id = ?", (mistake_id,))


def add_review_log(
    mistake_id: str,
    review_mode: str,
    question_text: str,
    student_answer: str,
    is_correct: bool,
    ai_feedback: str,
    old_mastery: int,
    new_mastery: int,
    reviewed_at: str,
) -> Dict[str, Any]:
    log_id = str(uuid.uuid4())[:12]
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO review_logs (
                id, mistake_id, review_mode, question_text, student_answer,
                is_correct, ai_feedback, old_mastery, new_mastery, reviewed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                log_id,
                mistake_id,
                review_mode,
                question_text,
                student_answer,
                1 if is_correct else 0,
                ai_feedback,
                old_mastery,
                new_mastery,
                reviewed_at,
            ),
        )
    return {
        "id": log_id,
        "mistake_id": mistake_id,
        "review_mode": review_mode,
        "is_correct": is_correct,
        "old_mastery": old_mastery,
        "new_mastery": new_mastery,
        "reviewed_at": reviewed_at,
    }


def list_review_logs(mistake_id: str = "", limit: int = 30) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        if mistake_id:
            rows = conn.execute(
                "SELECT * FROM review_logs WHERE mistake_id = ? ORDER BY reviewed_at DESC LIMIT ?",
                (mistake_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM review_logs ORDER BY reviewed_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "mistake_id": r["mistake_id"],
                "review_mode": r["review_mode"],
                "question_text": r["question_text"],
                "student_answer": r["student_answer"],
                "is_correct": bool(r["is_correct"]),
                "ai_feedback": r["ai_feedback"],
                "old_mastery": r["old_mastery"],
                "new_mastery": r["new_mastery"],
                "reviewed_at": r["reviewed_at"],
            }
            for r in rows
        ]
