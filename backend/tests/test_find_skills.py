import pytest
from pydantic import BaseModel, Field

from app.core.skill_base import Skill
from app.core.skill_registry import SkillRegistry
from app.engine.governance.guardian import Guardian, GuardianAction
from app.engine.protocol.dispatch_hooks import DispatchContext, FindSkillsContextHook
from app.engine.protocol.skill_context import current_skill_pool, current_user_id
from app.engine.reactor.primitives import FindSkillsPrimitive
from app.engine.reactor.session import ReactorSession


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
async def test_no_query_returns_category_digest_with_examples():
    pool = [_S("a"), _S("b", category="platform")]
    result = await FindSkillsPrimitive().execute(_skill_pool=pool, _user_id="u1")
    assert result["ok"] is True
    assert "categories" in result
    assert result["categories"]["create"] == 1
    assert result["categories"]["platform"] == 1
    # examples：每类最多 3 个池内技能名；无池内技能的类别不出现
    assert result["examples"]["create"] == ["a"]
    assert result["examples"]["platform"] == ["b"]
    assert "dev" not in result["examples"]


@pytest.mark.asyncio
async def test_no_query_examples_prefer_category_meta():
    pool = [_S("z1"), _S("card_xiaohongshu")]
    result = await FindSkillsPrimitive().execute(_skill_pool=pool, _user_id="u1")
    examples = result["examples"]["create"]
    assert examples[0] == "card_xiaohongshu", "CATEGORY_META 代表技能应优先"
    assert "z1" in examples
    assert len(examples) <= 3


@pytest.mark.asyncio
async def test_category_only_lists_all_names_with_first_30_descriptions(monkeypatch):
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": [])
    pool = [
        _S(f"create_{i:02d}", desc=f"第{i}个技能描述", category="create") for i in range(35)
    ]
    result = await FindSkillsPrimitive().execute(
        category="create", _skill_pool=pool, _user_id="u1"
    )
    assert result["ok"] is True
    assert result["total_matched"] == 35
    assert len(result["matched"]) == 35
    assert [m["name"] for m in result["matched"]] == [s.name for s in pool]
    assert all(m["source"] == "pool" for m in result["matched"])
    for item in result["matched"][:30]:
        assert "description" in item
        assert len(item["description"]) <= 80
    assert all("description" not in item for item in result["matched"][30:])
    assert "query" in result["hint"]


@pytest.mark.asyncio
async def test_category_only_sorts_hot_first(monkeypatch):
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": [])
    hot = _S("zz_hot", category="create")
    hot.skill_priority = "hot"
    cold = _S("aa_cold", category="create")
    cold.skill_priority = "cold"
    warm = _S("mm_warm", category="create")
    warm.skill_priority = "warm"
    result = await FindSkillsPrimitive().execute(
        category="create", _skill_pool=[cold, hot, warm], _user_id="u1"
    )
    assert [m["name"] for m in result["matched"]] == ["zz_hot", "mm_warm", "aa_cold"]


@pytest.mark.asyncio
async def test_invalid_category_returns_empty_not_all_skills(monkeypatch):
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": [])
    pool = [_S("a"), _S("b", category="platform")]
    result = await FindSkillsPrimitive().execute(
        category="not_a_category", _skill_pool=pool, _user_id="u1"
    )
    assert result["ok"] is True
    assert result["matched"] == []
    assert result["total_matched"] == 0
    assert "create" in result["hint"]
    assert "platform" in result["hint"]


@pytest.mark.asyncio
async def test_global_fallback_capped_at_three(monkeypatch):
    class _GlobalReport(Skill):
        node_type = "produce"
        name = "global_report"
        description = "报表 数据报表"
        trigger_words = ["报表"]

        async def execute(self, inputs):
            return {}

    globals_ = []
    for i in range(8):
        globals_.append(
            type(
                f"GlobalReport{i}",
                (_GlobalReport,),
                {"name": f"global_report_{i}"},
            )
        )
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": globals_)
    result = await FindSkillsPrimitive().execute(
        query="报表", _skill_pool=[], _user_id="u1"
    )
    assert 0 < len(result["matched"]) <= 3
    assert all(m["source"] == "global" for m in result["matched"])


@pytest.mark.asyncio
async def test_no_match_returns_hint(monkeypatch):
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": [])
    result = await FindSkillsPrimitive().execute(
        query="绝对不存在的量子能力zzz", _skill_pool=[], _user_id="u1"
    )
    assert result["matched"] == []
    assert result["total_matched"] == 0
    assert "未命中" in result["hint"]
    assert "category=" in result["hint"]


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
async def test_hook_injects_user_without_pool():
    ctx = DispatchContext(run_context={}, workflow_id="w", turn_id=None, user_id="u1")
    _, args = await FindSkillsContextHook().pre_execute("find_skills", {}, ctx)
    assert args["_user_id"] == "u1"
    # 活技能池不能进 tool args（Guardian str(arguments) 膨胀 / HTTP 不可序列化）
    assert "_skill_pool" not in args
    assert len(str(args)) < 500


@pytest.mark.asyncio
async def test_skill_call_args_have_no_pool():
    ctx = DispatchContext(
        run_context={"user_id": "u1"},
        workflow_id="w",
        turn_id=None,
    )
    _, args = await FindSkillsContextHook().pre_execute(
        "skill_call", {"skill": "some_skill", "arguments": {}, "_user_id": "u2"}, ctx
    )
    assert "_skill_pool" not in args
    # 模型自带的 user_id 必须被后端上下文覆盖
    assert args["_user_id"] == "u1"
    assert len(str(args)) < 1000


@pytest.mark.asyncio
async def test_forged_user_id_is_overridden(monkeypatch):
    seen = {}

    class U2Skill(Skill):
        node_type = "produce"
        name = "u2_secret"
        description = "报表私有技能"
        trigger_words = ["报表"]

        async def execute(self, inputs):
            return {}

    def fake_iter(self, user_id=""):
        seen["user_id"] = user_id
        return [U2Skill] if user_id == "u2" else []

    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", fake_iter)

    ctx = DispatchContext(
        run_context={"user_id": "u1"}, workflow_id="w", turn_id=None, user_id="u1"
    )
    _, args = await FindSkillsContextHook().pre_execute(
        "find_skills", {"query": "报表", "_user_id": "u2"}, ctx
    )
    result = await FindSkillsPrimitive().execute(**args)
    assert seen["user_id"] == "u1"
    assert result["matched"] == []


@pytest.mark.asyncio
async def test_guardian_allows_find_skills():
    decision = await Guardian().check("find_skills", {"query": "report"})
    assert decision.action == GuardianAction.ALLOW
    assert decision.risk_level == "low"


@pytest.mark.asyncio
async def test_dispatch_end_to_end_allows_find_skills(monkeypatch):
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": [])
    pool = [_S("report_skill", "把数据生成完整报告。", triggers=["报表"], schema=_Schema)]
    session = ReactorSession(
        primitives=[FindSkillsPrimitive()],
        skills=pool,
        workflow_id="w1",
    )
    session._run_context = {"user_id": "u1"}

    result = await session._dispatch(
        {"name": "find_skills", "arguments": {"query": "数据报表"}}
    )

    assert result["ok"] is True
    assert result["matched"][0]["name"] == "report_skill"
    assert result["matched"][0]["source"] == "pool"


@pytest.mark.asyncio
async def test_dispatch_resets_contextvars_between_sessions(monkeypatch):
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": [])

    s1 = ReactorSession(
        primitives=[FindSkillsPrimitive()],
        skills=[_S("alpha", "报表技能甲", triggers=["报表"])],
        workflow_id="w1",
    )
    s1._run_context = {"user_id": "u1"}
    r1 = await s1._dispatch({"name": "find_skills", "arguments": {"query": "报表"}})
    assert [m["name"] for m in r1["matched"]] == ["alpha"]
    assert current_skill_pool.get() == []
    assert current_user_id.get() == ""

    s2 = ReactorSession(
        primitives=[FindSkillsPrimitive()],
        skills=[_S("beta", "报表技能乙", triggers=["报表"])],
        workflow_id="w2",
    )
    s2._run_context = {"user_id": "u2"}
    r2 = await s2._dispatch({"name": "find_skills", "arguments": {"query": "报表"}})
    assert [m["name"] for m in r2["matched"]] == ["beta"]
    assert current_skill_pool.get() == []
    assert current_user_id.get() == ""


def _real_pool():
    from app.core.skill_registry import SkillRegistry, ensure_builtin_skills_registered

    ensure_builtin_skills_registered()
    return [cls() for cls in SkillRegistry.instance().all_skill_classes()]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_registry_data_report_hit():
    result = await FindSkillsPrimitive().execute(
        query="数据报表", _skill_pool=_real_pool(), _user_id="u1"
    )
    names = [m["name"] for m in result["matched"]]
    assert "data_report" in names[:3], f"data_report 未进前三：{names[:5]}"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_registry_beat_sync_video_hit():
    result = await FindSkillsPrimitive().execute(
        query="帮我做音乐卡点视频", _skill_pool=_real_pool(), _user_id="u1"
    )
    names = [m["name"] for m in result["matched"]]
    assert "beat-sync-video" in names[:3], f"beat-sync-video 未进前三：{names[:5]}"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_registry_remove_bg_hit():
    result = await FindSkillsPrimitive().execute(
        query="去背景", _skill_pool=_real_pool(), _user_id="u1"
    )
    names = [m["name"] for m in result["matched"]]
    assert "remove-bg" in names[:3], f"remove-bg 未进前三：{names[:5]}"
