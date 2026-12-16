"""国产多模态大模型统一封装层（v2：三插槽路由 + 输出硬封顶 + 用量记账 + LaTeX JSON 容错）。

- PRE_CHECK_MODEL：阶段 0 轻量视觉预审
- BLUEPRINT_MODEL：阶段 1 隐藏解题蓝图（带图题原图 + 确认文本联合送入）
- TUTOR_MODEL    ：阶段 2~4 启发对话 / 独立裁判 / 变式 / 打标
全部走 OpenAI 兼容协议，可在设置面板热切换任意厂商。
"""

from __future__ import annotations

import base64
import contextvars
import json
import re
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple

from openai import BadRequestError, OpenAI, UnprocessableEntityError

from backend import database as db
from backend.config import config


class LLMError(RuntimeError):
    """大模型调用异常。"""


# 常见以 f/t/n/r/b 开头的 LaTeX 命令，模型输出单反斜杠时容易与 JSON 转义冲突
_LATEX_CMD_PREFIXES = (
    "forall",
    "frac",
    "fbox",
    "flat",
    "triangle",
    "therefore",
    "textbf",
    "textit",
    "textrm",
    "text",
    "theta",
    "times",
    "tilde",
    "top",
    "tau",
    "tan",
    "to",
    "nparallel",
    "nabla",
    "neq",
    "neg",
    "not",
    "ne",
    "nu",
    "ni",
    "rightarrow",
    "Rightarrow",
    "rceil",
    "rfloor",
    "right",
    "rho",
    "rm",
    "because",
    "bigcup",
    "bigcap",
    "binom",
    "boxed",
    "begin",
    "beta",
    "bmod",
    "bar",
    "big",
    "bot",
)
_LATEX_CMD_START_RE = re.compile(
    r"(?:" + "|".join(_LATEX_CMD_PREFIXES) + r")(?![A-Za-z])"
)
_HEX4_RE = re.compile(r"[0-9a-fA-F]{4}")


def _sanitize_json_strings(raw: str, fix_inner_quotes: bool = False) -> str:
    """按字符扫描修复 JSON 字符串中的 LaTeX 单反斜杠、非法 \\u 转义、原始换行、尾逗号及未转义双引号。"""
    out: List[str] = []
    in_string = False
    i = 0
    n = len(raw)

    while i < n:
        ch = raw[i]
        if not in_string:
            if ch == '"':
                in_string = True
                out.append(ch)
            elif ch == ",":
                # 跳过对象或数组末尾多余的尾逗号
                j = i + 1
                while j < n and raw[j] in " \t\r\n":
                    j += 1
                if j >= n or raw[j] not in "}]":
                    out.append(ch)
            else:
                out.append(ch)
            i += 1
            continue

        # 以下均位于 JSON 字符串内部
        if ch == "\\":
            if i + 1 >= n:
                out.append("\\\\")
                i += 1
                continue
            nxt = raw[i + 1]
            if nxt in ("\\", '"', "/"):
                out.append("\\" + nxt)
                i += 2
            elif nxt == "u":
                if _HEX4_RE.match(raw, i + 2):
                    out.append(raw[i : i + 6])
                    i += 6
                else:
                    # 如 \underline、\uparrow 等非法 \u 转义，补双反斜杠
                    out.append("\\\\u")
                    i += 2
            elif nxt in ("b", "f", "n", "r", "t"):
                if _LATEX_CMD_START_RE.match(raw, i + 1):
                    out.append("\\\\" + nxt)
                else:
                    out.append("\\" + nxt)
                i += 2
            else:
                # 其余所有非标准 JSON 转义（如 \sqrt、\le、\ge、\parallel、\angle、\cdot、\Delta 等）
                out.append("\\\\" + nxt)
                i += 2
        elif ch == '"':
            if not fix_inner_quotes:
                in_string = False
                out.append(ch)
            else:
                j = i + 1
                while j < n and raw[j] in " \t\r\n":
                    j += 1
                is_closing = False
                if j >= n or raw[j] in ("}", "]", ":"):
                    is_closing = True
                elif raw[j] == ",":
                    k = j + 1
                    while k < n and raw[k] in " \t\r\n":
                        k += 1
                    if k < n and raw[k] in '"{}[]-0123456789tfn':
                        is_closing = True
                if is_closing:
                    in_string = False
                    out.append(ch)
                else:
                    out.append('\\"')
            i += 1
        elif ch == "\n":
            out.append("\\n")
            i += 1
        elif ch == "\r":
            out.append("\\r")
            i += 1
        elif ch == "\t":
            out.append("\\t")
            i += 1
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
            i += 1
        else:
            out.append(ch)
            i += 1

    return "".join(out)


def _repair_json_latex(raw: str) -> str:
    """自动修复大模型在 JSON 字符串中漏写双反斜杠的 LaTeX 公式。"""
    return _sanitize_json_strings(raw, fix_inner_quotes=False)


def _try_parse_json_obj(text: str) -> tuple[Dict[str, Any] | None, str]:
    last_err = ""
    candidates = (
        _sanitize_json_strings(text, fix_inner_quotes=False),
        text,
        _sanitize_json_strings(text, fix_inner_quotes=True),
    )
    for candidate in candidates:
        try:
            data = json.loads(candidate, strict=False)
            if isinstance(data, dict):
                return data, ""
            last_err = f"顶层类型为 {type(data).__name__} 而非对象"
        except Exception as exc:
            last_err = str(exc)
    return None, last_err


def _extract_json(text: str) -> Dict[str, Any]:
    """从大模型返回文本中稳健提取 JSON 对象（自动修复 LaTeX 反斜杠、尾逗号与未转义引号）。"""
    raw = text.strip()
    parsed, last_err = _try_parse_json_obj(raw)
    if parsed is not None:
        return parsed

    for pattern in (r"```(?:json)?\s*(\{.*\})\s*```", r"```(?:json)?\s*(\{.*?\})\s*```"):
        fence_match = re.search(pattern, raw, re.DOTALL)
        if fence_match:
            parsed, err = _try_parse_json_obj(fence_match.group(1))
            if parsed is not None:
                return parsed
            last_err = err or last_err

    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        parsed, err = _try_parse_json_obj(raw[start : end + 1])
        if parsed is not None:
            return parsed
        last_err = err or last_err

    preview = raw[:180] if len(raw) <= 360 else f"{raw[:160]} ... {raw[-160:]}"
    err_hint = f"（解析错误：{last_err}）" if last_err else ""
    raise LLMError(f"模型未返回有效 JSON 格式{err_hint}，原始输出片段：{preview}")


def _extract_tag(text: str, tag: str) -> str:
    m = re.search(rf"<{tag}>(.*?)</{tag}>", text, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else ""


# =========================================================
# v2：三插槽模型客户端（PRE_CHECK / BLUEPRINT / TUTOR）
# =========================================================

_usage_ctx: contextvars.ContextVar[Dict[str, str]] = contextvars.ContextVar("usage_ctx", default={})


@contextmanager
def usage_context(student_id: str = "", session_id: str = "") -> Iterator[None]:
    """在一次业务调用内标记归属学生/会话，所有模型调用自动记账到 usage_logs。"""
    token = _usage_ctx.set({"student_id": student_id or "", "session_id": session_id or ""})
    try:
        yield
    finally:
        _usage_ctx.reset(token)


# 统一的 JSON 输出格式约束（固定文本，放在 System Prompt 末尾，保证前缀稳定可命中 Context Caching）
_JSON_FORMAT_RULE = (
    "\n\n【格式硬性要求】只输出一个完整合法的 JSON 对象，不要输出多余前缀或注释；"
    "字符串正文中的引号请使用“”或「」，不要出现未转义的英文双引号；"
    "JSON 字符串里所有 LaTeX 反斜杠请双写（例如 \\\\frac、\\\\sqrt、\\\\triangle）。"
)


class LLMClient:
    """按逻辑插槽路由的统一客户端；所有调用都带 max_tokens 硬封顶并记录用量。"""

    def _client(self, slot: str) -> OpenAI:
        cfg = config.slot(slot)
        if not cfg.api_key:
            raise LLMError(f"插槽 {slot.upper()}_MODEL 未配置 API Key，请在右上角「⚙️ 设置」中填写。")
        timeout = 180.0 if slot == "blueprint" else 90.0
        return OpenAI(api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout)

    def _record_usage(self, slot: str, resp: Any) -> None:
        try:
            usage = getattr(resp, "usage", None)
            ctx = _usage_ctx.get()
            db.add_usage_log(
                ctx.get("student_id", ""),
                ctx.get("session_id", ""),
                slot,
                config.slot(slot).model,
                int(getattr(usage, "prompt_tokens", 0) or 0),
                int(getattr(usage, "completion_tokens", 0) or 0),
            )
        except Exception:
            pass

    @staticmethod
    def _with_image(messages: List[Dict[str, Any]], image: Optional[Tuple[bytes, str]]) -> List[Dict[str, Any]]:
        """把图片挂到最后一条 user 消息上（原图 + 文本联合送入多模态模型）。"""
        if not image:
            return messages
        img_bytes, mime = image
        data_url = f"data:{mime or 'image/jpeg'};base64,{base64.b64encode(img_bytes).decode('utf-8')}"
        out = list(messages)
        for i in range(len(out) - 1, -1, -1):
            if out[i]["role"] == "user":
                text = out[i]["content"] if isinstance(out[i]["content"], str) else ""
                out[i] = {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url}},
                        {"type": "text", "text": text},
                    ],
                }
                break
        return out

    def chat_text(
        self,
        slot: str,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        temperature: float = 0.35,
        max_tokens: Optional[int] = None,
    ) -> str:
        client = self._client(slot)
        cfg = config.slot(slot)
        full = [{"role": "system", "content": system_prompt}] + messages
        try:
            resp = client.chat.completions.create(
                model=cfg.model,
                messages=full,  # type: ignore[arg-type]
                temperature=temperature,
                max_tokens=max_tokens or cfg.max_tokens,
            )
        except Exception as exc:
            raise LLMError(f"{slot.upper()}_MODEL 调用失败（{cfg.model}）：{exc}") from exc
        self._record_usage(slot, resp)
        return (resp.choices[0].message.content or "").strip()

    def _call_json_once(
        self,
        slot: str,
        client: OpenAI,
        full_messages: List[Dict[str, Any]],
        temperature: float,
        use_json_mode: bool,
        max_tokens: int,
    ) -> Tuple[str, str, bool]:
        cfg = config.slot(slot)
        attempts = [(True, max_tokens), (False, max_tokens)] if use_json_mode else [(False, max_tokens)]
        last_exc: Exception | None = None
        for json_mode, limit in attempts:
            kwargs: Dict[str, Any] = {
                "model": cfg.model,
                "messages": full_messages,
                "temperature": temperature,
                "max_tokens": limit,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            try:
                resp = client.chat.completions.create(**kwargs)
            except (BadRequestError, UnprocessableEntityError) as exc:
                last_exc = exc
                continue
            except Exception as exc:
                raise LLMError(f"{slot.upper()}_MODEL 结构化推理失败（{cfg.model}）：{exc}") from exc
            self._record_usage(slot, resp)
            choice = resp.choices[0]
            return (choice.message.content or "").strip(), str(getattr(choice, "finish_reason", "") or ""), json_mode
        raise LLMError(f"{slot.upper()}_MODEL 结构化推理失败（{cfg.model}）：{last_exc}") from last_exc

    def chat_json(
        self,
        slot: str,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        image: Optional[Tuple[bytes, str]] = None,
    ) -> Dict[str, Any]:
        client = self._client(slot)
        limit = int(max_tokens or config.slot(slot).max_tokens)
        full = [{"role": "system", "content": system_prompt + _JSON_FORMAT_RULE}] + self._with_image(messages, image)
        content, finish, used_json = self._call_json_once(slot, client, full, temperature, True, limit)
        try:
            return _extract_json(content)
        except LLMError as first_err:
            if finish == "length":
                # 输出硬封顶触发：不再无限加预算，只要求压缩重写一次
                note = "你上一次输出过长被截断。请重新输出更精炼的完整 JSON，压缩每条文字，确保 JSON 完整闭合。"
            else:
                note = f"你上一次输出未能解析为合法 JSON（{first_err}）。请严格重新输出完整合法的 JSON 对象。"
            retry = full + [{"role": "assistant", "content": content[:2000]}, {"role": "user", "content": note}]
            content2, finish2, _ = self._call_json_once(slot, client, retry, min(temperature, 0.2), used_json, limit)
            try:
                return _extract_json(content2)
            except LLMError as second_err:
                hint = "（输出触达 max_tokens 硬封顶）" if finish2 == "length" else ""
                raise LLMError(f"{slot.upper()}_MODEL 结构化输出失败{hint}：{second_err}") from second_err

    # ---------------- 阶段 0：轻量预审 ----------------
    def precheck_image(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> Dict[str, Any]:
        """PRE_CHECK_MODEL：提取题干文字/公式 + 判断有无配图 + 难度 1~3（XML 标签输出，规避 JSON 转义问题）。"""
        prompt = (
            "你是中国初中数学教研员。图片是学生框选的【一道】数学题。不要解题，严格按以下标签输出：\n"
            "<PROBLEM>完整抄录印刷题干，数学符号用 $...$ 行内 LaTeX；忽略手写草稿；若图中有多道题只抄最完整的那一道。</PROBLEM>\n"
            "<HAS_DIAGRAM>true 或 false（题目是否依赖几何图形/函数图像/数轴/表格才能作答）</HAS_DIAGRAM>\n"
            "<DIAGRAM_BRIEF>若有配图，用一句话概括图中关键点线关系（仅供学生核对，不用于解题）；无图留空</DIAGRAM_BRIEF>\n"
            "<DIFFICULTY>1、2 或 3（1=基础计算/概念，2=中档综合，3=压轴/多问综合）</DIFFICULTY>\n"
            "<NOTE>若有反光/模糊/遮挡，提醒学生重点核对哪几个数字或字母；清晰则写：识别清晰，请核对后开始。</NOTE>"
        )
        slot = "pre_check"
        client = self._client(slot)
        cfg = config.slot(slot)
        data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('utf-8')}"
        try:
            resp = client.chat.completions.create(
                model=cfg.model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ],  # type: ignore[arg-type]
                temperature=0.1,
                max_tokens=cfg.max_tokens,
            )
        except Exception as exc:
            raise LLMError(f"阶段0 预审识题失败（{cfg.model}）：{exc}") from exc
        self._record_usage(slot, resp)
        content = (resp.choices[0].message.content or "").strip()

        problem = _extract_tag(content, "PROBLEM") or content
        has_diagram = _extract_tag(content, "HAS_DIAGRAM").lower() in ("true", "yes", "1", "是")
        try:
            difficulty = int(re.findall(r"[123]", _extract_tag(content, "DIFFICULTY") or "2")[0])
        except Exception:
            difficulty = 2
        if not problem.strip():
            raise LLMError("预审模型返回空内容，请重新框选更清晰的题目区域。")
        return {
            "problem_text": problem.strip(),
            "has_diagram": has_diagram,
            "diagram_brief": _extract_tag(content, "DIAGRAM_BRIEF"),
            "difficulty": difficulty,
            "note": _extract_tag(content, "NOTE") or "识别完成，请核对数字与符号后开始。",
        }

    def read_scratch_image(self, image_bytes: bytes, mime_type: str = "image/jpeg", step_goal: str = "") -> str:
        """PRE_CHECK_MODEL：识别学生在草稿纸上写的手写步骤、公式或画的辅助线。"""
        goal_hint = f"（当前正在做这一步：{step_goal}）" if step_goal else ""
        prompt = (
            f"你是中国初中数学老师。这张图片是学生手写的草稿纸作答或画的辅助线{goal_hint}。\n"
            "请忠实、完整地抄录学生手写的公式、推导过程、数值结论或所画辅助线（不要帮学生改错，也不要自己解题！）。\n"
            "数学公式请用 $...$ 行内 LaTeX 表示，直接输出识别到的学生作答内容即可。"
        )
        slot = "pre_check"
        client = self._client(slot)
        cfg = config.slot(slot)
        data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('utf-8')}"
        try:
            resp = client.chat.completions.create(
                model=cfg.model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ],  # type: ignore[arg-type]
                temperature=0.1,
                max_tokens=min(1200, cfg.max_tokens),
            )
        except Exception as exc:
            raise LLMError(f"草稿纸识图失败（{cfg.model}）：{exc}") from exc
        self._record_usage(slot, resp)
        text = (resp.choices[0].message.content or "").strip()
        if not text:
            raise LLMError("未识别到清晰的手写内容，请拍清楚草稿区域再试一次。")
        return text

    def test_connection(self) -> Dict[str, Any]:
        results: Dict[str, Any] = {}
        for slot in ("pre_check", "blueprint", "tutor"):
            cfg = config.slot(slot)
            if not cfg.api_key:
                results[slot] = {"ok": False, "detail": "未配置 API Key"}
                continue
            try:
                reply = self.chat_text(slot, "你是数学助手。", [{"role": "user", "content": "只回复：OK"}], 0.0, 16)
                results[slot] = {"ok": True, "detail": f"{cfg.model} 连接成功（{reply[:12]}）"}
            except LLMError as exc:
                results[slot] = {"ok": False, "detail": str(exc)[:300]}
        return {"ok": all(r["ok"] for r in results.values()), "slots": results}


llm_client = LLMClient()
