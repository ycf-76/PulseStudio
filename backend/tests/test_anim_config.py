"""动画四级自定义配置（Task 4）——纯函数测试。

L1 节奏预设 PRESETS（slow/normal/fast）；L2/L3 overrides 键级合并；
L4 自然语言风格意图词表映射（无 LLM）。normal.enter_dur=0.30 对齐
v1 常量（台账 Ruling，Task 3）。
"""

from capabilities.video.services.anim_config import (
    PRESETS,
    parse_style_hints,
    resolve_anim_config,
)


def test_presets_differ():
    assert (
        PRESETS["fast"]["enter_dur"]
        < PRESETS["normal"]["enter_dur"]
        < PRESETS["slow"]["enter_dur"]
    )


def test_normal_matches_v1_constants():
    """normal 档与 deck_orchestrator v1 常量一致（向后兼容基线）。"""
    from capabilities.video.services.deck_orchestrator import (
        _LAYER_FADE,
        _LAYER_STAGGER,
    )

    assert PRESETS["normal"]["enter_dur"] == _LAYER_FADE
    assert PRESETS["normal"]["stagger"] == _LAYER_STAGGER


def test_unknown_preset_falls_back_normal():
    assert resolve_anim_config("nope") == resolve_anim_config("normal")


def test_override_merges():
    cfg = resolve_anim_config("normal", {"wipe_dur": 2.0})
    assert cfg["wipe_dur"] == 2.0
    assert cfg["stagger"] == PRESETS["normal"]["stagger"]


def test_style_hints_slow_and_upward():
    hints = parse_style_hints("数字滚动慢一点，柱状图自底向上生长")
    assert hints.get("preset") == "slow"
    assert hints.get("anim_map", {}).get("chart-bar") == "wipe-v"


def test_style_hints_fast():
    assert parse_style_hints("节奏快一点") .get("preset") == "fast"


def test_unparseable_hints_return_empty():
    assert parse_style_hints("天气不错") == {}
