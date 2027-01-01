# -*- coding: utf-8 -*-
"""Obsidian Local REST API 客户端。

对接社区插件 Local REST API（coddingtonbear/obsidian-local-rest-api）：
- GET  /                  连接测试（返回版本与鉴权状态）
- GET/PUT /vault/{path}   笔记与二进制文件读写
- PUT 二进制按整文件覆盖（PATCH 仅支持文本），与附件「按 hash 只写一次」策略配套。

安全：path 仅允许 vault 内相对路径，拒绝 `..` 与绝对路径，防目录穿越；
api_key 仅置于请求头，任何异常/日志不得携带明文。
"""

from __future__ import annotations

import urllib.parse

import httpx

_VAULT_PREFIX = "/vault/"


class ObsidianError(Exception):
    """Local REST API 非 2xx 响应的统一异常（message 不含 api_key）。"""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"Obsidian API {status_code}: {message}")


def validate_vault_path(path: str) -> str:
    """校验并规范化 vault 内相对路径。

    拒绝：`..`（目录穿越）、以 `/` 开头（绝对路径）、空路径。
    返回去掉首尾斜杠的规范路径。
    """
    cleaned = path.strip()
    if not cleaned.strip("/"):
        raise ValueError("vault path 不能为空")
    if cleaned.startswith("/") or cleaned.startswith("\\"):
        raise ValueError(f"vault path 不允许绝对路径: {path!r}")
    cleaned = cleaned.strip("/")
    parts = cleaned.replace("\\", "/").split("/")
    if any(part == ".." for part in parts):
        raise ValueError(f"vault path 不允许目录穿越: {path!r}")
    return cleaned


class ObsidianClient:
    """Local REST API 异步客户端（每用户一实例，来自各自配置）。"""

    def __init__(self, base_url: str, api_key: str, insecure: bool = False) -> None:
        # 插件默认自签证书，统一 verify=False（httpx 对此不产生 Python warning，
        # 无需 urllib3 抑制——httpx 走 httpcore，不依赖 urllib3）
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            verify=False,
            timeout=30,
        )

    def _vault_url(self, path: str) -> str:
        return _VAULT_PREFIX + urllib.parse.quote(validate_vault_path(path), safe="/")

    async def test_connection(self) -> dict:
        """GET /：鉴权与版本探测。"""
        resp = await self._client.get("/")
        if resp.status_code >= 300:
            raise ObsidianError(resp.status_code, resp.text[:300])
        data = resp.json()
        return {
            "ok": True,
            "authenticated": data.get("authenticated"),
            "versions": data.get("versions", {}),
        }

    async def get_text(self, path: str) -> str | None:
        """读取文本文件；404 返回 None。"""
        resp = await self._client.get(self._vault_url(path))
        if resp.status_code == 404:
            return None
        if resp.status_code >= 300:
            raise ObsidianError(resp.status_code, resp.text[:300])
        return resp.text

    async def put_text(self, path: str, content: str) -> None:
        """写入/覆盖 Markdown 文件（PUT 为 upsert 语义）。"""
        resp = await self._client.put(
            self._vault_url(path), content=content, headers={"Content-Type": "text/markdown"}
        )
        if resp.status_code >= 300:
            raise ObsidianError(resp.status_code, resp.text[:300])

    async def put_binary(self, path: str, data: bytes | object, content_type: str) -> None:
        """整文件写入二进制附件（图片/视频）。

        data 支持 bytes 或可读文件对象（httpx 对文件对象走 chunked 流式上传，
        避免大体积成片整体读入内存）。
        """
        resp = await self._client.put(
            self._vault_url(path), content=data, headers={"Content-Type": content_type}
        )
        if resp.status_code >= 300:
            raise ObsidianError(resp.status_code, resp.text[:300])

    async def aclose(self) -> None:
        await self._client.aclose()
