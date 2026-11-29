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


def ease(p: float) -> float:
    """cubic ease-in-out（设计 §4B：镜头插值缓动）。p 不裁剪由调用方保证。"""
    if p < 0.5:
        return 4.0 * p * p * p
    return 1.0 - ((-2.0 * p + 2.0) ** 3) / 2.0


def elem_progress(t: float, t0: float, dur: float) -> float:
    """元素生长进度 clamp01((t-t0)/dur)。"""
    if dur <= 0:
        return 1.0 if t >= t0 else 0.0
    p = (t - t0) / dur
    return 0.0 if p < 0 else (1.0 if p > 1 else p)


def flatten_starts(
    stations_sentences: list[list[str]], sent_durs: list[float]
) -> tuple[list[float], list[int]]:
    """逐站句数组 → (全局句起点前缀和, 每站首句全局索引)。

    空句跳过；durs 缺失按 0（对齐 aggregate_page_durations 规则）；
    无句站的 offset = 当时扁平索引（compile_timeline 据此判空站）。
    """
    starts: list[float] = []
    offsets: list[int] = []
    acc = 0.0
    for page in stations_sentences:
        offsets.append(len(starts))
        for _s in page:
            if not str(_s or "").strip():
                continue
            starts.append(acc)
            d = sent_durs[len(starts) - 1] if len(starts) - 1 < len(sent_durs) else 0.0
            acc += float(d)
    return starts, offsets


def _station_sentence_count(station_offsets: list[int], i: int, n_flat: int) -> bool:
    """站 i 是否有句（offset 与下一站/扁平末尾比较）。"""
    nxt = station_offsets[i + 1] if i + 1 < len(station_offsets) else n_flat
    return station_offsets[i] < nxt


def compile_timeline(
    scene: dict[str, Any],
    boxes: list[dict[str, float]],
    sent_starts: list[float],
    station_offsets: list[int],
    total: float,
    grow_dur: float = 0.5,
    move_dur: float = 0.7,
) -> dict[str, Any]:
    """场景图 + 布局 + 句起点 → 时间轴（镜头关键帧 + 元素生长时刻）。

    纯函数（设计 §5.3）。camera 每站一帧 {t0, cx, cy, zoom}：t0 = 该站首句
    全局起点（站 0 强制 0；无句站 = 下一有句站首句起点 +0.3，末站用
    total+0.3）；zoom = fit 站点框（视口 0.9 利用率）；move_dur 随输出携带
    （preflight ruling：JS 插值窗与 preset 系数联动）。元素 t0 按句 say 索引
    解析；code 行在站时间窗内均摊。
    """
    if not boxes:
        return {"camera": [], "stations": [], "total": max(0.0, total),
                "move_dur": move_dur, "grow_dur": grow_dur}
    canvas_w = max(b["x"] + b["w"] for b in boxes)
    canvas_h = max(b["y"] + b["h"] for b in boxes)
    vp_w, vp_h = canvas_w / 2, canvas_h / 2
    n_flat = len(sent_starts)
    n_st = len(boxes)
    has = [_station_sentence_count(station_offsets, i, n_flat) for i in range(n_st)]

    def next_sent_t(i: int) -> float | None:
        for j in range(i + 1, n_st):
            if has[j]:
                return sent_starts[station_offsets[j]]
        return None

    camera: list[dict[str, float]] = []
    for i, box in enumerate(boxes):
        if i == 0:
            t0 = 0.0
        elif has[i] and station_offsets[i] < n_flat:
            t0 = float(sent_starts[station_offsets[i]])
        else:
            nxt = next_sent_t(i)
            t0 = (float(nxt) if nxt is not None else float(total)) + 0.3
        camera.append({
            "t0": t0,
            "cx": box["x"] + box["w"] / 2,
            "cy": box["y"] + box["h"] / 2,
            "zoom": min(vp_w * 0.9 / max(box["w"], 1e-6),
                        vp_h * 0.9 / max(box["h"], 1e-6)),
        })

    def base_t(i: int) -> float:
        return camera[i]["t0"]

    def say_t(i: int, say: int) -> float:
        """站 i 第 say 句的全局起点；越界回退站基线。"""
        if has[i]:
            gi = station_offsets[i] + max(0, int(say))
            end = station_offsets[i + 1] if i + 1 < n_st else n_flat
            if gi < end:
                return float(sent_starts[gi])
        return base_t(i)

    out_stations: list[dict[str, Any]] = []
    max_end = 0.0

    for i, st in enumerate(scene.get("stations", [])):
        if i >= n_st:
            break
        kind = st.get("kind")
        elems: list[dict[str, Any]] = []
        n = 0  # 站内元素序号（id 后缀）

        def emit(anim: str, t0: float, dur: float, extra: dict | None = None) -> None:
            nonlocal n, max_end
            el = {"id": f"s{i}-{n}", "anim": anim, "t0": t0, "dur": dur}
            if extra:
                el.update(extra)
            elems.append(el)
            n += 1
            max_end = max(max_end, t0 + dur)

        if kind == "title":
            emit("fade", base_t(i), grow_dur, {"part": "title"})
            if str(st.get("subtitle", "")).strip():
                emit("fade", base_t(i) + 0.4, grow_dur, {"part": "subtitle"})
        elif kind == "concept":
            node_t: list[float] = []
            for node in st.get("nodes") or []:
                t0 = say_t(i, node.get("say", 0))
                node_t.append(t0)
                emit("grow", t0, grow_dur, {"part": "node", "idx": len(node_t) - 1})
            for a, b in st.get("links") or []:
                if a < len(node_t) and b < len(node_t):
                    emit("stroke", max(node_t[a], node_t[b]) + 0.3, grow_dur,
                         {"part": "link", "a": a, "b": b})
        elif kind == "flow":
            step_t: list[float] = []
            for step in st.get("steps") or []:
                t0 = say_t(i, step.get("say", 0))
                step_t.append(t0)
                emit("grow", t0, grow_dur, {"part": "step", "idx": len(step_t) - 1})
            for k in range(len(step_t) - 1):
                emit("stroke", max(step_t[k], step_t[k + 1]) + 0.3, grow_dur,
                     {"part": "arrow", "a": k, "b": k + 1})
        elif kind == "code":
            span_start = base_t(i)
            span_end = camera[i + 1]["t0"] if i + 1 < n_st else max(total, base_t(i) + 1.0)
            span = max(span_end - span_start, 0.2)
            lines = list(st.get("lines") or [])
            n_lines = max(len(lines), 1)
            hl = set(st.get("highlight") or [])
            for k in range(len(lines)):
                emit("type_hl" if k in hl else "type",
                     span_start + k / n_lines * span, span / n_lines,
                     {"part": "line", "idx": k})
        elif kind == "metric":
            emit("count", base_t(i), grow_dur * 2, {"part": "value"})
        elif kind == "summary":
            for j, point in enumerate(st.get("points") or []):
                emit("grow", say_t(i, point.get("say", 0)), grow_dur,
                     {"part": "point", "idx": j})
        out_stations.append({"index": i, "elements": elems})

    last_start = float(sent_starts[-1]) if sent_starts else 0.0
    return {
        "camera": camera,
        "stations": out_stations,
        "total": max(float(total), last_start + grow_dur, max_end),
        "move_dur": move_dur,
        "grow_dur": grow_dur,
    }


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
