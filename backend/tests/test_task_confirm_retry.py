# backend/tests/test_task_confirm_retry.py
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.services.creative_artifact as ca_mod
from app.config import get_settings
from app.db.models import (
    TaskItem,
    TaskItemStatus,
    TaskPlan,
    TaskPlanStatus,
    TaskRun,
    TaskRunStatus,
)
from app.services import publish_service as ps
from app.services import task_plan as tp_mod
from app.services.creative_artifact import build_artifact
from app.services.task_plan import TaskActionError, TaskPlanService


async def _awaiting_item(monkeypatch, tmp_path, *, auto_submit_default=False):
    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
    art = build_artifact(
        owner_user_id="u1",
        artifact_id="ca_c1",
        card_draft={
            "title": "待确认稿",
            "pages": [{"type": "content", "htmlContent": "<p>正文</p>"}],
        },
    )
    ca_mod.save_artifact(art)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__):
            await conn.run_sync(t.create)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    async with sf() as db:
        plan = TaskPlan(
            user_id="u1",
            title="p",
            intent_text="x",
            status=TaskPlanStatus.ACTIVE,
            total_days=1,
            plan_config={
                "daily_time": "09:00",
                "review_mode": "quality_gate",
                "model_settings": {"auto_publish": False},
                "confirm_timeout_min": 30,
            },
        )
        db.add(plan)
        await db.flush()
        item = TaskItem(
            plan_id=plan.id,
            day_index=1,
            topic="t",
            plan_time=datetime.now(UTC),
            status=TaskItemStatus.RUNNING,
            workflow_id="x",
        )
        db.add(item)
        await db.flush()
        run = TaskRun(
            task_item_id=item.id,
            plan_id=plan.id,
            workflow_id=item.id,
            status=TaskRunStatus.AWAITING_CONFIRMATION,
            detail={
                "artifact_id": "ca_c1",
                "draft": {"title": "待确认稿", "content": "正文", "tags": []},
                "awaiting_since": datetime.now(UTC).isoformat(),
            },
        )
        db.add(run)
        await db.commit()
    return engine, sf, plan.id, item.id, run.id


async def test_confirm_approve_publishes_and_is_idempotent(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _awaiting_item(monkeypatch, tmp_path)
    monkeypatch.setattr(get_settings(), "automation_enabled", True)
    calls = []

    async def _pub(**kw):
        calls.append(kw)
        return {
            "ok": True,
            "platform": kw["platform"],
            "status": "submitted",
            "message": "ok",
            "url": "u",
            "note_id": "n",
            "screenshot_base64": "",
        }

    monkeypatch.setattr(ps, "publish_work", _pub)
    async with sf() as db:
        svc = TaskPlanService(db)
        out = await svc.confirm_item("u1", plan_id, item_id, "approve")
        assert out["status"] == "published"
        out2 = await svc.confirm_item("u1", plan_id, item_id, "approve")
        assert out2["status"] == "published"
        item = await db.get(TaskItem, item_id)
        run = await db.get(TaskRun, run_id)
        assert item.status == TaskItemStatus.PUBLISHED and run.status == TaskRunStatus.SUCCEEDED
    assert len(calls) == 1
    await engine.dispose()


async def test_confirm_approve_failure_keeps_awaiting_and_can_retry(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _awaiting_item(monkeypatch, tmp_path)
    monkeypatch.setattr(get_settings(), "automation_enabled", True)

    async def _pub(**kw):
        return {
            "ok": False,
            "platform": kw["platform"],
            "status": "awaiting_manual",
            "message": "内容已填写",
            "url": "",
            "note_id": "",
            "screenshot_base64": "x",
        }

    monkeypatch.setattr(ps, "publish_work", _pub)
    async with sf() as db:
        svc = TaskPlanService(db)
        await svc.confirm_item("u1", plan_id, item_id, "approve")
        item = await db.get(TaskItem, item_id)
        run = await db.get(TaskRun, run_id)
        assert item.status == TaskItemStatus.RUNNING
        assert run.status == TaskRunStatus.AWAITING_CONFIRMATION
        assert run.detail["publish"]["status"] == "awaiting_manual"
    await engine.dispose()


async def test_confirm_errors_and_reject_skip(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _awaiting_item(monkeypatch, tmp_path)
    async with sf() as db:
        svc = TaskPlanService(db)
        notified = []

        async def _n(p, t, m):
            notified.append(t)

        svc._notify_feishu_or_fallback = _n
        with pytest.raises(TaskActionError) as ei:
            await svc.confirm_item("other", plan_id, item_id, "approve")
        assert ei.value.status_code == 404
        item = await db.get(TaskItem, item_id)
        run = await db.get(TaskRun, run_id)
        await svc.confirm_item("u1", plan_id, item_id, "skip")
        assert item.status == TaskItemStatus.SKIPPED and run.status == TaskRunStatus.SKIPPED
        with pytest.raises(TaskActionError) as ei2:
            await svc.confirm_item("u1", plan_id, item_id, "approve")
        assert ei2.value.status_code == 409
    await engine.dispose()


async def test_retry_only_failed_and_reset_pending(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _awaiting_item(monkeypatch, tmp_path)
    async with sf() as db:
        svc = TaskPlanService(db)
        with pytest.raises(TaskActionError) as ei:
            await svc.retry_item("u1", plan_id, item_id)
        assert ei.value.status_code == 409
        item = await db.get(TaskItem, item_id)
        item.status = TaskItemStatus.FAILED
        item.retry_count = 5
        await db.commit()
        out = await svc.retry_item("u1", plan_id, item_id)
        assert out["status"] == "pending" and out["retry_count"] == 0
    await engine.dispose()


async def test_expire_awaiting_confirmation_and_recover_orphans(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _awaiting_item(monkeypatch, tmp_path)
    monkeypatch.setattr(tp_mod, "AsyncSessionLocal", sf)
    async with sf() as db:
        run = await db.get(TaskRun, run_id)
        run.detail = {
            **run.detail,
            "awaiting_since": (datetime.now(UTC) - timedelta(minutes=31)).isoformat(),
        }
        svc = TaskPlanService(db)
        notified = []

        async def _n(p, t, m):
            notified.append(t)

        svc._notify_feishu_or_fallback = _n
        await db.commit()
    res = await tp_mod.expire_awaiting_confirmations()
    assert res["expired"] == 1
    async with sf() as db:
        item = await db.get(TaskItem, item_id)
        run = await db.get(TaskRun, run_id)
        assert item.status != TaskItemStatus.RUNNING
    await engine.dispose()
