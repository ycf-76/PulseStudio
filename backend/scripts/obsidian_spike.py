# -*- coding: utf-8 -*-
"""Obsidian Local REST API 连通性 spike（一次性排障工具，保留供手工验证）。

用法（PowerShell）：
    $env:OBSIDIAN_SPIKE_URL = "http://127.0.0.1:27123"   # 或 https://127.0.0.1:27124
    $env:OBSIDIAN_SPIKE_KEY = "<插件设置页显示的 API Key>"
    python scripts/obsidian_spike.py

按顺序验证 4 步：GET /（鉴权+版本）、PUT markdown、PUT png、PUT 约 5MB mp4（计时）。
"""

from __future__ import annotations

import os
import time

import httpx

BASE_URL = os.environ.get("OBSIDIAN_SPIKE_URL", "https://127.0.0.1:27124")
API_KEY = os.environ.get("OBSIDIAN_SPIKE_KEY", "")

if not API_KEY:
    raise SystemExit("请先设置 OBSIDIAN_SPIKE_KEY 环境变量（Obsidian 插件设置页可见）")

client = httpx.Client(
    base_url=BASE_URL,
    headers={"Authorization": f"Bearer {API_KEY}"},
    verify=False,
    timeout=60,
)

# 1x1 透明 PNG
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d494844520000000100000001080600000"
    "01f15c4890000000d49444154789c626001000000ffff030000060005"
    "57bfabd40000000049454e44ae426082"
)
MP4_5MB = os.urandom(5 * 1024 * 1024)  # 随机字节，仅测传输体积

steps = [
    ("GET /（鉴权+版本）", lambda: client.get("/")),
    (
        "PUT markdown",
        lambda: client.put(
            "/vault/PulseStudio-Spike/test.md",
            content="# PulseStudio Spike\n\n连通性测试\n",
            headers={"Content-Type": "text/markdown"},
        ),
    ),
    (
        "PUT png",
        lambda: client.put(
            "/vault/PulseStudio-Spike/spike.png",
            content=PNG_1X1,
            headers={"Content-Type": "image/png"},
        ),
    ),
    (
        "PUT 5MB mp4",
        lambda: client.put(
            "/vault/PulseStudio-Spike/spike.mp4",
            content=MP4_5MB,
            headers={"Content-Type": "video/mp4"},
        ),
    ),
]

results = []
for name, fn in steps:
    start = time.monotonic()
    try:
        resp = fn()
        elapsed = time.monotonic() - start
        ok = resp.status_code < 300
        results.append(ok)
        print(f"[{'OK' if ok else 'FAIL'}] {name} -> {resp.status_code} ({elapsed:.2f}s)")
        if not ok:
            print(f"       body: {resp.text[:200]}")
    except Exception as exc:  # noqa: BLE001
        elapsed = time.monotonic() - start
        results.append(False)
        print(f"[FAIL] {name} -> {type(exc).__name__}: {exc} ({elapsed:.2f}s)")

print()
print(
    "结论："
    + (
        "全部通过，mp4 传输正常，附件走复制主路径"
        if all(results)
        else "存在失败项，检查插件配置后重试"
    )
)
