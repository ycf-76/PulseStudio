# -*- coding: utf-8 -*-
"""Obsidian 路由与 T+7 复盘回写测试。

覆盖计划 Task 5 五项：GET /config 脱敏、PUT /config 往返、POST /sync 计数、
update_review_note frontmatter 重写、笔记缺失时自愈降级。
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.routers import obsidian as obsidian_router_module
from app.crypto.token_crypto import TokenCrypto
from app.db.models import ObsidianSyncRecord, ObsidianUserConfig, PublishedContentPerformance
from app.db.session import Base, get_db
from app.services import obsidian_sync

USER_ID = "user-router-001"
PLAIN_KEY = "sk-router-test-key"


@pytest.fixture(autouse=True)
def secure_settings(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "aes_secret_key", TokenCrypto.generate_key())
    return settings


@pytest.fixture
async def session_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    tables = [
        ObsidianUserConfig.__table__,
        ObsidianSyncRecord.__table__,
        PublishedContentPerformance.__table__,
    ]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def patch_session_local(monkeypatch, session_factory):
    import app.services.obsidian_config as config_mod

    monkeypatch.setattr(obsidian_sync, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(config_mod, "AsyncSessionLocal", session_factory)


@pytest.fixture
async def api_client(session_factory):
    app = FastAPI()
    app.include_router(obsidian_router_module.router)

    async def _override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: USER_ID

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _save_config_with_key(session_factory):
    import app.services.obsidian_config as config_mod

    payload = {
        "enabled": True,
        "base_url": "http://127.0.0.1:27123",
        "api_key": PLAIN_KEY,
        "works_dir": "PulseStudio/作品",
        "attachments_dir": "PulseStudio/附件",
    }
    async with config_mod.AsyncSessionLocal() as db:
        pass
    await config_mod.save_user_obsidian_config(USER_ID, payload)


async def test_get_config_masks_api_key(api_client, session_factory):
    await _save_config_with_key(session_factory)

    response = await api_client.get("/api/obsidian/config")

    assert response.status_code == 200
    data = response.json()
    assert data["has_api_key"] is True
    assert data["enabled"] is True
    assert PLAIN_KEY not in response.text


async def test_put_config_roundtrip(api_client):
    response = await api_client.put(
        "/api/obsidian/config",
        json={
            "enabled": True,
            "base_url": "http://127.0.0.1:27123",
            "api_key": PLAIN_KEY,
            "works_dir": "Works",
        },
    )
    assert response.status_code == 200

    follow = await api_client.get("/api/obsidian/config")
    data = follow.json()
    assert data["base_url"] == "http://127.0.0.1:27123"
    assert data["works_dir"] == "Works"
    assert data["has_api_key"] is True
    assert PLAIN_KEY not in follow.text


async def test_post_sync_returns_counts(api_client, monkeypatch):
    async def fake_sync_all(user_id: str) -> dict:
        return {"total": 2, "synced": 1, "failed": 1}

    monkeypatch.setattr(obsidian_sync, "sync_all_for_user", fake_sync_all)

    response = await api_client.post("/api/obsidian/sync", json={})

    assert response.status_code == 200
    assert response.json() == {"total": 2, "synced": 1, "failed": 1}


async def test_update_review_note_rewrites_frontmatter(session_factory, monkeypatch):
    from datetime import UTC, datetime

    from app.services.obsidian_config import save_user_obsidian_config
    from app.services.obsidian_sync import update_review_note

    await save_user_obsidian_config(
        USER_ID,
        {"enabled": True, "base_url": "http://127.0.0.1:27123", "api_key": PLAIN_KEY},
    )

    # 先准备一条已同步的记录与笔记文本
    perf_id = "01REVPERF00000000000000000"
    pulse_id = "01REVPUSE0000000000000000AA"
    note_path = "PulseStudio/作品/2026-11-27-note-01REVPU1.md"
    async with session_factory() as db:
        db.add(
            PublishedContentPerformance(
                id=perf_id,
                user_id=USER_ID,
                platform="xiaohongshu",
                title="note",
                published_at=datetime(2026, 11, 27, tzinfo=UTC),
            )
        )
        db.add(
            ObsidianSyncRecord(
                pulse_id=pulse_id,
                user_id=USER_ID,
                perf_id=perf_id,
                note_type="work",
                note_path=note_path,
                status="synced",
            )
        )
        await db.commit()

    note_text = (
        "---\n"
        f"pulse_id: {pulse_id}\n"
        "type: work\n"
        "platform: xiaohongshu\n"
        "collected_likes: 0\n"
        "collected_collects: 0\n"
        "collected_comments: 0\n"
        "collected_shares: 0\n"
        "performance_score: null\n"
        "---\n\n# note\n"
    )

    written: dict = {}

    async def fake_build_client(cfg):
        class _C:
            async def get_text(self, path: str) -> str | None:
                assert path == note_path
                return note_text

            async def put_text(self, path: str, content: str) -> None:
                written["note"] = (path, content)

            async def aclose(self) -> None:
                pass

        return _C()

    monkeypatch.setattr(obsidian_sync, "_build_client", fake_build_client)

    ok = await update_review_note(
        USER_ID,
        perf_id,
        {
            "collected_likes": 42,
            "collected_collects": 7,
            "collected_comments": 3,
            "collected_shares": 1,
            "performance_score": 0.87,
        },
    )

    assert ok is True
    path, content = written["note"]
    assert path == note_path
    assert "collected_likes: 42" in content
    assert "collected_collects: 7" in content
    assert "performance_score: 0.87" in content
    assert "collected_likes: 0" not in content


async def test_update_review_note_self_heals_on_missing(session_factory, monkeypatch):
    from app.services.obsidian_config import save_user_obsidian_config
    from app.services.obsidian_sync import update_review_note

    await save_user_obsidian_config(
        USER_ID,
        {"enabled": True, "base_url": "http://127.0.0.1:27123", "api_key": PLAIN_KEY},
    )

    async def fake_get_text(path: str) -> str | None:
        return None

    called = {"sync": False}

    async def fake_sync_published_work(user_id: str, perf_id: str) -> str | None:
        called["sync"] = True
        return "01SELFHEAL0000000000000000AA"

    monkeypatch.setattr(obsidian_sync, "sync_published_work", fake_sync_published_work)

    # 记录存在但笔记读不到（get_text 返回 None）→ 全量重同步自愈
    async def fake_build_client(cfg):
        class _C:
            async def aclose(self) -> None:
                pass

        return _C()

    monkeypatch.setattr(obsidian_sync, "_build_client", fake_build_client)

    ok = await update_review_note(USER_ID, "01MISSPERF000000000000000AA", {"collected_likes": 1})

    assert ok is True
    assert called["sync"] is True
