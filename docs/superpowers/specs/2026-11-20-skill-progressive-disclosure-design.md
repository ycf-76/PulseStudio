# Skill 分层发现与渐进式披露设计

- 日期：2026-11-20
- 状态：待实现
- 关联问题：技能目录 description 被硬截断、大量技能只剩名字、首轮路由冻结导致后续意图找不到技能

## 1. 背景与问题

### 1.1 现状实测（147 个已注册技能）

| 指标 | 实测值 | 来源 |
|---|---|---|
| 已注册技能 | 147 | `scripts/diag_skill_truncation.py` |
| description 超过 80 字被硬切 | 121 / 147 | `prompt.py:26,155` |
| 被丢弃字符总量 | 15,240 字（平均 126 字/技能） | 实测 |
| 「当用户说…时使用」整段被切掉 | 16 个技能 | 实测 |
| 首轮「你好」后只剩名字的技能 | 107 个 | 实测 |
| description 完整目录 | 17,870 字符 | 实测 |
| 完整 system prompt（全量） | 23,649 字符 | 实测 |
| 完整 system prompt（路由后） | 12,980 字符 | 实测 |
| hot / warm / cold 分布 | 91 / 41 / 15 | 实测 |
| 分类分布 | 创作 71、运营 36、分析 26、审核 6、平台 5、开发 3 | 实测 |

### 1.2 根因

1. **RC1 硬截断**：`prompt.py:155` 用 `desc[:_DESC_MAX_CHARS]`（80 字）直接切片，不加省略号。技能 description 的结构是「做什么 + 当用户说…时使用 + 补充」，80 字通常只够「做什么」，恰好切掉用于匹配用户措辞的触发语料。
2. **RC2 只展开 40 个**：`session.py:68` `_SKILL_CATALOG_MAX_TOOLS = 40`，其余技能在 `prompt.py:188-202` 只列名字，模型没有任何描述可判断。
3. **RC3 首轮冻结**：`session.py:1604-1640` 只在首轮 `run()` 按第一句话路由一次，之后 `_prompt_routed=True` 永久固定。首轮寒暄时，后续任务的技能永远只剩名字。
4. **RC4 选择顺序不等于相关度**：hot 池 91 > 40 个名额，触发命中后按注册顺序填满，哪 51 个被排除是任意的；触发词模糊匹配（汉字重合率 ≥ 0.6）还会误报，挤掉正确技能。

### 1.3 不是上下文窗口问题

`context_window.py:86` 配置 64,000 tokens，完整 prompt 约 12–20k tokens，塞得下。问题不是"模型装不下"，而是"代码在装入前就把描述切了、把技能藏了"。

## 2. 目标 / 非目标 / 反目标

### 目标

1. **零丢失**：当前会话技能池内的技能在 L0/L1 至少名字可见；池外已注册技能通过 `find_skills` 的全局兜底仍可被发现，并能拿到完整描述（可信来源标注）。
2. **描述可用**：目录里每条描述保留"做什么 + 何时用"，不再出现无提示的句中截断。
3. **前缀稳定**：system prompt 主前缀跨轮完全一致，LLM 前缀缓存可命中。
4. **不依赖单一分类正确性**：分类错了最多多一次检索，不会导致技能不可达。
5. **可扩展**：技能数到 300+ 时机制仍然成立。
6. **体积可控**：技能段从当前 7.7k 字符降到 6k 以内，且不再随技能数线性膨胀到不可控。

### 非目标

- 不做向量检索 / embedding 服务（本期用确定性词法排序）。
- 不合并、删除、重写现有技能实现。
- 不改技能执行逻辑、鉴权、Guardian、产物落盘。
- 不改前端 UI。
- 不引入 function calling；继续使用现有 JSON ReAct 协议。

### 反目标

- 不要把 147 个技能全量展开（回到 30k token 级）。
- 不要靠"每轮重写 system prompt"实现路由。
- 不要以"分类一定分对"为前提设计。

## 3. 方案比较与选择

| 方案 | 做法 | 优点 | 缺点 |
|---|---|---|---|
| A 六分类自动路由 + 类内 Top-N | 框架每轮判类别，展开该类前 20 + 高频，其余列名 | 模型零感知、零额外回合 | 创作类 71 个仍需类内截断；误分类直接藏技能；每轮重写破坏缓存，只在类别变化时重建又回到首轮冻结 |
| B 全静态分类索引 + `find_skills` 工具 | prompt 固定为分类摘要，模型按需检索 | 前缀 100% 稳定、无冻结、可扩展、不受误分类影响 | 多一次工具往返；需明确调用纪律 |
| **C 混合（已选）** | L0 分类摘要 + 常驻技能；L1 按类列名；L2 `find_skills` 按需展开完整描述；L3 现有 `skill_doc` | 兼顾自动分类展示与缓存稳定；技能零丢失；描述可完整 | 多一层工具；分类元数据需维护 |

**选择 C 的理由**：分类的价值是"让模型知道能力边界"，不是"替模型做选择"。让框架猜类别（A）会把误判变成不可恢复的丢失；让模型按需检索（C）把误判降级为一次额外工具调用。同时 C 保持主 prompt 静态，顺带消除 RC3 首轮冻结。

## 4. 选定方案：三层披露

```
L0 常驻（静态 system prompt）
  6 类摘要（每类数量 + 代表技能）
  + 13 个常驻技能完整条目（ALWAYS_LOAD_SKILLS + vl_analyze + find_skills）
        │
L1 常驻（静态 system prompt）
  其余技能按 category 分组，只列名字
        │
        ├─ 模型不确定用哪个 ──► find_skills(query / category)
        │                         └─ 返回 Top N：完整 description + 必填参数
        │
L2 调用 skill_call(skill=...)
        └─ 首次调用返回 skill_doc（完整用法纪律 + 未截断参数）——已有，不改
```

### 4.0 发现范围：池优先 + 全局兜底（已拍板）

| 层 | 覆盖范围 |
|---|---|
| L0 分类计数 / L1 分组名单 | 当前 session 技能池 `self._skills`（遵守 creation_type 与 agent 白名单） |
| `find_skills` | 先搜池；结果不足或无命中时，再搜全局注册表（系统技能 + 当前用户技能），返回结果带 `source: "pool" \| "global"` |
| `skill_call` 执行 | 保持现状：全局注册表解析（白名单只在目录层生效） |
| `did_you_mean` 兜底 | 与 `find_skills` 同范围 |

**为什么不是纯池**：`short_video` 等 filtered 池只有约 30 个技能，且不含 `vl_analyze`、`remove-bg`、`gzh_design` 等跨类能力；纯池会让 filtered 会话重现「找不到技能」。全局兜底保证真正零丢失，池只负责目录体积与焦点。

**全局兜底的硬约束**：池外技能必须也能拿到 `skill_doc`。现有 `_build_skill_doc` 只查 `self._skills`，需改为：先查池，未命中再用 `SkillRegistry` + `user_id` 解析（与 `skill_call` 的解析范围一致），否则池外技能会执行成功但没有参数说明。

**用户技能**：全局兜底包含当前用户的 `_user_skills`；`skill_create` 在会话中实时注册的新技能，`find_skills` 下一次调用立即可见（L0/L1 是构造期快照，不保证同步，这是可接受的）。不同用户的技能永不互相可见。

### 4.1 L0：分类摘要 + 常驻技能

渲染格式（示例，实际由 `CATEGORY_META` 和注册表生成）：

```
### 技能分类（不确定用哪个时，先调 find_skills 检索，再 skill_call 调用；find_skills 是工具，不要放进 skill_call）
- 🎨 创作(create)：71 个，如 compose_card_deck、generate_card_image、generate_video
- 🔍 分析(analyze)：26 个，如 vl_analyze、comment_insights、skill_create
- 📊 运营(operate)：36 个，如 spawn_agent、send_message、wait_agent
- 🛡 审核(audit)：6 个，如 post_scorer、persona_check、publish_checklist
- 🛠 开发(dev)：3 个，如 file_read、file_write、file_edit
- 🔌 平台(platform)：5 个，如 wechat_send_text、wechat_send_file、feishu_file_ops

### 常驻技能（直接可用）
- file_read — ...
- file_write — ...
- ...（共 13 个常驻技能，描述用 5.1 规则渲染）
```

- 分类复用现有 `SkillCategory` / `CATEGORY_META` / `infer_category()`，不新建分类体系。
- 每类代表技能：**在 `CATEGORY_META` 增加 `examples: tuple[str, ...]` 显式维护**（3 个左右），不按注册顺序取前三个，避免目录随文件顺序漂移。
- 常驻集合 = `core_skill_names`，由 `ALWAYS_LOAD_SKILLS`（12 个，见 `agents/registry.py:211`）加 `vl_analyze` 组成，共 **13 个**。`vl_analyze` 是纯文本主模型看图的唯一通道，必须常驻。
- **注入方式（engine 纯净度约束）**：`prompt.py` / `session.py` 不得 import `app.agents`，也不得硬编码 `vl_analyze` 等业务名。做法是 `build_reactor_session(..., core_skill_names=None)` 新增参数，`AgentRegistry.build_session` 传入 `ALWAYS_LOAD_SKILLS + ["vl_analyze"]`，`get_reactor_system_prompt(..., core_skill_names=...)` 透传。显式白名单的子 Agent 仍尊重白名单——常驻只展开「白名单 ∩ core_skill_names」。
- **`vl_analyze` 加入 `ALWAYS_LOAD_SKILLS`**，保证所有 creation_type 池都包含它；这会同步影响 `_resolve_creation_type_skills` 与既有 `test_build_skills_*` 测试，属于有意变更。
- **`find_skills` 不作为常驻技能条目**（它是 Primitive，不是 Skill）：只在 L0 头部放一行指针，并在 `base.md` 的「可用工具」里由 `build_tool_descriptions()` 自动出现。禁止出现 `- find_skills — …` 这种技能-shaped 条目，否则会诱导模型 `skill_call(skill="find_skills")`。

### 4.2 L1：按类分组列名

```
**🎨 创作（71）**：compose_card_deck、generate_card_image、generate_video、…
**🔍 分析（26）**：…
```

- 只列名字，不展开描述；名字后不追加截断描述（避免再次制造半句）。
- **例外——`usage_hint` 必须保留**：凡 `usage_hint` 非空的技能，在名字下方保留缩进纪律行（与当前目录行为一致）。这是安全约束（如「必须分两步走，禁止一步出片」），不能等到 `skill_doc` 首次调用后才出现。现有契约测试 `test_usage_hint_aggregates_into_catalog` 必须继续通过。
- 同一技能不得同时出现在 L0 常驻条目和 L1 名单中。
- 目标：当前技能池内每个技能名字只出现一次，L0 条目 ∪ L1 名单 = 技能池全集（契约测试保证；池大小随 creation_type 变化，不写死 147）。

### 4.3 L2：`find_skills` 工具

新增一个只读 Primitive（不是 Skill），与 `skill_call` 同级。

**输入**

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `query` | str | 否 | 自然语言能力描述，如"把图片去背景""数据报表""卡点视频" |
| `category` | str | 否 | create / analyze / operate / audit / dev / platform，先按类过滤 |
| `top_k` | int | 否 | 默认 8，上限 15 |

- `query` 为空且 `category` 为空 → 返回 6 类摘要 + 每类代表技能，提示用 query 检索。
- `query` 为空但给了 `category` → 返回该类全部技能的"名字 + 80 字以内的做什么"（该类最多 71 个时按 hot 优先取前 30，其余只列名），并提示可继续用 query 缩小。

**排序算法（确定性，无 embedding）**

```
score = 0
+ 10  名称完全等于 query
+ 6   名称包含 query 或 query 包含名称
+ 5 × min(3, 命中 trigger_words 的个数)
+ 4   完整 description 包含 query 子串
+ 3 × 与 description/name/trigger_words 的中文二字组重合率
+ 2   category 精确匹配（若显式传入）
过滤：score > 0；category 指定时先过滤
排序：score 降序，同分按 name 升序
```

- 中文二字组重合率是可选增强；若 jieba 不可用，退化为纯子串匹配。
- 复用/升级 `app/core/skill_registry.py:223` 已有的 `find_by_description()`（已用 jieba），但需要：支持 `category`、纳入 `trigger_words` 与用户技能、返回完整 description。
- 允许把检索逻辑放在 `skill_router.py` 作为纯函数 `search_skills(skills, query, category, top_k)`，便于单测；Primitive 只负责取技能池、调纯函数、裁剪输出。

**输出**

```json
{
  "ok": true,
  "query": "数据报表",
  "matched": [
    {
      "name": "data_report",
      "category": "create",
      "source": "pool",
      "description": "把数据生成包含 KPI、图表和洞察的完整可视化报告 HTML。...（完整，不截断）",
      "usage_hint": "（若该技能声明了调用纪律，原样返回；没有则省略）",
      "required_params": [{"name": "...", "type": "str", "description": "..."}],
      "score": 9
    }
  ],
  "total_matched": 3,
  "hint": "用 skill_call(skill='data_report', arguments={...}) 调用"
}
```

- `description` 完整返回，单条上限 400 字符，`usage_hint` 原样返回，整体上限 3,000 字符。
- `required_params` 只列必填字段（复用 `_schema_param_spec`），避免模型首调缺参。
- 无命中时返回 `matched: []` + `hint`：列出 6 个类别并建议换关键词。

**技能池范围（池优先 + 全局兜底）**

- 第一轮检索：当前 session 技能池 `self._skills`（遵守 agent 白名单与 creation_type 过滤），结果标 `source: "pool"`。
- 若命中数 < `top_k` 或无命中：再用 `SkillRegistry` 查全局（系统技能 + 当前用户 `_user_skills`，用户同名覆盖系统），补足结果并标 `source: "global"`；全局补位最多 3 条，避免淹没池内结果。
- 不同用户的用户技能永不互相可见；`skill_create` 实时注册的新技能下一次 `find_skills` 即可见。
- 实现方式：技能池与 `user_id` 经 `app/engine/protocol/skill_context.py` 的 ContextVar（`current_skill_pool` / `current_user_id`）传递，由 `ReactorSession._dispatch` 在执行段 set/reset；**不走 `DispatchContext.skill_pool`，也不进 tool args**（活对象列表会让 Guardian 的 `str(arguments)` 膨胀、HttpTransport 无法序列化，且模型可伪造）。新增独立 `FindSkillsContextHook` 只负责注入 `_user_id`（不要塞进 `SkillCallUnwrapHook`，职责不同）。
- `SkillRegistry` 增加 `iter_skill_classes(user_id: str = "")`：合并系统技能与当前用户技能（用户优先），供全局兜底使用；保留 `all_skill_classes()` 向后兼容。
- `_build_skill_doc` 同步改造：先查 `self._skills`，未命中用 `SkillRegistry` + `user_id` 解析，保证池外技能也有 `skill_doc`。

**权限**：`required_permissions = []`，只读，无副作用。

### 4.4 L3：`skill_doc`

行为保持（首次 `skill_call` 返回一次完整参数与纪律）。唯一改动是解析范围：先查 `self._skills`，未命中再用 `SkillRegistry` + `user_id` 解析，保证池外技能也有 doc（见 §4.0）。

## 5. 描述渲染规则

### 5.1 目录层截断：句子感知 + 保留 when_to_use

新增 `_truncate_desc(desc: str, limit: int = 160) -> str`：

1. 把换行/连续空白压成单个空格，去首尾空白。
2. 长度 ≤ limit → 原样返回。
3. 用正则找「当用户…时使用」片段（`当用户[^。]{0,150}?时使用`，同时兼容全角引号与顿号）。
   - 找到且片段长度 ≤ limit：保留「片段前的做什么（最多填充到 limit - 片段长度）+ 片段」，丢弃片段之后的补充说明。
   - 找到但片段本身超长：保留片段前 120 字 + `…`。
4. 没找到：在 limit 前最后一个 `。` / `；` / `;` 处截断；找不到句界再硬切，并**必须**追加 `…`。

**关键不变量（测试锁定）**：
- 任何被截断的目录条目必须以 `…` 结尾。
- 只要原 description 含「当用户…时使用」且该片段 ≤ 160 字，渲染结果必须包含该片段。
- 不得出现 `desc[:80]` 这类无标记硬切。

### 5.2 参数层截断

`_render_schema_params` 的字段说明截断保持 80 字不变；`_render_required_params` 的 160 字上限保持不变。本次只改目录层的技能 description。

## 6. 会话与路由改动

1. **删除首轮路由重写**：`ReactorSession._route_system_prompt()` 不再被 `_build_initial_messages` 调用。保留 `_skills` 全集；`system_prompt` 在构造期一次生成后不再变化。
2. **删除 40 条展开上限**：`_SKILL_CATALOG_MAX_TOOLS` 不再参与目录生成；L0/L1 由 4.1/4.2 决定。
3. **保留 `_system_prompt_explicit` 语义**：显式传入的 system prompt 仍原样使用，不追加技能段。
4. **`_prompt_routed` 哨兵与 `_route_system_prompt` 方法**：可保留为未调用的死代码一版，便于回滚；下个版本删除。设计建议直接删除调用点，方法体保留但标注 deprecated。
5. **persona 前缀**：`_with_persona` 逻辑不变。
6. **动态 design 块**：保持现有 P2-3 的独立 system message 方式，不进主 prompt。
7. **常驻技能注入**：`build_reactor_session` 新增 `core_skill_names: list[str] | None = None`，`get_reactor_system_prompt` 新增同名参数；`AgentRegistry.build_session` 传 `ALWAYS_LOAD_SKILLS + ["vl_analyze"]`。engine 侧不 import `app.agents`、不硬编码业务技能名（遵守 `test_engine_purity_contract.py`）。

## 7. `skill_call` 未命中兜底

当前未知技能名只返回 `unknown skill`。改为：

- 先按现有逻辑解析；失败时调用同一套 `search_skills`（与 `find_skills` 相同的「池优先 + 全局兜底」范围），把 Top 5 候选（name + 80 字描述 + `source`）放进错误返回：

```json
{
  "ok": false,
  "error": "unknown skill: xhs_report",
  "did_you_mean": [
    {"name": "data_report", "description": "把数据生成包含 KPI、图表和洞察的完整可视化报告…"},
    {"name": "publish_analytics", "description": "..."}
  ],
  "hint": "技能名见系统提示「可用技能」清单；也可先调 find_skills 检索"
}
```

这保证模型猜错名字时一次往返即可纠正，而不是反复瞎猜。

## 8. 模板与提示词改动

### 8.1 `templates/skills.md`

改写为三层协议说明：

- L0 分类摘要的读法；
- L1 分组名单的读法；
- **明确调用纪律**：不确定用哪个技能、或用户需求跨越多个类别时，先 `find_skills(query=...)`，不要凭空猜技能名；
- 目录只展示当前会话的常用技能池；`find_skills` 会同时检索池外已注册技能（返回 `source` 标注），需要长尾能力时以它的结果为准；
- `find_skills` 返回完整描述、`usage_hint` 和必填参数，拿到后再 `skill_call`；
- 保留现有 `skill_call` 用法、`必填:` 硬约束、`skill_doc` 说明；
- 删除"其他可用技能（未展开，可按名直接调用）"的旧说法。

### 8.2 `base.md`

无需手改：`build_tool_descriptions()` 遍历 `ALL_PRIMITIVES`，新增 Primitive 会自动出现在「可用工具」一节。Primitive 的 `description` 要写成模型可执行的一句话，例如：

> 检索可用技能：按自然语言描述或类别返回匹配技能的完整说明与必填参数。不确定用哪个技能时先调它，再 skill_call。

## 9. 分类治理

- 继续使用现有 6 类，`infer_category()` 的 node_type 映射不变；未知 node_type 仍落到 operate。
- `CATEGORY_META` 增加 `examples`（3 个代表技能），供 L0 渲染。
- 创作类 71 个不做二次拆分（本期非目标）；靠 `find_skills` 的 query 排序解决类内定位。
- 发现 `skill-` 前缀命名不一致（`skill-zhihu-answer` 等）不本期处理；`find_skills` 的名称/触发词匹配会缓解。

## 10. 体积预算

原型实测（全量池 147 技能）：

| 段 | 字符数 |
|---|---|
| L0 分类摘要 + 13 个常驻技能（160 字描述，含 `vl_analyze` 的 hint） | ~2,000 |
| L1 分组列名（134 个） | ~2,100 |
| L1 `usage_hint` 缩进行（5 个技能，安全纪律） | ~1,400 |
| skills.md 协议说明 | ~1,200 |
| **技能段合计** | **~6,700**（当前路由后 7,692） |

- 上限：技能段 ≤ 7,000 字符；超过时优先压缩 L1（按类别折叠为"另有 N 个"）而不是截断 L0 描述或 `usage_hint`。
- filtered 会话（如 `short_video`，池约 30 个）技能段预期 ≤ 4,500 字符（含 L1 必须保留的 `usage_hint` 安全纪律行，约 1,400 字符不可压）。
- 全量 system prompt 目标 ≤ 16,000 字符。

## 11. 测试计划

### 单元测试

1. `_truncate_desc`：
   - 超长且含「当用户…时使用」→ 结果包含该片段；
   - 超长且无该片段 → 以 `…` 结尾；
   - 不超长 → 原样。
2. `search_skills`：
   - `query="数据报表"` → `data_report` 排第一；
   - `query="卡点视频"` → `beat-sync-video` 进前三；
   - `query="去背景"` → `remove-bg` 进前三；
   - `category="platform"` 过滤后不返回 create 技能；
   - 无命中 → 空列表，不抛异常。
3. 目录完整性：
   - L0 条目名 ∪ L1 名单 = 当前技能池全集（不写死 147）；
   - L0 与 L1 无重复；
   - L0 中不得出现 `- find_skills — …` 这种技能条目；
   - 每条展开描述均以完整句或 `…` 结尾；
   - 凡 `usage_hint` 非空的技能，其 hint 文本必须出现在技能段中（保住 `test_usage_hint_aggregates_into_catalog`）。
4. `find_skills` 范围与兜底：
   - 池内能命中的技能，结果 `source == "pool"`；
   - 构造一个不含 `data_report` 的小池，`query="数据报表"` 仍能通过全局兜底返回 `data_report`，且 `source == "global"`；
   - 全局兜底最多补 3 条，不淹没池内结果；
   - 当前用户 A 的用户技能不出现在用户 B 的检索结果中。
5. `skill_doc` 池外兜底：
   - 对不在 `self._skills`、但能全局解析的技能，首次 `skill_call` 仍返回 `skill_doc`。
6. engine 纯净度：
   - `test_engine_purity_contract.py` 继续通过（engine 不 import `app.agents`、不硬编码业务技能名）。

### 会话测试

7. 同一 session 连续两次 `_build_initial_messages`（不同意图）→ `messages[0]["content"]` 完全一致（前缀稳定）。
8. 显式 `system_prompt` 不被追加技能段（保留现有 `test_session_explicit_prompt_not_overridden` 语义）。
9. `_route_system_prompt` 不再改变 prompt；现有 `test_session_routes_catalog_on_first_run` / `test_session_catalog_stable_on_second_run` 需按新契约重写。

### 集成测试

10. 真实 registry：
   - 全量池（无 creation_type）技能段 < 7,000 字符；`short_video` 池技能段 ≤ 4,500 字符；
   - `find_skills("数据报表")` 返回 `data_report`；
   - `find_skills("帮我做音乐卡点视频")` 返回 `beat-sync-video`；
   - 任何技能名都能被 `get_skill_class_by_name` 解析（执行侧不受影响）。

### 回归

11. `test_skill_doc_attached_on_first_call_only` 等 P2 测试保持通过。
12. 未知技能兜底：返回 `did_you_mean` 且包含最接近技能。
13. `test_build_skills_creation_type_filtering` / `test_build_skills_image_text_has_required_tools` 在 `vl_analyze` 加入 `ALWAYS_LOAD_SKILLS` 后仍通过（需要时同步更新断言）。

## 12. 兼容与迁移

- 改动集中在 `engine/reactor/prompt.py`、`tools/skill_router.py`、`engine/reactor/primitives.py`、`engine/reactor/session.py`、`engine/protocol/dispatch_hooks.py`、`core/skill_registry.py`、`agents/registry.py`、`engine/reactor/templates/skills.md`。
- 现有依赖"首轮路由"的测试会失败，属于**有意变更契约**，需同步重写：
  - `tests/test_skill_catalog_routing.py::test_session_routes_catalog_on_first_run`
  - `tests/test_skill_catalog_routing.py::test_session_catalog_stable_on_second_run`
  - `tests/test_skill_catalog_routing.py::test_extra_names_deduped_against_selected`
  - `tests/test_skill_catalog_routing.py::test_real_registry_routed_catalog_size`
- 以下契约测试必须保持通过（设计上不能破坏）：
  - `tests/contract/test_engine_purity_contract.py::test_usage_hint_aggregates_into_catalog`
  - `tests/contract/test_engine_purity_contract.py` 中 engine 不 import `app.agents` / 不硬编码业务名的检查
- `vl_analyze` 加入 `ALWAYS_LOAD_SKILLS` 是有意变更，需同步检查 `test_build_skills_creation_type_filtering` 等断言。
- `SkillRouter.select_skills(enforce_priority=True)` 暂时保留，供其他调用方与回滚；主链路不再依赖它。
- 不新增数据库字段、不改 API schema、不改前端。

## 13. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 模型不主动调 `find_skills` | 退化到只用常驻技能，找不到长尾 | skills.md 写明确纪律；`skill_call` 未知名兜底返回候选；L1 名字始终可见 |
| 词法排序质量不如向量 | 检索 Top N 不含目标 | 147 规模下触发词 + 名称匹配足够；上线后收集 miss 日志，再考虑 embedding |
| L1 名单仍然很长（全量池 134 个） | 模型扫读负担 | 按类分组 + 每类计数；常驻高频技能已在 L0；filtered 池显著更小 |
| 池外技能可执行但无 `skill_doc` | 首调缺参、反复失败 | §4.0 要求 `_build_skill_doc` 增加全局兜底；纳入测试 |
| `usage_hint` 从目录消失 | 确认闸门被绕过（未确认直接出片） | L1 保留 hint 缩进行；`find_skills` 返回 hint；契约测试锁定 |
| engine 硬编码业务技能名 | 违反纯净度契约、CI 失败 | 常驻名单由 `core_skill_names` 参数注入；契约测试锁定 |
| 分类元数据腐化 | L0 代表性下降 | `examples` 用测试校验必须存在；CI 检查每个技能都有 category |
| prompt 体积回升 | token 成本 | 体积预算测试（全量池技能段 < 7,000，filtered ≤ 4,500） |

## 14. 留给实现者的决定

- `CATEGORY_META.examples` 的具体技能名（每类 3 个）。
- `search_skills` 的权重微调（以上为初始值）。
- 全局兜底最多补 3 条的具体数值（实现时可调）。
- `_route_system_prompt` 是保留死代码一版还是直接删除（建议保留一版并标注 deprecated）。
- 是否把 `find_skills` 的中文二字组重合率做成可选依赖（jieba 已安装则启用）。
