"""配置管理模块（v2）：三插槽模型解耦 + 成本风控参数 + 运行时热更新。

v2 将模型配置抽象为三个独立的逻辑插槽（均走 OpenAI 兼容协议，随时可热切换）：
- PRE_CHECK_MODEL：阶段 0，轻量视觉模型，1~2 秒提字 + 判图 + 难度分级
- BLUEPRINT_MODEL：阶段 1，原生多模态旗舰，看图深度推演 + 生成【隐藏解题蓝图】
- TUTOR_MODEL    ：阶段 2~4，低价文本模型，多轮启发对话 + 独立裁判 + 错题打标
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

from dotenv import load_dotenv

APP_VERSION = "2.0.0"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "math_tutor.db"
RUNTIME_CONFIG_PATH = DATA_DIR / "runtime_config.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

load_dotenv(BASE_DIR / ".env")

SLOTS = ("pre_check", "blueprint", "tutor")

SLOT_LABELS: Dict[str, str] = {
    "pre_check": "PRE_CHECK_MODEL · 阶段0 轻量预审（识字/判图/难度）",
    "blueprint": "BLUEPRINT_MODEL · 阶段1 多模态旗舰（隐藏解题蓝图）",
    "tutor": "TUTOR_MODEL · 阶段2~4 启发对话/裁判/打标",
}

# 每个插槽的输出硬封顶（防止印刷残缺题让深度思考模型死循环烧钱）
DEFAULT_MAX_TOKENS: Dict[str, int] = {
    "pre_check": 1500,
    "blueprint": 8000,
    "tutor": 1500,
}
# 压轴题（难度 3）蓝图允许的最大输出
BLUEPRINT_HARD_MAX_TOKENS = 18000

# 国内主流厂商预设（全部 OpenAI 兼容）。模型名均可在设置面板中手动改成你实测效果最好的版本。
PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "qwen": {
        "label": "阿里云百炼 · 通义千问（推荐，一个 Key 驱动三插槽）",
        "doc_url": "https://bailian.console.aliyun.com/",
        "pre_check": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-vl-plus"},
        "blueprint": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-vl-max"},
        "tutor": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
    },
    "doubao": {
        "label": "字节火山方舟 · 豆包（模型名可填推理接入点 ep-xxx）",
        "doc_url": "https://console.volcengine.com/ark",
        "pre_check": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-1-6-flash-250615"},
        "blueprint": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-1-6-250615"},
        "tutor": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-1-6-flash-250615"},
    },
    "mix_doubao_deepseek": {
        "label": "国产混搭：豆包识图/出蓝图 + DeepSeek 跑多轮引导（需两个 Key）",
        "doc_url": "https://platform.deepseek.com/",
        "pre_check": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-1-6-flash-250615"},
        "blueprint": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-1-6-250615"},
        "tutor": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    },
    "zhipu": {
        "label": "智谱 BigModel（GLM-4V 识图 + GLM-4 对话，免费额度友好）",
        "doc_url": "https://open.bigmodel.cn/",
        "pre_check": {"base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4v-flash"},
        "blueprint": {"base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4v-plus"},
        "tutor": {"base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
    },
    "siliconflow": {
        "label": "硅基流动 SiliconFlow（Qwen-VL + DeepSeek，一个 Key）",
        "doc_url": "https://cloud.siliconflow.cn/",
        "pre_check": {"base_url": "https://api.siliconflow.cn/v1", "model": "Qwen/Qwen2.5-VL-32B-Instruct"},
        "blueprint": {"base_url": "https://api.siliconflow.cn/v1", "model": "Qwen/Qwen2.5-VL-72B-Instruct"},
        "tutor": {"base_url": "https://api.siliconflow.cn/v1", "model": "deepseek-ai/DeepSeek-V3"},
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口（海外旗舰 / 本地 Ollama 等）",
        "doc_url": "",
        "pre_check": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
        "blueprint": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o"},
        "tutor": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    },
}

# 复习策略：v2 默认 2天 → 7天 → 21天，再错重置为 2 天
REVIEW_STRATEGIES: Dict[str, Dict[str, Any]] = {
    "srs_2_7_21": {"label": "分级间隔（2天 → 7天 → 21天，再错重置2天）", "intervals": [2, 7, 21], "reset_days": 2},
    "ebbinghaus": {"label": "艾宾浩斯（2 → 4 → 7 → 15 → 30天，再错重置2天）", "intervals": [2, 4, 7, 15, 30], "reset_days": 2},
}

_PERSIST_FIELDS = (
    "provider",
    "review_strategy",
    "simulated_day_offset",
    "single_problem_minutes",
    "default_monthly_quota",
    "notify_webhook_url",
)


class SlotConfig:
    def __init__(self, name: str, base_url: str, model: str, api_key: str = "", max_tokens: int = 0) -> None:
        self.name = name
        self.base_url = base_url
        self.model = model
        self.api_key = api_key
        self.max_tokens = max_tokens or DEFAULT_MAX_TOKENS[name]

    def to_dict(self) -> Dict[str, Any]:
        return {"base_url": self.base_url, "model": self.model, "api_key": self.api_key, "max_tokens": self.max_tokens}


def _mask(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}****{key[-4:]}"


class AppConfig:
    """应用运行时配置，支持网页端热修改并持久化到 data/runtime_config.json。"""

    def __init__(self) -> None:
        self.provider: str = os.getenv("LLM_PROVIDER", "qwen")
        preset = PROVIDER_PRESETS.get(self.provider, PROVIDER_PRESETS["qwen"])
        shared_key = os.getenv("LLM_API_KEY", "").strip()

        self.slots: Dict[str, SlotConfig] = {}
        for slot in SLOTS:
            env = slot.upper()
            self.slots[slot] = SlotConfig(
                name=slot,
                base_url=os.getenv(f"{env}_BASE_URL", preset[slot]["base_url"]).strip(),
                model=os.getenv(f"{env}_MODEL", preset[slot]["model"]).strip(),
                api_key=os.getenv(f"{env}_API_KEY", "").strip() or shared_key,
                max_tokens=int(os.getenv(f"{env}_MAX_TOKENS", "0") or 0),
            )

        self.review_strategy: str = os.getenv("REVIEW_STRATEGY", "srs_2_7_21").strip()
        self.simulated_day_offset: int = 0
        self.single_problem_minutes: int = int(os.getenv("SINGLE_PROBLEM_MINUTES", "5"))
        self.default_monthly_quota: int = int(os.getenv("DEFAULT_MONTHLY_QUOTA", "150"))
        self.notify_webhook_url: str = os.getenv("NOTIFY_WEBHOOK_URL", "").strip()
        self._runtime_mtime: float = 0.0
        self._load_runtime_override()

    # ---------- 持久化 & 热重载 ----------
    def _maybe_reload(self) -> None:
        if not RUNTIME_CONFIG_PATH.exists():
            return
        try:
            mtime = RUNTIME_CONFIG_PATH.stat().st_mtime
        except OSError:
            return
        if mtime > self._runtime_mtime:
            self._load_runtime_override()

    def _load_runtime_override(self) -> None:
        if not RUNTIME_CONFIG_PATH.exists():
            return
        try:
            self._runtime_mtime = RUNTIME_CONFIG_PATH.stat().st_mtime
            data = json.loads(RUNTIME_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return
        for field in _PERSIST_FIELDS:
            if field in data and data[field] is not None:
                setattr(self, field, data[field])
        if self.review_strategy not in REVIEW_STRATEGIES:
            self.review_strategy = "srs_2_7_21"

        slots_data = data.get("slots")
        if isinstance(slots_data, dict):
            for slot in SLOTS:
                s = slots_data.get(slot) or {}
                cfg = self.slots[slot]
                cfg.base_url = s.get("base_url") or cfg.base_url
                cfg.model = s.get("model") or cfg.model
                if s.get("api_key") is not None:
                    cfg.api_key = str(s.get("api_key") or "").strip()
                cfg.max_tokens = int(s.get("max_tokens") or cfg.max_tokens)
        elif data.get("text_api_key") or data.get("text_model"):
            # 兼容 v1 的 text_* / vision_* 配置：文本 -> TUTOR，视觉 -> PRE_CHECK + BLUEPRINT
            text_key = data.get("text_api_key") or ""
            vision_key = data.get("vision_api_key") or text_key
            self.slots["tutor"].api_key = text_key or self.slots["tutor"].api_key
            self.slots["tutor"].base_url = data.get("text_base_url") or self.slots["tutor"].base_url
            self.slots["tutor"].model = data.get("text_model") or self.slots["tutor"].model
            for slot in ("pre_check", "blueprint"):
                self.slots[slot].api_key = vision_key or self.slots[slot].api_key
                self.slots[slot].base_url = data.get("vision_base_url") or self.slots[slot].base_url
                self.slots[slot].model = data.get("vision_model") or self.slots[slot].model

    def _persist(self) -> None:
        payload: Dict[str, Any] = {field: getattr(self, field) for field in _PERSIST_FIELDS}
        payload["slots"] = {slot: cfg.to_dict() for slot, cfg in self.slots.items()}
        RUNTIME_CONFIG_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            self._runtime_mtime = RUNTIME_CONFIG_PATH.stat().st_mtime
        except OSError:
            pass

    def save_runtime_override(self, updates: Dict[str, Any]) -> None:
        self._maybe_reload()
        for field in _PERSIST_FIELDS:
            if field in updates and updates[field] is not None:
                val = updates[field]
                if isinstance(val, str):
                    val = val.strip()
                setattr(self, field, val)

        shared_key = updates.get("shared_api_key")
        if isinstance(shared_key, str) and shared_key.strip():
            for cfg in self.slots.values():
                cfg.api_key = "" if shared_key == "__CLEAR__" else shared_key.strip()

        slot_updates = updates.get("slots") or {}
        for slot in SLOTS:
            s = slot_updates.get(slot)
            if not isinstance(s, dict):
                continue
            cfg = self.slots[slot]
            if s.get("base_url"):
                cfg.base_url = str(s["base_url"]).strip()
            if s.get("model"):
                cfg.model = str(s["model"]).strip()
            if s.get("max_tokens"):
                cfg.max_tokens = max(256, int(s["max_tokens"]))
            key = s.get("api_key")
            if isinstance(key, str) and key != "":
                cfg.api_key = "" if key == "__CLEAR__" else key.strip()
        self._persist()

    # ---------- 派生属性 ----------
    def slot(self, name: str) -> SlotConfig:
        self._maybe_reload()
        return self.slots[name]

    @property
    def is_demo_mode(self) -> bool:
        """三个插槽都没有 Key 时，自动启用内置教研剧本演示模式。"""
        self._maybe_reload()
        return not any(cfg.api_key for cfg in self.slots.values())

    def missing_slots(self) -> list[str]:
        self._maybe_reload()
        return [slot for slot, cfg in self.slots.items() if not cfg.api_key]

    @property
    def review_intervals(self) -> list[int]:
        return list(REVIEW_STRATEGIES.get(self.review_strategy, REVIEW_STRATEGIES["srs_2_7_21"])["intervals"])

    @property
    def review_reset_days(self) -> int:
        return int(REVIEW_STRATEGIES.get(self.review_strategy, REVIEW_STRATEGIES["srs_2_7_21"])["reset_days"])

    def to_public_dict(self) -> Dict[str, Any]:
        self._maybe_reload()
        return {
            "version": APP_VERSION,
            "provider": self.provider,
            "slots": {
                slot: {
                    "label": SLOT_LABELS[slot],
                    "base_url": cfg.base_url,
                    "model": cfg.model,
                    "max_tokens": cfg.max_tokens,
                    "has_api_key": bool(cfg.api_key),
                    "api_key_masked": _mask(cfg.api_key),
                }
                for slot, cfg in self.slots.items()
            },
            "missing_slots": self.missing_slots(),
            "review_strategy": self.review_strategy,
            "review_strategies": {k: v["label"] for k, v in REVIEW_STRATEGIES.items()},
            "simulated_day_offset": self.simulated_day_offset,
            "single_problem_minutes": self.single_problem_minutes,
            "default_monthly_quota": self.default_monthly_quota,
            "notify_webhook_url": self.notify_webhook_url,
            "is_demo_mode": self.is_demo_mode,
            "presets": PROVIDER_PRESETS,
            "blueprint_hard_max_tokens": BLUEPRINT_HARD_MAX_TOKENS,
        }


config = AppConfig()
