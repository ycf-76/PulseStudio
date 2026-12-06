# 会话存储止损修复 · 设计

**日期：** 2026-12-06
**状态：** 已选定 A 路线（最小修复现有链路）
**范围：** PulseStudio backend 会话历史读取、摘要注入、单轮截断、侧会话上下文、DB 兼容性

## 背景与问题

PulseStudio 的创作会话通常是“一个作品持续多轮”，视频/口播任务单轮 20–40 步。当前实现存在：

1. `chat_session.list_messages()` 升序取 `limit=200`，拿到的是**最早** 200 条；长会话丢最近上下文。
2. 摘要与全量历史同时注入，且摘要还通过 `extra_system_prompt` 再注入一次；摘要没有替换旧消息。
3. 单轮超过 60 条按条数硬截断，会丢掉原始用户任务，且无提示。
4. 侧会话的 system prompt 被 `ReactorSession.run()` 覆盖，主任务快照背景丢失。
5. `count_messages()` 全量拉行；排序缺少 `id` tie-break；缺 `(session_id, created_at, id)` 索引。
6. MySQL 下 `ChatMessage.content` 是 `Text`（64KB）；SQLite 默认不启用外键级联。

## Goals

- 每轮加载**最近** N 条消息，并按 `(created_at, id)` 稳定排序。
- 摘要通过 `summarized_until_id` 游标**替换**已摘要历史，只注入一次。
- 单轮截断同时受条数与 token 估算约束，并钉住本轮任务锚点。
- 侧会话保留调用方预设的 system prompt。
- 补齐索引、SQLite 外键、MySQL LONGTEXT。
- 所有改动有 pytest 覆盖，不新增依赖。

## Non-goals

- 不引入事件溯源 / ThreadStore 主链路 / 向量记忆。
- 不做完整 LLM compaction 接线与 TokenBudget 重构（留待后续）。
- 不做会话归档、保留策略、并发锁、turn trace 全量落库（Phase 3）。
- 不改前端交互；只保证 API 兼容。

## Approaches

- **A. 最小修复现有链路（选定）**：DB 仍是唯一真相源，修历史投影、摘要替换、截断与索引。风险低，直接解决长会话失忆与 token 膨胀。
- **B. 会话事件日志**：append-only 事件 + 快照，支持回滚/审计。工作量大，当前不急。
- **C. 向量检索记忆**：不适合需要精确决策的创作会话。

## Key Decisions

1. `list_messages(session_id, limit=200, after_id=None, role=None, include_system=False)`：倒序取最新 N 条再反转；默认排除 system 行；`after_id` 使用 ULID 字典序游标。
2. 摘要元数据写 `summarized_until_id`；`_agentic_loop` 只加载游标之后的消息，摘要作为唯一 system 摘要注入。
3. 移除 router 中 `extra_system_prompt` 的摘要拼接，保留作品/微信等其它提示。
4. 截断保留 system + 本轮任务锚点 + 尾部消息；触发条件为条数 > 60 或非 system token 估算 > 48k。
5. `ReactorSession.run()` 只在 ContextManager 未预设 system prompt 时才覆盖。
6. SQLite 连接安装 `PRAGMA foreign_keys=ON`；`ChatMessage.content` 在 MySQL 使用 LONGTEXT。
7. 事务性 system 注入（work_context 等）暂时保留落库，但默认不进入 LLM 历史视图。

## Impact

- 长会话：最近上下文不再丢失；摘要不再双份注入。
- 成本：每轮 prompt 减少“摘要 + 全量旧消息”的重复部分。
- 稳定性：同秒写入顺序稳定；SQLite 删除会话不再留孤儿消息。
- 兼容性：`list_messages` 参数均为可选；前端现有调用不变。

## Phase 3（治理与可恢复）

**目标**
- 同一会话同一时刻只处理一个回合（防并发写乱序/creative_state 覆盖）。
- 每轮把“工具名 + 成败 + 短摘要”作为紧凑 trace 落进 assistant 消息的 `agent_meta`，并在下一轮以 system 消息注入，弥补跨轮工具轨迹丢失。
- 定期清理过期 `loop_state` 磁盘文件，避免暂停态永久堆积。

**非目标**
- 不删除/归档用户历史会话（需要产品策略与导出方案，留待后续）。
- 不引入事件溯源 / ThreadStore 主链路。
- 不在本机无 PostgreSQL 实例的情况下声称完成 PG 迁移验证。

**决策**
- 会话锁：进程内 `set` 做单进程互斥 + Redis `SET NX EX 900` 做多进程互斥；释放时 token 比对删除，Redis 不可用降级为进程内锁。
- turn trace：最多 20 步、每步 8 个工具调用、摘要 160 字；下一轮只注入最近 5 步/每步 4 个调用。
- loop_state：启动时清理一次 + APScheduler 每小时清理一次；TTL 复用 `REACTOR_STATE_TTL`（默认 3600s）。
- 保留 Phase 1/2 的“不做破坏性归档”边界。
