"""会话存储止损修复测试。

覆盖：
1. list_messages 返回最近 N 条（不是最早 N 条），排序稳定，支持游标/角色/系统过滤；
2. count_messages 使用 SQL COUNT；
3. 摘要游标与摘要替换旧历史；
4. 单轮截断的 token 阈值与任务锚点；
5. 侧会话 system prompt 不被覆盖；
6. SQLite 外键与 MySQL LONGTEXT 兼容。
"""

import importlib.util
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite://")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-session-storage")

from app.agents.chat_agent import ChatAgent  # noqa: E402
from app.db.models import ChatMessage, ChatSession, User  # noqa: E402
from app.engine.governance.context_manager import ContextManager  # noqa: E402
from app.engine.reactor.session import ReactorSession  # noqa: E402
from app.services import chat_session, side_session  # noqa: E402


@pytest.fixture
async def session_db(monkeypatch):
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        for table in (User.__table__, ChatSession.__table__, ChatMessage.__table__):
            await conn.run_sync(table.create, checkfirst=True)

    sf = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(chat_session, "AsyncSessionLocal", sf)
    yield sf
    await engine.dispose()


async def _seed(sf, n: int = 250, system: int = 0) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    async with sf() as db:
        db.add(User(id="u1", nickname="tester"))
        await db.flush()
        db.add(ChatSession(id="s1", user_id="u1", title="test"))
        await db.flush()
        for i in range(n):
            db.add(
                ChatMessage(
                    id=f"MSG{i:023d}",
                    session_id="s1",
                    role="user" if i % 2 == 0 else "assistant",
                    content=f"m{i}",
                    created_at=now,
                )
            )
        for i in range(system):
            db.add(
                ChatMessage(
                    id=f"SYS{i:023d}",
                    session_id="s1",
                    role="system",
                    content=f"sys{i}",
                    created_at=now,
                )
            )
        await db.commit()


async def test_list_messages_returns_latest_not_oldest(session_db):
    await _seed(session_db, 250)

    rows = await chat_session.list_messages("s1", limit=200)

    assert len(rows) == 200
    assert rows[0]["content"] == "m50"
    assert rows[-1]["content"] == "m249"


async def test_list_messages_after_cursor_and_role(session_db):
    await _seed(session_db, 10)

    rows = await chat_session.list_messages(
        "s1", limit=3, after_id="MSG00000000000000000000005"
    )
    assert [r["content"] for r in rows] == ["m7", "m8", "m9"]

    only_user = await chat_session.list_messages("s1", role="user")
    assert [r["content"] for r in only_user] == ["m0", "m2", "m4", "m6", "m8"]


async def test_list_messages_excludes_system_by_default(session_db):
    await _seed(session_db, 4, system=1)

    rows = await chat_session.list_messages("s1")
    assert all(r["role"] != "system" for r in rows)

    all_rows = await chat_session.list_messages("s1", include_system=True)
    assert any(r["role"] == "system" for r in all_rows)


async def test_list_messages_oldest_first_mode(session_db):
    await _seed(session_db, 10)

    rows = await chat_session.list_messages("s1", limit=3, latest=False)
    assert [r["content"] for r in rows] == ["m0", "m1", "m2"]

    rows_after = await chat_session.list_messages(
        "s1", limit=3, after_id="MSG00000000000000000000005", latest=False
    )
    assert [r["content"] for r in rows_after] == ["m6", "m7", "m8"]


async def test_count_messages_uses_sql_count(session_db):
    await _seed(session_db, 250, system=5)

    assert await chat_session.count_messages("s1") == 250


async def test_add_message_list_roundtrip(session_db):
    """pytest-native 覆盖 test_chat_session_db.py 里的 CRUD 脚本行为。"""
    created = await chat_session.create_session("u1", "roundtrip")
    sid = created["id"]

    await chat_session.add_message(sid, "user", "hello")
    await chat_session.add_message(sid, "assistant", "hi", agent_meta={"source": "test"})

    rows = await chat_session.list_messages(sid)
    assert {(r["role"], r["content"]) for r in rows} == {
        ("user", "hello"),
        ("assistant", "hi"),
    }
    assert await chat_session.count_messages(sid) == 2


# ============================================================
# Task 2: 摘要游标 / 摘要替换旧历史
# ============================================================


async def test_summary_cursor_roundtrip(session_db):
    await _seed(session_db, 10)

    await chat_session.save_session_summary(
        "s1",
        "摘要内容",
        10,
        summarized_until_id="MSG00000000000000000000009",
    )

    assert await chat_session.get_session_summary("s1") == "摘要内容"
    meta = await chat_session.get_session_summary_meta("s1")
    assert meta["summarized_until_id"] == "MSG00000000000000000000009"


class _FinalLLM:
    model_name = "mock-chat"

    async def chat(self, messages, response_format=None):
        return {
            "content": '{"thought": "done", "final": true, "output": {"_message": "ok"}}',
            "reasoning_content": None,
            "token_usage": 1,
        }


class _CapturingSession:
    def __init__(self):
        self.llm = _FinalLLM()
        self.system_prompt = "SYS"
        self.auto_approve = True
        self.side_session_id = None
        self.last_cm = None
        self.last_context = None

    async def run(self, message, context=None, context_manager=None, **kwargs):
        self.last_cm = context_manager
        self.last_context = dict(context or {})
        return {"_message": "ok"}


class _FakeRegistry:
    def __init__(self, session):
        self._session = session

    def build_session(self, agent_id, workflow_id=None, creation_type=None, auto_approve=True):
        return self._session


async def test_agent_history_starts_after_summary_cursor(monkeypatch):
    captured: dict = {}
    cursor = "MSG00000000000000000000005"

    async def fake_list_messages(
        session_id,
        limit=200,
        after_id=None,
        role=None,
        include_system=False,
    ):
        captured["session_id"] = session_id
        captured["after_id"] = after_id
        captured["include_system"] = include_system
        return [
            {"id": "MSG00000000000000000000006", "role": "user", "content": "m6"},
            {"id": "MSG00000000000000000000007", "role": "assistant", "content": "m7"},
            {"id": "MSG00000000000000000000008", "role": "user", "content": "m8"},
            {"id": "MSG00000000000000000000009", "role": "assistant", "content": "m9"},
        ]

    async def fake_summary(session_id):
        return "OLD SUMMARY"

    async def fake_summary_meta(session_id, db=None):
        return {"summarized_count": 6, "summarized_until_id": cursor}

    async def fake_creative_state(session_id):
        return None

    async def fake_get_snapshot(sid):
        return None

    async def fake_last_sid(session_id):
        return None

    async def fake_update_state(session_id, snap):
        return None

    monkeypatch.setattr(chat_session, "list_messages", fake_list_messages)
    monkeypatch.setattr(chat_session, "get_session_summary", fake_summary)
    monkeypatch.setattr(chat_session, "get_session_summary_meta", fake_summary_meta)
    monkeypatch.setattr(chat_session, "get_creative_state", fake_creative_state)
    monkeypatch.setattr(chat_session, "get_last_session_id", fake_last_sid)
    monkeypatch.setattr(chat_session, "update_creative_state", fake_update_state)
    monkeypatch.setattr(side_session, "get_snapshot", fake_get_snapshot)

    session = _CapturingSession()
    agent = ChatAgent(registry=_FakeRegistry(session), llm=_FinalLLM())
    await agent.process("new message", "s1", "u1", db=object())

    assert captured["after_id"] == cursor
    assert captured["include_system"] is False
    items = [(i.role, i.content) for i in session.last_cm.history._items]
    assert ("system", "[早期对话摘要]\nOLD SUMMARY\n[摘要结束]") in items
    assert ("user", "m6") in items
    assert ("user", "m0") not in items
    prompt = session.last_cm.for_prompt()
    assert sum(1 for m in prompt if "OLD SUMMARY" in m["content"]) == 1


class _CapturingSummaryLLM:
    def __init__(self, summary: str):
        self.summary = summary
        self.last_messages: list[dict] | None = None

    async def chat(self, messages, response_format=None):
        self.last_messages = messages
        return {"content": self.summary, "reasoning_content": None, "token_usage": 1}


class _SummaryRegistry:
    def __init__(self, llm):
        self.llm = llm

    def build_session(self, agent_id, **kwargs):
        llm = self.llm

        class _Session:
            pass

        session = _Session()
        session.llm = llm
        return session


class _AllowCircuit:
    def allow_request(self) -> bool:
        return True


def _patch_summary_llm(monkeypatch, llm):
    import app.agents.registry as agent_registry_mod
    import app.engine.governance.llm_circuit as llm_circuit_mod

    monkeypatch.setattr(agent_registry_mod, "AgentRegistry", lambda: _SummaryRegistry(llm))
    monkeypatch.setattr(llm_circuit_mod, "get_llm_circuit", lambda: _AllowCircuit())


async def test_summary_incremental_reads_earliest_chunk(session_db, monkeypatch):
    await _seed(session_db, 250)
    async with session_db() as db:
        m0 = await db.get(ChatMessage, "MSG00000000000000000000000")
        m0.content = "关键决策：做一期手冲咖啡视频"
        await db.commit()

    summary_text = "更新后的摘要：用户要做一期手冲咖啡视频，保留核心决策与修改指令。"
    llm = _CapturingSummaryLLM(summary_text)
    _patch_summary_llm(monkeypatch, llm)

    from app.api.routers.chat_agent import _generate_session_summary

    result = await _generate_session_summary("s1", recent_limit=4)

    assert result is not None
    summary, until_id, summarized_count = result
    assert summary == summary_text
    # 增量摘要必须从最早未摘要的消息开始，而不是最近 200 条。
    assert until_id == "MSG00000000000000000000095"
    assert summarized_count == 96
    prompt_text = "\n".join(m["content"] for m in llm.last_messages or [])
    assert "关键决策：做一期手冲咖啡视频" in prompt_text


async def test_summary_incremental_merges_previous_summary(session_db, monkeypatch):
    await _seed(session_db, 20)
    await chat_session.save_session_summary(
        "s1",
        "旧摘要：用户在做咖啡系列",
        10,
        summarized_until_id="MSG00000000000000000000009",
    )

    summary_text = "合并后的摘要：用户在做咖啡系列，保留旧摘要与新增决策。"
    llm = _CapturingSummaryLLM(summary_text)
    _patch_summary_llm(monkeypatch, llm)

    from app.api.routers.chat_agent import _generate_session_summary

    result = await _generate_session_summary("s1", recent_limit=4)

    assert result is not None
    summary, until_id, summarized_count = result
    assert summary == summary_text
    assert until_id == "MSG00000000000000000000015"
    assert summarized_count == 16  # 旧摘要覆盖 10 条 + 新增 6 条
    prompt_text = "\n".join(m["content"] for m in llm.last_messages or [])
    assert "旧摘要：用户在做咖啡系列" in prompt_text
    assert "m10" in prompt_text
    assert "m9" not in prompt_text


# ============================================================
# Task 3: 单轮截断 token 阈值 + 任务锚点
# ============================================================


def test_truncation_pins_task_anchor():
    session = ReactorSession(llm=None, primitives=[], skills=[], system_prompt="SYS")
    session._task_anchor = "原始任务：做一期咖啡视频"
    messages = [{"role": "system", "content": "SYS"}]
    messages += [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"}
        for i in range(70)
    ]

    out = session._maybe_truncate_messages(messages)

    assert any(
        m["role"] == "system" and "本轮任务锚点" in m["content"] and "做一期咖啡视频" in m["content"]
        for m in out
    )
    assert len([m for m in out if m["role"] != "system"]) <= 59


def test_truncation_triggers_on_token_budget():
    session = ReactorSession(llm=None, primitives=[], skills=[], system_prompt="SYS")
    session._task_anchor = "任务"
    messages = [{"role": "system", "content": "SYS"}]
    messages += [{"role": "user", "content": "x" * 10_000} for _ in range(30)]

    out = session._maybe_truncate_messages(messages)

    assert len(out) < len(messages)
    assert any("本轮任务锚点" in m["content"] for m in out)


def test_token_estimate_counts_cjk():
    from app.engine.reactor.session import _estimate_tokens

    assert _estimate_tokens("中" * 100) == 100
    assert _estimate_tokens("a" * 400) == 100
    assert _estimate_tokens("") == 0


def test_truncation_triggers_on_chinese_token_budget():
    session = ReactorSession(llm=None, primitives=[], skills=[], system_prompt="SYS")
    session._task_anchor = "任务"
    messages = [{"role": "system", "content": "SYS"}]
    messages += [{"role": "user", "content": "中" * 10_000} for _ in range(6)]

    out = session._maybe_truncate_messages(messages)

    assert len(out) < len(messages)


def test_truncation_keeps_single_anchor_across_repeated_calls():
    session = ReactorSession(llm=None, primitives=[], skills=[], system_prompt="SYS")
    session._task_anchor = "原始任务"
    messages = [{"role": "system", "content": "SYS"}]

    for i in range(80):
        messages.append({"role": "user", "content": f"m{i}"})
        messages = session._maybe_truncate_messages(messages)

    anchors = [
        m
        for m in messages
        if m["role"] == "system" and "[本轮任务锚点]" in m["content"]
    ]
    assert len(anchors) == 1
    assert len([m for m in messages if m["role"] != "system"]) >= 55


# ============================================================
# Task 4: 侧会话 system prompt 不被覆盖
# ============================================================


async def test_reactor_preserves_preset_context_system_prompt():
    cm = ContextManager("s1")
    cm.set_system_prompt("SIDE PROMPT")
    cm.history.add_user_message("hi")
    session = ReactorSession(
        llm=_FinalLLM(), primitives=[], skills=[], system_prompt="DEFAULT"
    )

    await session.run("hi", context_manager=cm)

    assert cm.for_prompt()[0]["content"] == "SIDE PROMPT"


async def test_reactor_fills_empty_context_system_prompt():
    cm = ContextManager("s1")
    cm.history.add_user_message("hi")
    session = ReactorSession(
        llm=_FinalLLM(), primitives=[], skills=[], system_prompt="DEFAULT"
    )

    await session.run("hi", context_manager=cm)

    assert cm.for_prompt()[0]["content"] == "DEFAULT"


# ============================================================
# Task 5: SQLite 外键 / MySQL LONGTEXT
# ============================================================


async def test_sqlite_foreign_keys_pragma_enabled():
    from app.db.session import install_sqlite_pragmas

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
    )
    install_sqlite_pragmas(engine)
    async with engine.connect() as conn:
        assert (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1
    await engine.dispose()


async def test_sqlite_cascade_delete_removes_messages():
    from app.db.session import install_sqlite_pragmas

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
    )
    install_sqlite_pragmas(engine)
    async with engine.begin() as conn:
        for table in (User.__table__, ChatSession.__table__, ChatMessage.__table__):
            await conn.run_sync(table.create, checkfirst=True)

    sf = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with sf() as db:
        db.add(User(id="u1", nickname="tester"))
        await db.flush()
        db.add(ChatSession(id="s1", user_id="u1", title="test"))
        await db.flush()
        db.add(ChatMessage(id="MSG00000000000000000000001", session_id="s1", role="user", content="hi"))
        await db.commit()

        session = await db.get(ChatSession, "s1")
        await db.delete(session)
        await db.commit()

        count = await db.scalar(
            select(func.count())
            .select_from(ChatMessage)
            .where(ChatMessage.session_id == "s1")
        )
        assert count == 0

    await engine.dispose()


def test_chat_message_content_is_longtext_on_mysql():
    from sqlalchemy.dialects import mysql

    impl = ChatMessage.__table__.c.content.type.dialect_impl(mysql.dialect())
    assert isinstance(impl, mysql.LONGTEXT)


def _load_migration_026():
    path = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "026_chat_message_session_created_index.py"
    )
    spec = importlib.util.spec_from_file_location("migration_026", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_migration_026_revision_id_and_index_roundtrip():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = _load_migration_026()
    # alembic_version.version_num is VARCHAR(32) by default.
    assert len(migration.revision) <= 32

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE chat_messages ("
            "id VARCHAR(26) PRIMARY KEY, session_id VARCHAR(26), "
            "created_at DATETIME, role VARCHAR(20), content TEXT)"
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()
        indexes = {i["name"] for i in sa_inspect(conn).get_indexes("chat_messages")}
        assert "ix_chat_messages_session_created" in indexes

        with Operations.context(ctx):
            migration.downgrade()
        indexes = {i["name"] for i in sa_inspect(conn).get_indexes("chat_messages")}
        assert "ix_chat_messages_session_created" not in indexes
    engine.dispose()
