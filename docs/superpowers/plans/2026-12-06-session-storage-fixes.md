# 会话存储止损修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修好 PulseStudio 长会话的上下文读取、摘要替换、单轮截断与侧会话上下文，让最近历史不再丢失、摘要不再重复烧 token。

**Architecture:** 保持 `chat_sessions` / `chat_messages` 为唯一真相源；每轮只投影“摘要 + 游标之后的消息 + WorldState”；截断改为条数 + token 双阈值并钉住任务锚点；补齐索引与 DB 兼容性。

**Tech Stack:** Python 3.10+ / FastAPI / SQLAlchemy async / pytest / SQLite（测试）/ MySQL·PostgreSQL（生产）

**Spec:** `docs/superpowers/specs/2026-12-06-session-storage-design.md`

## Global Constraints

- 不新增第三方依赖。
- `list_messages` 新参数全部可选，保持现有调用兼容。
- 默认排除 `role=system` 的消息进入 LLM 历史视图。
- 所有时间排序必须带 `id` tie-break。
- 不提交 git（用户未要求）。
- 测试用 pytest，`asyncio_mode = auto`。

## Review Focus

- 同一秒写入的 user/assistant 消息必须稳定按插入顺序返回。
- 长会话（>200 条）必须返回最近 200 条，而不是最早 200 条。
- 有摘要游标时，摘要覆盖的旧消息不得再次进入 prompt。
- 单轮超过 60 条或 token 超预算时，原始任务锚点必须仍在 prompt 里。
- 侧会话调用方预设的 system prompt 不得被 `run()` 覆盖。

---

### Task 1: 历史读取改为最新 N 条 + 稳定排序 + SQL count

**Files:**
- Modify: `backend/app/services/chat_session.py:368-419, 475-483`
- Modify: `backend/app/api/routers/chat_session.py:77-84`
- Modify: `backend/app/db/models.py:526-527`
- Create: `backend/alembic/versions/026_chat_message_session_created_index.py`
- Test: `backend/tests/test_session_storage_fixes.py`

**Interfaces:**
- Produces:
  - `list_messages(session_id: str, limit: int = 200, after_id: str | None = None, role: str | None = None, include_system: bool = False, latest: bool = True) -> list[dict[str, Any]]`
  - `count_messages(session_id: str) -> int`（SQL COUNT，仍只统计 user/assistant）
- Consumes: `ChatMessage.id` 为 26 字符 ULID，可按字典序比较。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_session_storage_fixes.py` 建隔离 SQLite 测试（monkeypatch `chat_session.AsyncSessionLocal`），至少包含：

```python
async def test_list_messages_returns_latest_not_oldest(session_db):
    # 250 条同 created_at、id 为 MSG000...000 ~ MSG000...249
    rows = await chat_session.list_messages("s1", limit=200)
    assert len(rows) == 200
    assert rows[0]["content"] == "m50"
    assert rows[-1]["content"] == "m249"

async def test_list_messages_after_cursor_and_role(session_db):
    rows = await chat_session.list_messages("s1", limit=3, after_id="MSG00000000000000000000005")
    assert [r["content"] for r in rows] == ["m7", "m8", "m9"]
    only_assistant = await chat_session.list_messages("s1", role="assistant")
    assert all(r["role"] == "assistant" for r in only_assistant)

async def test_list_messages_excludes_system_by_default(session_db):
    rows = await chat_session.list_messages("s1")
    assert all(r["role"] != "system" for r in rows)
    rows_all = await chat_session.list_messages("s1", include_system=True)
    assert any(r["role"] == "system" for r in rows_all)

async def test_count_messages_uses_sql_count(session_db):
    assert await chat_session.count_messages("s1") == 250
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -v`
Expected: FAIL（`list_messages` 返回最早 200 条 / 参数不存在）

- [ ] **Step 3: 实现**

`chat_session.list_messages` 改为：

```python
stmt = select(ChatMessage).where(ChatMessage.session_id == session_id)
if role:
    stmt = stmt.where(ChatMessage.role == role)
elif not include_system:
    stmt = stmt.where(ChatMessage.role != "system")
if after_id:
    stmt = stmt.where(ChatMessage.id > after_id)
stmt = stmt.order_by(desc(ChatMessage.created_at), desc(ChatMessage.id)).limit(limit)
rows = list((await db.scalars(stmt)).all())
rows.reverse()
```

`count_messages` 改为 `select(func.count()).select_from(ChatMessage).where(...)`。

`get_last_session_id` / `get_recent_messages` / `mark_*` 的 `order_by` 补 `desc(ChatMessage.id)` 或 `ChatMessage.id` tie-break。

`chat_session.py` router 的 `GET /{session_id}/messages` 增加 `limit: int = 200`、`role: str | None = None`、`after_id: str | None = None`、`include_system: bool = False` 并透传；`limit` 限制在 1–500。

`ChatMessage.__table_args__` 增加：

```python
Index("ix_chat_messages_session_created", "session_id", "created_at", "id")
```

新增迁移 `026_chat_message_session_created_index.py`，`revision = "026_chat_msg_session_idx"`（必须 ≤32 字符，`alembic_version.version_num` 默认 VARCHAR(32)），`down_revision = "025_obsidian_tables"`；`upgrade()` 检查索引不存在后 `op.create_index(...)`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -v`
Expected: PASS

---

### Task 2: 摘要游标 + 摘要替换旧历史 + 去掉重复注入

**Files:**
- Modify: `backend/app/services/chat_session.py:523-565`
- Modify: `backend/app/agents/chat_agent.py:450-462`
- Modify: `backend/app/api/routers/chat_agent.py:600-670, 863-920`
- Test: `backend/tests/test_session_storage_fixes.py`

**Interfaces:**
- `save_session_summary(session_id, summary_text, summarized_count, summarized_until_id: str | None = None) -> None`
- `_generate_session_summary(...) -> tuple[str, str, int] | None`（返回 `(summary, until_id, summarized_count)`）
- 摘要从 `after_id=cursor` 之后最早的 100 条开始，并把旧摘要一起交给 LLM 合并；这样 >200 条会话也能逐轮把早期历史摘要完。
- `list_messages(..., after_id=cursor, latest=False)` 来自 Task 1。

- [ ] **Step 1: 写失败测试**

```python
async def test_summary_cursor_roundtrip(session_db):
    await chat_session.save_session_summary("s1", "摘要", 10, summarized_until_id="MSG00000000000000000000009")
    meta = await chat_session.get_session_summary_meta("s1")
    assert meta["summarized_until_id"] == "MSG00000000000000000000009"

async def test_agent_history_starts_after_summary_cursor(monkeypatch):
    # fake list_messages 断言收到 after_id=游标；
    # fake get_session_summary 返回 "OLD SUMMARY"；
    # fake get_session_summary_meta 返回 {"summarized_until_id": "MSG...005"}
    # 断言 ContextManager.history 只有摘要 + m6..m9，没有 m0..m5
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k "summary or cursor" -v`
Expected: FAIL

- [ ] **Step 3: 实现**

`save_session_summary` 的 `agent_meta` 同时写 `summarized_count` 与 `summarized_until_id`。

`routers/chat_agent.py::_generate_session_summary` 在生成摘要后返回 `(summary, old_msgs[-1]["id"])`；调用处解包并传入 `summarized_until_id`。

`agents/chat_agent.py::_agentic_loop`：

```python
summary_meta = await chat_session.get_session_summary_meta(session_id)
_cursor = (summary_meta or {}).get("summarized_until_id")
if isinstance(_cursor, str) and _cursor:
    all_messages = await chat_session.list_messages(session_id, limit=200, after_id=_cursor)
else:
    all_messages = await chat_session.list_messages(session_id, limit=200)
```

保留 `_cm.history.add_system_message("[早期对话摘要]...")`，删除 router 中把摘要拼进 `_extra_prompt` 的代码（`routers/chat_agent.py:917-920`），作品/微信提示保留。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k "summary or cursor" -v`
Expected: PASS

---

### Task 3: 单轮截断改 token 感知 + 钉住任务锚点

**Files:**
- Modify: `backend/app/engine/reactor/session.py:70, 218-311, 2878-2914`
- Test: `backend/tests/test_session_storage_fixes.py`

**Interfaces:**
- `_maybe_truncate_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]`
- 新常量：`_MESSAGES_MAX_TOKENS = 48_000`

- [ ] **Step 1: 写失败测试**

```python
def test_truncation_pins_task_anchor():
    session = ReactorSession(llm=None, primitives=[], skills=[], system_prompt="SYS")
    session._task_anchor = "原始任务：做一期咖啡视频"
    messages = [{"role": "system", "content": "SYS"}]
    messages += [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(70)]
    out = session._maybe_truncate_messages(messages)
    assert any(m["role"] == "system" and "本轮任务锚点" in m["content"] for m in out)
    assert any("原始任务：做一期咖啡视频" in m["content"] for m in out)
    assert len([m for m in out if m["role"] != "system"]) <= 59

def test_truncation_triggers_on_token_budget():
    session = ReactorSession(llm=None, primitives=[], skills=[], system_prompt="SYS")
    session._task_anchor = "任务"
    messages = [{"role": "system", "content": "SYS"}]
    messages += [{"role": "user", "content": "x" * 10_000} for _ in range(30)]
    out = session._maybe_truncate_messages(messages)
    assert len(out) < len(messages)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k truncation -v`
Expected: FAIL（无锚点 / token 不触发）

- [ ] **Step 3: 实现**

`ReactorSession.run()` 在 messages 解析完成后设置：

```python
self._task_anchor = (user_intent or "").strip()
if not self._task_anchor and seed_messages:
    for m in reversed(seed_messages):
        c = str(m.get("content") or "")
        if m.get("role") == "user" and not c.startswith(("[observation]", "[system]")):
            self._task_anchor = c.strip()
            break
```

`_maybe_truncate_messages` 改为：

```python
non_system = [m for m in messages if m.get("role") != "system"]
est_tokens = sum(len(str(m.get("content") or "")) // 4 for m in non_system)
if len(messages) <= _MESSAGES_MAX_LEN and est_tokens <= _MESSAGES_MAX_TOKENS:
    return messages
system_msgs = [m for m in messages if m.get("role") == "system"]
keep = max(1, _MESSAGES_MAX_LEN - len(system_msgs) - 1)
tail = non_system[-keep:]
if tail and tail[0].get("role") == "user" and str(tail[0].get("content", "")).startswith("[observation]"):
    tail = tail[1:]
result = list(system_msgs)
anchor = getattr(self, "_task_anchor", "")
if anchor and not any(anchor in str(m.get("content") or "") for m in tail):
    result.append({"role": "system", "content": f"[本轮任务锚点]\n{anchor}"})
result.extend(tail)
return result
```

日志同时记录触发原因（条数 / token）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k truncation -v`
Expected: PASS

---

### Task 4: 侧会话 system prompt 不被覆盖

**Files:**
- Modify: `backend/app/engine/governance/context_manager.py`
- Modify: `backend/app/engine/reactor/session.py:260-268`
- Test: `backend/tests/test_session_storage_fixes.py`

**Interfaces:**
- `ContextManager.system_prompt` property（getter）

- [ ] **Step 1: 写失败测试**

```python
async def test_reactor_preserves_preset_context_system_prompt():
    cm = ContextManager("s1")
    cm.set_system_prompt("SIDE PROMPT")
    cm.history.add_user_message("hi")
    session = ReactorSession(llm=_FinalLLM(), primitives=[], skills=[], system_prompt="DEFAULT")
    await session.run("hi", context_manager=cm)
    assert cm.for_prompt()[0]["content"] == "SIDE PROMPT"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k "preset_context" -v`
Expected: FAIL（返回 DEFAULT）

- [ ] **Step 3: 实现**

`ContextManager` 增加：

```python
@property
def system_prompt(self) -> str:
    return self._system_prompt
```

`ReactorSession.run()` 的 context_manager 分支改为：

```python
if not context_manager.system_prompt:
    context_manager.set_system_prompt(self.system_prompt)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k "preset_context" -v`
Expected: PASS

---

### Task 5: DB 兼容性（SQLite 外键 + MySQL LONGTEXT）

**Files:**
- Modify: `backend/app/db/session.py:29-34`
- Modify: `backend/app/db/models.py:534`
- Modify: `backend/alembic/versions/026_chat_message_session_created_index.py`
- Test: `backend/tests/test_session_storage_fixes.py`

- [ ] **Step 1: 写失败测试**

```python
async def test_sqlite_foreign_keys_pragma_enabled():
    engine = create_async_engine("sqlite+aiosqlite://", connect_args={"check_same_thread": False})
    install_sqlite_pragmas(engine)
    async with engine.connect() as conn:
        assert (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1
    await engine.dispose()

def test_chat_message_content_is_longtext_on_mysql():
    from sqlalchemy.dialects import mysql
    impl = ChatMessage.__table__.c.content.type.dialect_impl(mysql.dialect())
    assert isinstance(impl, mysql.LONGTEXT)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k "foreign or longtext" -v`
Expected: FAIL

- [ ] **Step 3: 实现**

`db/session.py` 提取：

```python
def install_sqlite_pragmas(engine) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
```

仅当 `is_sqlite` 时调用。

`ChatMessage.content` 改为：

```python
mapped_column(Text().with_variant(LONGTEXT(), "mysql"), nullable=False, default="")
```

迁移在 MySQL 方言下执行 `op.alter_column("chat_messages", "content", type_=mysql.LONGTEXT())`；其它方言跳过。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -k "foreign or longtext" -v`
Expected: PASS

---

### Task 6: 回归验证

- [ ] **Step 1: 运行新增测试**

Run: `cd backend && pytest tests/test_session_storage_fixes.py -v`

- [ ] **Step 2: 运行受影响既有测试**

Run:
```bash
cd backend
pytest tests/test_chat_agent.py tests/test_side_session_context.py tests/test_context_manager_system.py tests/test_context_compact.py -v
# test_chat_session_db.py 是脚本，不是 pytest 用例；直接运行：
python tests/test_chat_session_db.py
```

- [ ] **Step 3: 静态检查**

Run: `cd backend && ruff check app/services/chat_session.py app/agents/chat_agent.py app/api/routers/chat_agent.py app/api/routers/chat_session.py app/engine/reactor/session.py app/engine/governance/context_manager.py app/db/session.py app/db/models.py`
Expected: 无新增错误。
