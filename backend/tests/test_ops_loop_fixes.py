# backend/tests/test_ops_loop_fixes.py
"""终审修复阶段测试：覆盖 Critical 1-3 与 Important 1-6。"""

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import app.services.creative_artifact as ca_mod
from app.config import get_settings
from app.db.models import (
    PublishedContentPerformance,
    TaskItem,
    TaskItemStatus,
    TaskPlan,
    TaskPlanStatus,
    TaskRun,
    TaskRunStatus,
)
from app.services import publish_service as ps
from app.services import schedule_service as ss
from app.services import task_plan as tp_mod
from app.services.creative_artifact import build_artifact
from app.services.task_plan import TaskActionError, TaskPlanService

TZ_SH = timezone(timedelta(hours=8))


async def _sf(tables):
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        for t in tables:
            await conn.run_sync(t.create)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def _art(tmp_path, monkeypatch, *, artifact_id="ca_pipe", with_asset=False):
    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
    art = build_artifact(
        owner_user_id="u1",
        artifact_id=artifact_id,
        card_draft={
            "title": "管线稿",
            "pages": [{"type": "content", "htmlContent": "<p>正文</p>"}],
        },
    )
    if with_asset:
        art.assets = [{"base64": "aGVsbG8="}]
    ca_mod.save_artifact(art)


async def _seed_running(sf, *, work_id="artifact:ca_pipe", config=None):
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
                "review_mode": "auto",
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
            status=TaskRunStatus.RUNNING,
        )
        db.add(run)
        await db.commit()
    return plan.id, item.id, run.id


# ---------------- Critical 1: pipeline commit / short transactions ----------------


async def test_run_item_pipeline_commits_execution_results(monkeypatch, tmp_path):
    _art(tmp_path, monkeypatch)
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
        plan_id, item_id, _run_id = await _seed_running(sf)
        monkeypatch.setattr(tp_mod, "AsyncSessionLocal", sf)
        monkeypatch.setattr(get_settings(), "automation_enabled", True)

        async def _login(platform, *, video_path=None):
            return (True, "")

        async def _pub(**kw):
            return {
                "ok": True,
                "platform": kw["platform"],
                "status": "submitted",
                "message": "ok",
                "url": "u",
                "note_id": "n",
                "screenshot_base64": "",
            }

        monkeypatch.setattr(ps, "check_publish_login_state", _login)
        monkeypatch.setattr(ps, "publish_work", _pub)

        await tp_mod._run_item_pipeline(item_id)

        async with sf() as db:
            item = await db.get(TaskItem, item_id)
            plan = await db.get(TaskPlan, plan_id)
            run = (await db.scalars(select(TaskRun).where(TaskRun.task_item_id == item_id))).first()
            assert item.status == TaskItemStatus.PUBLISHED
            assert plan.published_days == 1
            assert run.status == TaskRunStatus.SUCCEEDED
            assert run.detail["draft"]["title"] == "管线稿"
            assert run.detail["publish"]["status"] == "submitted"
    finally:
        await engine.dispose()


async def test_run_item_pipeline_exception_marks_item_retryable(monkeypatch):
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
        plan_id, item_id, run_id = await _seed_running(sf)
        monkeypatch.setattr(tp_mod, "AsyncSessionLocal", sf)

        async def _boom(self, item, plan):
            raise RuntimeError("boom")

        async def _notify(self, plan, title, msg):
            return None

        monkeypatch.setattr(tp_mod.TaskPlanService, "execute_running_item", _boom)
        monkeypatch.setattr(tp_mod.TaskPlanService, "_notify_feishu_or_fallback", _notify)

        await tp_mod._run_item_pipeline(item_id)

        async with sf() as db:
            item = await db.get(TaskItem, item_id)
            run = await db.get(TaskRun, run_id)
            assert item.status == TaskItemStatus.PENDING and item.retry_count == 1
            assert "boom" in (item.last_error or {}).get("reason", "")
            assert run.status == TaskRunStatus.FAILED
    finally:
        await engine.dispose()


# ---------------- Critical 2: work 模式 PCP 透传 ----------------


async def test_work_mode_pcp_passes_work_id_to_publish(monkeypatch):
    engine, sf = await _sf(
        [
            TaskPlan.__table__,
            TaskItem.__table__,
            TaskRun.__table__,
            PublishedContentPerformance.__table__,
        ]
    )
    try:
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
                    "model_settings": {"auto_publish": True},
                },
            )
            db.add(plan)
            await db.flush()
            pcp = PublishedContentPerformance(
                user_id="u1",
                workflow_id=None,
                platform="xiaohongshu",
                title="采集稿",
                content_text="正文内容",
                published_at=datetime.now(UTC),
                images=[{"base64": "aGVsbG8="}],
                content_status="published",
            )
            db.add(pcp)
            await db.flush()
            item = TaskItem(
                plan_id=plan.id,
                day_index=1,
                topic="t",
                work_id=pcp.id,
                plan_time=datetime.now(UTC),
                status=TaskItemStatus.RUNNING,
                workflow_id="x",
            )
            db.add(item)
            await db.flush()
            db.add(
                TaskRun(
                    task_item_id=item.id,
                    plan_id=plan.id,
                    workflow_id=item.id,
                    status=TaskRunStatus.RUNNING,
                )
            )
            await db.commit()
            plan_id, item_id, pcp_id = plan.id, item.id, pcp.id

        monkeypatch.setattr(get_settings(), "automation_enabled", True)
        monkeypatch.setattr(ps, "AsyncSessionLocal", sf)

        async def _login(platform, *, video_path=None):
            return (True, "")

        async def _pub(**kw):
            captured.update(kw)
            return {
                "ok": True,
                "platform": kw["platform"],
                "status": "submitted",
                "message": "ok",
                "url": "u",
                "note_id": "n",
                "screenshot_base64": "",
            }

        captured: dict = {}
        monkeypatch.setattr(ps, "check_publish_login_state", _login)
        monkeypatch.setattr(ps, "publish_work", _pub)
        async with sf() as db:
            svc = TaskPlanService(db)
            item = await db.get(TaskItem, item_id)
            plan = await db.get(TaskPlan, plan_id)
            ok = await svc.execute_running_item(item, plan)
            await db.commit()
            assert ok is True
            assert item.status == TaskItemStatus.PUBLISHED

        assert captured.get("work_id") == pcp_id
        assert captured.get("artifact_id") is None
        assert captured.get("title") == "采集稿" and "正文内容" in captured.get("content", "")
    finally:
        await engine.dispose()


async def test_publish_service_uses_pcp_images_and_video(monkeypatch):
    engine, sf = await _sf([PublishedContentPerformance.__table__])
    try:
        async with sf() as db:
            p = PublishedContentPerformance(
                user_id="u1",
                workflow_id=None,
                platform="xiaohongshu",
                title="图文",
                published_at=datetime.now(UTC),
                images=[{"base64": "aGVsbG8="}],
                content_status="published",
            )
            v = PublishedContentPerformance(
                user_id="u1",
                workflow_id=None,
                platform="douyin",
                title="视频",
                published_at=datetime.now(UTC),
                local_video_path="D:/x.mp4",
                content_status="published",
            )
            db.add_all([p, v])
            await db.commit()
            pid, vid = p.id, v.id
        monkeypatch.setattr(ps, "AsyncSessionLocal", sf)
        monkeypatch.setattr(get_settings(), "automation_enabled", True)
        calls = []

        async def _dispatch(platform, **kw):
            calls.append((platform, kw))
            return {
                "ok": True,
                "platform": platform,
                "status": "submitted",
                "message": "ok",
                "url": "u",
                "note_id": "n",
                "screenshot_base64": "",
            }

        async def _register(**kw):
            return "pcp"

        monkeypatch.setattr(ps, "_dispatch_to_platform", _dispatch)
        monkeypatch.setattr(ps, "_register_success", _register)
        await ps.publish_work("u1", "xiaohongshu", work_id=pid, auto_submit=True)
        await ps.publish_work("u1", "douyin", work_id=vid, auto_submit=True)
        assert calls[0][1]["images_base64"] == ["aGVsbG8="]
        assert calls[1][1]["video_path"] == "D:/x.mp4"
    finally:
        await engine.dispose()


# ---------------- Critical 3: plan_time 往返 ----------------


async def test_create_plan_plan_time_roundtrips_through_schedule(monkeypatch):
    engine, sf = await _sf(
        [
            TaskPlan.__table__,
            TaskItem.__table__,
            TaskRun.__table__,
            PublishedContentPerformance.__table__,
        ]
    )
    try:
        monkeypatch.setattr(ss, "AsyncSessionLocal", sf)
        async with sf() as db:
            svc = TaskPlanService(db)
            await svc.create_plan(
                user_id="u1",
                intent_text="x",
                items=[{"day_index": 1, "topic": "九点"}, {"day_index": 2, "topic": "晚八"}],
                plan_config={"daily_time": "09:00"},
            )
            item2 = await db.scalar(select(TaskItem).where(TaskItem.topic == "晚八"))
            sh = datetime.now(TZ_SH).replace(
                hour=20, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            item2.plan_time = sh.astimezone(UTC)
            await db.commit()

        today_sh = datetime.now(TZ_SH).date()
        out = await ss.build_schedule("u1", today_sh, today_sh + timedelta(days=2))
        entries = {
            e["topic"]: e
            for d in out["days"]
            for e in d["items"]
            if e["kind"] == "scheduled"
        }
        assert entries["九点"]["date"] == today_sh.isoformat()
        assert entries["九点"]["time"] == "09:00"
        assert entries["晚八"]["date"] == (today_sh + timedelta(days=1)).isoformat()
        assert entries["晚八"]["time"] == "20:00"
    finally:
        await engine.dispose()


# ---------------- Important 1: reject/skip 守卫 ----------------


async def test_confirm_reject_skip_require_awaiting_status(monkeypatch):
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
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
                plan_time=datetime.now(UTC),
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
                    detail={"publish": {"status": "submitted", "platform": "xiaohongshu"}},
                )
            )
            item2 = TaskItem(
                plan_id=plan.id,
                day_index=2,
                topic="t2",
                plan_time=datetime.now(UTC),
                status=TaskItemStatus.PENDING,
            )
            db.add(item2)
            await db.commit()
            svc = TaskPlanService(db)

            with pytest.raises(TaskActionError) as e1:
                await svc.confirm_item("u1", plan.id, item.id, "reject")
            assert e1.value.status_code == 409
            with pytest.raises(TaskActionError) as e2:
                await svc.confirm_item("u1", plan.id, item.id, "skip")
            assert e2.value.status_code == 409
            with pytest.raises(TaskActionError) as e3:
                await svc.confirm_item("u1", plan.id, item2.id, "skip")
            assert e3.value.status_code == 409

            assert (await db.get(TaskItem, item.id)).status == TaskItemStatus.PUBLISHED
            assert (await db.get(TaskItem, item2.id)).status == TaskItemStatus.PENDING
    finally:
        await engine.dispose()


# ---------------- Important 2: recover_orphans / sync_running_runs ----------------


async def test_recover_orphans_min_age_semantics(monkeypatch):
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
        async with sf() as db:
            plan = TaskPlan(
                user_id="u1",
                title="p",
                intent_text="x",
                status=TaskPlanStatus.ACTIVE,
                total_days=1,
                plan_config={"max_retry": 0},
            )
            db.add(plan)
            await db.flush()
            item = TaskItem(
                plan_id=plan.id,
                day_index=1,
                topic="t",
                plan_time=datetime.now(UTC),
                status=TaskItemStatus.RUNNING,
            )
            db.add(item)
            await db.flush()
            run = TaskRun(
                task_item_id=item.id,
                plan_id=plan.id,
                workflow_id=item.id,
                status=TaskRunStatus.RUNNING,
                created_at=datetime.now(UTC),
            )
            db.add(run)
            await db.commit()
            item_id, run_id = item.id, run.id

        async def _notify(self, plan, title, msg):
            return None

        monkeypatch.setattr(tp_mod.TaskPlanService, "_notify_feishu_or_fallback", _notify)

        async with sf() as db:
            svc = TaskPlanService(db)
            fresh = await svc.recover_orphans()
            assert fresh["converged"] == 0

        async with sf() as db:
            svc = TaskPlanService(db)
            converged = await svc.recover_orphans(min_age_minutes=0)
            await db.commit()
            assert converged["converged"] == 1
            assert (await db.get(TaskItem, item_id)).status == TaskItemStatus.FAILED
            assert (await db.get(TaskRun, run_id)).status == TaskRunStatus.FAILED
    finally:
        await engine.dispose()


async def test_sync_running_runs_converges_terminal_item():
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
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
                plan_time=datetime.now(UTC),
                status=TaskItemStatus.PUBLISHED,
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
            run_id = run.id
            svc = TaskPlanService(db)
            res = await svc.sync_running_runs()
            await db.commit()
            assert res["published"] == 1
            run = await db.get(TaskRun, run_id)
            assert run.status == TaskRunStatus.SUCCEEDED and run.finished_at is not None
    finally:
        await engine.dispose()


# ---------------- Important 3: generate 先预检再生成 ----------------


async def test_generate_mode_prechecks_login_before_llm(monkeypatch, tmp_path):
    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
        plan_id, item_id, run_id = await _seed_running(
            sf,
            work_id=None,
            config={
                "daily_time": "09:00",
                "review_mode": "auto",
                "model_settings": {"auto_publish": True},
                "generation_timeout_sec": 5,
            },
        )
        monkeypatch.setattr(get_settings(), "automation_enabled", True)

        async def _login(platform, *, video_path=None):
            return (False, "未检测到 xiaohongshu 登录态")

        monkeypatch.setattr(ps, "check_publish_login_state", _login)
        calls = []

        class _FakeAgent:
            def __init__(self, *a, **k):
                pass

            async def process(self, *a, **kw):
                calls.append(1)
                raise AssertionError("should not generate")

        monkeypatch.setattr(tp_mod, "ChatAgent", _FakeAgent)
        async with sf() as db:
            svc = TaskPlanService(db)

            async def _n(p, t, m):
                return None

            svc._notify_feishu_or_fallback = _n
            item = await db.get(TaskItem, item_id)
            plan = await db.get(TaskPlan, plan_id)
            ok = await svc.execute_running_item(item, plan)
            await db.commit()
            assert ok is False
            assert calls == []
            assert item.status == TaskItemStatus.FAILED
            assert plan.status == TaskPlanStatus.PAUSED
    finally:
        await engine.dispose()


# ---------------- Important 4: 质量门问题摘要 ----------------


async def test_quality_gate_failure_reason_includes_issue_message(monkeypatch, tmp_path):
    _art(tmp_path, monkeypatch)
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
        plan_id, item_id, run_id = await _seed_running(
            sf,
            config={
                "daily_time": "09:00",
                "review_mode": "quality_gate",
                "model_settings": {"auto_publish": True},
            },
        )
        monkeypatch.setattr(get_settings(), "automation_enabled", True)

        class _Report:
            passed = False
            issues = None

            @staticmethod
            def all_issues():
                return [SimpleNamespace(message="第1页字数超限")]

            @staticmethod
            def model_dump():
                return {"passed": False}

        monkeypatch.setattr(tp_mod, "run_quality_gate", lambda draft, **kw: _Report())
        async with sf() as db:
            svc = TaskPlanService(db)

            async def _n(p, t, m):
                return None

            svc._notify_feishu_or_fallback = _n
            item = await db.get(TaskItem, item_id)
            plan = await db.get(TaskPlan, plan_id)
            ok = await svc.execute_running_item(item, plan)
            await db.commit()
            assert ok is False
            assert item.status == TaskItemStatus.PENDING and item.retry_count == 1
            assert "第1页字数超限" in (item.last_error or {}).get("reason", "")
    finally:
        await engine.dispose()


# ---------------- Important 6 / Focus 1: generate awaiting & timeout 经执行器 ----------------


class _FakeOut:
    def __init__(self, output):
        self.output = output


class _FakeResult:
    def __init__(self, status, message="m"):
        self.status = status
        self.message = message
        self.output = None


async def test_generate_awaiting_through_executor_retries_without_stuck(monkeypatch, tmp_path):
    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
        plan_id, item_id, run_id = await _seed_running(
            sf,
            work_id=None,
            config={
                "daily_time": "09:00",
                "review_mode": "auto",
                "model_settings": {"auto_publish": True},
                "generation_timeout_sec": 5,
            },
        )
        monkeypatch.setattr(get_settings(), "automation_enabled", True)

        async def _login(platform, *, video_path=None):
            return (True, "")

        async def _noop(*a, **kw):
            return {"id": "s"} if a else None

        class _FakeAgent:
            def __init__(self, *a, **k):
                pass

            async def process(self, *a, **kw):
                return _FakeResult("awaiting_clarification", "需要澄清")

        monkeypatch.setattr(ps, "check_publish_login_state", _login)
        monkeypatch.setattr(tp_mod.chat_session, "ensure_session", _noop)
        monkeypatch.setattr(tp_mod.chat_session, "add_message", _noop)
        monkeypatch.setattr(tp_mod, "ChatAgent", _FakeAgent)
        async with sf() as db:
            svc = TaskPlanService(db)

            async def _n(p, t, m):
                return None

            svc._notify_feishu_or_fallback = _n
            item = await db.get(TaskItem, item_id)
            plan = await db.get(TaskPlan, plan_id)
            ok = await svc.execute_running_item(item, plan)
            await db.commit()
            assert ok is False
            assert item.status == TaskItemStatus.PENDING and item.retry_count == 1
            run = await db.get(TaskRun, run_id)
            assert run.status == TaskRunStatus.FAILED
            assert "awaiting_clarification" in (item.last_error or {}).get("reason", "")
    finally:
        await engine.dispose()


async def test_generate_timeout_through_executor_retries(monkeypatch, tmp_path):
    import asyncio as _asyncio

    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
        plan_id, item_id, run_id = await _seed_running(
            sf,
            work_id=None,
            config={
                "daily_time": "09:00",
                "review_mode": "auto",
                "model_settings": {"auto_publish": True},
                "generation_timeout_sec": 0.05,
            },
        )
        monkeypatch.setattr(get_settings(), "automation_enabled", True)

        async def _login(platform, *, video_path=None):
            return (True, "")

        async def _noop(*a, **kw):
            return {"id": "s"} if a else None

        class _SlowAgent:
            def __init__(self, *a, **k):
                pass

            async def process(self, *a, **kw):
                await _asyncio.sleep(0.5)
                return _FakeResult("agent_output")

        monkeypatch.setattr(ps, "check_publish_login_state", _login)
        monkeypatch.setattr(tp_mod.chat_session, "ensure_session", _noop)
        monkeypatch.setattr(tp_mod.chat_session, "add_message", _noop)
        monkeypatch.setattr(tp_mod, "ChatAgent", _SlowAgent)
        async with sf() as db:
            svc = TaskPlanService(db)

            async def _n(p, t, m):
                return None

            svc._notify_feishu_or_fallback = _n
            item = await db.get(TaskItem, item_id)
            plan = await db.get(TaskPlan, plan_id)
            ok = await svc.execute_running_item(item, plan)
            await db.commit()
            assert ok is False
            assert item.status == TaskItemStatus.PENDING and item.retry_count == 1
            assert "生成失败" in (item.last_error or {}).get("reason", "")
    finally:
        await engine.dispose()


# ---------------- Focus 2: 同一产物多平台各自发布/登记一次 ----------------


async def test_same_artifact_two_platforms_publish_and_register_each(monkeypatch, tmp_path):
    _art(tmp_path, monkeypatch, artifact_id="ca_mp", with_asset=True)
    engine, sf = await _sf(
        [
            TaskPlan.__table__,
            TaskItem.__table__,
            TaskRun.__table__,
            PublishedContentPerformance.__table__,
        ]
    )
    try:
        async with sf() as db:
            plan = TaskPlan(
                user_id="u1",
                title="p",
                intent_text="x",
                status=TaskPlanStatus.ACTIVE,
                total_days=2,
                plan_config={
                    "daily_time": "09:00",
                    "review_mode": "auto",
                    "model_settings": {"auto_publish": True},
                },
            )
            db.add(plan)
            await db.flush()
            items = []
            for idx, platform in enumerate(("xiaohongshu", "douyin"), start=1):
                item = TaskItem(
                    plan_id=plan.id,
                    day_index=idx,
                    topic=f"t{idx}",
                    work_id="artifact:ca_mp",
                    platform=platform,
                    plan_time=datetime.now(UTC),
                    status=TaskItemStatus.RUNNING,
                    workflow_id="x",
                )
                db.add(item)
                await db.flush()
                db.add(
                    TaskRun(
                        task_item_id=item.id,
                        plan_id=plan.id,
                        workflow_id=item.id,
                        status=TaskRunStatus.RUNNING,
                    )
                )
                items.append(item.id)
            await db.commit()
            plan_id = plan.id

        monkeypatch.setattr(get_settings(), "automation_enabled", True)

        async def _login(platform, *, video_path=None):
            return (True, "")

        dispatched, registered = [], []

        async def _dispatch(platform, **kw):
            dispatched.append(platform)
            return {
                "ok": True,
                "platform": platform,
                "status": "submitted",
                "message": "ok",
                "url": f"https://x/{platform}",
                "note_id": "",
                "screenshot_base64": "",
            }

        async def _register(**kw):
            registered.append(kw)
            return "pcp"

        monkeypatch.setattr(ps, "check_publish_login_state", _login)
        monkeypatch.setattr(ps, "_dispatch_to_platform", _dispatch)
        monkeypatch.setattr(ps, "_register_success", _register)

        for item_id in items:
            async with sf() as db:
                svc = TaskPlanService(db)
                item = await db.get(TaskItem, item_id)
                plan = await db.get(TaskPlan, plan_id)
                assert await svc.execute_running_item(item, plan) is True
                await db.commit()

        assert dispatched == ["xiaohongshu", "douyin"]
        assert len(registered) == 2
        assert {r["workflow_id"] for r in registered} == set(items)
        async with sf() as db:
            plan = await db.get(TaskPlan, plan_id)
            assert plan.published_days == 2
            for item_id in items:
                assert (await db.get(TaskItem, item_id)).status == TaskItemStatus.PUBLISHED
    finally:
        await engine.dispose()


async def test_retry_item_reset_is_picked_by_next_scan(monkeypatch):
    engine, sf = await _sf([TaskPlan.__table__, TaskItem.__table__, TaskRun.__table__])
    try:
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
                plan_time=datetime.now(UTC) - timedelta(hours=1),
                status=TaskItemStatus.FAILED,
                retry_count=3,
            )
            db.add(item)
            await db.commit()
            plan_id, item_id = plan.id, item.id
            svc = TaskPlanService(db)
            out = await svc.retry_item("u1", plan_id, item_id)
            assert out["status"] == "pending"

        monkeypatch.setattr(tp_mod, "AsyncSessionLocal", sf)
        seeded = []
        monkeypatch.setattr(tp_mod, "_run_item_pipeline", lambda iid: _noop_coro())
        monkeypatch.setattr(tp_mod, "_spawn", lambda coro: seeded.append(coro) or coro.close())
        async with sf() as db:
            res = await TaskPlanService(db).scan_and_execute()
            assert res["executed"] == 1
            assert (await db.get(TaskItem, item_id)).status == TaskItemStatus.RUNNING
        assert len(seeded) == 1
    finally:
        await engine.dispose()


async def _noop_coro():
    return None
