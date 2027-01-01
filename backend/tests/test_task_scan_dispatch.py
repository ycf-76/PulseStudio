# backend/tests/test_task_scan_dispatch.py
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import (
    TaskItem,
    TaskItemStatus,
    TaskPlan,
    TaskPlanStatus,
    TaskRun,
    TaskRunStatus,
)
from app.services import task_plan as tp_mod
from app.services.task_plan import TaskPlanService


async def _setup():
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
        )
        db.add(plan)
        await db.flush()
        item = TaskItem(
            plan_id=plan.id,
            day_index=1,
            topic="t",
            plan_time=datetime.now(UTC) - timedelta(minutes=1),
            status=TaskItemStatus.PENDING,
        )
        db.add(item)
        await db.commit()
        return engine, sf, plan.id, item.id


async def _capture(store, iid):
    store.append(iid)


async def test_due_item_is_flipped_and_dispatched(monkeypatch):
    engine, sf, plan_id, item_id = await _setup()
    dispatched, seeded = [], []
    monkeypatch.setattr(tp_mod, "AsyncSessionLocal", sf)
    monkeypatch.setattr(tp_mod, "_run_item_pipeline", lambda iid: _capture(dispatched, iid))
    monkeypatch.setattr(tp_mod, "_spawn", lambda coro: seeded.append(coro) or coro.close())
    async with sf() as db:
        res = await TaskPlanService(db).scan_and_execute()
        item = await db.get(TaskItem, item_id)
        assert res["executed"] == 1
        assert item.status == TaskItemStatus.RUNNING
        assert item.workflow_id == item.id
    assert len(seeded) == 1
    await engine.dispose()


async def test_fail_item_no_retry_pauses_immediately(monkeypatch):
    engine, sf, plan_id, item_id = await _setup()
    async with sf() as db:
        svc = TaskPlanService(db)
        plan = await db.get(TaskPlan, plan_id)
        item = await db.get(TaskItem, item_id)
        notified = []

        async def _fake_notify(p, title, msg):
            notified.append(title)

        svc._notify_feishu_or_fallback = _fake_notify
        item.status = TaskItemStatus.RUNNING
        await svc._fail_item(item, plan, "未检测到登录态", pause_plan=True, no_retry=True)
        await db.commit()
        assert item.status == TaskItemStatus.FAILED
        assert plan.status == TaskPlanStatus.PAUSED
        assert item.retry_count == 0
        assert notified == ["定时任务失败（Day 1）"]
    await engine.dispose()
