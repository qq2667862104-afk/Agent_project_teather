"""多角色认证与权限隔离模块（v2.1）：零外部依赖 PBKDF2 密码哈希 + HMAC-SHA256 签名会话。

支持四种视角：
- student：学生端，使用【手机号 + 密码】登录，仅可访问本人伴学、错题与复习数据
- teacher：老师端，使用【手机号 + 密码】登录，仅可管理自己名下的学生席位与备课看板，无法查看平台 API Key
- admin  ：设计者/平台管理员端，使用【管理员账号 + 密码】登录，掌控三插槽模型配置、老师账号与全平台成本大盘
- parent ：家长端免登专属链接（/p/{parent_token}），微信点开直达自己孩子的周报与 A4 巩固卷
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Callable, Dict, Optional

from fastapi import HTTPException, Request

from backend.config import DATA_DIR

COOKIE_NAME = "math_tutor_session"
TOKEN_TTL_SECONDS = 7 * 24 * 3600
_SECRET_FILE = DATA_DIR / ".auth_secret"


def _get_secret_bytes() -> bytes:
    env_sec = os.getenv("AUTH_SECRET", "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    if _SECRET_FILE.exists():
        val = _SECRET_FILE.read_text(encoding="utf-8").strip()
        if val:
            return val.encode("utf-8")
    val = secrets.token_hex(32)
    try:
        _SECRET_FILE.write_text(val, encoding="utf-8")
    except OSError:
        pass
    return val.encode("utf-8")


# =========================================================
# 密码哈希与校验（PBKDF2-HMAC-SHA256）
# =========================================================


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"pbkdf2_sha256$120000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash:
        return False
    try:
        algo, iters_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters_str))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def generate_parent_token() -> str:
    return secrets.token_urlsafe(18)


# =========================================================
# 会话 Token 签发与验签
# =========================================================


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(txt: str) -> bytes:
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def issue_session_token(role: str, uid: str, teacher_id: str = "") -> str:
    payload = {
        "role": role,
        "uid": uid,
        "tid": teacher_id,
        "exp": int(time.time()) + TOKEN_TTL_SECONDS,
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64url_encode(hmac.new(_get_secret_bytes(), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_session_token(token: str) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        body, sig = token.split(".", 1)
        expected = _b64url_encode(hmac.new(_get_secret_bytes(), body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_b64url_decode(body).decode("utf-8"))
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def _extract_raw_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.cookies.get(COOKIE_NAME, "")


def resolve_user_from_request(request: Request) -> Optional[Dict[str, Any]]:
    """从 Cookie 或 Bearer Token 解析当前用户，并回查数据库确认账号有效且未被禁用。"""
    from backend import database as db

    payload = verify_session_token(_extract_raw_token(request))
    if not payload:
        return None
    role = payload.get("role")
    uid = payload.get("uid") or ""

    if role == "admin":
        adm = db.get_admin(uid)
        if not adm:
            return None
        return {
            "role": "admin",
            "id": adm["id"],
            "username": adm["username"],
            "name": adm["name"],
            "teacher_id": "",
        }
    if role == "teacher":
        t = db.get_teacher(uid)
        if not t or not t.get("is_active", True):
            return None
        return {
            "role": "teacher",
            "id": t["id"],
            "phone": t.get("phone", ""),
            "name": t["name"],
            "brand_title": t.get("brand_title", ""),
            "teacher_id": t["id"],
        }
    if role == "student":
        s = db.get_student(uid)
        if not s or not s.get("is_active", True):
            return None
        t = db.get_teacher(s.get("teacher_id", "")) or {}
        return {
            "role": "student",
            "id": s["id"],
            "phone": s.get("phone", ""),
            "name": s["name"],
            "grade": s.get("grade", ""),
            "teacher_id": s.get("teacher_id", ""),
            "brand_title": t.get("brand_title", ""),
        }
    return None


def require_user(request: Request) -> Dict[str, Any]:
    user = resolve_user_from_request(request)
    if not user:
        raise HTTPException(status_code=401, detail="请先登录后再访问")
    return user


def require_roles(*roles: str) -> Callable[[Request], Dict[str, Any]]:
    def _dep(request: Request) -> Dict[str, Any]:
        user = require_user(request)
        if user["role"] not in roles:
            raise HTTPException(status_code=403, detail="当前角色无权执行此操作")
        return user

    return _dep


def assert_student_access(user: Dict[str, Any], student_id: str) -> Dict[str, Any]:
    """严格校验多租户数据归属：学生仅限本人，老师仅限自己名下学生，管理员不限。"""
    from backend import database as db

    student = db.get_student(student_id)
    if not student:
        raise HTTPException(status_code=404, detail="学生档案不存在")
    role = user["role"]
    if role == "admin":
        return student
    if role == "teacher":
        if student.get("teacher_id") != user["id"]:
            raise HTTPException(status_code=403, detail="无权访问其他老师名下的学生数据")
        return student
    if role == "student":
        if student["id"] != user["id"]:
            raise HTTPException(status_code=403, detail="学生端只能访问自己的学习记录")
        return student
    raise HTTPException(status_code=403, detail="无权访问")


def sanitize_user_record(record: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """对外输出老师/学生记录时，始终剥离 password_hash。"""
    if record is None:
        return None
    return {k: v for k, v in record.items() if k != "password_hash"}
