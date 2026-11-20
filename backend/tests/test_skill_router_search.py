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


def test_empty_category_means_no_filter():
    skills = [
        _S("a", "创建", category="create"),
        _S("b", "平台", category="platform"),
    ]
    out = search_skills(skills, "", category="", top_k=5)
    assert sorted(r["name"] for r in out) == ["a", "b"]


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


def test_category_examples_match_their_declared_category():
    """L0 代表技能必须与 infer_category 的归类一致（否则分类摘要会自相矛盾）。"""
    from app.core.skill_registry import SkillRegistry, ensure_builtin_skills_registered
    from app.tools.skill_router import infer_category

    ensure_builtin_skills_registered()
    by_name = {c.name: c for c in SkillRegistry.instance().all_skill_classes()}
    for cat, meta in CATEGORY_META.items():
        assert meta.examples, f"{cat} 缺少 examples"
        for name in meta.examples:
            cls = by_name.get(name)
            assert cls is not None, f"{cat} 的代表技能不存在: {name}"
            actual = infer_category(cls)
            assert actual == cat, f"{cat} 示例 {name} 实际归类为 {actual.value}"
