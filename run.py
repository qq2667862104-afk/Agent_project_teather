"""一键启动入口：运行 `python run.py` 即可启动初中数学 AI 智能体 Web 服务。"""

from __future__ import annotations

import os
import socket

import uvicorn


def _get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    lan_ip = _get_lan_ip()
    print("=" * 60)
    print("  数智伴学 · 初中数学 AI 智能体 已启动")
    print(f"  电脑访问：http://127.0.0.1:{port}")
    print(f"  手机同局域网拍照访问：http://{lan_ip}:{port}")
    print("=" * 60)
    uvicorn.run("backend.main:app", host="0.0.0.0", port=port, reload=False)
