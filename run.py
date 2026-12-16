"""一键启动入口：运行 `python run.py` 即可启动初中数学 AI 智能体 Web 服务。"""

from __future__ import annotations

import ipaddress
import os
import socket
import threading
import webbrowser

import uvicorn

_TUN_NET = ipaddress.IPv4Network("198.18.0.0/15")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_RFC1918_NETS = (
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
)


def _is_valid_lan_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return False
    if (
        addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr in _TUN_NET
        or addr in _CGNAT_NET
    ):
        return False
    return any(addr in net for net in _RFC1918_NETS)


def _ip_priority(ip_str: str) -> tuple[int, int]:
    """数值越小优先级越高：优先避开虚拟网卡常见的 .1 地址，再按常见私网段排序。"""
    addr = ipaddress.IPv4Address(ip_str)
    is_gateway_like = 1 if addr.packed[-1] == 1 else 0
    if addr in _RFC1918_NETS[0]:
        net_rank = 0
    elif addr in _RFC1918_NETS[1]:
        net_rank = 1
    else:
        net_rank = 2
    return (is_gateway_like, net_rank)


def _get_lan_ip() -> str:
    # 1. 优先尝试默认路由出口 IP（未开启 TUN 代理时最准确）
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        if _is_valid_lan_ip(ip) and not ip.endswith(".1"):
            return ip
    except OSError:
        pass

    # 2. 若命中 198.18.x.x 等代理 TUN 虚拟网卡，则枚举本机所有 IPv4 并择优筛选真实局域网 IP
    candidates: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if _is_valid_lan_ip(ip) and ip not in candidates:
                candidates.append(ip)
    except OSError:
        pass

    if candidates:
        return min(candidates, key=_ip_priority)
    return "127.0.0.1"


def _is_port_available(host: str, port: int) -> bool:
    hosts_to_check = (host,) if host == "127.0.0.1" else (host, "127.0.0.1")
    for bind_host in hosts_to_check:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((bind_host, port))
            except OSError:
                return False
    return True


def _find_available_port(start_port: int, host: str = "0.0.0.0", max_attempts: int = 50) -> int:
    for offset in range(max_attempts):
        candidate = start_port + offset
        if candidate > 65535:
            break
        if _is_port_available(host, candidate):
            return candidate
    end_port = min(start_port + max_attempts - 1, 65535)
    raise RuntimeError(
        f"端口 {start_port}–{end_port} 均已被占用，请释放端口或通过 PORT 环境变量指定其他端口。"
    )


if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0")
    requested_port = int(os.getenv("PORT", "8000"))
    port = _find_available_port(requested_port, host=host)
    lan_ip = _get_lan_ip()
    print("=" * 60)
    print("  数智伴学 v2.0 · 初中数学 AI 伴学智能体 已启动")
    if port != requested_port:
        print(f"  提示：端口 {requested_port} 已被占用，已自动切换至端口 {port}")
    local_url = f"http://127.0.0.1:{port}"
    print(f"  电脑访问（推荐）：{local_url}")
    print(f"  手机同局域网拍照访问：http://{lan_ip}:{port}")
    print("  提示：Windows 下请访问上方 127.0.0.1 地址，不要点下方 0.0.0.0！")
    print("=" * 60)
    if os.getenv("AUTO_OPEN_BROWSER", "1") != "0":
        threading.Timer(1.2, lambda: webbrowser.open(local_url)).start()
    uvicorn.run("backend.main:app", host=host, port=port, reload=False)
