"""技能目录与会话接线测试：静态 prompt、常驻名单、skill_doc 二层披露。

验收标准（对应渐进式披露方案）：
1. 路由顺序：触发命中的技能优先于 hot 保序入选（SkillRouter 契约保持不变）
2. build_session 接回 _build_skills：creation_type 裁剪技能池，None 全量兜底
3. 主 prompt 构造期一次生成：不同意图的 _build_initial_messages 前缀完全一致
4. 常驻技能展开、其余技能列名、分类摘要同处一个目录
5. P2 二层披露：skill_call 首次调用附带 skill_doc，之后不再附
"""

import pytest

from app.engine.reactor.session import ReactorSession
from app.tools.skill_router import SkillRouter


class _FakeSkill:
    """路由所需的全部属性：name / trigger_words / 显式档位标注。"""

    def __init__(self, name, category="create", priority="hot", triggers=()):
        self.name = name
        self.skill_category = category
        self.skill_priority = priority
        self.trigger_words = list(triggers)
        self.description = f"{name} 的测试描述"
        self.usage_hint = ""
        self.input_schema = None
        self.node_type = ""


def test_triggered_beats_hot_truncation():
    """测试: 路由选中顺序修复
    场景: hot 技能数(45) > max_tools(40)，1 个 warm 技能带触发词命中
    预期: 触发命中的 warm 技能必须入选（旧实现 hot 在前会把它截掉）
    """
    hot = [_FakeSkill(f"h{i:02d}") for i in range(45)]
    warm_hit = _FakeSkill("coffee_skill", category="analyze", priority="warm", triggers=["咖啡"])
    router = SkillRouter(max_tools=40, enforce_priority=True)
    result = router.select_skills(hot + [warm_hit], "帮我做一杯咖啡")
    selected_names = [getattr(s, "name", "") for s in result.selected_skills]
    assert "coffee_skill" in selected_names
    assert len(result.selected_skills) == 40
    # 命中技能应排在未命中 hot 之前
    assert selected_names.index("coffee_skill") < selected_names.index("h00")


def test_cold_requires_trigger_under_enforce_priority():
    """测试: cold 技能默认不进目录
    场景: cold 技能无触发词命中 vs 有命中
    预期: 无命中不入选；命中则入选
    """
    cold = [
        _FakeSkill("cold_a", category="platform", priority="cold"),
        _FakeSkill("cold_b", category="platform", priority="cold", triggers=["飞书"]),
    ]
    router = SkillRouter(max_tools=40, enforce_priority=True)
    r1 = router.select_skills(cold, "写一篇文案")
    assert [s.name for s in r1.selected_skills] == []
    r2 = router.select_skills(cold, "发一条飞书消息")
    assert "cold_b" in [s.name for s in r2.selected_skills]


def test_build_skills_creation_type_filtering():
    """测试: _build_skills 技能池裁剪（P1 接线核心）
    场景: creation_type=short_video / None / 未知值
    预期: short_video 池 < 全量且非空；None 与未知值保持全量兜底；
         常驻的 vl_analyze 必须出现在 short_video 池
    """
    from app.agents.registry import _build_skills

    full = _build_skills(None, None)
    short_video = _build_skills(None, "short_video")
    assert len(full) > 100, "全量池应 ≥ 100（当前 140+）"
    assert 0 < len(short_video) < len(full)
    assert set(map(id, short_video)) <= set(map(id, full)), "裁剪池必须是全量子集"
    assert "vl_analyze" in {getattr(s, "name", "") for s in short_video}
    unknown = _build_skills(None, "nonexistent_type")
    assert len(unknown) == len(full), "未知 creation_type 应兜底全量"


def test_build_skills_image_text_has_required_tools():
    """测试: image_text 必须包含图文编排与飞书工具。"""
    from app.agents.registry import _build_skills

    pool = _build_skills(None, "image_text")
    names = {getattr(s, "name", "") for s in pool}
    assert "generate_card_image" in names
    assert "compose_card_deck" in names
    assert "feishu_file_ops" in names
    assert "feishu_wiki_doc" in names
    assert "wechat_send_text" in names
    assert "wechat_send_file" in names
    assert "email_send" in names


def test_feishu_file_ops_trigger_matches_generic_feishu():
    """测试: 用户只说“飞书”时，文件操作也进入触发命中集。"""
    from app.tools.skill_router import SkillRouter

    router = SkillRouter(max_tools=40, enforce_priority=True)
    from app.agents.registry import _build_skills

    pool = _build_skills(None, "image_text")
    result = router.select_skills(pool, "用飞书打开我的知识库")
    selected = {getattr(s, "name", "") for s in result.selected_skills}
    assert "feishu_file_ops" in selected
    assert "feishu_wiki_doc" in selected


def test_build_skills_whitelist_exact():
    """测试: 白名单模式
    场景: agent 定义了 skills 白名单
    预期: 返回的技能名 ⊆ 白名单
    """
    from app.agents.registry import _build_skills

    pool = _build_skills(["trending_search"], None)
    names = {getattr(s, "name", "") for s in pool}
    assert names <= {"trending_search"}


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


def test_production_entrypoints_inject_core_skill_names():
    """锁住生产入口接线：/reactor/run、/reactor/stream、spawn_agent 子会话。

    子会话构造依赖 AgentManager/ConcurrencyPool 等完整协作栈，行为级测试
    成本过高；这里用源码断言锁住「父会话 core 名单必须透传」这一路径。
    """
    from pathlib import Path

    import app.api.routers.reactor as reactor_router_mod
    from app.engine.reactor import session as session_mod

    router_src = Path(reactor_router_mod.__file__).read_text(encoding="utf-8")
    assert router_src.count("core_skill_names=list(ALWAYS_LOAD_SKILLS)") == 2, (
        "reactor_run 与 reactor_stream 都必须注入 ALWAYS_LOAD_SKILLS"
    )
    session_src = Path(session_mod.__file__).read_text(encoding="utf-8")
    assert "core_skill_names=self._core_skill_names" in session_src, (
        "spawn_agent 子会话必须透传父会话的常驻技能名单"
    )


# ---------------------------------------------------------------------------
# P2: 二层披露（skill_doc）+ design 块独立消息
# ---------------------------------------------------------------------------


class _DocFakeSkill:
    """skill_doc 测试用 fake：带 schema 与多行纪律。

    name 必须在 session._dispatch 的只读技能名单内（web_search 等），
    否则 Guardian 确认门会在执行前拦截，到不了 skill_doc 注入段。
    """

    name = "web_search"
    description = "搜索网络信息"
    usage_hint = "先 confirmed=false 探测\n确认后再执行"
    skill_category = "analyze"
    skill_priority = "hot"
    trigger_words = []
    node_type = ""

    def __init__(self):
        from pydantic import BaseModel, Field

        class _Schema(BaseModel):
            query: str = Field(description="搜索词")
            limit: int = Field(default=10, description="数量上限")

        self.input_schema = _Schema


def _make_transport_stub():
    """返回可编程 transport stub（get_tool + call 返回固定结果）。"""
    from app.engine.reactor.session import InProcessTransport  # 确保模块可用

    assert InProcessTransport is not None

    class _StubTool:
        name = "stub_tool"
        required_permissions: tuple = ()

    class _Stub:
        def __init__(self):
            self.calls: list[tuple[str, dict]] = []

        def get_tool(self, name):
            return _StubTool()

        async def call(self, name, args):
            self.calls.append((name, args))
            return {"ok": True, "result": "done"}

    return _Stub()


def _wire_session_for_dispatch(session):
    """只替换 transport，保留真实 Guardian（低风险默认放行）。"""
    session._transport = _make_transport_stub()
    return session


@pytest.mark.asyncio
async def test_skill_doc_attached_on_first_call_only():
    """测试: skill_doc 首次调用附带、二次不附（P2-2 核心）
    场景: 同一技能连续两次 skill_call
    预期: 第一次返回含 skill_doc（纪律+参数全文），第二次不含
    """
    from app.engine.reactor.session import ReactorSession

    session = ReactorSession(skills=[_DocFakeSkill()])
    _wire_session_for_dispatch(session)
    inner = {"skill": "web_search", "arguments": {"query": "咖啡"}}

    r1 = await session._dispatch({"name": "skill_call", "arguments": dict(inner)})
    assert r1["ok"] is True
    assert "skill_doc" in r1, "首次调用必须附带 skill_doc"
    assert "先 confirmed=false 探测" in r1["skill_doc"], "纪律 hint 进 doc"
    assert "query:str — 搜索词" in r1["skill_doc"], "参数全文进 doc"
    assert "web_search" in session._skill_doc_sent

    r2 = await session._dispatch({"name": "skill_call", "arguments": dict(inner)})
    assert "skill_doc" not in r2, "同一技能只附一次"
    assert len(session._transport.calls) == 2


@pytest.mark.asyncio
async def test_skill_doc_unknown_skill_no_attachment():
    """测试: 未注册技能名不附 doc、不记哨兵
    场景: skill_call 调用 _skills 里不存在的技能
    预期: 返回原样，_skill_doc_sent 不变
    """
    from app.engine.reactor.session import ReactorSession

    session = ReactorSession(skills=[_DocFakeSkill()])
    _wire_session_for_dispatch(session)
    r = await session._dispatch(
        {"name": "skill_call", "arguments": {"skill": "ghost", "arguments": {}}}
    )
    assert "skill_doc" not in r
    assert "ghost" not in session._skill_doc_sent


@pytest.mark.asyncio
async def test_skill_doc_non_skill_call_untouched():
    """测试: 非 skill_call 的工具调用不受二层披露影响
    场景: 直接调用普通工具名
    预期: 返回原样无 skill_doc
    """
    from app.engine.reactor.session import ReactorSession

    session = ReactorSession(skills=[])
    _wire_session_for_dispatch(session)
    r = await session._dispatch({"name": "file_read", "arguments": {"path": "x"}})
    assert r == {"ok": True, "result": "done"}


def test_design_block_injected_as_separate_message():
    """测试: design 块以独立 system 消息注入（P2-3）
    场景: _build_initial_messages 且 design 块非空
    预期: messages[0] 静态主 prompt；design 内容不在 [0] 中、在后续 system 消息
    """
    import app.engine.reactor.session as sess_mod
    from app.engine.reactor.session import ReactorSession

    session = ReactorSession(skills=[_DocFakeSkill()], creation_type="short_video")
    # monkeypatch design 块为可识别固定文案（真实 injector 内容不影响本测试）
    original = sess_mod.build_design_context_block
    sess_mod.build_design_context_block = lambda **kw: "DESIGN_BLOCK_MARKER"
    try:
        msgs = session._build_initial_messages("做视频", None)
    finally:
        sess_mod.build_design_context_block = original
    assert msgs[0]["role"] == "system"
    assert "DESIGN_BLOCK_MARKER" not in msgs[0]["content"], "动态块不得进主 prompt"
    assert any(
        m["role"] == "system" and m["content"] == "DESIGN_BLOCK_MARKER" for m in msgs
    ), "design 块应以独立 system 消息存在"
    # 同意图二次构建，主 prompt 稳定
    msgs2 = session._build_initial_messages("做视频", None)
    assert msgs2[0]["content"] == msgs[0]["content"]


def test_design_block_absent_when_no_input():
    """测试: 无 user_message/creation_type 时无 design 消息
    场景: build_design_context_block('', None)
    预期: 返回空串（调用方不追加消息）
    """
    from app.engine.reactor.prompt import build_design_context_block

    assert build_design_context_block("", None) == ""
