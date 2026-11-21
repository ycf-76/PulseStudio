"""Reactor system prompt 组装测试：分层技能目录（L0 分类摘要 + 常驻 + L1 名单）。

验收标准：
1. L0 分类摘要：6 类按 CATEGORY_META 渲染数量与代表技能
2. L0 常驻技能：core_skill_names 命中的技能展开描述 + 必填参数 + usage_hint
3. L1 分组名单：非核心技能只列名字（不展开描述），usage_hint 纪律保留
4. 句子感知截断：保留「当用户…时使用」片段；任何截断以 … 结尾
5. 二层披露：build_skill_doc 输出完整纪律 + 未截断参数（required 无标记/可选有标记）
"""

import pytest
from pydantic import BaseModel, Field

from app.engine.reactor.prompt import (
    _DESC_CATALOG_MAX_CHARS,
    _REQUIRED_MAX_CHARS,
    _render_required_params,
    _truncate_desc,
    build_skill_catalog,
    build_skill_catalog_section,
    build_skill_doc,
)


class _UniqueSchema(BaseModel):
    query: str = Field(description="搜索词")
    limit: int = Field(default=10, description="数量上限")


class _EmptySchema(BaseModel):
    pass


class _FakeSkill:
    """build_skill_catalog 按 duck-typing 读取属性，无需真实 Skill 实例。"""

    def __init__(
        self, name, description="", usage_hint="", schema=None, category="create", node_type=""
    ):
        self.name = name
        self.description = description
        self.usage_hint = usage_hint
        self.input_schema = schema
        self.skill_category = category
        self.node_type = node_type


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


@pytest.mark.parametrize(
    "desc",
    [
        # when-to-use 分支：片段前有大量前缀，旧实现会返回 limit + 1
        "做什么。" + "填充" * 80 + "当用户说去背景、抠图时使用。" + "补充" * 80,
        # 句读分支：句号恰好落在 limit 前，旧实现 text[:cut+1] + … 超 1 字
        "句" * 159 + "。" + "尾" * 20,
        # 无句读硬切分支
        "超长描述" * 100,
    ],
)
def test_truncate_desc_never_exceeds_limit(desc):
    out = _truncate_desc(desc)
    assert len(out) <= _DESC_CATALOG_MAX_CHARS
    if len(desc) > _DESC_CATALOG_MAX_CHARS:
        assert out.endswith("…")


def test_catalog_contains_every_pool_name():
    skills = [_FakeSkill(f"s{i}") for i in range(5)]
    catalog = build_skill_catalog(skills, core_skill_names=["s0"])
    for s in skills:
        assert s.name in catalog


def test_catalog_names_exactly_once():
    """L0 条目名 ∪ L1 名单 = 技能池全集，且同一技能只出现一次（无重复）。"""
    skills = [_FakeSkill("core_a"), _FakeSkill("a1"), _FakeSkill("p1", category="platform")]
    catalog = build_skill_catalog(skills, core_skill_names=["core_a"])
    l0 = {
        line[2:].split(" — ")[0]
        for line in catalog.splitlines()
        if line.startswith("- ") and " — " in line
    }
    l1: set[str] = set()
    for line in catalog.splitlines():
        if not (line.startswith("**") and "**：" in line):
            continue
        for name in line.split("**：", 1)[1].split("、"):
            assert name not in l1, f"{name} 在 L1 重复出现"
            l1.add(name)
    assert not (l0 & l1), "同一技能不得同时出现在 L0 与 L1"
    assert (l0 | l1) == {s.name for s in skills}


def test_l0_examples_stay_within_filtered_pool():
    """filtered 池：L0「如 …」只能用池内技能，不足 3 个用池内该类补足。"""
    skills = [
        _FakeSkill("wechat_send_text", category="platform"),
        _FakeSkill("x1", category="platform"),
        _FakeSkill("x2", category="platform"),
        _FakeSkill("s1", category="create"),
    ]
    pool_names = {s.name for s in skills}
    catalog = build_skill_catalog(skills)
    digest_lines = [line for line in catalog.splitlines() if " 个，如 " in line]
    assert digest_lines, "分类摘要应包含「如 …」示例"
    for line in digest_lines:
        for name in line.split("如 ", 1)[1].split("、"):
            assert name in pool_names, f"L0 示例 {name} 不在当前技能池内"
    assert "如 wechat_send_text、x1、x2" in catalog
    assert "feishu_wiki_doc" not in catalog, "池外代表技能不得进入分类摘要"


def test_required_line_truncated_to_max_chars():
    """必填行截断：常驻技能的超长必填说明不超过 _REQUIRED_MAX_CHARS。

    单个字段的描述会先被 _DESC_MAX_CHARS=80 截断，整行撑不到 160；这里用
    两个必填字段让拼接结果必然超长，确保覆盖 _render_required_params 的
    `line[:max_chars]` 切片路径。
    """
    long_desc = "超长" * 120
    schema_cls = type(
        "S",
        (BaseModel,),
        {
            "__annotations__": {"q": str, "w": str},
            "q": Field(description=long_desc),
            "w": Field(description=long_desc),
        },
    )
    catalog = build_skill_catalog(
        [_FakeSkill("x", "d", schema=schema_cls)], core_skill_names=["x"]
    )
    required_lines = [ln for ln in catalog.splitlines() if ln.strip().startswith("必填: ")]
    assert len(required_lines) == 1
    content = required_lines[0].strip()[len("必填: ") :]
    # 先证明未截断长度确实超过上限（否则本用例没有覆盖切片路径）
    untruncated = _render_required_params(schema_cls, max_chars=10**9)
    assert len(untruncated) > _REQUIRED_MAX_CHARS
    assert len(content) <= _REQUIRED_MAX_CHARS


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
    from app.agents.registry import ALWAYS_LOAD_SKILLS
    from app.core.skill_registry import SkillRegistry, ensure_builtin_skills_registered

    ensure_builtin_skills_registered()
    classes = SkillRegistry.instance().all_skill_classes()
    catalog = build_skill_catalog(classes, core_skill_names=list(ALWAYS_LOAD_SKILLS))
    assert len(classes) > 100
    assert "- find_skills —" not in catalog
    assert len(catalog) < 7000


@pytest.mark.integration
def test_short_video_filtered_catalog_size():
    """filtered 会话（short_video）技能段 <= 4,500（spec §10 预算）。"""
    from app.agents.registry import ALWAYS_LOAD_SKILLS, _build_skills

    pool = _build_skills(None, "short_video")
    catalog = build_skill_catalog(pool, core_skill_names=list(ALWAYS_LOAD_SKILLS))
    assert len(catalog) <= 4500


def test_skill_doc_required_vs_optional_marks():
    """测试: skill_doc 的 required/(可选) 标记（回归 is_required bug）
    场景: schema 含 1 个 required 字段 + 1 个可选字段
    预期: required 无 (可选) 标记，可选字段有；纪律 hint 在 doc 中
    """
    skill = _FakeSkill("u", "d", usage_hint="第一步先确认", schema=_UniqueSchema)
    doc = build_skill_doc(skill)
    assert "第一步先确认" in doc, "纪律 hint 应进 skill_doc"
    assert "query:str — 搜索词," in doc
    assert "query:str — 搜索词 (可选)" not in doc
    assert "limit:int — 数量上限 (可选)" in doc


def test_skill_doc_full_description_not_truncated():
    """测试: skill_doc 描述不截断（与目录截断对照）
    场景: 字段描述超过 _DESC_MAX_CHARS
    预期: 目录不展开该技能描述，skill_doc 保留全文
    """
    long_field_desc = "超长" * 60  # 120 字符 > _DESC_MAX_CHARS
    schema_cls = type(
        "S",
        (BaseModel,),
        {"__annotations__": {"q": str}, "q": Field(description=long_field_desc)},
    )
    skill = _FakeSkill("x", "d", schema=schema_cls)
    catalog = build_skill_catalog([skill])
    doc = build_skill_doc(skill)
    assert long_field_desc not in catalog
    assert long_field_desc in doc


def test_skill_doc_empty_schema_no_param_line():
    """测试: 无字段 schema 的 skill_doc
    预期: 只有 hint 行，无参数行；目录也不出现「参数: 无」
    """
    skill = _FakeSkill("e", "de", usage_hint="无需参数", schema=_EmptySchema)
    catalog = build_skill_catalog([skill])
    doc = build_skill_doc(skill)
    assert "  参数: 无" not in catalog
    assert "参数: " not in doc
    assert "无需参数" in doc
