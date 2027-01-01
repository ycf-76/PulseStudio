# -*- coding: utf-8 -*-
"""ObsidianClient（Local REST API 客户端）测试。

用 httpx.MockTransport 构造假 Obsidian 服务，覆盖：
  1. put_text 携带 text/markdown Content-Type
  2. get_text 404 返回 None
  3. put_binary 透传 Content-Type
  4. 路径穿越（../）被拒绝
  5. test_connection 返回版本信息
  6. 非 2xx 包装为 ObsidianError，且异常文本不含 api_key
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.services.obsidian_client import ObsidianClient, ObsidianError

API_KEY = "sk-obs-test-key"


def _make_client(handler) -> ObsidianClient:
    transport = httpx.MockTransport(handler)
    client = ObsidianClient(base_url="https://127.0.0.1:27124", api_key=API_KEY)
    # 测试注入 MockTransport（生产走真实连接）
    client._client = httpx.AsyncClient(
        base_url="https://127.0.0.1:27124",
        headers={"Authorization": f"Bearer {API_KEY}"},
        transport=transport,
        verify=False,
    )
    return client


async def test_put_text_sends_markdown_content_type():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["content_type"] = request.headers.get("Content-Type")
        captured["url"] = str(request.url)
        return httpx.Response(204)

    client = _make_client(handler)
    await client.put_text("PulseStudio/作品/note.md", "# hello")

    assert captured["content_type"].startswith("text/markdown")
    assert captured["url"].endswith("/vault/PulseStudio/%E4%BD%9C%E5%93%81/note.md")


async def test_get_text_returns_none_on_404():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "not found"})

    client = _make_client(handler)
    assert await client.get_text("no/such/note.md") is None


async def test_get_text_returns_content_on_200():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="# note body")

    client = _make_client(handler)
    assert await client.get_text("ok/note.md") == "# note body"


async def test_binary_put_passes_content_type():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["content_type"] = request.headers.get("Content-Type")
        captured["body"] = request.content
        return httpx.Response(204)

    client = _make_client(handler)
    await client.put_binary("PulseStudio/附件/img.png", b"\x89PNG-fake", "image/png")

    assert captured["content_type"] == "image/png"
    assert captured["body"] == b"\x89PNG-fake"


async def test_path_traversal_rejected():
    client = _make_client(lambda request: httpx.Response(204))

    with pytest.raises(ValueError):
        await client.put_text("../evil.md", "x")
    with pytest.raises(ValueError):
        await client.put_text("a/../../evil.md", "x")
    with pytest.raises(ValueError):
        await client.put_text("/abs/path.md", "x")


async def test_connection_returns_versions():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == f"Bearer {API_KEY}"
        return httpx.Response(
            200,
            json={"authenticated": True, "versions": {"self": "1.0.0", "obsidian": "1.5.0"}},
        )

    client = _make_client(handler)
    result = await client.test_connection()

    assert result["ok"] is True
    assert result["versions"]["obsidian"] == "1.5.0"


async def test_error_wraps_non_2xx_and_masks_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    client = _make_client(handler)
    with pytest.raises(ObsidianError) as exc_info:
        await client.put_text("x.md", "x")

    assert exc_info.value.status_code == 500
    assert API_KEY not in json.dumps(exc_info.value.message)
