# -*- coding: utf-8 -*-
"""Obsidian 集成路由。

按用户读写 Local REST API 连接配置（API Key 加密入库，绝不明文回传）、
连接测试、手动触发全量同步、查询同步记录。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import get_current_user
from app.db.models import ObsidianUserConfig
from app.db.session import get_db
from app.services import obsidian_sync
from app.services.obsidian_client import ObsidianClient, ObsidianError
from app.services.obsidian_config import (
    get_user_obsidian_config,
    save_user_obsidian_config,
)

router = APIRouter(prefix="/api/obsidian", tags=["obsidian"])


class ObsidianConfigPayload(BaseModel):
    enabled: bool | None = None
    base_url: str | None = None
    api_key: str | None = None
    insecure: bool | None = None
    works_dir: str | None = None
    topics_dir: str | None = None
    review_dir: str | None = None
    attachments_dir: str | None = None
    ingest_dir: str | None = None


def _config_view(cfg: ObsidianUserConfig) -> dict:
    """配置的安全视图：只回传非敏感字段，Key 仅以 has_api_key 布尔呈现。"""
    return {
        "enabled": cfg.enabled,
        "base_url": cfg.base_url,
        "insecure": cfg.insecure,
        "works_dir": cfg.works_dir,
        "topics_dir": cfg.topics_dir,
        "review_dir": cfg.review_dir,
        "attachments_dir": cfg.attachments_dir,
        "ingest_dir": cfg.ingest_dir,
        "has_api_key": bool(cfg.encrypted_api_key),
    }


@router.get("/config")
async def get_config(user_id: str = Depends(get_current_user)):
    cfg = await get_user_obsidian_config(user_id)
    if cfg is None:
        return {
            "enabled": False,
            "base_url": "https://127.0.0.1:27124",
            "insecure": False,
            "works_dir": "PulseStudio/作品",
            "topics_dir": "PulseStudio/选题",
            "review_dir": "PulseStudio/复盘",
            "attachments_dir": "PulseStudio/附件",
            "ingest_dir": None,
            "has_api_key": False,
        }
    return _config_view(cfg)


@router.put("/config")
async def put_config(
    payload: ObsidianConfigPayload,
    user_id: str = Depends(get_current_user),
):
    try:
        cfg = await save_user_obsidian_config(user_id, payload.model_dump(exclude_none=False))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _config_view(cfg)


@router.post("/test")
async def test_connection(user_id: str = Depends(get_current_user)):
    cfg = await get_user_obsidian_config(user_id)
    if cfg is None or not cfg.encrypted_api_key:
        raise HTTPException(status_code=400, detail="尚未配置 Obsidian API Key")
    client = await obsidian_sync._build_client(cfg)
    try:
        result = await client.test_connection()
        return {"ok": True, "detail": f"已连接 Obsidian {result['versions'].get('obsidian', '')}"}
    except ObsidianError as exc:
        return {"ok": False, "detail": f"连接失败（HTTP {exc.status_code}）：{exc.message[:200]}"}
    except Exception as exc:  # noqa: BLE001 网络层异常统一转 UI 可读结果
        return {"ok": False, "detail": f"连接失败：{type(exc).__name__}"}
    finally:
        await client.aclose()


@router.post("/sync")
async def trigger_sync(
    body: dict | None = None,
    user_id: str = Depends(get_current_user),
):
    """手动触发全量同步。body.range_days 预留（当前全量）。"""
    return await obsidian_sync.sync_all_for_user(user_id)


@router.get("/records")
async def list_records(
    limit: int = 50,
    user_id: str = Depends(get_current_user),
    db=Depends(get_db),
):
    from app.db.models import ObsidianSyncRecord

    result = await db.execute(
        select(ObsidianSyncRecord)
        .where(ObsidianSyncRecord.user_id == user_id)
        .order_by(ObsidianSyncRecord.last_synced_at.desc())
        .limit(min(limit, 200))
    )
    records = result.scalars().all()
    return [
        {
            "pulse_id": r.pulse_id,
            "note_type": r.note_type,
            "note_path": r.note_path,
            "status": r.status,
            "last_error": r.last_error,
            "last_synced_at": r.last_synced_at.isoformat() if r.last_synced_at else None,
        }
        for r in records
    ]
