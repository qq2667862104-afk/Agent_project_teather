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

from openai import OpenAI

from backend.config import config


class LLMError(RuntimeError):
    """大模型调用异常。"""


# 常见以 f/t/n/r/b 开头的 LaTeX 命令，模型输出单反斜杠时容易与 JSON 转义冲突
_LATEX_CMD_PREFIXES = (
    r"frac",
    r"forall",
    r"triangle",
    r"times",
    r"text",
    r"theta",
    r"tan",
    r"to",
    r"neq",
    r"ne",
    r"not",
    r"nabla",
    r"right",
    r"rightarrow",
    r"rho",
    r"beta",
    r"begin",
    r"boxed",
    r"bar",
    r"binom",
    r"big",
)
_LATEX_CONFLICT_RE = re.compile(
    r"(?<!\\)\\(" + "|".join(_LATEX_CMD_PREFIXES) + r")(?=[A-Za-z\{\s\(\[0-9]|$)"
)
# 任何不属于合法 JSON 转义符（" \ / b f n r t u）的单反斜杠，例如 \sqrt \le \ge \cdot \angle \pm \pi
_INVALID_JSON_ESCAPE_RE = re.compile(r'(?<!\\)\\(?!["\\/bfnrtu])')


def _repair_json_latex(raw: str) -> str:
    """自动修复大模型在 JSON 字符串中漏写双反斜杠的 LaTeX 公式。"""
    fixed = _LATEX_CONFLICT_RE.sub(r"\\\\\1", raw)
    fixed = _INVALID_JSON_ESCAPE_RE.sub(r"\\\\", fixed)
    return fixed


def _try_parse_json_obj(text: str) -> Dict[str, Any] | None:
    for candidate in (text, _repair_json_latex(text)):
        try:
            data = json.loads(candidate, strict=False)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return None


def _extract_json(text: str) -> Dict[str, Any]:
    """从大模型返回文本中稳健提取 JSON 对象（自动修复 LaTeX 反斜杠）。"""
    raw = text.strip()
    parsed = _try_parse_json_obj(raw)
    if parsed is not None:
        return parsed

    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if fence_match:
        parsed = _try_parse_json_obj(fence_match.group(1))
        if parsed is not None:
            return parsed

    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        parsed = _try_parse_json_obj(raw[start : end + 1])
        if parsed is not None:
            return parsed

    raise LLMError(f"模型未返回有效 JSON 格式，原始输出片段：{raw[:240]}")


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
            timeout=90.0,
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

    def chat_json(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.25,
    ) -> Dict[str, Any]:
        client = self._get_text_client()
        full_messages = [
            {
                "role": "system",
                "content": system_prompt
                + "\n\n【格式硬性要求】你必须严格输出一个合法的 JSON 对象，不要输出多余前缀。JSON 字符串里所有 LaTeX 反斜杠请双写（例如 \\\\frac、\\\\sqrt、\\\\triangle）。",
            }
        ] + messages
        try:
            resp = client.chat.completions.create(
                model=config.text_model,
                messages=full_messages,  # type: ignore[arg-type]
                temperature=temperature,
                response_format={"type": "json_object"},
            )
            content = (resp.choices[0].message.content or "").strip()
            return _extract_json(content)
        except Exception:
            try:
                resp = client.chat.completions.create(
                    model=config.text_model,
                    messages=full_messages,  # type: ignore[arg-type]
                    temperature=temperature,
                )
                content = (resp.choices[0].message.content or "").strip()
                return _extract_json(content)
            except Exception as exc:
                raise LLMError(f"结构化推理失败（{config.text_model}）：{exc}") from exc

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
            maybe_json = _try_parse_json_obj(content)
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
