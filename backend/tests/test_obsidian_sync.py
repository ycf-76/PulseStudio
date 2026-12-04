# -*- coding: utf-8 -*-
"""obsidian_sync 出站同步服务测试。

覆盖计划 Task 4 七项：frontmatter 渲染、首同步（含附件 PUT）、幂等更新、
附件 hash 去重、失败不抛出、选题同步、sync_all 计数。
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.crypto.token_crypto import TokenCrypto
from app.db.models import ObsidianSyncRecord, ObsidianUserConfig, PublishedContentPerformance, TopicPoolItem
from app.db.session import Base
from app.services import obsidian_sync
from app.services.obsidian_client import ObsidianError

USER_ID = "user-sync-001"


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
        TopicPoolItem.__table__,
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


class FakeClient:
    """替身客户端：记录调用序列，可配置失败。"""

    def __init__(self, fail: bool = False):
        self.puts_text: list[tuple[str, str]] = []
        self.puts_binary: list[tuple[str, bytes, str]] = []
        self.fail = fail

    async def put_text(self, path: str, content: str) -> None:
        if self.fail:
            raise ObsidianError(500, "fake failure")
        self.puts_text.append((path, content))

    async def put_binary(self, path: str, data: bytes, content_type: str) -> None:
        if self.fail:
            raise ObsidianError(500, "fake failure")
        self.puts_binary.append((path, data, content_type))

    async def get_text(self, path: str) -> str | None:
        return None

    async def aclose(self) -> None:
        pass


@pytest.fixture
def fake_client():
    client = FakeClient()
    monkeypatch_stub = None
    return client


@pytest.fixture(autouse=True)
def install_fake_client(monkeypatch, fake_client):
    async def _build(cfg, session_factory=session_factory, fake=fake_client):
        return fake

    monkeypatch.setattr(obsidian_sync, "_build_client", _build)


async def _save_enabled_config():
    from app.services.obsidian_config import save_user_obsidian_config

    await save_user_obsidian_config(
        USER_ID,
        {
            "enabled": True,
            "base_url": "http://127.0.0.1:27123",
            "api_key": "sk-x",
            "works_dir": "PulseStudio/作品",
            "topics_dir": "PulseStudio/选题",
            "attachments_dir": "PulseStudio/附件",
        },
    )


async def _insert_perf(session_factory, **overrides) -> str:
    from datetime import UTC, datetime

    fields = dict(
        id="01PERFTEST0000000000000000",
        user_id=USER_ID,
        platform="xiaohongshu",
        title="我的测试作品标题",
        content_text="正文内容",
        published_at=datetime(2026, 12, 4, tzinfo=UTC),
        content_status="published",
    )
    fields.update(overrides)
    async with session_factory() as db:
        perf = PublishedContentPerformance(**fields)
        db.add(perf)
        await db.commit()
        return perf.id


def test_render_work_note_frontmatter():
    from datetime import UTC, datetime

    perf = PublishedContentPerformance(
        id="01PERFTEST0000000000000000",
        user_id=USER_ID,
        platform="xiaohongshu",
        title="我的测试作品标题",
        content_text="正文内容",
        published_at=datetime(2026, 12, 4, tzinfo=UTC),
    )
    pulse_id = "01JTESTPULSE0000000000000AA"
    note_path, markdown = obsidian_sync.render_work_note(perf, pulse_id, attachments=[])

    assert note_path.startswith("PulseStudio/作品/")
    assert pulse_id[:8] in note_path
    assert f"pulse_id: {pulse_id}" in markdown
    assert "type: work" in markdown
    assert "platform: xiaohongshu" in markdown
    assert "published_at: 2026-12-04" in markdown
    assert "正文内容" in markdown


async def test_first_sync_creates_record_and_puts_video(session_factory, fake_client, tmp_path):
    await _save_enabled_config()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"fake-video-bytes")
    perf_id = await _insert_perf(session_factory, local_video_path=str(video))

    pulse_id = await obsidian_sync.sync_published_work(USER_ID, perf_id)

    assert pulse_id is not None
    assert len(fake_client.puts_binary) == 1
    assert "PulseStudio/附件" in fake_client.puts_binary[0][0]
    async with session_factory() as db:
        records = (await db.execute(select(ObsidianSyncRecord))).scalars().all()
        assert len(records) == 1
        assert records[0].status == "synced"
        assert records[0].note_type == "work"
        assert records[0].perf_id == perf_id


async def test_second_sync_updates_same_note(session_factory, fake_client):
    await _save_enabled_config()
    perf_id = await _insert_perf(session_factory)

    first = await obsidian_sync.sync_published_work(USER_ID, perf_id)
    paths_before = [p for p, _ in fake_client.puts_text]
    second = await obsidian_sync.sync_published_work(USER_ID, perf_id)

    assert first == second  # 复用同一 pulse_id
    paths_after = [p for p, _ in fake_client.puts_text]
    assert set(paths_after) == set(paths_before)  # 无新文件路径
    async with session_factory() as db:
        records = (await db.execute(select(ObsidianSyncRecord))).scalars().all()
        assert len(records) == 1


async def test_attachment_dedup_by_hash(session_factory, fake_client, tmp_path):
    await _save_enabled_config()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"fake-video-bytes")
    perf_id = await _insert_perf(session_factory, local_video_path=str(video))

    await obsidian_sync.sync_published_work(USER_ID, perf_id)
    binaries_first = len(fake_client.puts_binary)
    await obsidian_sync.sync_published_work(USER_ID, perf_id)

    assert len(fake_client.puts_binary) == binaries_first  # 内容未变，不再上传


async def test_sync_failure_does_not_raise(session_factory, fake_client):
    await _save_enabled_config()
    fake_client.fail = True
    perf_id = await _insert_perf(session_factory)

    result = await obsidian_sync.sync_published_work(USER_ID, perf_id)

    assert result is not None  # 返回 pulse_id 而非抛出
    async with session_factory() as db:
        records = (await db.execute(select(ObsidianSyncRecord))).scalars().all()
        assert records[0].status == "failed"
        assert records[0].last_error


async def test_render_topic_note_and_sync(session_factory, fake_client):
    await _save_enabled_config()
    async with session_factory() as db:
        topic = TopicPoolItem(
            id="01TOPICTEST0000000000000000",
            platform="hackernews",
            title="A great topic",
            summary="摘要内容",
            url="https://example.com/t",
            source_keyword="ai",
            heat_score=8.5,
            is_favorited=True,
        )
        db.add(topic)
        await db.commit()

    pulse_id = await obsidian_sync.sync_topic(USER_ID, topic.id)

    assert pulse_id is not None
    assert len(fake_client.puts_text) == 1
    path, markdown = fake_client.puts_text[0]
    assert path.startswith("PulseStudio/选题/")
    assert "type: topic" in markdown
    assert "heat_score" in markdown
    assert "ai" in markdown
    async with session_factory() as db:
        records = (await db.execute(select(ObsidianSyncRecord))).scalars().all()
        assert records[0].note_type == "topic"


async def test_sync_all_counts(session_factory, fake_client):
    from app.services.obsidian_config import save_user_obsidian_config

    await _save_enabled_config()
    for i in range(3):
        await _insert_perf(session_factory, id=f"01PERFALL{i:017d}", title=f"作品{i}")
    async with session_factory() as db:
        for i in range(2):
            db.add(
                TopicPoolItem(
                    id=f"01TOPICALL{i:017d}",
                    platform="hackernews",
                    title=f"选题{i}",
                    is_favorited=True,
                )
            )
        # 未收藏的选题不应被同步
        db.add(
            TopicPoolItem(
                id="01TOPICALLNOTFAV00000000",
                platform="hackernews",
                title="未收藏选题",
                is_favorited=False,
            )
        )
        await db.commit()
    # 一个未配置 Obsidian 的用户
    await save_user_obsidian_config("user-no-obs", {"enabled": False})

    counts = await obsidian_sync.sync_all_for_user(USER_ID)
    assert counts["total"] == 5
    assert counts["synced"] == 5
    assert counts["failed"] == 0

    no_cfg = await obsidian_sync.sync_all_for_user("user-never-configured")
    assert no_cfg == {"total": 0, "synced": 0, "failed": 0}