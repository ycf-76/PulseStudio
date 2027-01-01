"""动画组件库兜底（Task 5）——curve_draw/connector_draw 参数化 screencast。

组件是预置 HTML 模板（SVG stroke-dashoffset 路径绘制动画），LLM 只填
参数（设计文档 how-7）；渲染异常向上抛，由调用方（knowledge_demo）
降级为 wipe/enter 层。validate_params 为纯函数。
"""

import pytest

from capabilities.video.services.anim_components.components import (
    COMPONENTS,
    validate_params,
)


def test_registry_has_two_components():
    assert set(COMPONENTS) == {"curve_draw", "connector_draw"}


def test_validate_params_missing_field():
    errs = validate_params("curve_draw", {"points": [[0, 0], [100, 100]]})
    assert any("color" in e for e in errs)


def test_validate_params_unknown_component():
    assert validate_params("nope", {}) != []


def test_validate_params_ok():
    errs = validate_params(
        "curve_draw",
        {"points": [[100, 500], [600, 300]], "color": "#7C5CFF", "width": 4, "speed": 1.0},
    )
    assert errs == []


@pytest.mark.asyncio
async def test_render_clip_smoke(tmp_path):
    from capabilities.video.services.anim_components.components import (
        render_component_clip,
    )

    out = tmp_path / "curve.mp4"
    clip = await render_component_clip(
        "curve_draw",
        {
            "points": [[100, 500], [600, 300], [1100, 400]],
            "color": "#7C5CFF",
            "width": 4,
            "speed": 1.0,
        },
        out,
        width=1920,
        height=1080,
    )
    assert clip.is_file() and clip.stat().st_size > 0
