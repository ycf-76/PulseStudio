# 会话存储 Phase 3（治理与可恢复）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给会话加回合级互斥、跨轮紧凑工具轨迹、loop_state 定期清理，补齐 Phase 1/2 之后的治理缺口。

**Architecture:** Redis + 进程内集合做会话锁；assistant 消息的 `agent_meta._server_trace` 存紧凑工具轨迹并在下一轮注入；启动 + 每小时清理过期 loop_state 文件。公开 `POST /messages` 会剥离 `_` 前缀等服务端保留字段。

**Tech Stack:** Python 3.10+ / FastAPI / Redis / APScheduler / pytest

**Spec:** `docs/superpowers/specs/2026-12-06-session-storage-design.md`（Phase 3 小节）

## Global Constraints

- 不新增第三方依赖。
- 不删除/归档用户历史会话。
- Redis 不可用时降级为进程内锁，不阻断对话。
- 不提交 git（用户未要求）。

## Review Focus

- 同会话并发请求第二个必须 409，不能同时写消息/creative_state。
- 锁释放必须只删自己的 token，不能误删别的进程的锁。
- turn trace 必须有上限，不能把 agent_meta 撑爆。
- 下一轮注入的 trace 只能是紧凑摘要，不能重新引入原始 observation。
- loop_state 清理只能删 `loop_*` 且超过 TTL 的文件。

---

### Task 1: 会话回合锁

**Files:**
- Create: `backend/app/services/session_lock.py`
- Modify: `backend/app/api/routers/chat_agent.py`（`_run_with_session_lock` + `/agent` 包装器）
- Test: `backend/tests/test_session_phase3.py`

**Interfaces:**
- `SessionTurnLock(session_id: str, ttl: int = 900)`
  - `async acquire() -> bool`
  - `async release() -> None`
- `_run_with_session_lock(session_id: str | None, fn) -> Any`（拿不到锁抛 409；覆盖整个实现）

- [ ] **Step 1: 写失败测试**

```python
async def test_session_lock_blocks_second_acquire():
    lock = SessionTurnLock("lock-test-1")
    assert await lock.acquire() is True
    assert await SessionTurnLock("lock-test-1").acquire() is False
    await lock.release()
    assert await SessionTurnLock("lock-test-1").acquire() is True
```

再加一个 guard 测试：持锁时 `gen.__anext__()` 抛 409；正常路径 `aclose()` 后能再次 acquire。

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && pytest tests/test_session_phase3.py -k lock -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现**

`session_lock.py`：模块级 `_ACTIVE: set[str]`；`acquire()` 先做无 await 的集合占位，失败返回 False；Redis 可用时 `SET NX EX ttl`，失败则回滚集合并返回 False；Redis 异常只告警并保留进程内锁。`release()` 先 `_ACTIVE.discard`，Redis 可用时仅当 value == token 才 delete。

`chat_agent.py` 增加：

```python
async def _run_with_session_lock(session_id: str | None, fn):
    if not session_id:
        return await fn()
    lock = SessionTurnLock(session_id)
    if not await lock.acquire():
        raise HTTPException(status_code=409, detail="会话正在处理中，请等待上一轮完成")
    try:
        return await fn()
    finally:
        await lock.release()
```

原 `/agent` 函数改名为 `_agent_chat_impl`，新增同名 `agent_chat` 端点包装器调用 `_run_with_session_lock(request.session_id, lambda: _agent_chat_impl(...))`。这样避免 FastAPI 依赖再声明一个 `AgentChatRequest` 而破坏请求体。

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && pytest tests/test_session_phase3.py -k lock -v`
Expected: PASS

---

### Task 2: 紧凑 turn trace 落库 + 下一轮注入

**Files:**
- Modify: `backend/app/api/routers/chat_agent.py`（`_compact_turn_trace` + `agent_meta["_server_trace"]`）
- Modify: `backend/app/api/routers/chat_session.py`（公开 POST /messages 剥离 `_` 前缀等客户端可写的服务端字段）
- Modify: `backend/app/agents/chat_agent.py`（从上一轮 assistant 的 `agent_meta._server_trace` 注入 system 消息）
- Test: `backend/tests/test_session_phase3.py`

**Interfaces:**
- `_compact_turn_trace(output_data: dict | None) -> list[dict]`
  - 最多 20 步，每步最多 8 个调用，`summary` 截 160 字。
- 下一轮注入：最近 5 步、每步最多 4 个调用。

- [ ] **Step 1: 写失败测试**

```python
def test_compact_turn_trace_is_bounded():
    steps = [{"iteration": i, "tool_calls": [
        {"name": f"t{j}", "ok": j % 2 == 0, "summary": "x" * 300}
        for j in range(12)
    ]} for i in range(30)]
    trace = _compact_turn_trace({"steps": steps, "_steps": steps})
    assert len(trace) == 20
    assert all(len(s["tool_calls"]) == 8 for s in trace)
    assert all(len(c["summary"]) == 160 for s in trace for c in s["tool_calls"])
```

再加一个 agent 历史注入测试：`list_messages` 返回带 `agent_meta={"trace":[...]}` 的 assistant 消息，断言 `ContextManager.history` 出现 `[上一轮工具轨迹]` 且包含工具名/成败/摘要。

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && pytest tests/test_session_phase3.py -k trace -v`
Expected: FAIL（函数/注入不存在）

- [ ] **Step 3: 实现**

Router 的 `agent_meta` 增加：

```python
_trace = _compact_turn_trace(output_data)
if _trace:
    agent_meta["_server_trace"] = _trace
```

Agent 的 `_agentic_loop` 在 `for m in all_messages` 之后查找最后一条带 trace 的 assistant 消息，生成：

```python
[上一轮工具轨迹]
- tool_name ok=True: summary
```

调用 `_cm.history.add_system_message(...)`，只取最近 5 步/每步 4 个调用。

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && pytest tests/test_session_phase3.py -k trace -v`
Expected: PASS

---

### Task 3: loop_state 过期清理

**Files:**
- Modify: `backend/app/engine/reactor/loop_state.py`
- Modify: `backend/app/main.py`（启动清理 + APScheduler 每小时）
- Test: `backend/tests/test_session_phase3.py`

**Interfaces:**
- `cleanup_expired_loop_states(max_age_seconds: int | None = None) -> int`

- [ ] **Step 1: 写失败测试**

```python
def test_cleanup_expired_loop_states(tmp_path, monkeypatch):
    import os, time
    from app.engine.reactor import loop_state

    monkeypatch.setattr(loop_state, "_STATE_DIR", tmp_path)
    old = tmp_path / "loop_old"; old.write_text("{}")
    new = tmp_path / "loop_new"; new.write_text("{}")
    now = time.time()
    os.utime(old, (now - 7200, now - 7200))
    os.utime(new, (now, now))

    assert loop_state.cleanup_expired_loop_states(3600) == 1
    assert not old.exists()
    assert new.exists()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && pytest tests/test_session_phase3.py -k loop_state -v`
Expected: FAIL（函数不存在）

- [ ] **Step 3: 实现**

`cleanup_expired_loop_states` 遍历 `_STATE_DIR.glob("loop_*")`，删除 mtime 早于 `now - ttl` 的普通文件，返回删除数；忽略 `OSError`。

`main.py` 启动时调用一次并日志；`_scheduler_owned` 分支注册：

```python
scheduler.add_job(
    cleanup_expired_loop_states,
    IntervalTrigger(hours=1),
    id="loop_state_cleanup",
    replace_existing=True,
)
```

并在任务注册后调用 `app.services.scheduler_start.ensure_scheduler_started(_scheduler_owned)`；否则 job 只是注册在从未 `start()` 的 AsyncIOScheduler 上（`pool_startup()` 已被注释）。

- [ ] **Step 4: 运行确认通过**

Run: `cd backend && pytest tests/test_session_phase3.py -k loop_state -v`
Expected: PASS

---

### Task 4: 回归验证

- [ ] **Step 1: 新测试**

Run: `cd backend && pytest tests/test_session_phase3.py -v`

- [ ] **Step 2: 相关回归**

Run:
```bash
cd backend
pytest tests/test_session_storage_fixes.py tests/test_chat_agent.py tests/test_side_session_context.py tests/test_context_manager_system.py -q
```

- [ ] **Step 3: 静态检查**

Run: `cd backend && ruff check app/services/session_lock.py app/api/routers/chat_agent.py app/agents/chat_agent.py app/engine/reactor/loop_state.py app/main.py tests/test_session_phase3.py`
Expected: 无新增错误（既有 F401/F841 不计）。
