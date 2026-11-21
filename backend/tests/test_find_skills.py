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
async def test_hook_injects_user_without_pool():
    pool = [_S("a")]
    ctx = DispatchContext(
        run_context={}, workflow_id="w", turn_id=None, skill_pool=pool, user_id="u1"
    )
    _, args = await FindSkillsContextHook().pre_execute("find_skills", {}, ctx)
    assert args["_user_id"] == "u1"
    # 活技能池不能进 tool args（Guardian str(arguments) 膨胀 / HTTP 不可序列化）
    assert "_skill_pool" not in args
    assert len(str(args)) < 500


@pytest.mark.asyncio
async def test_skill_call_args_have_no_pool():
    pool = [_S(f"skill_{i}") for i in range(80)]
    ctx = DispatchContext(
        run_context={"user_id": "u1"},
        workflow_id="w",
        turn_id=None,
        skill_pool=pool,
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
