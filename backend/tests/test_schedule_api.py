# backend/tests/test_schedule_api.py
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import (
    PublishedContentPerformance,
    TaskItem,
    TaskItemStatus,
    TaskPlan,
    TaskPlanStatus,
    TaskRun,
    TaskRunStatus,
)
from app.services import schedule_service as ss


async def _sf():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (
            TaskPlan.__table__,
            TaskItem.__table__,
            TaskRun.__table__,
            PublishedContentPerformance.__table__,
        ):
            await conn.run_sync(t.create)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def test_group_by_day_timezone_boundary():
    entries = [{"kind": "scheduled", "date": "2027-01-02", "time": "07:30", "id": "a"}]
    days = ss.group_by_day(entries, date(2027, 1, 1), date(2027, 1, 2))
    assert days[0]["date"] == "2027-01-01" and days[0]["items"] == []
    assert days[1]["items"][0]["id"] == "a"


async def test_build_schedule_timezone_and_merge(monkeypatch):
    engine, sf = await _sf()
    monkeypatch.setattr(ss, "AsyncSessionLocal", sf)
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
        # UTC 23:30 → 上海次日 07:30
        t = datetime(2027, 1, 1, 23, 30, tzinfo=UTC)
        item = TaskItem(
            plan_id=plan.id,
            day_index=1,
            topic="跨天",
            plan_time=t,
            status=TaskItemStatus.PUBLISHED,
        )
        db.add(item)
        await db.flush()
        db.add(
            TaskRun(
                task_item_id=item.id,
                plan_id=plan.id,
                workflow_id=item.id,
                status=TaskRunStatus.SUCCEEDED,
                detail={"publish": {"status": "submitted", "platform": "xiaohongshu", "url": "u"}},
            )
        )
        # 排期发布产生的 PCP：workflow_id == item.id → 合并，不单列
        db.add(
            PublishedContentPerformance(
                user_id="u1",
                workflow_id=item.id,
                platform="xiaohongshu",
                title="跨天",
                published_at=t,
                collected_likes=5,
                content_status="published",
            )
        )
        # 其他 PCP：独立发布
        db.add(
            PublishedContentPerformance(
                user_id="u1",
                workflow_id=None,
                platform="douyin",
                title="独立",
                published_at=datetime(2027, 1, 2, 1, 0),
                collected_likes=9,
            )
        )
        # 别的用户
        db.add(
            PublishedContentPerformance(
                user_id="u2",
                workflow_id=None,
                platform="douyin",
                title="别人",
                published_at=t,
                collected_likes=1,
            )
        )
        await db.commit()
    out = await ss.build_schedule("u1", date(2027, 1, 1), date(2027, 1, 3))
    day2 = next(d for d in out["days"] if d["date"] == "2027-01-02")
    kinds = [(e["kind"], e.get("title") or e.get("topic")) for e in day2["items"]]
    assert ("scheduled", "跨天") in kinds and ("published", "独立") in kinds
    assert ("published", "跨天") not in kinds and ("published", "别人") not in kinds
    sched = next(e for e in day2["items"] if e["kind"] == "scheduled")
    assert sched["time"] == "07:30" and sched["status"] == "published"
    assert sched["likes"] == 5
    await engine.dispose()


async def test_build_schedule_platform_filter(monkeypatch):
    engine, sf = await _sf()
    monkeypatch.setattr(ss, "AsyncSessionLocal", sf)
    async with sf() as db:
        db.add(
            PublishedContentPerformance(
                user_id="u1",
                workflow_id=None,
                platform="douyin",
                title="dy",
                published_at=datetime(2027, 1, 1, 4, 0, tzinfo=UTC),
            )
        )
        db.add(
            PublishedContentPerformance(
                user_id="u1",
                workflow_id=None,
                platform="xiaohongshu",
                title="xhs",
                published_at=datetime(2027, 1, 1, 4, 0, tzinfo=UTC),
            )
        )
        await db.commit()
    out = await ss.build_schedule("u1", date(2027, 1, 1), date(2027, 1, 1), platform="douyin")
    titles = [e["title"] for d in out["days"] for e in d["items"] if e["kind"] == "published"]
    assert titles == ["dy"]
    await engine.dispose()
