# Skill 分层发现与渐进式披露 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 147 个技能的目录从「80 字硬截断 + 只展开 40 个 + 首轮冻结」改成「分类摘要 + 常驻技能展开 + 其余列名 + `find_skills` 按需检索」的三层渐进披露，保证技能零丢失、描述保留「何时用」、主 prompt 跨轮稳定。

**Architecture:** system prompt 只保留静态的 L0 分类摘要与 13 个常驻技能、L1 分组名单；模型不确定时调用只读 Primitive `find_skills`，它先搜当前会话技能池、再全局兜底（带 `source` 标注），返回完整 description、`usage_hint` 与必填参数。首轮路由重写与 40 条展开上限删除，`skill_call` 未知名时返回 `did_you_mean`。

**Tech Stack:** Python 3.12、pytest、pydantic、现有 ReAct JSON 协议、现有 SkillRegistry / SkillRouter / ReactorSession，无新依赖。

**Spec:** `docs/superpowers/specs/2026-11-20-skill-progressive-disclosure-design.md`

## Global Constraints

- 不新增第三方依赖；不引入 function calling，继续走 ReAct JSON。
- engine 纯净度（`tests/contract/test_engine_purity_contract.py`）：
  - `app/engine/` 模块级禁止 `import app.skills.*` / `import app.agents.*`；
  - `app/engine/` 业务工具名禁词（含 `vl_analyze`、`multi_image_video` 等）不得出现在非白名单文件；
  - `prompt.py` 不得出现任何业务技能名字面量。
- `_DESC_MAX_CHARS = 80` 仅保留给参数描述截断；目录技能描述使用新的 `_DESC_CATALOG_MAX_CHARS = 160`。
- 发现范围：L0/L1 用会话技能池；`find_skills` 池优先、全局兜底，全局补位最多 3 条，结果带 `source: "pool" | "global"`。
- 所有用户可见文案用中文。
- 体积预算：全量池技能段 ≤ 7,000 字符；filtered 池（如 `short_video`）技能段 ≤ 4,500 字符（spec §10；含 L1 必须保留的 `usage_hint` 安全纪律行）。
- `test_usage_hint_aggregates_into_catalog` 必须保持通过：`usage_hint` 不能只留到 `skill_doc`。
- 不提交任何密钥、`.env`、本地配置。

## Review Focus

以下五类输入是 spec 隐含、但容易被实现漏掉的，分别由对应任务的测试锁定：

1. **长描述且「当用户…时使用」在 160 字之后**（音频/视频类技能大量存在）→ 目录必须仍包含该片段，不能被硬切成半句。测试在 Task 2。
2. **filtered 会话（池约 30）里检索池外技能**（如 `data_report`、`remove-bg`）→ 必须通过全局兜底返回 `source="global"`，且首次 `skill_call` 仍返回 `skill_doc`。测试在 Task 3 / Task 4。
3. **只有名字出现在 L1 的技能**（如 `auto_short_video` / `multi_image_video`）→ 其「两步走 / `refine_shots`」确认纪律必须仍在目录里，不能等首次调用后才出现。测试在 Task 2。
4. **同一轮 `skill_create` 新建的用户技能** → 下一次 `find_skills` 可见；其他用户不可见。测试在 Task 1 / Task 3。
5. **模型把 `find_skills` 当技能名调 `skill_call`** → 必须返回可执行的 `did_you_mean`，而不是裸 `unknown skill`。测试在 Task 4。

---

### Task 1: 分类元数据、确定性检索、用户技能遍历

**Files:**
- Modify: `backend/app/tools/skill_router.py:44-58`（`CategoryMeta` 与 `CATEGORY_META`）
- Modify: `backend/app/tools/skill_router.py`（文件末尾新增 `search_skills`）
- Modify: `backend/app/core/skill_registry.py:291-296`（`all_skill_classes` 改为委托 `iter_skill_classes`）
- Create: `backend/tests/test_skill_router_search.py`
- Modify: `backend/tests/test_skill_registry.py`

**Interfaces:**
- Consumes: 现有 `infer_category(skill) -> SkillCategory`、`Skill` 基类。
- Produces:
  - `CategoryMeta(label: str, icon: str, description: str, examples: tuple[str, ...] = ())`
  - `search_skills(skills: list[Any], query: str, category: str | SkillCategory | None = None, top_k: int = 8) -> list[dict[str, Any]]`，每项 `{"skill": Any, "name": str, "category": SkillCategory, "score": float}`，按 `score` 降序、`name` 升序。
  - `SkillRegistry.iter_skill_classes(user_id: str = "") -> list[type[Skill]]`，用户同名技能覆盖系统技能。
  - `SkillRegistry.all_skill_classes() -> list[type[Skill]]` 行为不变（等价 `iter_skill_classes("")`）。

- [ ] **Step 1: 写失败测试（检索与分类元数据）**

创建 `backend/tests/test_skill_router_search.py`：

```python
from app.tools.skill_router import CATEGORY_META, search_skills


class _S:
    def __init__(self, name, desc="", triggers=(), category="create"):
        self.name = name
        self.description = desc
        self.trigger_words = list(triggers)
        self.skill_category = category
        self.node_type = ""


def test_name_exact_ranks_first():
    skills = [
        _S("data_report", "报表"),
        _S("data_tracker", "数据跟踪"),
        _S("report_plus", "报表增强"),
    ]
    out = search_skills(skills, "data_report", top_k=3)
    assert out[0]["name"] == "data_report"


def test_trigger_word_boosts_match():
    skills = [_S("alpha", "普通"), _S("beta", "普通", triggers=["卡点视频"])]
    out = search_skills(skills, "帮我做一个卡点视频", top_k=2)
    assert out[0]["name"] == "beta"


def test_category_filter_excludes_other_categories():
    skills = [
        _S("a", "创建", category="create"),
        _S("b", "平台", category="platform"),
    ]
    out = search_skills(skills, "", category="platform", top_k=5)
    assert [r["name"] for r in out] == ["b"]


def test_no_match_returns_empty():
    assert search_skills([_S("a", "完全无关")], "量子力学", top_k=5) == []


def test_category_meta_examples_are_registered():
    from app.core.skill_registry import SkillRegistry, ensure_builtin_skills_registered

    ensure_builtin_skills_registered()
    names = {c.name for c in SkillRegistry.instance().all_skill_classes()}
    for cat, meta in CATEGORY_META.items():
        assert meta.examples, f"{cat} 缺少 examples"
        for name in meta.examples:
            assert name in names, f"{cat} 的代表技能不存在: {name}"
```

在 `backend/tests/test_skill_registry.py` 追加：

```python
def test_iter_skill_classes_user_overrides_system():
    from app.core.skill_base import Skill
    from app.core.skill_registry import SkillRegistry

    class Sys(Skill):
        node_type = "x"
        name = "dup"

        async def execute(self, inputs):
            return {}

    class User(Skill):
        node_type = "x"
        name = "dup"
        owner_user_id = "u1"

        async def execute(self, inputs):
            return {}

    reg = SkillRegistry()
    reg.register(Sys)
    reg.register(User)

    default = [c for c in reg.iter_skill_classes() if c.name == "dup"][0]
    assert default is Sys
    mine = [c for c in reg.iter_skill_classes("u1") if c.name == "dup"][0]
    assert mine is User
    others = [c for c in reg.iter_skill_classes("u2") if c.name == "dup"][0]
    assert others is Sys
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_skill_router_search.py tests/test_skill_registry.py::test_iter_skill_classes_user_overrides_system -q`
Expected: FAIL，`ImportError: cannot import name 'search_skills'` 或 `AttributeError: examples`。

- [ ] **Step 3: 实现分类元数据与 `search_skills`**

`CategoryMeta` 增加字段并给出默认值：

```python
@dataclass(frozen=True)
class CategoryMeta:
    label: str
    icon: str
    description: str
    examples: tuple[str, ...] = ()
```

`CATEGORY_META` 每类补 3 个已注册代表技能：

```python
SkillCategory.CREATE: CategoryMeta("创作", "🎨", "文案/卡片/图文/视频脚本", ("compose_card_deck", "generate_video", "card_xiaohongshu")),
SkillCategory.ANALYZE: CategoryMeta("分析", "🔍", "诊断/复盘/数据/竞品分析", ("vl_analyze", "comment_insights", "topic_evaluator")),
SkillCategory.OPERATE: CategoryMeta("运营", "📊", "画像/排期/热点/策略", ("xhs_search", "trending_topics", "spawn_agent")),
SkillCategory.AUDIT: CategoryMeta("审核", "🛡", "风险/合规/质量门禁", ("post_scorer", "persona_check", "publish_checklist")),
SkillCategory.DEV: CategoryMeta("开发", "🛠", "文件/浏览器/工作流", ("file_read", "file_write", "file_edit")),
SkillCategory.PLATFORM: CategoryMeta("平台", "🔌", "微信/飞书等外部平台", ("wechat_send_text", "feishu_wiki_doc", "email_send")),
```

在 `skill_router.py` 顶部补 `import re`，并在文件末尾实现（算法固定，照写）：

```python
def _han_bigrams(text: str) -> set[str]:
    chars = [c for c in text if "一" <= c <= "鿿"]
    return {chars[i] + chars[i + 1] for i in range(len(chars) - 1)}


def _name_tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if t}


def search_skills(
    skills: list[Any],
    query: str,
    category: str | SkillCategory | None = None,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    """确定性检索：名称精确 > 触发词 > 描述包含 > 名称 token / 中文二字组重合。"""
    q = (query or "").strip().lower()
    q_tokens = _name_tokens(q)
    cat_filter = category
    if isinstance(cat_filter, str) and cat_filter:
        try:
            cat_filter = SkillCategory(cat_filter)
        except ValueError:
            cat_filter = None

    results: list[dict[str, Any]] = []
    for skill in skills:
        cat = infer_category(skill)
        if cat_filter is not None and cat != cat_filter:
            continue
        name = (getattr(skill, "name", "") or "").lower()
        desc = (getattr(skill, "description", "") or "").lower()
        triggers = [
            t.lower()
            for t in (getattr(skill, "trigger_words", []) or [])
            if isinstance(t, str) and t
        ]

        score = 0.0
        if q:
            if name == q:
                score += 10
            if q in name or (name and name in q):
                score += 6
            score += 5 * min(3, sum(1 for t in triggers if t in q))
            if q in desc:
                score += 4
            name_tokens = _name_tokens(name)
            if q_tokens and name_tokens:
                score += 3 * len(q_tokens & name_tokens)
            qb = _han_bigrams(q)
            db = _han_bigrams(desc + " " + name + " " + " ".join(triggers))
            if qb and db:
                score += 3 * (len(qb & db) / len(qb))
        else:
            score = 1.0

        if score > 0:
            results.append(
                {
                    "skill": skill,
                    "name": getattr(skill, "name", ""),
                    "category": cat,
                    "score": round(score, 3),
                }
            )

    results.sort(key=lambda r: (-r["score"], r["name"]))
    return results[: max(1, top_k)]
```

- [ ] **Step 4: 实现 `iter_skill_classes`**

`SkillRegistry` 新增：

```python
def iter_skill_classes(self, user_id: str = "") -> list[type[Skill]]:
    """合并系统技能与指定用户的用户技能（用户同名覆盖系统）。"""
    merged: dict[str, type[Skill]] = {}
    for skills_map in self._skills.values():
        for name, cls in skills_map.items():
            merged[name] = cls
    if user_id:
        for skills_map in self._user_skills.get(user_id, {}).values():
            for name, cls in skills_map.items():
                merged[name] = cls
    return list(merged.values())
```

`all_skill_classes()` 改为 `return self.iter_skill_classes("")`。

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_skill_router_search.py tests/test_skill_registry.py -q`
Expected: PASS。

- [ ] **Step 6: 提交**

```bash
git add backend/app/tools/skill_router.py backend/app/core/skill_registry.py backend/tests/test_skill_router_search.py backend/tests/test_skill_registry.py
git commit -m "feat(skills): add category examples, deterministic search, user-aware iteration"
```

---

### Task 2: 目录渲染、静态 prompt、常驻名单注入、模板协议

本任务一次性完成「新目录 + 会话接线」，保证提交后 `test_prompt_assembler.py` 与 `test_skill_catalog_routing.py` 同时绿灯。

**Files:**
- Modify: `backend/app/engine/reactor/prompt.py:23-28,132-222,252-285`
- Modify: `backend/app/engine/reactor/session.py:68,97-129,1604-1650,2937-3025`
- Modify: `backend/app/agents/registry.py:211-231,333-384`
- Modify: `backend/app/api/routers/reactor.py:80-85`
- Modify: `backend/app/engine/reactor/templates/skills.md`
- Rewrite: `backend/tests/test_prompt_assembler.py`
- Rewrite: `backend/tests/test_skill_catalog_routing.py`
- Keep green: `backend/tests/contract/test_engine_purity_contract.py`

**Interfaces:**
- Consumes: Task 1 的 `CATEGORY_META`、`SkillCategory`、`infer_category`。
- Produces:
  - `_DESC_CATALOG_MAX_CHARS = 160`
  - `_truncate_desc(desc: str, limit: int = 160) -> str`
  - `build_skill_catalog(skills: list | None, core_skill_names: list[str] | None = None) -> str`
  - `build_skill_catalog_section(skills: list | None, core_skill_names: list[str] | None = None) -> str`（删除 `extra_names`）
  - `get_reactor_system_prompt(skills=None, user_message="", creation_type=None, core_skill_names=None) -> str`（删除 `extra_skill_names`）
  - `ReactorSession.__init__(..., core_skill_names: list[str] | None = None)`
  - `build_reactor_session(..., core_skill_names: list[str] | None = None)`
  - `ALWAYS_LOAD_SKILLS` 包含 `"vl_analyze"`（13 个）。
  - `_build_initial_messages` 不再调用 `_route_system_prompt`。

- [ ] **Step 1: 重写目录测试（先写失败断言）**

重写 `backend/tests/test_prompt_assembler.py`。保留 `_CommonSchema`、`_UniqueSchema`、`_EmptySchema`、全部 `build_skill_doc` 测试；`_FakeSkill` 增加分类字段：

```python
class _FakeSkill:
    def __init__(self, name, description="", usage_hint="", schema=None,
                 category="create", node_type=""):
        self.name = name
        self.description = description
        self.usage_hint = usage_hint
        self.input_schema = schema
        self.skill_category = category
        self.node_type = node_type
```

删除旧测试：`test_common_params_deduped_to_single_line`、`test_catalog_entries_minimal_without_own_params`、`test_desc_truncated_to_max_chars`、`test_all_optional_schema_gets_no_required_line`。新增/替换：

```python
def test_catalog_has_category_digest_and_grouped_names():
    skills = [_FakeSkill("s1", "d1"), _FakeSkill("p1", "dp", category="platform")]
    catalog = build_skill_catalog(skills)
    assert "### 技能分类" in catalog
    assert "创作(create)" in catalog
    assert "平台(platform)" in catalog
    assert "s1" in catalog and "p1" in catalog


def test_core_skill_expanded_with_description_and_required_params():
    catalog = build_skill_catalog(
        [_FakeSkill("u1", "du", schema=_UniqueSchema)], core_skill_names=["u1"]
    )
    assert "- u1 — du" in catalog
    assert "必填: query:str — 搜索词" in catalog


def test_non_core_skill_listed_by_name_without_description():
    catalog = build_skill_catalog([_FakeSkill("s1", "这段描述不应出现")])
    assert "s1" in catalog
    assert "这段描述不应出现" not in catalog


def test_usage_hint_preserved_for_non_core_skill():
    catalog = build_skill_catalog(
        [_FakeSkill("v1", "d", usage_hint="第一步先确认\n第二步再执行")]
    )
    assert "第一步先确认" in catalog
    assert "第二步再执行" in catalog


def test_truncation_keeps_when_to_use_clause():
    desc = "做什么。" + "填充" * 80 + "当用户说去背景、抠图时使用。" + "补充" * 80
    catalog = build_skill_catalog([_FakeSkill("d1", desc)], core_skill_names=["d1"])
    line = next(l for l in catalog.splitlines() if l.startswith("- d1 —"))
    assert "当用户说去背景、抠图时使用" in line


def test_truncation_ends_with_ellipsis_when_cut():
    desc = "超长描述" * 100
    catalog = build_skill_catalog([_FakeSkill("x1", desc)], core_skill_names=["x1"])
    line = next(l for l in catalog.splitlines() if l.startswith("- x1 —"))
    assert line.endswith("…")


def test_catalog_contains_every_pool_name():
    skills = [_FakeSkill(f"s{i}") for i in range(5)]
    catalog = build_skill_catalog(skills, core_skill_names=["s0"])
    for s in skills:
        assert s.name in catalog


def test_find_skills_is_not_a_skill_entry():
    catalog = build_skill_catalog([_FakeSkill("s1")], core_skill_names=["s1"])
    assert "- find_skills —" not in catalog
    assert "find_skills 是工具" in catalog


def test_section_renders_with_template():
    section = build_skill_catalog_section([_FakeSkill("s1", "d1")])
    assert "## 可用技能" in section
    assert "find_skills" in section
    assert "skill_call" in section
    assert "skill_doc" in section
    assert build_skill_catalog_section([]) == ""


@pytest.mark.integration
def test_real_registry_catalog_size():
    from app.core.skill_registry import SkillRegistry, ensure_builtin_skills_registered

    ensure_builtin_skills_registered()
    classes = SkillRegistry.instance().all_skill_classes()
    core = ["file_read", "file_write", "file_edit", "vl_analyze",
            "url_collect", "video_transcribe", "feishu_file_ops",
            "feishu_wiki_doc", "feishu_bitable", "wechat_send_text",
            "wechat_send_file", "email_send", "skill_create"]
    catalog = build_skill_catalog(classes, core_skill_names=core)
    assert len(classes) > 100
    assert "- find_skills —" not in catalog
    assert len(catalog) < 7000
```

- [ ] **Step 2: 重写会话测试（同一提交内）**

在 `backend/tests/test_skill_catalog_routing.py`：
- 保留 `test_triggered_beats_hot_truncation`、`test_cold_requires_trigger_under_enforce_priority`、`test_build_skills_creation_type_filtering`、`test_build_skills_image_text_has_required_tools`、`test_feishu_file_ops_trigger_matches_generic_feishu`、`test_build_skills_whitelist_exact`、P2 `skill_doc` 系列测试。
- 删除 `test_session_routes_catalog_on_first_run`、`test_session_catalog_stable_on_second_run`、`test_session_routing_failure_falls_back_to_full_catalog`、`test_extra_names_block_rendering`、`test_extra_names_deduped_against_selected`、`test_real_registry_routed_catalog_size`。
- `_FakeSkill` 增加 `skill_category = category`、`node_type = ""`。
- 在 `test_build_skills_creation_type_filtering` 追加：

```python
assert "vl_analyze" in {getattr(s, "name", "") for s in short_video}
```

- 新增：

```python
def _make_static_session():
    skills = [_FakeSkill("h00"), _FakeSkill("h01"), _FakeSkill("h02")]
    return ReactorSession(skills=skills, core_skill_names=["h00"]), skills


def test_system_prompt_is_static_across_turns():
    session, _ = _make_static_session()
    m1 = session._build_initial_messages("做一张卡片", None)
    m2 = session._build_initial_messages("发一条飞书消息", None)
    assert m1[0]["content"] == m2[0]["content"]
    assert session._prompt_routed is False


def test_core_skill_expanded_and_others_listed():
    session, skills = _make_static_session()
    sp = session.system_prompt
    assert "- h00 —" in sp
    for s in skills:
        assert s.name in sp
    assert "### 技能分类" in sp


def test_explicit_prompt_not_overridden():
    session = ReactorSession(system_prompt="CUSTOM PROMPT", skills=[_FakeSkill("h00")])
    msgs = session._build_initial_messages("任意意图", None)
    assert msgs[0]["content"] == "CUSTOM PROMPT"
```

- [ ] **Step 3: 运行测试确认失败**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_prompt_assembler.py tests/test_skill_catalog_routing.py -q`
Expected: FAIL（`TypeError: build_skill_catalog() got an unexpected keyword argument 'core_skill_names'` / `ReactorSession.__init__() got an unexpected keyword argument 'core_skill_names'`）。

- [ ] **Step 4: 实现截断与目录渲染**

在 `prompt.py` 增加：

```python
_DESC_CATALOG_MAX_CHARS = 160
_WHEN_TO_USE_RE = re.compile(r"当用户[^。；;]{0,150}?时使用")
```

`_truncate_desc` 规则（逐步实现）：

```python
def _truncate_desc(desc: str, limit: int = _DESC_CATALOG_MAX_CHARS) -> str:
    text = re.sub(r"\s+", " ", (desc or "").strip())
    if len(text) <= limit:
        return text
    match = _WHEN_TO_USE_RE.search(text)
    if match:
        clause = match.group(0)
        if len(clause) >= limit:
            return clause[: limit - 1] + "…"
        prefix = text[: match.start()].rstrip("、，,;； ")
        room = limit - len(clause)
        prefix = prefix[: max(0, room)].rstrip("、，,;； ")
        return (prefix + clause) + "…"
    cut = max(text.rfind("。", 0, limit), text.rfind("；", 0, limit), text.rfind(";", 0, limit))
    if cut >= 40:
        return text[: cut + 1] + "…"
    return text[: limit - 1] + "…"
```

`build_skill_catalog` 渲染结构固定为：

1. `### 技能分类（不确定用哪个时，先调 find_skills 检索；find_skills 是工具，不要放进 skill_call）`
2. 每个非空类别一行：`- {icon} {label}({cat.value})：{count} 个，如 {examples 用顿号连接}`
3. 空行；若 `core_skill_names` 与技能池有交集，输出 `### 常驻技能（直接可用）`：
   - `- {name} — {_truncate_desc(desc)}`
   - 有必填字段时追加 `  必填: {_render_required_params(schema)}`
   - 有 `usage_hint` 时逐行以两个空格缩进追加
4. 空行；`### 其他技能（按类别列出；不确定时先调 find_skills）`
5. 每个有非核心技能的类别：
   - `**{icon} {label}（{count}）**：{名字用顿号连接}`
   - 该类别中每个带 `usage_hint` 的技能追加：
     - `  - {name} 用法说明：`
     - hint 的每个非空行以四个空格缩进
6. 不再输出「通用参数」行、不再输出独立参数行。

在 `prompt.py` 顶部添加 `from app.tools.skill_router import CATEGORY_META, SkillCategory, infer_category`（engine 纯净度只禁 `app.skills` / `app.agents`，`app.tools` 允许）。

`build_skill_catalog_section` 删除 `extra_names`，直接调用 `build_skill_catalog(skills, core_skill_names)` 后套模板。`get_reactor_system_prompt` 删除 `extra_skill_names`，新增 `core_skill_names=None` 并透传。

同步更新 `session._route_system_prompt` 的内部调用（删除 `extra_skill_names`，改传 `core_skill_names=[]`）；本任务 Step 7 会删除该调用点。

- [ ] **Step 5: 更新 `templates/skills.md`**

整段替换为（保留 `{{ }}` 转义）：

```markdown
## 可用技能（通过 skill_call 调用）

{skill_catalog}

skill_call 用法：{{"name": "skill_call", "arguments": {{"skill": "技能名", "arguments": {{该技能的参数}}}}}}
find_skills 用法：{{"name": "find_skills", "arguments": {{"query": "自然语言描述要做什么", "category": "可选：create/analyze/operate/audit/dev/platform", "top_k": 8}}}}
- 不确定该用哪个技能、或需求跨越多个类别时，先调 find_skills 检索，不要凭空猜技能名
- 目录只展示当前会话的常用技能池；find_skills 会先搜池、再兜底检索全部已注册技能（结果里的 source=pool/global）
- find_skills 返回完整描述、usage_hint 和必填参数，拿到后再按 skill_call 调用
- 技能条目下的「必填: ...」是硬约束：调用时这些字段一个都不能少
- 每个技能首次调用会在返回值里附 skill_doc（完整用法纪律 + 未截断参数说明），之后不再附——调用失败或结果不符预期时优先参照 skill_doc 修正参数重试
- 技能失败返回 {{"ok": false, "error": ...}} 时，思考原因后换参数重试或向用户说明，不要反复用同样参数撞同一堵墙（同一调用连刷 3 步会被强制终止）
- 各技能条目下的「用法说明」是该技能的专属调用纪律（如确认闸门、两步流程），必须遵守
- find_skills 是工具，不是技能：不要调用 skill_call(skill="find_skills")
```

- [ ] **Step 6: 给会话与工厂加参数、注入常驻名单**

`ReactorSession.__init__` 签名末尾增加 `core_skill_names: list[str] | None = None`，构造函数内：

```python
self._core_skill_names = list(core_skill_names) if core_skill_names else []
```

构造 `system_prompt` 时传入：

```python
self.system_prompt = system_prompt or get_reactor_system_prompt(
    skills=self._skills,
    user_message=getattr(self, "_initial_message", ""),
    creation_type=self._creation_type,
    core_skill_names=self._core_skill_names,
)
```

`build_reactor_session` 同样新增 `core_skill_names` 参数并传给 `ReactorSession`。

`backend/app/agents/registry.py`：
- 在 `ALWAYS_LOAD_SKILLS` 中加入 `"vl_analyze"`（建议放在 `"file_write"` 之后）。
- `build_session` 调用 `build_reactor_session` 时增加 `core_skill_names=list(ALWAYS_LOAD_SKILLS)`。

`backend/app/api/routers/reactor.py`：`reactor_run` 中延迟 import `from app.agents.registry import ALWAYS_LOAD_SKILLS`，`build_reactor_session(..., core_skill_names=list(ALWAYS_LOAD_SKILLS))`。

- [ ] **Step 7: 删除首轮路由调用**

`_build_initial_messages` 第一行 `self._route_system_prompt(user_intent)` 删除。`_route_system_prompt` 方法保留但标注 `# deprecated: 2026-11 起主链路不再调用，仅作回滚参考`。

- [ ] **Step 8: 运行测试确认通过**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_prompt_assembler.py tests/test_skill_catalog_routing.py tests/contract/test_engine_purity_contract.py -q`
Expected: PASS（含 `test_usage_hint_aggregates_into_catalog`、`test_prompt_has_no_business_names`）。

- [ ] **Step 9: 提交**

```bash
git add backend/app/engine/reactor/prompt.py backend/app/engine/reactor/session.py backend/app/engine/reactor/templates/skills.md backend/app/agents/registry.py backend/app/api/routers/reactor.py backend/tests/test_prompt_assembler.py backend/tests/test_skill_catalog_routing.py
git commit -m "feat(prompt): static categorized skill catalog with resident entries"
```

---

### Task 3: `find_skills` Primitive 与上下文钩子

**Files:**
- Modify: `backend/app/engine/protocol/dispatch_hooks.py`（新增 `FindSkillsContextHook`）
- Modify: `backend/app/engine/reactor/primitives.py:373-393` 附近（新增 `FindSkillsPrimitive`）、`:697-712`（注册）
- Modify: `backend/app/engine/reactor/session.py:104-107,2335-2339`
- Create: `backend/tests/test_find_skills.py`

**ContextVar 机制（实现裁定）**：技能池与 `user_id` 通过 `app/engine/protocol/skill_context.py` 的 `current_skill_pool` / `current_user_id` 传递，由 `_dispatch` 仅包住真正执行段 set/reset。**不给 `DispatchContext` 加 `skill_pool` 字段，也不把 `_skill_pool` 塞进 tool args**——活对象列表会撑爆 Guardian 的 `str(arguments)` 且无法经 HttpTransport 序列化。

**Interfaces:**
- Consumes: Task 1 的 `search_skills` / `iter_skill_classes`。
- Produces:
  - `DispatchContext(run_context, workflow_id, turn_id, user_id: str = "")`（无 `skill_pool` 字段）
  - `FindSkillsContextHook()`，在 `pre_execute` 为 `find_skills` / `skill_call` 注入 `_user_id`。
  - `FindSkillsPrimitive`，`name = "find_skills"`，输入 `query: str = ""`、`category: str = ""`、`top_k: int = 8`；返回 `{"ok": True, "query", "matched": [...], "total_matched", "hint"}`。
  - `matched` 每项：`{"name", "category", "source", "description", "usage_hint"?, "required_params", "score"}`。

- [ ] **Step 1: 写失败测试**

创建 `backend/tests/test_find_skills.py`：

```python
import pytest
from pydantic import BaseModel, Field

from app.core.skill_base import Skill
from app.core.skill_registry import SkillRegistry
from app.engine.protocol.dispatch_hooks import DispatchContext, FindSkillsContextHook
from app.engine.reactor.primitives import FindSkillsPrimitive


class _Schema(BaseModel):
    query: str = Field(description="检索词")


class _S:
    def __init__(self, name, desc="", triggers=(), category="create", schema=None):
        self.name = name
        self.description = desc
        self.trigger_words = list(triggers)
        self.skill_category = category
        self.node_type = ""
        self.input_schema = schema
        self.usage_hint = ""


@pytest.mark.asyncio
async def test_returns_full_description_and_required_params():
    long_desc = "把数据生成完整报告。" + "细节" * 120
    pool = [_S("data_report", long_desc, triggers=["报表"], schema=_Schema)]
    result = await FindSkillsPrimitive().execute(
        query="数据报表", _skill_pool=pool, _user_id="u1"
    )
    assert result["ok"] is True
    first = result["matched"][0]
    assert first["name"] == "data_report"
    assert len(first["description"]) > 160
    assert first["required_params"][0]["name"] == "query"
    assert first["source"] == "pool"


@pytest.mark.asyncio
async def test_global_fallback_marks_source(monkeypatch):
    class GlobalSkill(Skill):
        node_type = "produce"
        name = "data_report"
        description = "数据报表"
        trigger_words = ["报表"]

        async def execute(self, inputs):
            return {}

    monkeypatch.setattr(
        SkillRegistry, "iter_skill_classes", lambda self, user_id="": [GlobalSkill]
    )
    result = await FindSkillsPrimitive().execute(
        query="数据报表", _skill_pool=[_S("other", "无关")], _user_id="u1"
    )
    assert result["matched"][0]["name"] == "data_report"
    assert result["matched"][0]["source"] == "global"


@pytest.mark.asyncio
async def test_no_query_returns_category_digest():
    pool = [_S("a"), _S("b", category="platform")]
    result = await FindSkillsPrimitive().execute(_skill_pool=pool, _user_id="u1")
    assert result["ok"] is True
    assert "categories" in result
    assert result["categories"]["create"] == 1
    assert result["categories"]["platform"] == 1


@pytest.mark.asyncio
async def test_user_id_passed_to_registry(monkeypatch):
    seen = {}

    def fake_iter(self, user_id=""):
        seen["user_id"] = user_id
        return []

    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", fake_iter)
    await FindSkillsPrimitive().execute(query="报表", _skill_pool=[], _user_id="u1")
    assert seen["user_id"] == "u1"


@pytest.mark.asyncio
async def test_hook_injects_pool_and_user():
    pool = [_S("a")]
    ctx = DispatchContext(
        run_context={}, workflow_id="w", turn_id=None, skill_pool=pool, user_id="u1"
    )
    _, args = await FindSkillsContextHook().pre_execute("find_skills", {}, ctx)
    assert args["_skill_pool"] == pool
    assert args["_user_id"] == "u1"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_find_skills.py -q`
Expected: FAIL（`ImportError: cannot import name 'FindSkillsPrimitive'`）。

- [ ] **Step 3: 扩展 `DispatchContext` 与钩子**

`dispatch_hooks.py`：

```python
from dataclasses import dataclass, field
from typing import Any, Protocol

@dataclass
class DispatchContext:
    run_context: dict[str, Any]
    workflow_id: str
    turn_id: str | None
    skill_pool: list[Any] = field(default_factory=list)
    user_id: str = ""


class FindSkillsContextHook:
    """为 find_skills / skill_call 注入技能池与用户上下文。"""

    async def pre_clarify(self, name, args, ctx):
        return name, args

    async def pre_execute(self, name, args, ctx):
        if name not in ("find_skills", "skill_call"):
            return name, args
        if not args.get("_skill_pool"):
            args["_skill_pool"] = ctx.skill_pool
        if not args.get("_user_id"):
            args["_user_id"] = ctx.user_id or ctx.run_context.get("user_id", "")
        return name, args
```

- [ ] **Step 4: 在 session 中接线**

`session.py` 顶部从 `app.engine.protocol.dispatch_hooks` 的 import 中补上 `FindSkillsContextHook`。`ReactorSession.__init__` 的钩子链改为：

```python
self._dispatch_hooks = [
    SkillCallUnwrapHook(),
    FindSkillsContextHook(),
    *(dispatch_hooks or []),
]
```

`_dispatch` 构造 context 时增加：

```python
ctx = DispatchContext(
    run_context=getattr(self, "_run_context", {}) or {},
    workflow_id=self.workflow_id or "",
    turn_id=self.turn_id,
    skill_pool=list(self._skills),
    user_id=str((getattr(self, "_run_context", {}) or {}).get("user_id") or ""),
)
```

- [ ] **Step 5: 实现 `FindSkillsPrimitive`**

在 `primitives.py` 中新增。要点（实现者写具体辅助函数）：

- `name = "find_skills"`，`description` 用中文一句话，`required_permissions = []`。
- `execute` 读取 `query`、`category`、`top_k`（限制 1..15）、`_skill_pool`、`_user_id`。
- 无 `query` 且无 `category`：按池内技能统计 6 类数量，返回 `{"ok": True, "categories": {cat.value: count}, "hint": "..."}`。
- 其余情况（在 `execute` 内延迟 import `from app.tools.skill_router import search_skills`、`from app.core.skill_registry import SkillRegistry`）：
  1. 池检索：`search_skills(pool, query, category, top_k)`，结果标 `source="pool"`。
  2. 若结果数 < `top_k`：用 `SkillRegistry.instance().iter_skill_classes(user_id)` 取全局类，实例化后按 name 去重（池内优先），再 `search_skills(..., top_k=3)`，补位结果标 `source="global"`。
  3. 每条输出 `description`（上限 400 字）、`usage_hint`（有则原样）、`required_params`（复用 `_schema_param_spec`，只取 `required=True`）。
  4. 总字符数超过 3,000 时，从末尾丢弃条目。
  5. 无命中：`{"ok": True, "matched": [], "total_matched": 0, "hint": "未命中，可换关键词或用 category=create/analyze/..."}`。
- 把 `FindSkillsPrimitive()` 加入 `ALL_PRIMITIVES` 列表。

- [ ] **Step 6: 运行测试确认通过**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_find_skills.py -q`
Expected: PASS。

- [ ] **Step 7: 提交**

```bash
git add backend/app/engine/protocol/dispatch_hooks.py backend/app/engine/reactor/primitives.py backend/app/engine/reactor/session.py backend/tests/test_find_skills.py
git commit -m "feat(skills): add find_skills primitive with pool-first global fallback"
```

---

### Task 4: `skill_call` 未命中兜底与 `skill_doc` 池外解析

**Files:**
- Modify: `backend/app/engine/reactor/primitives.py:425-435`（未知技能分支）
- Modify: `backend/app/engine/reactor/session.py:2553-2560`（`_build_skill_doc`）
- Create: `backend/tests/test_skill_call_fallback.py`

**Interfaces:**
- Consumes: Task 3 的 `_skill_pool` 注入、Task 1 的 `search_skills` / `iter_skill_classes`。
- Produces:
  - 未知技能返回增加 `did_you_mean: list[{"name": str, "description": str}]`。
  - `_build_skill_doc(skill_name)` 在池内查不到时回退到 `get_skill_class_by_name(skill_name, user_id=...)`。

- [ ] **Step 1: 写失败测试**

创建 `backend/tests/test_skill_call_fallback.py`：

```python
import pytest

from app.core.skill_base import Skill
from app.core.skill_registry import SkillRegistry
from app.engine.reactor.primitives import SkillCallPrimitive
from app.engine.reactor.session import ReactorSession


class _ReportSkill(Skill):
    node_type = "produce"
    name = "data_report"
    description = "数据报表"
    trigger_words = ["报表"]

    async def execute(self, inputs):
        return {"ok": True}


@pytest.mark.asyncio
async def test_unknown_skill_returns_did_you_mean(monkeypatch):
    monkeypatch.setattr(
        SkillRegistry, "iter_skill_classes", lambda self, user_id="": [_ReportSkill]
    )
    result = await SkillCallPrimitive().execute(
        skill="xhs_report", arguments={}, _user_id="u1", _skill_pool=[]
    )
    assert result["ok"] is False
    assert result["did_you_mean"][0]["name"] == "data_report"
    assert "find_skills" in result["hint"]


def test_build_skill_doc_falls_back_to_registry(monkeypatch):
    class GlobalOnly(Skill):
        node_type = "produce"
        name = "global_only"
        description = "全局技能"
        usage_hint = "全局纪律"

        async def execute(self, inputs):
            return {}

    monkeypatch.setattr(
        "app.core.skill_registry.get_skill_class_by_name",
        lambda name, user_id="": GlobalOnly,
    )
    session = ReactorSession(skills=[])
    assert "全局纪律" in session._build_skill_doc("global_only")
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_skill_call_fallback.py -q`
Expected: FAIL（`KeyError: 'did_you_mean'` 或 `_build_skill_doc` 返回空）。

- [ ] **Step 3: 实现 `did_you_mean`**

在 `SkillCallPrimitive.execute` 的 `skill_cls is None` 分支，先构造候选池（`_skill_pool` 优先，再用 `SkillRegistry.instance().iter_skill_classes(user_id)` 补齐、按 name 去重；两处均在函数内延迟 import），调用 `search_skills(candidates, skill_name, top_k=5)`，返回：

```python
{
    "ok": False,
    "error": f"unknown skill: {skill_name}",
    "did_you_mean": [
        {"name": r["name"], "description": (getattr(r["skill"], "description", "") or "")[:80]}
        for r in matches
    ],
    "hint": "技能名见系统提示「可用技能」清单；也可先调 find_skills 检索",
}
```

不要硬编码任何业务技能名（engine 纯净度契约）。

- [ ] **Step 4: 实现 `_build_skill_doc` 兜底**

```python
def _build_skill_doc(self, skill_name: str) -> str:
    for s in self._skills:
        if getattr(s, "name", "") == skill_name:
            return build_skill_doc(s)
    try:
        from app.core.skill_registry import (
            ensure_builtin_skills_registered,
            get_skill_class_by_name,
        )

        ensure_builtin_skills_registered()
        user_id = str((getattr(self, "_run_context", {}) or {}).get("user_id") or "")
        cls = get_skill_class_by_name(skill_name, user_id=user_id)
        if cls is not None:
            return build_skill_doc(cls())
    except Exception:
        return ""
    return ""
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_skill_call_fallback.py tests/test_skill_catalog_routing.py -q`
Expected: PASS。

- [ ] **Step 6: 提交**

```bash
git add backend/app/engine/reactor/primitives.py backend/app/engine/reactor/session.py backend/tests/test_skill_call_fallback.py
git commit -m "fix(skills): suggest close matches for unknown skill and resolve out-of-pool docs"
```

---

### Task 5: 旧脚本清理与全量回归

**Files:**
- Modify: `backend/scripts/diag_skill_truncation.py`
- Modify: 任何仍引用已删除参数的调用点（`grep -rn "extra_skill_names\|extra_names" backend`）
- Test: 全量 `backend/tests`

**Interfaces:**
- Consumes: Task 1–4 的全部新接口。
- Produces: 无新接口；仓库内无过时调用。

- [ ] **Step 1: 更新诊断脚本**

`diag_skill_truncation.py`：
- `build_skill_catalog(skills)` → `build_skill_catalog(skills, core_skill_names=list(ALWAYS_LOAD_SKILLS))`；
- `build_skill_catalog_section(routing.selected_skills, None)` → `build_skill_catalog_section(routing.selected_skills)`；
- `get_reactor_system_prompt(..., extra_skill_names=[...])` → `get_reactor_system_prompt(..., core_skill_names=list(ALWAYS_LOAD_SKILLS))`；
- 增加打印：全量目录字符数，以及 `FindSkillsPrimitive` 对「数据报表」「卡点视频」「去背景」的命中结果。

- [ ] **Step 2: 搜索并清理过时调用**

Run: `cd backend && grep -rn "extra_skill_names\|extra_names" app tests scripts`
Expected: 无输出（除文档/注释）。若有，改为新参数或删除。

- [ ] **Step 3: 运行定向回归**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_prompt_assembler.py tests/test_skill_catalog_routing.py tests/test_find_skills.py tests/test_skill_call_fallback.py tests/test_skill_router_search.py tests/test_skill_registry.py tests/contract/test_engine_purity_contract.py -q`
Expected: PASS。

- [ ] **Step 4: 运行全量测试**

Run: `cd backend && PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests -q`
Expected: PASS（若既有无关测试因环境失败，记录失败项并确认与本变更无关，不得静默跳过）。

- [ ] **Step 5: 提交**

```bash
git add backend/scripts/diag_skill_truncation.py
git commit -m "chore(skills): update diagnostics for progressive disclosure APIs"
```

---

## Self-Review

- **Spec coverage**：§1 根因 → Task 2；§2 目标 → Task 2/3；§3 方案 C → Task 2/3；§4.0 范围 → Task 1/3/4；§4.1 L0 → Task 2；§4.2 L1 → Task 2；§4.3 find_skills → Task 3；§4.4 skill_doc → Task 4；§5 截断 → Task 2；§6 会话改动 → Task 2；§7 did_you_mean → Task 4；§8 模板 → Task 2；§9 分类治理 → Task 1；§10 体积（filtered ≤ 4,500）→ Task 2；§11 测试 → 各任务；§12 迁移 → Task 5。
- **类型一致性**：`core_skill_names` 在 `get_reactor_system_prompt` / `build_skill_catalog` / `build_skill_catalog_section` / `ReactorSession` / `build_reactor_session` 中同名同类型；`search_skills` 返回键在 Task 1/3/4 一致；`source` 取值固定为 `"pool" | "global"`。
- **Review Focus**：五类输入均有明确任务与测试（Task 2 两条截断/usage_hint；Task 3 全局兜底；Task 4 skill_doc 与 did_you_mean；Task 1 用户覆盖）。
- **Proportion**：计划以签名、断言与算法规则为主，未转录实现正文。
