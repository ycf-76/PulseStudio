# 运营排期闭环设计（自用工作台 · 复用三层补执行器）

日期：2027-01-01 ｜ 状态：待确认（已过 builder-check，7 项裁定见文末）

## 意图

PulseStudio 定位为**自用工作台**，当前优先解决「运营排期闭环」：让用户在任务清单里写下的一句话意图，能真正走到「排期 → 到点执行 → 审核 → 发布 → 回执 → 数据回收 → 复盘」。

现状不是没有骨架，而是执行段被掏空：

- `TaskPlan → TaskItem → TaskRun` 三层模型、CRUD、LLM 拆解器、暂停/恢复/取消、每分钟 APScheduler 扫描、失败重试/连续失败自动暂停、飞书/SSE 通知都在（`app/db/models.py:731/777/814`、`app/services/task_plan.py`、`app/main.py:450-476`）。
- 执行是 stub：`_execute_item` 写死「workflow engine not available」并把条目翻回 pending；`_get_pipeline_definition_id` 返回 `None`；`sync_running_runs`、`handle_paused_workflows`、`recover_orphans` 全是 no-op。
- 内容日历没有权威数据源：`content-calendar-log.md` 提到的 `outputs/_schedule.json`、`/api/schedule`、Web 日历页均不存在；首页「今日排期」实际读的是 TaskPlan 明细。
- 发布逻辑分裂在 `api/routers/browser.py:470-575` 与 `api/routers/workflows.py:77-141` 两处（外加 `api/routers/douyin.py` 的抖音 CLI preview/confirm），都各自调 `publish_to_platform` + `register_publish_success`；对话里没有发布技能；发布回执只进 `PublishedContentPerformance`，不回写排期条目。
- 发布后的 T+7 回采与权重校准已有（`services/performance_collector.py`），但和排期没有接上。

本次只补这条运营主干，不新增通用工作流引擎。

## 方案取舍（已选定方案 A）

| 方案 | 说明 | 取舍 |
| --- | --- | --- |
| **方案 A · 复用三层补执行器（选定）** | 沿用 `TaskPlan/TaskItem/TaskRun` 作为排期主干，填实执行器；抽统一发布服务；新增 `/api/schedule` 聚合接口与日历页；排期相关空壳提示词技能收口 | 兑现任务清单页已写明的「一句话意图，逐日自动写图文并定时发布」；全部落在现有 `ChatAgent` / `CreativeArtifact` / 质量门 / `publisher` / PCP 原子上；工作量约 1.5–2 周 |
| 方案 B · 轻量提醒式 | 只做日历 + 到期提醒 + 一键跳去生成/发布 | 3–5 天、最稳，但闭环靠人肉，产品承诺要改文案 |
| 方案 C · 确定性流水线 | 绕过 ChatAgent，按 `文案 → 卡片方案 → 质量门 → 渲图 → 发布` 写死代码流水线 | 便宜可控，但和对话创作成为两套链路，视频/复杂需求覆盖差 |

选定 A 的理由：它兑现已有产品承诺、复用现有原子不引入新引擎；且 B 是 A 的退化档（`review_mode=manual` + `auto_publish=false` 即 B 的行为），不必二选一。

## 目标（v1 范围）

- **G1 排期执行器**：`_execute_item` 真执行。支持两种内容来源：
  - `work`：条目直接排已有作品（`CreativeArtifact`）；
  - `generate`（默认）：到期用 `ChatAgent.process` 无头生成图文卡片草稿（与飞书/微信桥同一条调用路径），再进审核与发布。
  - 创建接口 `POST /api/task-plans` 的条目支持可选 `work_id` / `platform`；任务清单页创建表单可选择「自动生成 / 选已有作品」与目标平台。
- **G2 统一发布服务**：前端发布页、对话发布技能、排期执行三处共用同一个服务；发布结果统一落回执；发布成功后登记 PCP（`register_publish_success`）。
- **G3 内容日历**：新增 `GET /api/schedule` 聚合接口 + 前端 `/calendar` 页面（月视图 + 今日列表 + 待确认/失败入口）；首页「今日排期」改读同一接口。
- **G4 失败恢复**：重试、连续失败暂停、挂起确认、重启收敛（`recover_orphans` / `sync_running_runs`）从 stub 变真。
- **G5 回采接通**：发布回执写入 `TaskRun.detail`，发布成功登记 PCP，T+7 回采与权重校准链路自然接上。
- **G6 空壳技能收口**：与排期/发布相关的缺脚本提示词技能下线或改由真服务承载；新增对话可用的 `publish_work` 代码技能。

## 非目标

- 不做通用工作流引擎 / DAG 编排器。
- 不做评论互动（`xhs-comment-reply` 等）、团队协作、模板市场、桌面端。
- v1 不做活动/节日事件管理（日历只聚合排期条目与已发布记录，事件表留作后续扩展点）。
- v1 不做「到期自动生成视频」：generate 模式只承诺图文卡片链路；视频作品通过 `work` 模式人工排期。
- 不重写 `platform_publisher` 的各平台浏览器自动化选择器。
- 不改现有前端发布页的交互流程（内部改为调统一服务）。

## 反目标

- **不引入新表**：复用 `TaskPlan/TaskItem/TaskRun`、`CreativeArtifact`、`PublishedContentPerformance`；回执/审核结果不进新表，放 `task_runs.detail`（JSONB）。
- **不复制第二套内容生成流水线**：generate 模式必须走 `ChatAgent.process`，不另写一套「直接调技能」的并行生成器。
- **不破坏现有发布路径**：改造期间前端发布按钮、抖音 preview/confirm、对话创作行为保持可用。

## 约束

- `automation_enabled` 默认 `False`（`app/config.py:69-72`），平台自动化总开关关闭时 `/publish/submit` 等直接拒绝；排期执行在 `auto_publish=true` 但开关关闭时必须降级为「待确认」而不是失败。
- 真实发布依赖平台账号登录态（`PlatformAccount` + `storage_states`），执行前必须做账号预检，缺失时失败并暂停清单（复用现有 `_fail_item(pause_plan=True)` 语义）。
- `register_publish_success` 只在 `result["status"] == "submitted"` 时登记 PCP；`note_id` 优先取 `result["note_id"]`，否则从 `result["url"]` 解析，解析不到不造假（交给平台同步 spider 发现）。
- 扫描 job 每分钟跑一次（`main.py` 注册，`max_instances=1`、`coalesce=True`），批处理上限 5（`_SCAN_BATCH_LIMIT`），过期超 6 小时的条目跳过不补发（`_STALE_SKIP_HOURS`）。
- 数据库：启动时 `Base.metadata.create_all`（`main.py:187`）会自动建新表，但**已有表加列不会自动生效**；需要同时补 alembic 迁移（当前最新 `028_topic_pool_owner_isolation.py`）。SQLite 为默认库，单写者特性要求长耗时生成不要把扫描 job 的数据库会话长时间占住。
- 时区：`plan_time` 的 `HH:MM` 按 Asia/Shanghai（`_TZ_SH`）解释；数据库存 UTC。
- 对话无头调用参考 `capabilities/rpa/feishu_agent_bridge.py:588-600`：`ChatAgent().process(message, session_id, user_id, ..., db=AsyncSessionLocal())`。`ChatResult.status` 取值为 `agent_output`（成功）/ `awaiting_*` / `chat`（LLM 不可用降级）/ `blocked`。
- 产物落盘：`ReactorSession._persist_card_draft`（`engine/reactor/session.py:211-235`、`1335-1345`）用 run context 的 `user_id` + `chat_session_id` 调 `save_card_draft_artifact`；`ChatAgent` 把 `chat_session_id=session_id`、`user_id` 注入 run context（`agents/chat_agent.py:330-345`）。
- 卡片渲图可用 `app/cards/export.py`：`prepare_card_htmls(deck, user_id)` / `render_htmls_to_pngs(...)` / `render_png_pages(deck, user_id) -> list[bytes]`。

## 数据模型（最小变更）

只加两列，均为可空字段，走 alembic 迁移 `029_task_items_work_platform.py`（同时 `models.py` 更新）：

| 表.列 | 类型 | 含义 |
| --- | --- | --- |
| `task_items.work_id` | `VARCHAR(64) NULL` | 非空 = `work` 模式，指向已有产物（`artifact:ca_xxx`）；空 = `generate` 模式 |
| `task_items.platform` | `VARCHAR(32) NULL` | 单条平台覆盖；空时取 `plan_config["platform"]`，再空默认 `"xiaohongshu"` |

不改结构、复用现有字段/JSON 承载的约定：

- `task_items.workflow_id`：存本次执行的 agent 会话 id（`= item.id`，26 字符，正好落在 `String(26)` 内），用于关联 `ChatSession` 消息 / 产物 `source.session_id`。
- `task_runs.detail`（JSONB）承载单次执行的现场与回执，结构：
  ```json
  {
    "artifact_id": "ca_xxx",
    "draft": {"title": "...", "content": "...", "tags": ["..."]},
    "generation": {"status": "ok", "duration_ms": 12345, "session_id": "01..."},
    "quality": {"passed": true, "issues": []},
    "publish": {"status": "submitted|awaiting_manual|failed", "platform": "xiaohongshu",
                "url": "", "note_id": "", "message": "", "screenshot_base64": ""},
    "awaiting_since": "2027-01-01T09:00:00+00:00",
    "confirmation": {"action": "approve|reject|skip", "at": "...", "by": "web"}
  }
  ```
  `draft` 是发布所需的标题/正文/标签快照（派生规则见 §3），生成或排已有作品时写入；待确认后再 approve 时直接使用快照，不重新派生。
- `plan_config` 复用并补充键（不新增表）：
  - 已有：`daily_time`、`review_mode`（`quality_gate | auto | manual`）、`model_settings.auto_publish`、`confirm_timeout_min`、`max_retry`、`feishu_open_id`
  - 新增可选：`platform`（默认 `"xiaohongshu"`）、`generation_timeout_sec`（默认 300）、`creation_type`（默认 `"image_text"`）
- 内容日历**不建表**：`/api/schedule` 由 `task_items`（join `task_plans`、每条的最近 `task_runs`）+ `published_content_performance.published_at` 聚合而来；未来活动/节日事件可加独立表或 JSON 文件，v1 不做。

## 执行流程设计

### 1. 扫描与并发（`services/task_plan.py`）

`run_task_scan()` 每分钟触发：

1. `scan_and_execute` 在一个短事务里捞出到期 `pending` 条目（沿用现有查询与上限 5、过期 6 小时跳过逻辑），对每条做原子翻转 `pending → running` 并建 `TaskRun(status=running, workflow_id=item.id)`，提交后**不再在扫描会话里直接 await 长耗时执行**。
2. 用任务强引用池（参考 `performance_collector._spawn` 的写法）为每条派发执行协程；扫描函数很快返回。`max_instances=1` + 条目已翻转为 running，保证不会重复派发。
3. 每个执行协程自己开 `AsyncSessionLocal`（短事务分段 commit），长耗时 LLM 生成期间不占用扫描会话、不持有 SQLite 写锁。

### 2. 单条执行 `_execute_item(item, plan)`（新实现）

```
① 解析 platform = item.platform or plan_config.platform or "xiaohongshu"
② 登录态预检（按发布器实际读取的登录态判定）：
   - 浏览器自动化平台：`backend/app/storage_states/{platform}.json` 存在且 cookies 非空
     （`platform_publisher._load_cookies_from_storage` 读的就是这份全局每平台文件）；
   - 抖音 CLI 通道（platform=douyin 且 work 是视频）：`douyin_cli` 授权状态可用；
   - `PlatformAccount` 仅用于账号关联/展示，不作硬条件（扫码登录只覆盖小红书/抖音/B站，
     其余 5 个平台需自行放好 storage state 文件，见“风险”）；
   - 缺失 → `_fail_item(reason, pause_plan=True, no_retry=True)`：立即失败并暂停清单、只通知一次，
     不空转 30 分钟重试（`_fail_item` 增加 `no_retry: bool = False` 参数，见 §5）。
③ 建 TaskRun(running) 已有；解析内容来源：
   A. work 模式（item.work_id 非空）：
      - 解析 artifact:ca_xxx（verify_owner 校验归属，复用 creative_artifact.verify_owner）；
      - 取不到/非本人 → _fail_item
      - 按 §3 的同一套规则从作品/产物派生 draft（title/content/tags）写入 TaskRun.detail.draft
   B. generate 模式（默认）：
      - 会话落库：执行前 `chat_session.ensure_session(session_id=item.id, user_id=plan.user_id,
        title=f"[排期] {item.topic[:40]}")`；生成结束后 `chat_session.add_message` 写入
        user 生成指令 + assistant 结果摘要（`agent_meta={"source": "task_plan", "workflow_status": ...}`，
        creative_state 取 output 的 `_world_state_snapshot`，如有）。这样日历/任务清单的“查看”
        能跳到对话页继续编辑该作品；生成过程不推 SSE（无头执行无前端订阅）。
      - 调用 ChatAgent.process(
          message = 生成指令（固定模板，见下），
          session_id = item.id, user_id = plan.user_id, account_id = plan.account_id or "",
          workflow_id = item.id, creation_type = plan_config.creation_type,
          auto_approve = True,           # 无头执行无人可确认，必须放行
          extra_system_prompt = 任务清单上下文（只写一篇、不改别的、输出 JSON 卡片草稿）,
          db = 独立短会话（执行协程自己的 db）
        )，整体 asyncio.wait_for(..., generation_timeout_sec)
      - status == "agent_output" → 从 output.output.card_draft 或
        list_artifacts_for_user(user_id, session_id=item.id) 取 artifact_id；
        若产物未落盘（output 有 card_draft 但没 artifact）则补调 save_card_draft_artifact；
        同时按 §3 规则派生 title/content/tags 写入 TaskRun.detail.draft
      - status == awaiting_* → 视为“需要人工处理”：TaskRun 标 AWAITING_CONFIRMATION，
        通知用户到对话里处理（v1 不自动续跑 loop_state）；条目按失败策略走 _fail_item
      - status == "chat"/"blocked" 或超时/异常 → _fail_item(reason)
④ 确定性质量门（review_mode != "auto" 时）：
   - 用 app/cards 的 quality_gate（check_draft/run_quality_gate）检查产物 card_draft，
     结果写 TaskRun.detail.quality；不通过 → _fail_item(reason=质量门问题摘要)
⑤ 发布决策：
   - review_mode == "manual" 或 model_settings.auto_publish == false 或 automation_enabled == false
     → TaskRun.status = awaiting_confirmation；写 detail.artifact_id；
       经 notification_bus.publish("task_plan_event", {kind: "awaiting_confirmation", ...}, user_id)
       推送（有飞书配置时同时发确认卡片/文本）；item 保持 running，等确认接口。
   - 否则 → 直接走 ⑥
⑥ 统一发布服务（见 §3）发布该产物到 platform（auto_submit=True）
⑦ 回写：
   - submitted → item.status=published；plan.published_days += 1；
     TaskRun.status=succeeded、detail.publish=回执、finished_at=now；
     产物/作品标记已发布；若发布结果带 note_id 或可从 url 解析出 note_id，
     register_publish_success 自动登记 PCP（在发布服务内部完成，`workflow_id=item.id`）；
     没有 note_id 时不造 PCP，等平台同步 spider 发现（与现有约定一致）
   - 失败 → 走现有 _fail_item（retry_count < max_retry → 30 分钟后重扫；
     超限 → failed，连续 2 天失败自动暂停清单 + 通知）
```

**generate 模式的生成指令模板**（放在 `task_plan.py` 常量，不写死业务文案）：

```
请为以下排期选题创作一篇小红书图文笔记并完成卡片草稿：
- 选题：{item.topic}
- 关键词：{item.keyword or ""}
- 输出要求：标题 + 正文 + 标签 + card_draft（pages 数组，调用现有卡片技能产出）。
- 只生成这一条内容，不要发布、不要询问澄清、不要修改其他作品。
```

### 3. 统一发布服务（新模块 `services/publish_service.py`）

把现在散在两处（+抖音 CLI）的发布路径收成一个入口，供三处调用：前端发布页（`browser.py` / `workflows.py` 内部改为调它）、对话技能 `publish_work`、排期执行器。

```text
publish_work(user_id, platform, *, artifact_id=None, work_id=None | title, content, tags,
             images_base64=None, images_urls=None, page_htmls=None,
             video_path=None, auto_submit=False, account_id=None,
             workflow_id=None, topic=None, source="web|chat|task_plan")
```

职责：

1. `automation_enabled` 检查（沿用现有 403 语义；调用方按 `source` 决定是否降级为待确认）。
2. `account_id` 归属与平台匹配校验（复用 `workflows._resolve_account`）。
3. **内容派生**（未显式传 `title/content/tags` 时，产物本身没有正文/标签字段）：
   - `title`：work.title / `artifact.brief.title` / card_draft title；
   - `content`：work.contentText / PCP.content_text；都没有时从 `card_draft.pages` 的
     `content.htmlContent` / `htmlContent` 抽纯文本按页拼接（与前端 `ContextSidebar.submitPublish`
     的现有 fallback 一致）；
   - `tags`：work.tags；无则 `[]`；
   - 排期执行把派生结果快照进 `task_runs.detail.draft`；确认再发布时优先用快照，不重新派生。
4. 素材准备：
   - 若给定 `artifact_id` 且 `CreativeArtifact.card_deck` 非空：`CardDeck.model_validate(card_deck)`，
     用 `cards/export`（或 `browser_capability.render_card_pngs`，自动 local/remote 切换）渲成 PNG base64；
   - 若 `card_deck` 为空：依次尝试 `artifact.assets` / `storyboard[].image_url` / 作品 `images` 字段；
     仍无可用图 → 返回 `failed`，message 说明“产物缺少可渲染卡片数据/素材”，由调用方按失败处理
     （绝不带空图去调平台发布）；
   - 兼容现有 `images_base64` / `images_urls` / `page_htmls` 参数（把 `browser.py` 的图片下载与 page_htmls 截图逻辑搬进来）。
5. 平台分发：
   - `douyin` 且有 `video_path`：走 `services/douyin_cli.publish_video(confirm=auto_submit)`（preview/confirm 语义不变）；
   - 其余平台：`publish_to_platform(...)`（8 平台 `PLATFORM_ACTIONS`）。
6. 结果归一化返回：`{ok, status: submitted|awaiting_manual|failed, platform, url, note_id, message, screenshot_base64}`。
7. `submitted` 时调 `register_publish_success(..., workflow_id=workflow_id)`（PCP + agent_memory 记忆）；
   若传了 `artifact_id`，把作品内容状态标记为已发布（沿用现有前端/作品侧的状态写法）。
   `task_plan` 调用时传 `workflow_id=item.id`，写进 `PCP.workflow_id` 供日历去重。
8. **不重复发布的判定粒度是（条目, 平台），不是产物**：仅当该条目最新 `TaskRun.detail.publish.platform == platform`
   且 `status == submitted` 时直接返回当前回执；同一产物排到不同平台或不同天不受影响
   （按产物拦截会误伤多平台分发）。
9. 不改平台选择器；不改 `/api/douyin/publish/preview|confirm`、`/api/workflows/publish*`、`/api/browser/publish/*` 的对外路径与请求体。

### 4. 确认与重试接口（`api/routers/task_plan.py` 追加）

- `POST /api/task-plans/{plan_id}/items/{item_id}/confirm`
  body：`{"action": "approve" | "reject" | "skip"}`
  - 仅当该条目最新 `TaskRun.status == awaiting_confirmation` 且条目属于当前用户时允许；
  - `approve` → 用 `detail.draft`（缺失时按 §3 规则从 artifact 派生）+ `detail.artifact_id`
    走统一发布服务（`auto_submit=True, workflow_id=item.id`）；
    - 返回 `submitted`：条目置 `published`、TaskRun 置 `succeeded`、回写 `detail.publish`；
    - 返回 `awaiting_manual` / `failed` 或抛异常：条目保持 `running`、TaskRun 保持
      `awaiting_confirmation`，本次结果写进 `detail.publish`（含截图/message）并带回前端；
      用户可再次 approve 重试发布，或 reject/skip；**不重新生成内容**；
    - 若 `detail.publish.status` 已是 `submitted`：幂等直接返回当前状态，不重复发布；
  - `reject` → 条目按失败策略处理（可重试则回 pending，否则 failed），记 detail.confirmation；
  - `skip` → 条目置 skipped，TaskRun 置 skipped；
  - 返回更新后的条目。
- `POST /api/task-plans/{plan_id}/items/{item_id}/retry`
  - 仅 `failed` 且属于当前用户的条目可重置为 `pending`（`plan_time=now`，清 `retry_count`），通知调度器下一分钟拾取。
- 复用现有 `GET /api/task-plans`、`GET /api/task-plans/{plan_id}`；`_plan_to_dict` / `_item_to_dict` 额外带出 `latest_run.detail` 里的 `artifact_id`、`publish`、`quality` 摘要。

### 5. 状态收敛与重启恢复

- `_fail_item` 增加 `no_retry: bool = False` 参数（默认行为不变）：为 `True` 时跳过 `retry_count < max_retry`
  的重试分支，直接置 failed（并按 `pause_plan`/连续 2 天规则决定暂停）与通知；供“登录态缺失”与
  “重启中断”这类重试不会自愈的场景使用，避免重复通知（调用方不再额外发通知）。
- `sync_running_runs`：扫描 `TaskRun.status == running` 但对应条目已终态（published/skipped/failed/cancelled）的运行记录，收敛为对应终态（避免悬挂）。
- `recover_orphans`（启动时）：把 `running` 且创建超过 45 分钟、对应条目仍非终态的条目按 `_fail_item(reason="进程重启，执行中断")` 处理（有重试次数则回 pending，否则 failed）；对应 `TaskRun` 置 failed。
- `TaskRunStatus.AWAITING_CONFIRMATION` 的条目按 `detail.awaiting_since`（首次进入待确认或最近一次 approve 失败后写回的时刻）计 `confirm_timeout_min`（默认 30 分钟），到期由扫描 job 自动按 `reject` 语义处理（失败策略），并通知用户。
- `handle_paused_workflows` / `handle_card_action` 保持 no-op（无工作流引擎，本设计不复活它）。

### 6. 内容日历聚合接口 `GET /api/schedule`

- 路由 `api/routers/schedule.py`，挂 `/api/schedule`；查询参数：`start`、`end`（`YYYY-MM-DD`，默认今天起 14 天）、`platform`（可选）。鉴权取当前用户。
- 聚合来源（只读，无写库）：
  1. `TaskItem`（join `TaskPlan`，只取当前用户；`plan_time` 落在区间内）→ 状态取 item.status + 最新 run 的 `awaiting_confirmation` / `publish` 摘要；`kind="scheduled"`。
  2. `PublishedContentPerformance`（当前用户，`published_at` 落在区间内）→ `kind="published"`，带平台、标题、互动数据（如有）。
     - **去重**：`PCP.workflow_id` 命中某个排期条目 id（`publish_service` 由 task_plan 调用时传 `workflow_id=item.id`）
       时，不再单独成条，而是把互动数据合并到该条目的 `published` 状态条目上（merge `likes/collects/comments/url/note_id`）；
       其余 PCP（发布页/对话发布、spider 同步）照常单列。
- 响应结构：
  ```json
  {
    "days": [
      {"date": "2027-01-01", "items": [
        {"kind": "scheduled", "id": "...", "item_id": "...", "plan_id": "...",
         "platform": "xiaohongshu", "time": "09:00", "topic": "...",
         "status": "pending|running|awaiting_confirmation|published|failed|skipped|cancelled",
         "artifact_id": "", "url": "", "error": ""},
        {"kind": "published", "id": "...", "platform": "douyin", "title": "...",
         "published_at": "...", "likes": 0, "collects": 0, "comments": 0}
      ]}
    ],
    "today": [...同 items 扁平...],
    "upcoming": [...]
  }
  ```
- `GET /api/schedule/today` 可省：首页用 `start=end=今天` 取 `today`。

### 7. 前端

- 新路由 `/calendar` + `frontend/src/views/CalendarView.vue`（沿用 AppShell 壳、`da-*` 既有样式）：
  - 月视图：日期格显示每条的小圆点/标签（按平台色 + 状态），点日期在右侧/下方展开当天明细；
  - 明细行显示：时间、选题/标题、平台、状态；操作按状态给：`awaiting_confirmation` → 确认/打回/跳过（调 confirm 接口）；`failed` → 重试（调 retry 接口）；`running` → 查看（跳对话会话或作品）；`published` → 查看作品；
  - 顶部入口：新建排期（跳任务清单页）、平台筛选。
  - API 封装 `frontend/src/api/schedule.ts` + `taskPlan.ts` 补 confirm/retry。
- `HomeView.vue`：「今日排期 / 接下来」从 `GET /api/schedule` 取（保留现有 `schedule` 渲染结构），并展示待确认/失败条目的操作入口。
- 通知：沿用 `notification_bus` → `GET /api/sse/notifications`；前端收到 `task_plan_event` 时提示待确认条目（不强制弹窗）。
- `TaskPlanView.vue`：主结构不改；新建清单表单补两项（可选、默认值保持现状）：内容来源「自动生成图文 / 选已有作品」（选已有作品时列出我的空间与创作产物）、目标平台（默认 `xiaohongshu`）。后端 `CreatePlanItem` 增可选 `work_id`、`platform`，`PlanCreateRequest.plan_config` 增可选 `platform`。状态标签/操作按钮对齐新状态（`awaiting_confirmation` 在条目上给确认入口）。

### 8. 对话发布技能与空壳技能收口

- 新增代码技能 `publish_work`（注册到能力/内核，`node_type="publish"`，权限包含 `NET_HTTP_POST`），参数：`platform`、`artifact_id` 或 `title/content/tags`、`auto_submit`（默认 `False`，走确认闸门语义）；内部调 `publish_service.publish_work(source="chat")`，返回回执 dict（含 `status`、`message`、`url`）。加入 `ALWAYS_LOAD_SKILLS` 或按需在 `chat_agent` 技能池出现。
- 提示词技能加载器 `app/core/prompt_skills.py` 支持 frontmatter `enabled: false` 跳过注册（可逆的“下架”）。
- 对与排期/发布闭环冲突且依赖缺失脚本的提示词技能加 `enabled: false`：`content-calendar-log`、`publish-scheduler`、`publish-log`、`publish-notify`、`xhs-publisher`、`wechat-publisher`、`zhihu-publisher`、`zhihu-answer`；`xhs-comment-reply` 不在 v1 范围但同样缺脚本，一并 disable，避免被 LLM 选中。保留纯文本类（`content-calendar`、`publish-checklist`、`quality-gate` 等）。
- `ops_team.py` / `creation_type_map.py` 的 `talking_head_overlay`、`analyze.comment_insights` 两个未解析技能名顺带修正为真实技能名（小改，非阻塞）。

## 关键不变量与风险

- **长耗时生成不占扫描会话**：扫描只做状态翻转与派发；生成在执行协程自己的短会话里。
- **幂等**：条目状态翻转用 `WHERE status=pending` 的原子 UPDATE；确认/重试接口同样条件更新，重复调用不会二次发布。
- **发布不重复**：统一发布服务内部先检查作品/条目是否已有成功发布回执（detail.publish.status == submitted）再执行；`register_publish_success` 只在 submitted 时登记 PCP。
- **风控**：`automation_enabled=false` 时绝不自动提交，一律转待确认；发布失败/风控截图进 detail 便于排查。
- **登录态现状**：`storage_states/{platform}.json` 是全局每平台一份、不按用户区分（`publish_to_platform` 也不接收 `account_id`）；扫码登录入口只覆盖小红书/抖音/B站。其余平台（快手/知乎/微博/微信/公众号/微信视频）需要用户手工准备该平台的 storage state 文件，否则排期预检会失败并暂停清单——v1 接受这一限制并在错误信息里写明。
- **无头生成失败面**：LLM 选错技能、澄清、超时都会落到 `_fail_item` 重试/失败通知，不会卡死清单（连续 2 天失败自动暂停、通知）。
- **产物定位**：生成后优先从 `output.output.card_draft` 与 `list_artifacts_for_user(session_id=item.id)` 双路取 artifact_id；两路都空视为生成失败。

## 测试要点

- 后端（pytest，用 Fake/ChatAgent monkeypatch + fake publish，不打真实平台与真实 LLM）：
  - `_execute_item`：work 模式成功发布回写；generate 模式成功生成→质量门→发布；account 缺失暂停清单；ChatAgent 返回 awaiting_* / chat / 超时的失败与重试；质量门不通过；auto_publish=false 进入 awaiting_confirmation 且不发请求；automation_enabled=false 降级待确认。
  - confirm 接口三种 action；重复 approve 幂等；非本人 404；非 awaiting 状态 409/400。
  - retry 接口只允许 failed；重置后下一轮扫描能拾取。
  - `sync_running_runs` / `recover_orphans` / 确认超时收敛。
  - `/api/schedule` 聚合区间过滤、用户隔离、task 与 published 两类条目、时区边界（上海 vs UTC）。
  - `publish_service.publish_work` 归一化返回、auto_submit 透传、submitted 才登记 PCP、artifact_id 渲图分支。
  - 提示词技能 `enabled: false` 跳过注册；`publish_work` 技能注册成功。
- 前端：日历分组/状态映射的工具函数测试；`/calendar` 页面冒烟（可选 Vitest 或手工走查）；HomeView 数据源切换。
- 手工端到端（自用环境）：建清单 → 到点执行 → 待确认通知 → 日历页确认 → 发布 → PCP 出现 → 重启进程验证恢复。

## 实施顺序

1. **阶段 1 · 闭环最小可跑**：迁移 029（`work_id`、`platform`）→ `publish_service` + 现有两处发布改为调用它 → `_execute_item` 执行器（work/generate/质量门/确认/回写）→ 确认/重试接口 → `sync_running_runs` / `recover_orphans` / 超时收敛 → 测试。
2. **阶段 2 · 日历**：`/api/schedule` → `CalendarView` + 前端 API → HomeView 切换 → 测试。
3. **阶段 3 · 收口**：`publish_work` 代码技能 + `enabled: false` 技能下线 + 两个技能名修正 → 文档/README 对齐。

## 留给构建者的决策

- `CalendarView` 的具体排版与配色细节（沿用现有 `da-*` 与 HomeView 时间线样式即可）。
- `/api/schedule` 响应里 `upcoming` 取几条、是否分页。
- `publish_work` 技能归类到哪个能力包（`capabilities/messaging` 或 `capabilities/rpa` 或内核模块）。
- 生成指令模板的最终措辞（需实测 ChatAgent 能稳定一键产出 `card_draft` 而不澄清；必要时按实测微调）。
- confirm 超时后通知文案与是否重发提醒。

## builder-check 评审问题与裁定（我的决定，供审批时核对）

独立评审子代理提出 7 个会导致实现猜错的问题，均已对照仓库核实并裁定如下：

1. **发布所需的标题/正文/标签从哪来**（`CreativeArtifact` 无正文/标签字段）：由统一发布服务按固定规则派生——title 取 `work.title`/`artifact.brief.title`；content 取 `work.contentText`/`PCP.content_text`，都没有时从 `card_draft.pages` 的 html 抽纯文本（与前端 `ContextSidebar.submitPublish` 的现有 fallback 一致）；tags 取 `work.tags` 否则 `[]`。排期执行时把派生结果快照进 `task_runs.detail.draft`，确认发布用快照。`card_deck` 为空时按 `assets → storyboard[].image_url → 作品 images` 依次回退，仍无图则明确失败，不带空图发布。
2. **怎么创建 `work` 模式条目 / 单条平台**：扩展 `CreatePlanItem`（可选 `work_id`、`platform`）与 `plan_config.platform`；`TaskPlanView` 新建表单加「自动生成 / 选已有作品」与平台选择器（阶段 1 做接口，阶段 2 做前端表单）。
3. **账号/登录态预检的通过条件**：以发布器实际读取的登录态为准——`storage_states/{platform}.json` 存在且 cookies 非空（抖音视频 CLI 通道看 `douyin_cli` 授权状态）；`PlatformAccount` 只用于关联与展示，不作硬条件。限制写入“风险”。
4. **账号缺失立即暂停还是先重试**：立即失败并暂停清单，不空转重试。实现方式：`_fail_item` 增加 `no_retry: bool = False` 参数（默认行为不变），该场景传 `True`；只通知一次，避免重复。
5. **无头生成是否建 `ChatSession` / 写消息**：要建。执行前 `ensure_session(session_id=item.id, user_id, title="[排期] …")`，生成后写 user 生成指令 + assistant 结果摘要（附 creative_state 快照如可得），日历/任务清单“查看”才能跳到对话页；生成过程不推 SSE。
6. **日历里排期条目与 PCP 已发布记录如何避免重复**：task_plan 调用发布服务时传 `workflow_id=item.id` 写入 `PCP.workflow_id`；`/api/schedule` 聚合时把 `PCP.workflow_id` 命中排期条目 id 的记录合并进该条目、不再单列；其余 PCP 照常单列。
7. **confirm approve 时发布失败 / 返回 `awaiting_manual` 怎么落状态**：条目保持 `running`、`TaskRun` 保持 `awaiting_confirmation`，把本次结果（含截图/消息）写进 `detail.publish` 并带回前端；用户可再点 approve 重试或 reject/skip；**不重新生成内容**；若已是 `submitted` 则幂等返回；待确认超时按 `detail.awaiting_since` 计。
