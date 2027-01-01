"""studio 编辑 API 单元测试：读项目 / PATCH 参数字幕 / 排序 / 重渲任务 / 导出回写。

零 LLM 断言隐含在端点行为里（全部端点只做 JSON 与文件操作）；
渲染/导出打桩，真实渲染由 test_studio_project 覆盖。
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

import capabilities.video.services.studio_workspace as sw
from app.api.routers import studio_projects
from capabilities.video.services.studio_project import beat_cache_key
from capabilities.video.services.studio_workspace import create_workspace, save_timeline

_TL = {
    "fps": 30,
    "duration": 4.0,
    "canvas": {"w": 1080, "h": 1920},
    "speech": [
        {"start": 0.0, "end": 2.0, "text": "第一句", "words": []},
        {"start": 2.0, "end": 4.0, "text": "第二句", "words": []},
    ],
    "beats": [
        {
            "id": "b1",
            "t_start": 0.0,
            "t_end": 2.0,
            "title": "a",
            "visual_task": "x",
            "triggers": [],
        },
        {
            "id": "b2",
            "t_start": 2.0,
            "t_end": 4.0,
            "title": "b",
            "visual_task": "y",
            "triggers": [],
        },
    ],
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """独立 FastAPI app + studio 根重定向到 tmp。"""
    sw._STUDIO_ROOT = tmp_path / "studio"
    app = FastAPI()
    app.include_router(studio_projects.router)
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://t")


def _make_project(film_id: str = "proj_api1", with_fragment: bool = True) -> dict:
    ws = create_workspace(film_id)
    save_timeline(ws, _TL)
    (ws["analysis"] / "source.json").write_text(
        json.dumps({"video_path": "whatever.mp4"}), encoding="utf-8"
    )
    (Path(ws["scene"]) / "index.html").write_text(
        "<script>window.seekTo=(t)=>{};window.seekTo(0);</script>", encoding="utf-8"
    )
    if with_fragment:
        (ws["beats"] / "beat_b1.mp4").write_bytes(b"junk-fragment")  # 有片段但无 meta → stale
    return ws


async def test_get_project_and_stale(client):
    _make_project()
    r = await client.get("/api/studio/projects/proj_api1")
    assert r.status_code == 200
    data = r.json()
    assert data["film_id"] == "proj_api1"
    assert data["timeline"]["beats"][0]["id"] == "b1"
    b0 = data["beats"][0]
    assert b0["fragment_url"].startswith("/outputs/studio/proj_api1/beats/")
    assert b0["stale"] is True  # 有片段无 meta（键不一致视为过期）
    b1 = data["beats"][1]
    assert b1["fragment_url"] is None and b1["stale"] is True
    # 404：未知项目
    assert (await client.get("/api/studio/projects/no_such")).status_code == 404


async def test_patch_params_beats_speech_order(client):
    ws = _make_project()
    base = "/api/studio/projects/proj_api1"
    # 全局 params 深合并
    r = await client.patch(f"{base}/params", json={"params": {"accent": "#111111"}})
    assert r.status_code == 200
    r = await client.patch(f"{base}/params", json={"params": {"font": "serif"}})
    tl = r.json()["timeline"]
    assert tl["params"] == {"accent": "#111111", "font": "serif"}
    # beat 覆盖合并 + title 改写
    r = await client.patch(f"{base}/beats/b1", json={"params": {"x": 1}, "title": "新标题"})
    assert r.status_code == 200
    tl = r.json()["timeline"]
    assert tl["beats"][0]["params"] == {"x": 1} and tl["beats"][0]["title"] == "新标题"
    assert (await client.patch(f"{base}/beats/b9", json={"title": "x"})).status_code == 404
    # speech 改写：编辑期不做忠实转录校验（乱文本也放行）
    r = await client.patch(f"{base}/speech", json={"index": 0, "text": "随便改成啥都行"})
    assert r.status_code == 200
    assert r.json()["timeline"]["speech"][0]["text"] == "随便改成啥都行"
    assert (await client.patch(f"{base}/speech", json={"index": 9, "text": "x"})).status_code == 400
    # order：唯一且命中 beat id
    r = await client.post(f"{base}/order", json={"order": ["b2", "b1"]})
    assert r.status_code == 200 and r.json()["timeline"]["order"] == ["b2", "b1"]
    assert (await client.post(f"{base}/order", json={"order": ["b9"]})).status_code == 400
    assert (await client.post(f"{base}/order", json={"order": ["b1", "b1"]})).status_code == 400


async def test_render_job_flow_updates_stale(client, monkeypatch, tmp_path):
    ws = _make_project()

    # 打桩：真实写片段 + 正确缓存键 meta（模拟一次成功重渲）
    def fake_render_beat(ws_, tl_, beat_id, force=False):
        frag = Path(ws_["beats"]) / f"beat_{beat_id}.mp4"
        frag.write_bytes(b"fresh-fragment")
        key = beat_cache_key(tl_, next(b for b in tl_["beats"] if b["id"] == beat_id), ws_)
        (Path(ws_["beats"]) / f"beat_{beat_id}.meta.json").write_text(
            json.dumps({"key": key}), encoding="utf-8"
        )
        return frag

    monkeypatch.setattr(studio_projects.sp, "render_beat", fake_render_beat)
    r = await client.post("/api/studio/projects/proj_api1/render", json={"beat_ids": ["b1"]})
    assert r.status_code == 200
    job_id = r.json()["id"]
    # 测试端事件循环不跨请求持久 → 直接冲刷任务集后断言终态
    await studio_projects._drain_pending()
    jobs = (await client.get("/api/studio/projects/proj_api1/jobs")).json()["jobs"]
    job = next(j for j in jobs if j["id"] == job_id)
    assert job["status"] == "done", job
    data = (await client.get("/api/studio/projects/proj_api1")).json()
    assert data["beats"][0]["stale"] is False  # 缓存键一致 → 不再过期
    assert data["beats"][1]["stale"] is True


async def test_export_publishes_media_artifact(client, monkeypatch, tmp_path):
    ws = _make_project()
    captured = []

    async def fake_publish(workflow_id, event_type, payload, turn_id=None):
        captured.append((workflow_id, event_type, payload))

    monkeypatch.setattr(studio_projects.sse_bus, "publish", fake_publish)

    def fake_export(ws_, tl_):
        final = Path(ws_["exports"]) / "v1" / "final.mp4"
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b"exported")
        return {
            "version": 1,
            "video_path": str(final),
            "snapshot_path": str(final).replace("final.mp4", "timeline.snapshot.json"),
        }

    monkeypatch.setattr(studio_projects.sp, "export_project", fake_export)
    r = await client.post(
        "/api/studio/projects/proj_api1/export", json={"session_id": "wf-studio-test"}
    )
    assert r.status_code == 200
    data = r.json()
    assert data["version"] == 1
    assert data["video_url"].startswith("/outputs/studio/proj_api1/exports/")
    assert captured and captured[0][0] == "wf-studio-test"
    assert captured[0][1] == "media_artifact_ready"
    assert captured[0][2]["video_url"] == data["video_url"]
    arts = captured[0][2]["media_artifacts"]
    assert arts and arts[0]["kind"] == "video" and arts[0]["url"] == data["video_url"]


async def test_path_traversal_rejected(client):
    for bad in ("..%2Fetc", "..", "a/b", "a%2Fb", "."):
        r = await client.get(f"/api/studio/projects/{bad}")
        assert r.status_code == 404, bad


async def test_preview_start_stop(client):
    ws = _make_project()
    r = await client.post("/api/studio/projects/proj_api1/preview", json={"action": "start"})
    assert r.status_code == 200
    scene_url = r.json()["scene_url"]
    assert scene_url.endswith("/scene/")
    import urllib.request

    body = urllib.request.urlopen(scene_url).read().decode("utf-8")
    assert "seekTo" in body  # scene/index.html 可达
    r = await client.post("/api/studio/projects/proj_api1/preview", json={"action": "stop"})
    assert r.status_code == 200  # 幂等
