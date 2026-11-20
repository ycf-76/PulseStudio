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
