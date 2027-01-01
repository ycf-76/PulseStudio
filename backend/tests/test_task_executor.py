# backend/tests/test_task_executor.py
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
from app.services.task_plan import TaskPlanService


async def _mk(monkeypatch, tmp_path, *, work_id="artifact:ca_w1", config=None):
    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
    art = build_artifact(
        owner_user_id="u1",
        artifact_id="ca_w1",
        card_draft={
            "title": "排期稿",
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
            plan_config=config
            or {
                "daily_time": "09:00",
                "review_mode": "quality_gate",
                "model_settings": {"auto_publish": True},
            },
        )
        db.add(plan)
        await db.flush()
        item = TaskItem(
            plan_id=plan.id,
            day_index=1,
            topic="t",
            work_id=work_id,
            plan_time=datetime.now(UTC) - timedelta(minutes=1),
            status=TaskItemStatus.RUNNING,
        )
        db.add(item)
        await db.flush()
        run = TaskRun(
            task_item_id=item.id,
            plan_id=plan.id,
            workflow_id=item.id,
            status=TaskRunStatus.RUNNING,
        )
        db.add(run)
        await db.commit()
    return engine, sf, plan.id, item.id, run.id


async def _wire(monkeypatch, *, login=True, publish_status="submitted", quality_passed=True):
    monkeypatch.setattr(get_settings(), "automation_enabled", True)

    async def _login(platform, *, video_path=None):
        return (login, "" if login else "未登录")

    monkeypatch.setattr(ps, "check_publish_login_state", _login)
    published = []

    async def _publish(**kw):
        published.append(kw)
        return {
            "ok": publish_status != "failed",
            "platform": kw["platform"],
            "status": publish_status,
            "message": "m",
            "url": "u",
            "note_id": "",
            "screenshot_base64": "",
        }

    monkeypatch.setattr(ps, "publish_work", _publish)
    monkeypatch.setattr(
        tp_mod,
        "run_quality_gate",
        lambda draft, **kw: type(
            "R",
            (),
            {
                "passed": quality_passed,
                "issues": [],
                "model_dump": lambda self: {"passed": quality_passed, "issues": []},
            },
        )(),
    )
    return published


async def test_work_mode_auto_publish_success(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _mk(monkeypatch, tmp_path)
    published = await _wire(monkeypatch)
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        ok = await svc.execute_running_item(item, plan)
        await db.commit()
        assert ok is True
        assert item.status == TaskItemStatus.PUBLISHED and plan.published_days == 1
        assert run.status == TaskRunStatus.SUCCEEDED
        assert run.detail["artifact_id"] == "ca_w1"
        assert run.detail["draft"]["title"] == "排期稿"
        assert run.detail["publish"]["status"] == "submitted"
    assert (
        len(published) == 1
        and published[0]["auto_submit"] is True
        and published[0]["workflow_id"] == item_id
    )
    await engine.dispose()


async def test_auto_publish_false_goes_awaiting_confirmation(monkeypatch, tmp_path):
    cfg = {
        "daily_time": "09:00",
        "review_mode": "quality_gate",
        "model_settings": {"auto_publish": False},
    }
    engine, sf, plan_id, item_id, run_id = await _mk(monkeypatch, tmp_path, config=cfg)
    published = await _wire(monkeypatch)
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        await svc.execute_running_item(item, plan)
        await db.commit()
        assert run.status == TaskRunStatus.AWAITING_CONFIRMATION
        assert item.status == TaskItemStatus.RUNNING
        assert run.detail["awaiting_since"]
    assert published == []
    await engine.dispose()


async def test_automation_disabled_degrades_to_awaiting_confirmation(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _mk(monkeypatch, tmp_path)
    published = await _wire(monkeypatch)
    monkeypatch.setattr(get_settings(), "automation_enabled", False)
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        await svc.execute_running_item(item, plan)
        await db.commit()
        assert run.status == TaskRunStatus.AWAITING_CONFIRMATION
    assert published == []
    await engine.dispose()


async def test_missing_login_pauses_plan_without_publish(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _mk(monkeypatch, tmp_path)
    published = await _wire(monkeypatch, login=False)
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        notified = []

        async def _n(p, t, m):
            notified.append(t)

        svc._notify_feishu_or_fallback = _n
        await svc.execute_running_item(item, plan)
        await db.commit()
        assert item.status == TaskItemStatus.FAILED
        assert plan.status == TaskPlanStatus.PAUSED
        assert notified
    assert published == []
    await engine.dispose()


async def test_quality_gate_failure_retries_without_publish(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _mk(monkeypatch, tmp_path)
    published = await _wire(monkeypatch, quality_passed=False)
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        notified = []

        async def _n(p, t, m):
            notified.append(t)

        svc._notify_feishu_or_fallback = _n
        await svc.execute_running_item(item, plan)
        await db.commit()
        assert item.status == TaskItemStatus.PENDING and item.retry_count == 1
    assert published == []
    await engine.dispose()


async def test_publish_failure_goes_through_retry(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _mk(monkeypatch, tmp_path)
    published = await _wire(monkeypatch, publish_status="failed")
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        notified = []

        async def _n(p, t, m):
            notified.append(t)

        svc._notify_feishu_or_fallback = _n
        ok = await svc.execute_running_item(item, plan)
        await db.commit()
        assert ok is False
        assert item.status == TaskItemStatus.PENDING and item.retry_count == 1
    assert len(published) == 1
    await engine.dispose()
