"""白板推演画布编排服务（2026-11-29，whiteboard mode）。

设计文档：docs/superpowers/specs/2026-11-29-knowledge-demo-whiteboard-mode-design.md
计划：docs/superpowers/plans/2026-11-29-knowledge-demo-whiteboard-mode.md

链路（同 deck_orchestrator 先例：LLM 只产紧凑 JSON，零动画代码）：
  LLM 场景图 → parse_scene 白名单校验/兜底 → layout_stations 蛇形布局 →
  compile_timeline 时间轴编译（镜头关键帧 + 元素生长时刻，全纯函数）→
  build_scene_html 确定性 setFrame 页面 → render_canvas_video 逐帧渲染
  （帧号即真相，时间轴完全由句时长前缀和驱动）→ plan_whiteboard_sfx +
  compose_whiteboard_video 合流出片。

反目标（设计 §2）：成片 HTML 禁 @keyframes/animation CSS——逐帧进度全部
由 setFrame(t) 按 t 计算，CSS 动画不可回放任意 t。
"""

from __future__ import annotations

import math
from typing import Any

# 站点 kind 白名单（设计 §5.1）；theme 白名单（设计 §5.2）
KINDS = {"title", "concept", "flow", "code", "metric", "summary"}
THEMES = {"whiteboard", "midnight"}
_MAX_STATIONS = 6

# 小站 kind（0.75× 单元格居中）；其余大站占满单元格（设计 §4C）
_SMALL_KINDS = {"title", "metric", "summary"}
_CELL_PAD = 0.05  # 单元格内边距（占比）


def layout_stations(
    kinds: list[str], canvas_w: int, canvas_h: int
) -> list[dict[str, float]]:
    """站点序列 → 蛇形网格布局（设计 §4C：LLM 不出坐标）。

    landscape（w≥h）→ 2 行 × ceil(n/2) 列，第 0 行左→右、第 1 行右→左；
    portrait → 2 列 × ceil(n/2) 行，第 0 列上→下、第 1 列下→上。
    单元格 = 画布均分，内边距 5%；小站 kind ∈ _SMALL_KINDS 用 0.75×
    可用区并在单元格内居中。纯函数。
    """
    n = len(kinds)
    if n <= 0:
        return []
    landscape = canvas_w >= canvas_h
    if landscape:
        cols, rows = math.ceil(n / 2), 2
    else:
        cols, rows = 2, math.ceil(n / 2)
    cell_w, cell_h = canvas_w / cols, canvas_h / rows

    boxes: list[dict[str, float]] = []
    for i, kind in enumerate(kinds):
        if landscape:
            row, k = i // cols, i % cols
            col = k if row == 0 else cols - 1 - k
        else:
            col, k = i // rows, i % rows
            row = k if col == 0 else rows - 1 - k
        cx0, cy0 = col * cell_w, row * cell_h
        avail_w = cell_w * (1 - 2 * _CELL_PAD)
        avail_h = cell_h * (1 - 2 * _CELL_PAD)
        if kind in _SMALL_KINDS:
            w, h = avail_w * 0.75, avail_h * 0.75
            x = cx0 + (cell_w - w) / 2
            y = cy0 + (cell_h - h) / 2
        else:
            w, h = avail_w, avail_h
            x = cx0 + cell_w * _CELL_PAD
            y = cy0 + cell_h * _CELL_PAD
        boxes.append({"kind": kind, "x": x, "y": y, "w": w, "h": h})
    return boxes


def _clean_sentences(raw: Any) -> list[str]:
    """sentences 字符串化过滤空（LLM 字段防御，同 deck 先例）。"""
    if not isinstance(raw, list):
        return []
    return [str(s).strip() for s in raw if str(s).strip()]


def _clean_nodes(raw: Any) -> list[dict[str, Any]]:
    """concept.nodes → [{label: str, say: int>=0}]；非 dict 元素剔除、
    数字 label 归一（Task 1 测试钉死：仅 dict 参与归一）。"""
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for n in raw:
        if not isinstance(n, dict):
            continue
        label = str(n.get("label", "")).strip()
        try:
            say = max(0, int(n.get("say", 0)))
        except (TypeError, ValueError):
            say = 0
        if label:
            out.append({"label": label, "say": say})
    return out


def _clean_points(raw: Any) -> list[dict[str, Any]]:
    """summary.points → [{text: str, say: int>=0}]（同 _clean_nodes 契约）。"""
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for p in raw:
        if not isinstance(p, dict):
            continue
        text = str(p.get("text", "")).strip()
        try:
            say = max(0, int(p.get("say", 0)))
        except (TypeError, ValueError):
            say = 0
        if text:
            out.append({"text": text, "say": say})
    return out


def _clean_links(raw: Any, n_nodes: int) -> list[list[int]]:
    """concept.links → 越界索引对剔除。"""
    out: list[list[int]] = []
    if not isinstance(raw, list):
        return out
    for pair in raw:
        if (
            isinstance(pair, (list, tuple))
            and len(pair) == 2
            and all(isinstance(i, int) and 0 <= i < n_nodes for i in pair)
        ):
            out.append([pair[0], pair[1]])
    return out


def _clean_steps(raw: Any) -> list[dict[str, Any]]:
    """flow.steps → [{label: str, say: int>=0}]。"""
    return _clean_nodes(raw)


def _clean_lines(raw: Any) -> list[str]:
    """code.lines 字符串化（保留缩进原样，只去首尾空行）。"""
    if not isinstance(raw, list):
        return []
    return [str(line) for line in raw]


def _clean_highlight(raw: Any, n_lines: int) -> list[int]:
    """code.highlight → 合法行号列表（0 起，越界剔除、去重保序）。"""
    out: list[int] = []
    if not isinstance(raw, list):
        return out
    for h in raw:
        try:
            i = int(h)
        except (TypeError, ValueError):
            continue
        if 0 <= i < n_lines and i not in out:
            out.append(i)
    return out


def _fallback_scene(topic: str, content: str) -> dict[str, Any]:
    """title+summary 两站兜底（设计 §5.5：LLM 失败不阻断出片）。"""
    topic = (topic or "知识点").strip() or "知识点"
    content = (content or "").strip()
    return {
        "theme": "whiteboard",
        "stations": [
            {"kind": "title", "title": topic, "subtitle": "",
             "sentences": [f"今天讲{topic}。", content[:100] or f"关于{topic}的核心内容。"]},
            {"kind": "summary",
             "points": [{"text": content[:60] or topic, "say": 0}],
             "sentences": [content[:100] or f"以上就是{topic}的核心要点。"]},
        ],
    }


def parse_scene(raw: dict | None, topic: str, content: str) -> tuple[dict[str, Any], list[str]]:
    """LLM 场景图 → 白名单校验归一（station clamp 6、kind 白名单剔除、
    字段防御）；raw 为 None/空/无有效站 → title+summary 兜底。

    返回 (scene, notes)；notes 为空表示零降级。纯函数，三重锁同
    deck_orchestrator 先例。
    """
    notes: list[str] = []
    if not isinstance(raw, dict) or not raw.get("stations"):
        fb = _fallback_scene(topic, content)
        notes.append("场景图缺失/解析失败 → title+summary 兜底")
        return fb, notes

    theme = str(raw.get("theme", "")).strip()
    if theme not in THEMES:
        theme = "whiteboard"
        notes.append("theme 非法 → 默认 whiteboard")

    stations_raw = list(raw.get("stations") or [])
    if len(stations_raw) > _MAX_STATIONS:
        stations_raw = stations_raw[:_MAX_STATIONS]
        notes.append(f"站点数超限 → clamp {_MAX_STATIONS}")

    stations: list[dict[str, Any]] = []
    for i, st in enumerate(stations_raw):
        if not isinstance(st, dict):
            continue
        kind = str(st.get("kind", "")).strip()
        if kind not in KINDS:
            notes.append(f"station[{i}] kind '{kind or '缺失'}' 非白名单 → 剔除")
            continue
        sentences = _clean_sentences(st.get("sentences"))
        if not sentences:
            notes.append(f"station[{i}]（{kind}）无旁白句 → 剔除")
            continue
        clean: dict[str, Any] = {"kind": kind, "sentences": sentences}
        title = str(st.get("title", "")).strip()
        if title:
            clean["title"] = title
        if kind == "title":
            clean["subtitle"] = str(st.get("subtitle", "")).strip()
        elif kind == "concept":
            clean["nodes"] = _clean_nodes(st.get("nodes"))
            clean["links"] = _clean_links(st.get("links"), len(clean["nodes"]))
        elif kind == "flow":
            clean["steps"] = _clean_steps(st.get("steps"))
        elif kind == "code":
            clean["language"] = str(st.get("language", "")).strip() or "python"
            clean["lines"] = _clean_lines(st.get("lines"))
            clean["highlight"] = _clean_highlight(st.get("highlight"), len(clean["lines"]))
        elif kind == "metric":
            try:
                clean["value"] = float(st.get("value", 0))
            except (TypeError, ValueError):
                clean["value"] = 0.0
            clean["unit"] = str(st.get("unit", "")).strip()
            try:
                clean["decimals"] = max(0, min(4, int(st.get("decimals", 0))))
            except (TypeError, ValueError):
                clean["decimals"] = 0
        elif kind == "summary":
            clean["points"] = _clean_points(st.get("points"))
        stations.append(clean)

    if not stations:
        fb = _fallback_scene(topic, content)
        notes.append("无有效站点（kind 白名单/空句剔除后为空）→ title+summary 兜底")
        return fb, notes
    return {"theme": theme, "stations": stations}, notes
