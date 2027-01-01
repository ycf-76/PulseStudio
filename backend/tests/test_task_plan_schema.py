# backend/tests/test_task_plan_schema.py
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import TaskItem, TaskPlan
from app.services.task_plan import TaskPlanService


def test_migration_029_declares_columns():
    import importlib.util
    from pathlib import Path

    p = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "029_task_items_work_platform.py"
    )
    spec = importlib.util.spec_from_file_location("mig029", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "029_task_items_work_platform"
    assert mod.down_revision == "028_topic_pool_owner"


async def test_create_plan_persists_work_id_and_platform():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (TaskPlan.__table__, TaskItem.__table__):
            await conn.run_sync(t.create)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    async with sf() as db:
        await TaskPlanService(db).create_plan(
            user_id="u1",
            intent_text="x",
            items=[
                {"day_index": 1, "topic": "t", "work_id": "artifact:ca_1", "platform": "douyin"}
            ],
        )
        item = (await db.execute(TaskItem.__table__.select())).first()
        assert item.work_id == "artifact:ca_1"
        assert item.platform == "douyin"
    await engine.dispose()
