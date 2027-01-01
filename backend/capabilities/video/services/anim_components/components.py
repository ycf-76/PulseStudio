"""动画组件库兜底（知识点动态演示，设计文档 how-7）。

预置 HTML 动画组件（SVG stroke-dashoffset 路径绘制），LLM 只填参数
→ Playwright 逐帧截图 → ffmpeg 合成 MP4 → 作为 component 层（clip）
接入 _build_layers_cmd v2（Task 2 输入契约）。渲染异常向上抛，调用方
降级为该元素的 wipe/enter 层（how-7 降级链）。

首批组件（设计文档）：
- curve_draw       折线/曲线渐进绘制（知识点曲线生长）
- connector_draw   连接线/路径描边（流程推进感）
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from capabilities.video.skills.smart_cut import _run_ffmpeg

# 参数 schema：字段 → (类型, 必填)。width/speed 缺省由 validate 填补。
COMPONENTS: dict[str, dict[str, dict[str, tuple[type, bool]]]] = {
    "curve_draw": {
        "params": {
            "points": (list, True),  # [[x, y], ...] 页面像素坐标折线
            "color": (str, True),  # 描边色（对齐 deck theme accent）
            "width": (int, False),  # 描边宽 px（默认 6）
            "speed": (float, False),  # 绘制速度倍率（默认 1.0）
        }
    },
    "connector_draw": {
        "params": {
            "path": (list, True),  # [[x, y], ...] 描边路径
            "color": (str, True),
            "width": (int, False),
            "speed": (float, False),
        }
    },
}

_DEFAULTS = {"width": 6, "speed": 1.0}
_DUR_BASE = 2.0  # speed=1.0 时绘制时长秒
_FPS = 30


def validate_params(name: str, params: dict[str, Any]) -> list[str]:
    """参数校验（纯函数）— 返回错误列表，空列表 = 合法。"""
    spec = COMPONENTS.get(name)
    if spec is None:
        return [f"unknown component: {name}"]
    errs: list[str] = []
    for field, (typ, required) in spec["params"].items():
        if field not in params:
            if required:
                errs.append(f"missing required param: {field}")
            continue
        if params[field] is not None and not isinstance(params[field], typ):
            errs.append(f"param {field} must be {typ.__name__}")
    return errs


def _component_html(points: list[list[float]], color: str, width: int) -> str:
    """预置 HTML 模板 — SVG 路径 + stroke-dashoffset 绘制动画。

    JS 逐步设置 dashoffset（无 CSS 过渡 → 逐帧确定性截图，与
    deck_orchestrator 打字机 JS 同构思路）。坐标即页面像素坐标。
    """
    pts = points or [[0, 0]]
    d = "M" + " L".join(f"{float(x):.1f} {float(y):.1f}" for x, y in pts)
    # 路径总长近似：折线段长和（dasharray 用浏览器 getTotalLength 精确值）
    total = sum(
        math.dist((pts[i][0], pts[i][1]), (pts[i + 1][0], pts[i + 1][1]))
        for i in range(len(pts) - 1)
    )
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
* {{ margin:0; padding:0; }}
body {{ overflow:hidden; background:transparent; }}
svg {{ position:absolute; inset:0; }}
path {{ fill:none; stroke:{color}; stroke-width:{width};
  stroke-linecap:round; stroke-linejoin:round;
  stroke-dasharray:{total:.1f}; stroke-dashoffset:{total:.1f}; }}
</style></head><body>
<svg width="100%" height="100%"><path id="p" d="{d}"/></svg>
<script>
window.__setT = function(k) {{
  var p = document.getElementById("p");
  var L = {total:.1f};
  p.style.strokeDashoffset = Math.max(0, L * (1 - k));
}};
</script></body></html>"""


async def render_component_clip(
    name: str,
    params: dict[str, Any],
    out_path: Path,
    fps: int = _FPS,
    width: int = 1920,
    height: int = 1080,
) -> Path:
    """组件 → MP4 片段（Playwright 逐帧截图 → ffmpeg）。

    帧序：k/fps * 绘制总时长 → __setT(k) 路径比例绘制。异常向上抛
    （调用方降级 wipe/enter）。
    """
    errs = validate_params(name, params)
    if errs:
        raise ValueError(f"component {name}: {errs}")
    pts = [list(map(float, p)) for p in (params.get("points") or params.get("path") or [])]
    color = str(params["color"])
    lw = int(params.get("width") or _DEFAULTS["width"])
    speed = float(params.get("speed") or _DEFAULTS["speed"])
    dur = _DUR_BASE / max(speed, 0.1)

    html = _component_html(pts, color, lw)
    frames_dir = out_path.parent / (out_path.stem + "_frames")
    frames_dir.mkdir(parents=True, exist_ok=True)

    def _render() -> None:
        from playwright.sync_api import sync_playwright

        n = int(dur * fps) + 1
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": width, "height": height})
            try:
                page.set_content(html, wait_until="networkidle")
                for k in range(n):
                    page.evaluate(f"window.__setT({k / (n - 1):.4f})")
                    page.screenshot(
                        path=str(frames_dir / f"f_{k:04d}.png"),
                        omit_background=True,
                    )
            finally:
                browser.close()

    import asyncio

    await asyncio.to_thread(_render)

    from pathlib import Path as _P

    cmd = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(fps),
        "-i",
        (frames_dir / "f_%04d.png").as_posix(),
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]
    await _run_ffmpeg(cmd)
    import shutil

    shutil.rmtree(frames_dir, ignore_errors=True)
    return _P(out_path)
