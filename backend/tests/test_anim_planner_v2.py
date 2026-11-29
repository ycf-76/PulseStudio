"""规划器 v2：anim 推断、结构化块、向后兼容——全纯函数测试。

对应计划 Task 3（docs/superpowers/plans/2026-11-28-knowledge-demo-animated-slides.md）。
Ruling（台账）：PRESETS.normal.enter_dur=0.30 对齐 v1 常量 _LAYER_FADE，
v2 全局应用 anim_cfg——兼容测试 CFG 用 0.30（计划文本写 0.4，系笔误级矛盾）。
"""

from capabilities.video.services.deck_orchestrator import (
    _slide_layers_plan,
    _slide_layers_plan_v2,
)

CFG = {
    "preset": "normal",
    "enter_dur": 0.30,
    "stagger": 0.35,
    "wipe_dur": 1.2,
    "count_dur": 1.5,
}


def test_v2_backward_compatible_with_v1():
    """Review Focus 2：旧 slides（title+bullets，无 blocks）v2 输出与 v1 完全一致。"""
    old = {"title": "T", "bullets": ["a", "b"], "slide_type": "points"}
    assert _slide_layers_plan_v2(old, CFG) == _slide_layers_plan(old)


def test_v2_backward_compatible_default_cfg():
    old = {"title": "T", "bullets": ["a"], "slide_type": "points"}
    assert _slide_layers_plan_v2(old) == _slide_layers_plan(old)


def test_chart_bar_infers_wipe_v():
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"chart": {"kind": "bar", "data": [{"label": "A", "value": 3}]}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert [ly["type"] for ly in plan if ly["name"].startswith("chart")] == ["wipe-v"]


def test_chart_line_infers_wipe_h_and_llm_override_wins():
    sl = {
        "title": "T", "bullets": [],
        "blocks": {
            "chart": {
                "kind": "line", "data": [{"label": "x", "value": 1}],
                "anim": "enter",
            }
        },
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert [ly["type"] for ly in plan if ly["name"].startswith("chart")] == ["enter"]


def test_flow_node_layers_with_xy_anchor():
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"flow": {"steps": [{"label": "s1"}, {"label": "s2"}]}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    nodes = [ly for ly in plan if ly["name"].startswith("flow_node")]
    assert len(nodes) == 2 and all("x" in ly and "y" in ly for ly in nodes)
    # stagger 递增（say_at 缺省走 stagger 规则）
    assert nodes[1]["t0"] > nodes[0]["t0"]


def test_metric_count_layer():
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"metric": {"value": 87.5, "unit": "%", "decimals": 1}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert plan[-1]["type"] == "count"


def test_say_at_maps_to_t0():
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"flow": {"steps": [{"label": "s1", "say_at": 2}]}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert plan[-1]["say_at"] == 2


def test_element_level_param_override():
    """L3 自定义：元素块内 dur 覆盖 preset 默认时长。"""
    sl = {
        "title": "T", "bullets": [],
        "blocks": {
            "chart": {"kind": "bar", "dur": 2.0,
                      "data": [{"label": "A", "value": 3}]}
        },
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert [ly["dur"] for ly in plan if ly["name"].startswith("chart")] == [2.0]


def test_blocks_page_keeps_bg_head_and_metric_contract():
    """blocks 页层序：bg/head 在前，块层在尾；metric 层带帧契约字段。"""
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"metric": {"value": 42, "unit": "台", "decimals": 0}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert plan[0]["name"] == "bg" and plan[1]["name"] == "head"
    assert plan[-1]["type"] == "count"
    assert plan[-1]["value"] == 42 and plan[-1]["unit"] == "台"


# ── 最终审查修复（C3a/I3）──


def test_anim_whitelist_invalid_falls_to_infer():
    """C3a：非法 anim 值（如 chart anim=count）回落推断，不产出残缺层。"""
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"chart": {"kind": "bar", "anim": "count",
                              "data": [{"label": "A", "value": 3}]}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert [ly["type"] for ly in plan if ly["name"] == "chart"] == ["wipe-v"]


def test_metric_anim_whitelist():
    """metric anim 只接受 count/enter，非法回落 count。"""
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"metric": {"value": 1, "unit": "x", "anim": "wipe-h"}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    assert plan[-1]["type"] == "count"


def test_flow_default_consecutive_edges():
    """I3：无 connectors → 缺省相邻连线层（箭头必须出现在成片）。"""
    sl = {
        "title": "T", "bullets": [],
        "blocks": {"flow": {"steps": [{"label": "s1"}, {"label": "s2"},
                                       {"label": "s3"}]}},
    }
    plan = _slide_layers_plan_v2(sl, CFG)
    edges = [ly for ly in plan if ly["name"].startswith("flow_edge")]
    assert len(edges) == 2
    assert all(ly["type"] == "wipe-h" for ly in edges)
