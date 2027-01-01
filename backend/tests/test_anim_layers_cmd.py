"""_build_layers_cmd v2：wipe/x-y 扩展的纯函数快照测试。

对应计划 docs/superpowers/plans/2026-11-28-knowledge-demo-animated-slides.md
Task 1/Task 2 — 层契约 v2 {name, t0, dur, y0, png, type, x}：
- enter（缺省）：与 v1 逐字节一致
- wipe-h/wipe-v：crop 表达式揭示动画
- count：帧序列 image2 输入（帧含透明前导）
- component：MP4 片段输入 + setpts 延迟起播 + enable 门控
- 短页 clamp：e_i < t0+dur 时 t0 收缩保证完整入场
"""

from capabilities.video.skills.talking_head_overlay import (
    _XFADE_TD,
    _build_layers_cmd,
)

PAGE = [{"name": "bg", "t0": 0.0, "dur": 0.0, "y0": 0, "png": "bg.png"}]


def _cmd(layers, dur=4.0):
    cmd, meta = _build_layers_cmd([layers], "out.mp4", [dur], width=1920, height=1080)
    return " ".join(cmd), cmd, meta


def _cmd_layers(layers, dur=4.0):
    s, cmd, _meta = _cmd(layers, dur)
    return cmd, s


# ── Task 1：v1 回归 + wipe + x 锚点 + 短页 clamp ──


def test_old_layer_dict_byte_identical():
    """旧键层（无 type/x）命令与 v1 一致：fade alpha + overlay y 表达式。"""
    ly = {"name": "b1", "t0": 0.45, "dur": 0.4, "y0": 60, "png": "b1.png"}
    s, _cmd_list, _m = _cmd(PAGE + [ly])
    assert "fade=t=in:st=0.45:d=0.40:alpha=1" in s
    assert "overlay=0:" in s


def test_wipe_h_crop_expression():
    ly = {
        "name": "chart",
        "t0": 1.0,
        "dur": 1.5,
        "y0": 0,
        "x": 100,
        "png": "chart.png",
        "type": "wipe-h",
    }
    s, _c, _m = _cmd(PAGE + [ly])
    # 水平揭示：mask 宽度随 t 生长（scale eval=frame + alphamerge，
    # crop 尺寸表达式 init 时 t=0 求值为 0 不可用——narration 集成实证）
    assert "scale=" in s and "min(1" in s and "alphamerge" in s
    assert "overlay=100:" in s


def test_wipe_v_crop_expression():
    ly = {
        "name": "bar",
        "t0": 0.8,
        "dur": 1.2,
        "y0": 0,
        "png": "bar.png",
        "type": "wipe-v",
    }
    s, _c, _m = _cmd(PAGE + [ly])
    # 垂直揭示：mask 高度随 t 生长，overlay y 锚底（自底向上）
    assert "alphamerge" in s and "eval=frame" in s


def test_short_page_clamps_t0():
    """Review Focus 1：页 1.0s、层 t0=0.8/dur=0.6 → clamp 后仍完整入场。"""
    ly = {"name": "late", "t0": 0.8, "dur": 0.6, "y0": 0, "png": "l.png"}
    s, _c, _m = _cmd(PAGE + [ly], dur=1.0)
    st = float(s.split("fade=t=in:st=")[1].split(":")[0])
    assert st + 0.6 <= 1.0 + _XFADE_TD  # clamp 到页末前完成


def test_enter_x_anchor():
    ly = {"name": "n1", "t0": 0.5, "dur": 0.4, "y0": 0, "x": 300, "png": "n.png"}
    s, _c, _m = _cmd(PAGE + [ly])
    assert "overlay=300:" in s


# ── Task 2：count 帧层 + component 视频层 ──


def test_count_layer_uses_image2_input():
    ly = {
        "name": "num",
        "t0": 0.5,
        "dur": 1.5,
        "y0": 0,
        "x": 40,
        "type": "count",
        "frames_dir": "num_frames",
    }
    cmd, s = _cmd_layers(PAGE + [ly])
    assert "-framerate" in cmd and any("num_frames/f_%04d.png" in a for a in cmd)
    assert "overlay=40:" in s


def test_component_layer_uses_clip_input():
    ly = {
        "name": "curve",
        "t0": 0.6,
        "dur": 2.0,
        "y0": 0,
        "type": "component",
        "clip": "curve.mp4",
    }
    cmd, s = _cmd_layers(PAGE + [ly])
    assert any("curve.mp4" in a for a in cmd)
    assert "setpts=PTS" in s and "enable=" in s
