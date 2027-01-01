"""Studio 编辑 API：项目态读取 / 微调 PATCH / beat 重渲任务 / 导出回写。

全部端点零 LLM——只做 JSON 读写与文件操作（token 成本硬约束）。
路由不直接改渲染逻辑：beat 重渲走 studio_project.render_beat（缓存键决定
是否真的重渲），导出走 studio_project.export_project（版本快照 + 流复制）。
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.sse_bus import sse_bus
from capabilities.video.services import studio_project as sp
from capabilities.video.services import studio_workspace as sw
from capabilities.video.services.studio_preview import StudioPreviewServer
from capabilities.video.services.studio_workspace import (
    load_timeline,
    save_timeline,
    validate_timeline,
)

router = APIRouter(prefix="/api/studio", tags=["studio"])

# film_id 由 skill 侧生成（时间戳+uuid 片段），白名单字符，杜绝路径穿越
_FILM_ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")

# beat 重渲任务注册表（进程内；编辑场景单用户低频，够用）
_JOBS: dict[str, dict[str, Any]] = {}

# 场景实时预览服务（G6 零渲染热更），按 film_id 持活
_PREVIEWS: dict[str, StudioPreviewServer] = {}


def _film_dir(film_id: str) -> Path:
    if not _FILM_ID_RE.match(film_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    # 调用期取 sw._STUDIO_ROOT（支持测试重定向；不可顶部 import 按值捕获）
    p = Path(sw._STUDIO_ROOT) / film_id
    if not p.is_dir():
        raise HTTPException(status_code=404, detail="项目不存在")
    return p


def _load_ws(film_id: str) -> dict:
    root = _film_dir(film_id)
    sub = ("inputs", "analysis", "scene", "assets", "review", "out", "beats", "exports")
    return {name: str(root / name) for name in sub} | {
        "frames": str(root / ".cache" / "frames"),
        ".cache": str(root / ".cache"),
        "root": str(root),
    }


def _to_web(abs_path: Path) -> str:
    """outputs 内本地绝对路径 → /outputs/... web 路径（与 main.py 静态挂载同口径）。"""
    try:
        rel = abs_path.resolve().relative_to(Path(sw._STUDIO_ROOT).resolve())
    except ValueError:
        return ""
    return f"/outputs/studio/{rel.as_posix()}"


def _beat_entry(ws: dict, tl: dict, beat: dict) -> dict:
    frag = Path(ws["beats"]) / f"beat_{beat['id']}.mp4"
    meta = Path(ws["beats"]) / f"beat_{beat['id']}.meta.json"
    stale = True
    if frag.is_file() and meta.is_file():
        try:
            stale = json.loads(meta.read_text(encoding="utf-8")).get("key") != sp.beat_cache_key(
                tl, beat, ws
            )
        except (OSError, json.JSONDecodeError):
            stale = True
    thumb = Path(ws["beats"]) / f"beat_{beat['id']}.jpg"
    return {
        "id": beat["id"],
        "title": beat.get("title"),
        "t_start": beat.get("t_start"),
        "t_end": beat.get("t_end"),
        "params": beat.get("params", {}),
        "fragment_url": _to_web(frag) if frag.is_file() else None,
        "thumb_url": _to_web(thumb) if thumb.is_file() else None,
        "stale": stale,
    }


def _project_payload(ws: dict, film_id: str) -> dict:
    tl = load_timeline(ws)
    errs = validate_timeline(tl)
    if errs:
        raise HTTPException(
            status_code=422, detail={"message": "timeline 校验失败", "errors": errs}
        )
    assets_root = Path(ws["assets"]) / "gen"
    assets = (
        sorted(
            _to_web(p)
            for p in assets_root.glob("*")
            if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
        )
        if assets_root.is_dir()
        else []
    )
    duration = (tl.get("beats") or [{}])[-1].get("t_end", tl.get("duration", 0.0))
    return {
        "film_id": film_id,
        "timeline": tl,
        "canvas": tl.get("canvas"),
        "duration": duration,
        "beats": [_beat_entry(ws, tl, b) for b in tl["beats"]],
        "assets": assets,
        "jobs": [
            {"id": j["id"], "status": j["status"], "beat_ids": j["beat_ids"], "error": j["error"]}
            for j in _JOBS.values()
            if j["film_id"] == film_id
        ],
    }


def _save_checked(ws: dict, tl: dict) -> dict:
    errs = validate_timeline(tl)
    if errs:
        raise HTTPException(status_code=400, detail={"message": "校验失败", "errors": errs})
    save_timeline(ws, tl)
    return tl


class ParamsIn(BaseModel):
    params: dict[str, Any]


class BeatIn(BaseModel):
    params: dict[str, Any] | None = None
    title: str | None = None


class SpeechIn(BaseModel):
    index: int = Field(ge=0)
    text: str


class OrderIn(BaseModel):
    order: list[str]


class RenderIn(BaseModel):
    beat_ids: list[str] = Field(min_length=1)


class ExportIn(BaseModel):
    session_id: str | None = None


class PreviewIn(BaseModel):
    action: str = Field(pattern="^(start|stop)$")


@router.get("/projects/{film_id}")
async def get_project(film_id: str) -> dict:
    ws = _load_ws(film_id)
    return _project_payload(ws, film_id)


@router.patch("/projects/{film_id}/params")
async def patch_params(film_id: str, body: ParamsIn) -> dict:
    ws = _load_ws(film_id)
    tl = load_timeline(ws)
    merged = dict(tl.get("params") or {})
    for k, v in body.params.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = {**merged[k], **v}
        else:
            merged[k] = v
    tl["params"] = merged
    return {"timeline": _save_checked(ws, tl)}


@router.patch("/projects/{film_id}/beats/{beat_id}")
async def patch_beat(film_id: str, beat_id: str, body: BeatIn) -> dict:
    ws = _load_ws(film_id)
    tl = load_timeline(ws)
    beat = next((b for b in tl["beats"] if b.get("id") == beat_id), None)
    if beat is None:
        raise HTTPException(status_code=404, detail="beat 不存在")
    if body.title is not None:
        beat["title"] = body.title
    if body.params is not None:
        beat["params"] = {**(beat.get("params") or {}), **body.params}
    return {"timeline": _save_checked(ws, tl)}


@router.patch("/projects/{film_id}/speech")
async def patch_speech(film_id: str, body: SpeechIn) -> dict:
    """改字幕文案。编辑期不做「忠实转录」校验——改错别字正是核心场景。"""
    ws = _load_ws(film_id)
    tl = load_timeline(ws)
    if body.index >= len(tl.get("speech", [])):
        raise HTTPException(status_code=400, detail="speech index 越界")
    tl["speech"][body.index]["text"] = body.text
    return {"timeline": _save_checked(ws, tl)}


@router.post("/projects/{film_id}/order")
async def post_order(film_id: str, body: OrderIn) -> dict:
    """beat 排序 = 纯导出顺序（顶层 order），不动 beats 数组时间轴。"""
    ws = _load_ws(film_id)
    tl = load_timeline(ws)
    tl["order"] = body.order
    return {"timeline": _save_checked(ws, tl)}


@router.post("/projects/{film_id}/render")
async def post_render(film_id: str, body: RenderIn) -> dict:
    """单/多 beat 重渲（异步任务，GET /jobs 轮询）。force=True：键未变也强制重渲。"""
    import uuid

    ws = _load_ws(film_id)
    tl = load_timeline(ws)
    unknown = [b for b in body.beat_ids if b not in {x["id"] for x in tl["beats"]}]
    if unknown:
        raise HTTPException(status_code=400, detail=f"未知 beat id：{unknown}")
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "film_id": film_id,
        "status": "queued",
        "beat_ids": body.beat_ids,
        "error": None,
    }
    _JOBS[job_id] = job
    task = asyncio.create_task(_run_render_job(film_id, job_id, body.beat_ids))
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)
    return {"id": job_id, "status": "queued"}


# 事件循环对 task 仅持弱引用——保存强引用防 GC；_drain_pending 供测试确定性冲刷
_PENDING: set[asyncio.Task] = set()


async def _drain_pending() -> None:
    if _PENDING:
        await asyncio.gather(*list(_PENDING), return_exceptions=True)


async def _run_render_job(film_id: str, job_id: str, beat_ids: list[str]) -> None:
    job = _JOBS[job_id]
    job["status"] = "running"
    try:
        ws = _load_ws(film_id)
        tl = load_timeline(ws)
        for bid in beat_ids:
            await asyncio.to_thread(sp.render_beat, ws, tl, bid, True)
        # 重渲完顺手刷缩略图：beat 横条 thumb_url 有图可显（只抽有片段的 beat）
        await asyncio.to_thread(sp.beat_thumbs, ws, tl)
        job["status"] = "done"
    except Exception as exc:  # noqa: BLE001 — 任务失败必须可见而非炸掉事件循环
        job["status"] = "error"
        job["error"] = str(exc)


@router.get("/projects/{film_id}/jobs")
async def get_jobs(film_id: str) -> dict:
    _film_dir(film_id)  # 404 校验
    return {
        "jobs": [
            {"id": j["id"], "status": j["status"], "beat_ids": j["beat_ids"], "error": j["error"]}
            for j in _JOBS.values()
            if j["film_id"] == film_id
        ]
    }


@router.post("/projects/{film_id}/export")
async def post_export(film_id: str, body: ExportIn) -> dict:
    """正式导出：版本快照 + 按序流复制 concat；session_id 带上时经
    media_artifact_ready 事件回写主聊天流（前端既有渲染链路，零新增）。"""
    ws = _load_ws(film_id)
    tl = load_timeline(ws)
    # 导出与渲染并发会读到半写 mp4 → 等本项目的渲染任务收尾（最多 30s）
    for _ in range(120):
        if not any(
            j["film_id"] == film_id and j["status"] in {"queued", "running"} for j in _JOBS.values()
        ):
            break
        await asyncio.sleep(0.25)
    result = await asyncio.to_thread(sp.export_project, ws, tl)
    video_url = _to_web(Path(result["video_path"]))
    if body.session_id:
        await sse_bus.publish(
            body.session_id,
            "media_artifact_ready",
            {
                "media_artifacts": [
                    {"title": f"微调成片 v{result['version']}", "kind": "video", "url": video_url}
                ],
                "video_url": video_url,
            },
        )
    return {
        "version": result["version"],
        "video_url": video_url,
        "skipped": result.get("skipped", []),
    }


@router.post("/projects/{film_id}/preview")
async def post_preview(film_id: str, body: PreviewIn) -> dict:
    """场景实时预览：start 返回 scene_url（改 params 后刷新该页即生效，零渲染）。"""
    ws = _load_ws(film_id)
    if body.action == "stop":
        server = _PREVIEWS.pop(film_id, None)
        if server is not None:
            await asyncio.to_thread(server.stop)
        return {"stopped": True}
    server = _PREVIEWS.get(film_id)
    if server is None:
        server = StudioPreviewServer(ws)
        _PREVIEWS[film_id] = server
        await asyncio.to_thread(server.start)
    return {"scene_url": server.scene_url()}
