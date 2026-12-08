"""国产多模态大模型统一封装层（OpenAI 兼容协议 + 数学 LaTeX 容错解析）。

支持：
- 阿里云百炼 通义千问（qwen-vl-max + qwen-plus / qwen-max）
- 智谱清言 BigModel（glm-4v-flash / glm-4-flash）
- 硅基流动 SiliconFlow（Qwen2.5-VL + Qwen2.5）
- 字节火山方舟 豆包大模型
- DeepSeek + Qwen-VL
- 任意 OpenAI 兼容接口
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Dict, List

from openai import BadRequestError, OpenAI, UnprocessableEntityError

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


class LLMClient:
    """统一文本推理与视觉识图客户端。"""

    def _get_text_client(self) -> OpenAI:
        if not config.text_api_key:
            raise LLMError("未配置文本模型 API Key，请先在右上角「⚙️ 设置」中填写。")
        return OpenAI(
            api_key=config.text_api_key,
            base_url=config.text_base_url,
            timeout=120.0,
        )

    def _get_vision_client(self) -> OpenAI:
        if config.needs_separate_vision_key:
            raise LLMError(
                "你当前文本模型与视觉模型属于不同厂商（如 DeepSeek + 通义千问），"
                "请在右上角「⚙️ 设置」中同时填写下方的【多模态视觉识图 API Key】，"
                "或者直接切换为同一厂商（如阿里云百炼通义千问 / 智谱 / 硅基流动，只需一个 Key）。"
            )
        key = config.effective_vision_api_key
        if not key:
            raise LLMError("未配置多模态视觉模型 API Key，请先在右上角「⚙️ 设置」中填写。")
        return OpenAI(
            api_key=key,
            base_url=config.vision_base_url,
            timeout=90.0,
        )

    def chat_text(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.35,
    ) -> str:
        client = self._get_text_client()
        full_messages = [{"role": "system", "content": system_prompt}] + messages
        try:
            resp = client.chat.completions.create(
                model=config.text_model,
                messages=full_messages,  # type: ignore[arg-type]
                temperature=temperature,
            )
            return (resp.choices[0].message.content or "").strip()
        except Exception as exc:
            raise LLMError(f"文本模型调用失败（{config.text_model}）：{exc}") from exc

    def _call_json_once(
        self,
        client: OpenAI,
        full_messages: List[Dict[str, str]],
        temperature: float,
        use_json_mode: bool,
        max_tokens: int | None,
    ) -> tuple[str, str, bool]:
        """执行单次 JSON 推理，自动兼容不支持 json_object 或 max_tokens 较大的模型接口。"""
        attempts: List[tuple[bool, int | None]] = []
        if use_json_mode and max_tokens is not None:
            attempts.append((True, max_tokens))
        if use_json_mode:
            attempts.append((True, None))
        if max_tokens is not None:
            attempts.append((False, max_tokens))
        attempts.append((False, None))

        last_exc: Exception | None = None
        for json_mode, limit in attempts:
            kwargs: Dict[str, Any] = {
                "model": config.text_model,
                "messages": full_messages,
                "temperature": temperature,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            if limit is not None:
                kwargs["max_tokens"] = limit
            try:
                resp = client.chat.completions.create(**kwargs)
                choice = resp.choices[0]
                content = (choice.message.content or "").strip()
                finish_reason = str(getattr(choice, "finish_reason", "") or "")
                return content, finish_reason, json_mode
            except (BadRequestError, UnprocessableEntityError) as exc:
                last_exc = exc
                continue
            except Exception as exc:
                raise LLMError(f"结构化推理失败（{config.text_model}）：{exc}") from exc

        raise LLMError(f"结构化推理失败（{config.text_model}）：{last_exc}") from last_exc

    def chat_json(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.25,
        max_tokens: int = 8192,
    ) -> Dict[str, Any]:
        client = self._get_text_client()
        full_messages = [
            {
                "role": "system",
                "content": system_prompt
                + "\n\n【格式硬性要求】你必须严格输出一个完整合法的 JSON 对象，不要输出多余前缀或注释；"
                + "字符串正文中的中文引号请使用“”或「」，不要出现未转义的英文双引号 \"；"
                + "JSON 字符串里所有 LaTeX 反斜杠请双写（例如 \\\\frac、\\\\sqrt、\\\\triangle、\\\\parallel）。",
            }
        ] + messages

        content, finish_reason, used_json_mode = self._call_json_once(
            client, full_messages, temperature=temperature, use_json_mode=True, max_tokens=max_tokens
        )
        try:
            return _extract_json(content)
        except LLMError as first_err:
            if finish_reason == "length":
                retry_note = (
                    "你上一次输出因为内容过长被截断，导致 JSON 不完整。"
                    "请重新输出完整且精炼的合法 JSON 对象，压缩每条解析的字数，确保整个 JSON 完整闭合。"
                )
            else:
                retry_note = (
                    f"你上一次输出未能解析为合法 JSON（{first_err}）。"
                    "请严格重新输出一个完整合法的 JSON 对象：不要出现未转义的英文双引号，所有 LaTeX 反斜杠务必双写。"
                )
            retry_messages = full_messages + [{"role": "user", "content": retry_note}]
            content2, finish_reason2, _ = self._call_json_once(
                client,
                retry_messages,
                temperature=min(temperature, 0.2),
                use_json_mode=used_json_mode,
                max_tokens=max_tokens,
            )
            try:
                return _extract_json(content2)
            except LLMError as second_err:
                trunc_hint = "（疑似输出过长被截断）" if finish_reason2 == "length" else ""
                raise LLMError(f"结构化推理失败（{config.text_model}）{trunc_hint}：{second_err}") from second_err

    def recognize_problem_image(
        self,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
    ) -> Dict[str, Any]:
        """调用多模态视觉大模型识别拍照题目。

        采用 XML 标签格式输出而非 JSON，彻底避免视觉模型输出 \\frac、\\sqrt、\\triangle 时触发 JSON 转义错误！
        """
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        data_url = f"data:{mime_type};base64,{b64}"

        prompt = (
            "你是一位经验丰富的中国初中数学教研员。请准确识别图片中的数学题目，严格按以下三个标签输出，不要解题：\n\n"
            "<PROBLEM>\n"
            "完整抄录题目文字，所有数学符号、分数、根号、方程、三角形、角度等用规范的 $...$ 行内 LaTeX 表示；"
            "如果图片里有学生手写草稿或错解，请忽略手写内容，只还原印刷原题。\n"
            "</PROBLEM>\n\n"
            "<GEOMETRY>\n"
            "如果题目配有几何图形、函数图像、数轴或表格，请精确描述图形中所有点、线段、角、平行/垂直/圆/坐标等已知条件；若无配图请留空。\n"
            "</GEOMETRY>\n\n"
            "<NOTE>\n"
            "如有反光、模糊或遮挡，提醒学生重点核对哪几个数字或字母；如果清晰则写：识别清晰，请核对后开始讲解。\n"
            "</NOTE>"
        )

        client = self._get_vision_client()
        try:
            resp = client.chat.completions.create(
                model=config.vision_model,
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
            )
            content = (resp.choices[0].message.content or "").strip()
        except Exception as exc:
            raise LLMError(
                f"拍照识题失败（模型：{config.vision_model}，接口：{config.vision_base_url}）：{exc}"
            ) from exc

        problem_text = _extract_tag(content, "PROBLEM")
        geometry_desc = _extract_tag(content, "GEOMETRY")
        note = _extract_tag(content, "NOTE")

        # 兼容兜底：万一某些模型依然输出了 JSON 或纯文本
        if not problem_text:
            maybe_json, _ = _try_parse_json_obj(content)
            if maybe_json and maybe_json.get("problem_text"):
                problem_text = str(maybe_json.get("problem_text", "")).strip()
                geometry_desc = str(maybe_json.get("geometry_description", "")).strip()
                note = str(maybe_json.get("confidence_note", "")).strip()
            else:
                problem_text = content

        if not problem_text:
            raise LLMError("视觉模型返回了空内容，请重新拍摄更清晰、端正的题目照片再试。")

        return {
            "problem_text": problem_text,
            "geometry_description": geometry_desc,
            "has_figure": bool(geometry_desc),
            "confidence_note": note or f"已由 {config.vision_model} 识别完成，请核对公式与符号无误后开始讲解。",
            "is_demo_fallback": False,
        }

    def test_connection(self) -> Dict[str, Any]:
        """测试当前配置的 API Key 是否可用，并检查跨厂商视觉 Key 提醒。"""
        reply = self.chat_text(
            "你是一个数学助手。",
            [{"role": "user", "content": "请只回复：连接成功"}],
            temperature=0.0,
        )
        warning = ""
        if config.needs_separate_vision_key:
            warning = " ⚠️ 注意：你当前文本和视觉属于不同厂商，但还没填写【多模态视觉识图 API Key】，拍照识图会失败，请补填或切换为同厂商预设！"
        return {
            "ok": True,
            "model": config.text_model,
            "vision_model": config.vision_model,
            "reply": f"文本模型（{config.text_model}）连接成功！{warning}",
        }


llm_client = LLMClient()
