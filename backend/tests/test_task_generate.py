# backend/tests/test_task_generate.py
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.services.creative_artifact as ca_mod
import app.services.task_plan as tp_mod
from app.db.models import (
    TaskItem,
    TaskItemStatus,
    TaskPlan,
    TaskPlanStatus,
    TaskRun,
    TaskRunStatus,
)
from app.services.task_plan import GenerationError, TaskPlanService, _build_generation_prompt


class _FakeOut:
    def __init__(self, output):
        self.output = output


class _FakeResult:
    def __init__(self, status, output=None, message="ok"):
        self.status = status
        self.output = output
        self.message = message
        self.card_draft = None


class _FakeAgent:
    result = None
    calls = []

    def __init__(self, *a, **k):
        pass

    async def process(self, *a, **kw):
        _FakeAgent.calls.append({"args": a, "kwargs": kw})
        return _FakeAgent.result


async def _setup(monkeypatch, tmp_path):
    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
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
                "review_mode": "auto",
                "model_settings": {"auto_publish": False},
                "generation_timeout_sec": 5,
            },
        )
        db.add(plan)
        await db.flush()
        item = TaskItem(
            plan_id=plan.id,
            day_index=1,
            topic="早八通勤穿搭",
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


def test_build_generation_prompt_contains_topic():
    item = TaskItem(plan_id="p", day_index=1, topic="早八通勤穿搭", keyword="通勤")
    prompt = _build_generation_prompt(item)
    assert "早八通勤穿搭" in prompt and "card_draft" in prompt


async def test_generate_mode_persists_session_messages_and_returns_draft(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _setup(monkeypatch, tmp_path)
    saved = {}

    async def _ensure(session_id, user_id, title="新会话", **kw):
        saved["ensured"] = (session_id, user_id, title)
        return {"id": session_id}

    msgs = []

    async def _add(session_id, role, content, agent_meta=None, **kw):
        msgs.append((role, content))
        return {"id": "m"}

    monkeypatch.setattr(tp_mod.chat_session, "ensure_session", _ensure)
    monkeypatch.setattr(tp_mod.chat_session, "add_message", _add)
    draft_pages = {
        "title": "早八通勤",
        "pages": [{"type": "content", "htmlContent": "<p>今天穿什么</p>"}],
    }
    _FakeAgent.result = _FakeResult(
        "agent_output",
        _FakeOut({"card_draft": draft_pages, "_world_state_snapshot": {"s": 1}}),
        "已生成",
    )
    monkeypatch.setattr(tp_mod, "ChatAgent", _FakeAgent)
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        artifact_id, draft = await svc._generate_content(item, plan, run)
        assert artifact_id.startswith("ca_")
        assert draft["title"] == "早八通勤" and "今天穿什么" in draft["content"]
        assert run.detail["generation"]["status"] == "agent_output"
    assert saved["ensured"][0] == item_id
    assert [m[0] for m in msgs] == ["user", "assistant"]
    call = _FakeAgent.calls[-1]["kwargs"]
    assert (
        call["user_id"] == "u1" and call["session_id"] == item_id and call["auto_approve"] is True
    )
    await engine.dispose()


async def test_generate_mode_awaiting_or_chat_raises(monkeypatch, tmp_path):
    engine, sf, plan_id, item_id, run_id = await _setup(monkeypatch, tmp_path)

    async def _noop(*a, **kw):
        return {"id": "s"} if a and a[0] else None

    monkeypatch.setattr(tp_mod.chat_session, "ensure_session", _noop)
    monkeypatch.setattr(tp_mod.chat_session, "add_message", _noop)
    _FakeAgent.result = _FakeResult("awaiting_clarification", None, "需要澄清")
    monkeypatch.setattr(tp_mod, "ChatAgent", _FakeAgent)
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        with pytest.raises(GenerationError):
            await svc._generate_content(item, plan, run)
    _FakeAgent.result = _FakeResult("chat", None, "AI 服务不可用")
    async with sf() as db:
        svc = TaskPlanService(db)
        item = await db.get(TaskItem, item_id)
        plan = await db.get(TaskPlan, plan_id)
        run = await db.get(TaskRun, run_id)
        with pytest.raises(GenerationError):
            await svc._generate_content(item, plan, run)
    await engine.dispose()
