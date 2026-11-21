"""Task 4：skill_call 未命中兜底（did_you_mean）与 skill_doc 池外解析。

权威上下文（技能池 / 用户身份）由 dispatch 期间的 ContextVar 提供，
`_skill_pool` / `_user_id` kwargs 仅作为单测直调的兜底。
"""

from types import SimpleNamespace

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


class _LongDescSkill(Skill):
    node_type = "produce"
    name = "xhs_report_pro"
    description = "报" * 120
    trigger_words = ["xhs_report"]

    async def execute(self, inputs):
        return {"ok": True}


@pytest.mark.asyncio
async def test_unknown_skill_returns_did_you_mean(monkeypatch):
    """未知技能名返回近似候选（候选来自全局注册表兜底）。"""
    from app.engine.protocol.skill_context import current_user_id

    captured: list[str] = []

    def _iter(self, user_id=""):
        captured.append(user_id)
        return [_ReportSkill]

    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", _iter)
    token = current_user_id.set("u1")
    try:
        # _user_id 是 dispatch 注入的私有 kwargs（非模型参数）；ContextVar 应优先。
        result = await SkillCallPrimitive().execute(
            skill="xhs_report", arguments={}, _user_id="u-arg"
        )
    finally:
        current_user_id.reset(token)

    assert result["ok"] is False
    assert result["did_you_mean"][0]["name"] == "data_report"
    assert result["did_you_mean"][0]["description"] == "数据报表"
    assert "find_skills" in result["hint"]
    assert captured == ["u1"], "用户身份应优先取 dispatch ContextVar"


@pytest.mark.asyncio
async def test_did_you_mean_prefers_pool_and_truncates_description(monkeypatch):
    """候选池来自 dispatch ContextVar；描述截断到 80 字符。"""
    from app.engine.protocol.skill_context import current_skill_pool

    monkeypatch.setattr(
        SkillRegistry, "iter_skill_classes", lambda self, user_id="": [_ReportSkill]
    )
    token = current_skill_pool.set([_LongDescSkill()])
    try:
        result = await SkillCallPrimitive().execute(
            skill="xhs_report", arguments={}, _user_id="u1"
        )
    finally:
        current_skill_pool.reset(token)

    names = [item["name"] for item in result["did_you_mean"]]
    assert names[0] == "xhs_report_pro", "池内技能应排在全局兜底之前"
    assert len(result["did_you_mean"][0]["description"]) == 80
    assert "data_report" in names


@pytest.mark.asyncio
async def test_did_you_mean_at_most_five_items(monkeypatch):
    """候选最多 5 条。"""
    from app.engine.protocol.skill_context import current_skill_pool

    skills = [
        SimpleNamespace(
            name=f"report_{i:02d}",
            description=f"报表技能 {i}",
            trigger_words=["报表"],
            skill_category="produce",
            skill_priority="hot",
            input_schema=None,
            node_type="produce",
            usage_hint="",
        )
        for i in range(8)
    ]
    monkeypatch.setattr(SkillRegistry, "iter_skill_classes", lambda self, user_id="": [])
    token = current_skill_pool.set(skills)
    try:
        result = await SkillCallPrimitive().execute(
            skill="report", arguments={}, _user_id="u1"
        )
    finally:
        current_skill_pool.reset(token)

    assert len(result["did_you_mean"]) == 5


def test_build_skill_doc_falls_back_to_registry(monkeypatch):
    """池外技能回退全局注册表构建 skill_doc，用户身份取自 _run_context。"""
    captured: list[str] = []

    class GlobalOnly(Skill):
        node_type = "produce"
        name = "global_only"
        description = "全局技能"
        usage_hint = "全局纪律"

        async def execute(self, inputs):
            return {}

    def _fake_get(name, user_id=""):
        captured.append(user_id)
        return GlobalOnly

    monkeypatch.setattr("app.core.skill_registry.get_skill_class_by_name", _fake_get)
    session = ReactorSession(skills=[])
    session._run_context = {"user_id": "u42"}
    assert "全局纪律" in session._build_skill_doc("global_only")
    assert captured == ["u42"]


def test_build_skill_doc_unknown_returns_empty(monkeypatch):
    """未知技能不抛错，返回空串。"""
    monkeypatch.setattr(
        "app.core.skill_registry.get_skill_class_by_name", lambda name, user_id="": None
    )
    session = ReactorSession(skills=[])
    assert session._build_skill_doc("ghost") == ""
