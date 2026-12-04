# -*- coding: utf-8 -*-
"""Obsidian 挂接测试：发布主流程不受同步失败影响 + 定时任务注册防回退。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db.models import PublishedContentPerformance
from app.db.session import Base
from app.services import obsidian_sync, performance_collector


@pytest.fixture
async def session_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn, tables=[PublishedContentPerformance.__table__]
            )
        )
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def patch_session_local(monkeypatch, session_factory):
    monkeypatch.setattr(performance_collector, "AsyncSessionLocal", session_factory)


async def test_record_publication_survives_obsidian_failure(session_factory, monkeypatch):
    """同步服务抛异常时，record_publication 必须正常返回（发布主流程隔离）。"""

    calls: list[str] = []

    async def exploding_sync(user_id: str, perf_id: str) -> None:
        calls.append(perf_id)
        raise RuntimeError("obsidian is down")

    monkeypatch.setattr(obsidian_sync, "sync_published_work", exploding_sync)

    perf_id = await performance_collector.record_publication(
        user_id="user-hook-001",
        platform="xiaohongshu",
        title="hook test",
        content_text="内容",
    )

    assert perf_id  # 正常返回记录 id，未被同步失败打断
    # 等待 fire-and-forget 任务执行完（异常被 _safe 包装吞掉）
    await asyncio.sleep(0.05)
    assert calls == [perf_id]  # 挂接确实触发了同步调用

    async with session_factory() as db:
        from sqlalchemy import select

        record = (
            await db.execute(
                select(PublishedContentPerformance).where(
                    PublishedContentPerformance.id == perf_id
                )
            )
        ).scalar_one()
        assert record.title == "hook test"


def test_obsidian_sync_all_cron_registered():
    """main.py 必须注册 obsidian_sync_all 定时任务（防回退的轻量源码断言）。"""
    source = Path("app/main.py").read_text(encoding="utf-8")
    assert "obsidian_sync_all" in source
    assert 'id="obsidian_sync_all"' in source
