"""配置管理模块：支持从 .env 和本地 runtime_config.json 读取与热更新模型配置。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "math_tutor.db"
RUNTIME_CONFIG_PATH = DATA_DIR / "runtime_config.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

load_dotenv(BASE_DIR / ".env")

# 国内主流多模态大模型预设（全部走 OpenAI 兼容协议）
PROVIDER_PRESETS: Dict[str, Dict[str, str]] = {
    "qwen": {
        "label": "阿里云百炼 · 通义千问（推荐，一个 Key 搞定识图+解题）",
        "text_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "text_model": "qwen-plus",
        "vision_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "vision_model": "qwen-vl-max",
        "doc_url": "https://bailian.console.aliyun.com/",
    },
    "zhipu": {
        "label": "智谱清言 BigModel（GLM-4 + GLM-4V 识图，免费额度友好）",
        "text_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "text_model": "glm-4-flash",
        "vision_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "vision_model": "glm-4v-flash",
        "doc_url": "https://open.bigmodel.cn/",
    },
    "siliconflow": {
        "label": "硅基流动 SiliconFlow（一个 Key 同时调 Qwen2.5 + Qwen2.5-VL）",
        "text_base_url": "https://api.siliconflow.cn/v1",
        "text_model": "Qwen/Qwen2.5-72B-Instruct",
        "vision_base_url": "https://api.siliconflow.cn/v1",
        "vision_model": "Qwen/Qwen2.5-VL-72B-Instruct",
        "doc_url": "https://cloud.siliconflow.cn/",
    },
    "doubao": {
        "label": "字节火山方舟 · 豆包大模型（注意：模型名可填你的推理接入点 ep-xxx）",
        "text_base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "text_model": "doubao-1-5-pro-32k-250115",
        "vision_base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "vision_model": "doubao-1-5-vision-pro-32k-250115",
        "doc_url": "https://console.volcengine.com/ark",
    },
    "deepseek_qwen": {
        "label": "DeepSeek（解题）+ 通义千问 Qwen-VL（识图，需填两个 Key）",
        "text_base_url": "https://api.deepseek.com/v1",
        "text_model": "deepseek-chat",
        "vision_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "vision_model": "qwen-vl-max",
        "doc_url": "https://platform.deepseek.com/",
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口（如 OpenAI / Gemini / 本地 Ollama）",
        "text_base_url": "https://api.openai.com/v1",
        "text_model": "gpt-4o",
        "vision_base_url": "https://api.openai.com/v1",
        "vision_model": "gpt-4o",
        "doc_url": "",
    },
}


class AppConfig:
    """应用运行时配置，支持网页端热修改并持久化到 data/runtime_config.json。"""

    def __init__(self) -> None:
        self.provider: str = os.getenv("LLM_PROVIDER", "qwen")
        preset = PROVIDER_PRESETS.get(self.provider, PROVIDER_PRESETS["qwen"])

        self.text_api_key: str = os.getenv("TEXT_API_KEY", "").strip()
        self.text_base_url: str = os.getenv("TEXT_BASE_URL", preset["text_base_url"]).strip()
        self.text_model: str = os.getenv("TEXT_MODEL", preset["text_model"]).strip()

        self.vision_api_key: str = os.getenv("VISION_API_KEY", "").strip()
        self.vision_base_url: str = os.getenv("VISION_BASE_URL", preset["vision_base_url"]).strip()
        self.vision_model: str = os.getenv("VISION_MODEL", preset["vision_model"]).strip()

        # half_month: 15 -> 30 -> 60 天；ebbinghaus: 3 -> 7 -> 15 -> 30 天
        self.review_strategy: str = os.getenv("REVIEW_STRATEGY", "half_month").strip()
        self.simulated_day_offset: int = 0
        self._load_runtime_override()

    def _load_runtime_override(self) -> None:
        if not RUNTIME_CONFIG_PATH.exists():
            return
        try:
            data = json.loads(RUNTIME_CONFIG_PATH.read_text(encoding="utf-8"))
            for field in (
                "provider",
                "text_api_key",
                "text_base_url",
                "text_model",
                "vision_api_key",
                "vision_base_url",
                "vision_model",
                "review_strategy",
                "simulated_day_offset",
            ):
                if field in data and data[field] is not None:
                    setattr(self, field, data[field])
        except Exception:
            pass

    def save_runtime_override(self, updates: Dict[str, Any]) -> None:
        for field in (
            "provider",
            "text_api_key",
            "text_base_url",
            "text_model",
            "vision_api_key",
            "vision_base_url",
            "vision_model",
            "review_strategy",
            "simulated_day_offset",
        ):
            if field in updates and updates[field] is not None:
                val = updates[field]
                if isinstance(val, str):
                    val = val.strip()
                setattr(self, field, val)

        payload = {
            "provider": self.provider,
            "text_api_key": self.text_api_key,
            "text_base_url": self.text_base_url,
            "text_model": self.text_model,
            "vision_api_key": self.vision_api_key,
            "vision_base_url": self.vision_base_url,
            "vision_model": self.vision_model,
            "review_strategy": self.review_strategy,
            "simulated_day_offset": self.simulated_day_offset,
        }
        RUNTIME_CONFIG_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @property
    def effective_vision_api_key(self) -> str:
        return self.vision_api_key or self.text_api_key

    @property
    def is_demo_mode(self) -> bool:
        """未配置 API Key 时自动启用内置初中数学演示模式。"""
        return not bool(self.text_api_key)

    @property
    def needs_separate_vision_key(self) -> bool:
        """当文本与视觉接口属于不同厂商时，若未单独填写视觉 Key 则给出提醒。"""
        if not self.text_api_key:
            return False
        t_url = self.text_base_url.rstrip("/").lower()
        v_url = self.vision_base_url.rstrip("/").lower()
        return t_url != v_url and not bool(self.vision_api_key)

    def to_public_dict(self) -> Dict[str, Any]:
        def mask(key: str) -> str:
            if not key:
                return ""
            if len(key) <= 8:
                return "*" * len(key)
            return f"{key[:4]}****{key[-4:]}"

        return {
            "provider": self.provider,
            "text_api_key_masked": mask(self.text_api_key),
            "has_text_api_key": bool(self.text_api_key),
            "text_base_url": self.text_base_url,
            "text_model": self.text_model,
            "vision_api_key_masked": mask(self.vision_api_key),
            "has_vision_api_key": bool(self.effective_vision_api_key),
            "needs_separate_vision_key": self.needs_separate_vision_key,
            "vision_base_url": self.vision_base_url,
            "vision_model": self.vision_model,
            "review_strategy": self.review_strategy,
            "simulated_day_offset": self.simulated_day_offset,
            "is_demo_mode": self.is_demo_mode,
            "presets": PROVIDER_PRESETS,
        }


config = AppConfig()
