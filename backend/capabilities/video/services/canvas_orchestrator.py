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

import html as _html_mod
import json
import math
from pathlib import Path
from typing import Any

from capabilities.video.services.wb_icons import resolve_icon

# 站点 kind 白名单（设计 §5.1）；theme 白名单（设计 §5.2）
KINDS = {"title", "concept", "flow", "code", "metric", "summary"}
THEMES = {"whiteboard", "midnight"}
_MAX_STATIONS = 6

# 小站 kind（0.75× 单元格居中）；其余大站占满单元格（设计 §4C）
_SMALL_KINDS = {"title", "metric", "summary"}
_CELL_PAD = 0.05  # 单元格内边距（占比）


def layout_stations(kinds: list[str], canvas_w: int, canvas_h: int) -> list[dict[str, float]]:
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
        return {
            "camera": [],
            "stations": [],
            "total": max(0.0, total),
            "move_dur": move_dur,
            "grow_dur": grow_dur,
        }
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
        camera.append(
            {
                "t0": t0,
                "cx": box["x"] + box["w"] / 2,
                "cy": box["y"] + box["h"] / 2,
                "zoom": min(vp_w * 0.9 / max(box["w"], 1e-6), vp_h * 0.9 / max(box["h"], 1e-6)),
            }
        )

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
                    emit(
                        "stroke",
                        max(node_t[a], node_t[b]) + 0.3,
                        grow_dur,
                        {"part": "link", "a": a, "b": b},
                    )
        elif kind == "flow":
            step_t: list[float] = []
            for step in st.get("steps") or []:
                t0 = say_t(i, step.get("say", 0))
                step_t.append(t0)
                emit("grow", t0, grow_dur, {"part": "step", "idx": len(step_t) - 1})
            for k in range(len(step_t) - 1):
                emit(
                    "stroke",
                    max(step_t[k], step_t[k + 1]) + 0.3,
                    grow_dur,
                    {"part": "arrow", "a": k, "b": k + 1},
                )
        elif kind == "code":
            span_start = base_t(i)
            span_end = camera[i + 1]["t0"] if i + 1 < n_st else max(total, base_t(i) + 1.0)
            span = max(span_end - span_start, 0.2)
            lines = list(st.get("lines") or [])
            n_lines = max(len(lines), 1)
            hl = set(st.get("highlight") or [])
            for k in range(len(lines)):
                emit(
                    "type_hl" if k in hl else "type",
                    span_start + k / n_lines * span,
                    span / n_lines,
                    {"part": "line", "idx": k},
                )
        elif kind == "metric":
            emit("count", base_t(i), grow_dur * 2, {"part": "value"})
        elif kind == "summary":
            for j, point in enumerate(st.get("points") or []):
                emit("grow", say_t(i, point.get("say", 0)), grow_dur, {"part": "point", "idx": j})
        out_stations.append({"index": i, "elements": elems})

    last_start = float(sent_starts[-1]) if sent_starts else 0.0
    return {
        "camera": camera,
        "stations": out_stations,
        "total": max(float(total), last_start + grow_dur, max_end),
        "move_dur": move_dur,
        "grow_dur": grow_dur,
    }


# ── 主题（设计 §5.2）——全纯色 token（SVG 渐变描边教训：禁渐变笔色）──

_WB_THEME: dict[str, dict[str, str]] = {
    "whiteboard": {
        "body_bg": "#faf7f0",
        "grid": "rgba(43,42,38,.05)",
        "vignette": "rgba(43,42,38,.12)",
        "ink": "#2b2a26",
        "accent": "#d97706",
        "muted": "rgba(43,42,38,.55)",
        "soft": "rgba(43,42,38,.08)",
    },
    "midnight": {
        "body_bg": "#141428",
        "grid": "rgba(245,245,250,.05)",
        "vignette": "rgba(0,0,0,.38)",
        "ink": "#f5f5fa",
        "accent": "#ffb84d",
        "muted": "rgba(245,245,250,.45)",
        "soft": "rgba(255,255,255,.06)",
    },
}

_FONT_SANS = '"Microsoft YaHei","PingFang SC",sans-serif'
_FONT_MONO = '"Cascadia Code","Consolas","JetBrains Mono",monospace'


def _j(raw: Any) -> str:
    """JSON 注入安全化（</ 转义，同 talking_head karaoke 先例）。"""
    return json.dumps(raw, ensure_ascii=False).replace("</", "<\\/")


# ── rough.js vendored 注入（白板手绘风 Task 3）──

_ROUGH_JS: str | None = None

# 映射层：页面加载时一次性把卡片 circle/rect/line 替换为 rough 手绘 path
# （seed = eid 字符码累加哈希、初值 1 → 恒 ≥1：vendored PRNG 在 seed=0 时回退
# Math.random 跨加载不可复现，审查 Important-1；同 eid 每次加载同 seed →
# 渲染确定性）；fillStyle 必须保持默认 hachure——rough.js 的 dots/zigzag-line
# 路径内部含 Math.random，会破坏逐帧确定性。完成后置
# __roughReady = true（Task 5 画手层依赖）。原节点是 <g data-eid> 或 <line.sk>
# 时，新 path 承接 data-eid/class/pathLength=100 与 dasharray:100/offset:100
# 初始样式（grow/stroke 帧动画契约，主 script 按 [pathLength] 选择器驱动）；
# 无 pathLength 的静态骨架（title 强调笔线）保持常显，不接动画。
_ROUGH_MAPPING = """(function(){
function eidSeed(id){ var s=1; for (var i=0; i<id.length; i++) s+=id.charCodeAt(i); return s; }
var NS='http://www.w3.org/2000/svg';
var shapes=document.querySelectorAll('.st circle, .st rect, .st line');
var lastRoot=null, rc=null;
for (var i=0; i<shapes.length; i++){
  var el=shapes[i], svgRoot=el.ownerSVGElement;
  if (!svgRoot) continue;
  var holder=el.closest('[data-eid]');
  var eid=holder ? holder.getAttribute('data-eid') : '';
  var opts={seed: eidSeed(eid), roughness: 1.2, bowing: 1};
  var stroke=el.getAttribute('stroke');
  if (stroke) opts.stroke=stroke;
  var sw=parseFloat(el.getAttribute('stroke-width')||'0');
  if (sw) opts.strokeWidth=sw;
  var fill=el.getAttribute('fill');
  if (fill && fill!=='none') opts.fill=fill;
  if (svgRoot!==lastRoot){ rc=rough.svg(svgRoot); lastRoot=svgRoot; }
  var node=null;
  if (el.tagName==='circle') node=rc.circle(parseFloat(el.getAttribute('cx')), parseFloat(el.getAttribute('cy')), parseFloat(el.getAttribute('r'))*2, opts);
  else if (el.tagName==='rect') node=rc.rectangle(parseFloat(el.getAttribute('x')), parseFloat(el.getAttribute('y')), parseFloat(el.getAttribute('width')), parseFloat(el.getAttribute('height')), opts);
  else if (el.tagName==='line') node=rc.line(parseFloat(el.getAttribute('x1')), parseFloat(el.getAttribute('y1')), parseFloat(el.getAttribute('x2')), parseFloat(el.getAttribute('y2')), opts);
  if (!node) continue;
  var src=node.querySelectorAll('path');
  var wrap=document.createElementNS(NS, 'g');
  var cls=el.getAttribute('class');
  if (cls) wrap.setAttribute('class', cls);
  if (el.hasAttribute('data-eid')) wrap.setAttribute('data-eid', eid);
  var animated=el.hasAttribute('pathLength');
  for (var p=0; p<src.length; p++){
    var o=src[p], dst=document.createElementNS(NS, 'path');
    dst.setAttribute('d', o.getAttribute('d'));
    var st=o.getAttribute('stroke');
    if (st) dst.setAttribute('stroke', st);
    var f=o.getAttribute('fill');
    if (f) dst.setAttribute('fill', f);
    var w=o.getAttribute('stroke-width');
    if (w) dst.setAttribute('stroke-width', w);
    var cap=o.getAttribute('stroke-linecap') || el.getAttribute('stroke-linecap');
    if (cap) dst.setAttribute('stroke-linecap', cap);
    if (animated) {
      dst.setAttribute('pathLength', '100');
      dst.setAttribute('style', 'stroke-dasharray:100;stroke-dashoffset:100');
    }
    wrap.appendChild(dst);
  }
  el.parentNode.replaceChild(wrap, el);
}
window.__roughReady=true;
})();"""


def _rough_block() -> str:
    """rough.min.js（本地 vendored，模块级缓存）+ 映射层 → 独立 <script> 块。

    主 script 块是 Python % 模板（%(tl)s 占位符），rough.min.js 含大量 % 字符
    绝不能并入该模板——本块独立拼接；内容先做 </ → <\\/ 转义（防 </script>
    提前闭合，同 _j 先例）。块必须插在主 script 前：映射层同步跑完
    （__roughReady=true）后主 script 末尾 setFrame(0) 才作用在手绘 DOM 上。
    """
    global _ROUGH_JS
    if _ROUGH_JS is None:
        p = Path(__file__).parent / "assets" / "rough.min.js"
        _ROUGH_JS = p.read_text(encoding="utf-8").replace("</", "<\\/")
    body = _ROUGH_JS + "\n" + _ROUGH_MAPPING.replace("</", "<\\/")
    return "<script>" + body + "</script>"


def _clip_text(text: str, max_units: float) -> str:
    """按 _char_units 估宽截断，超宽以 … 收尾（确定性，注释小字防溢出）。"""
    text = str(text).strip()
    if not text or _char_units(text) <= max_units:
        return text
    limit = max(max_units - 0.8, 0.6)
    acc = 0.0
    for i, c in enumerate(text):
        u = 1.0 if ord(c) > 0x2E80 else 0.6
        if acc + u > limit:
            return text[:i].rstrip() + "…"
        acc += u
    return text


def _icon_el(name: str, cx: float, cy: float, size: float, stroke: str, grow: bool = False) -> str:
    """手绘图标嵌入（spec §5.2/§5.4）：viewBox 24x24 的 resolve_icon path 经
    translate+scale 定位到 (cx,cy) 中心。

    外层 <g class="wb-icon"> 不带 data-eid——图标随宿主元素显现（宿主
    g[data-eid] 的 opacity 由 setFrame 控制，子树自然继承）。宿主为
    grow/stroke 类（concept 节点、flow 步骤）时传 grow=True：图标 path 带
    pathLength="100" 与 dasharray:100/offset:100 初始样式，随宿主进 setFrame
    的 [pathLength] 循环、以与宿主相同的 pp 逐笔生长（spec §5.2 图标与节点
    同步逐笔画出）；DOM 顺序保证宿主几何在前，updateHand 取首条
    [pathLength] path 的选择不受影响。静态上下文（title/metric 常显图标、
    summary fade 行）不传 grow——无宿主 pp 驱动，dashoffset:100 会永久隐藏。
    size<24 放不下不包。
    """
    d = resolve_icon(name) if isinstance(name, str) else None
    if not d or size < 24:
        return ""
    s = size / 24.0
    sw = min(1.5, max(0.7, 72.0 / size))  # 有效笔宽 = sw×scale（首档 1.5×scale，scale=size/24）
    path_attrs = (
        ' pathLength="100" style="stroke-dasharray:100;stroke-dashoffset:100"' if grow else ""
    )
    return (
        f'<g class="wb-icon" transform="translate({cx - size / 2:.1f},{cy - size / 2:.1f}) '
        f'scale({s:.3f})" stroke="{stroke}" fill="none" stroke-width="{sw:.2f}" '
        f'stroke-linecap="round" stroke-linejoin="round"><path d="{d}"{path_attrs}/></g>'
    )


def _station_body(
    st: dict[str, Any],
    box: dict[str, float],
    elems: list[dict[str, Any]],
    accent: str,
    muted: str,
    soft: str,
    ink: str,
) -> str:
    """单站 DOM/SVG（按 timeline 元素序渲染，id 唯一真源 = timeline）。

    手绘风高密度排版（spec §5.4）：circle/rect/line 写原生图元、由 rough
    映射层加载时手绘化（带 pathLength=100 才接生长动画；无则静态骨架常显，
    title 强调笔线先例）；图标走 _icon_el；注释小字只取站内已有字段。
    """
    x, y, w, h = box["x"], box["y"], box["w"], box["h"]
    parts: list[str] = []
    kind = st.get("kind")
    title = _html_escape(str(st.get("title", "")))

    def heading() -> str:
        return f'<div class="st-h" style="left:48px;top:28px;">{title}</div>'

    def note(text: str, top: float, max_w: float, fs: float, center: bool = False) -> str:
        """底部注释小字：来源=站内已有字段（首句），估宽截断确定性。"""
        txt = _html_escape(_clip_text(text, max_w / fs))
        pos = (
            f"left:{w / 2:.0f}px;top:{top:.0f}px;transform:translateX(-50%);"
            if center
            else f"left:48px;top:{top:.0f}px;"
        )
        return f'<div class="st-note" style="{pos}font-size:{fs:.0f}px;">' f"{txt}</div>"

    if kind == "title":
        # 大标题 + 副标题 + 强调笔线 + 大主题图标（右侧偏置构图，字号自适应）
        zone = w * 0.52
        t_raw = str(st.get("title", "")).strip() or " "
        fs_t = min(116.0, max(36.0, zone / max(_char_units(t_raw), 1.0)))
        title_top = h * 0.26
        line_y = title_top + fs_t + 20
        for e in elems:
            if e.get("part") == "title":
                parts.append(
                    f'<div class="t-title" data-eid="{e["id"]}" '
                    f'style="left:72px;top:{title_top:.0f}px;font-size:{fs_t:.1f}px;">{title}</div>'
                )
            elif e.get("part") == "subtitle":
                sub_raw = str(st.get("subtitle", ""))
                fs_s = min(52.0, max(24.0, zone / max(_char_units(sub_raw), 1.0)))
                parts.append(
                    f'<div class="t-sub" data-eid="{e["id"]}" '
                    f'style="left:76px;top:{line_y + 40:.0f}px;font-size:{fs_s:.1f}px;">'
                    f"{_html_escape(sub_raw)}</div>"
                )
        # 强调笔线（静态骨架，无 pathLength 不接动画——先例）+ 主题图标
        parts.append(
            f'<svg class="st-svg" style="left:0;top:0;" width="{w:.0f}" height="{h:.0f}">'
            + _icon_el("star", w * 0.72, h * 0.40, min(w * 0.24, h * 0.38, 280.0), accent)
            + f'<line x1="76" y1="{line_y:.0f}" x2="{76 + min(w * 0.30, 320):.0f}" y2="{line_y:.0f}" '
            f'stroke="{accent}" stroke-width="7" stroke-linecap="round" fill="none"/></svg>'
        )
        return "".join(parts)

    if kind == "concept":
        nodes = list(st.get("nodes") or [])
        n_nodes = len(nodes)
        cy = h * 0.40
        r = min(72.0, w / (n_nodes * 3 + 1)) if n_nodes else 40.0
        spacing = w / (n_nodes + 1) if n_nodes else w
        centers: list[tuple[float, float]] = [
            (w * (j + 1) / (n_nodes + 1), cy) for j in range(n_nodes)
        ]
        svg_parts: list[str] = []
        for e in elems:
            if e.get("part") == "node" and e.get("idx", 0) < len(centers):
                node = nodes[e["idx"]]
                cx, cyj = centers[e["idx"]]
                label = _html_escape(node["label"])
                fs_lab = min(44.0, max(20.0, spacing * 0.92 / max(_char_units(node["label"]), 1.0)))
                svg_parts.append(
                    f'<g class="node" data-eid="{e["id"]}">'
                    f'<circle cx="{cx:.0f}" cy="{cyj:.0f}" r="{r:.0f}" pathLength="100" '
                    f'stroke="{ink}" stroke-width="5" fill="{soft}"/>'
                    + _icon_el(node.get("icon"), cx, cyj, r * 1.16, accent, grow=True)
                    + f'<text x="{cx:.0f}" y="{cyj + r + fs_lab + 12:.0f}" text-anchor="middle" '
                    f'class="node-t" style="font-size:{fs_lab:.1f}px;">{label}</text></g>'
                )
            elif e.get("part") == "link":
                a, b = int(e.get("a", 0)), int(e.get("b", 0))
                if a < len(centers) and b < len(centers):
                    (x1, y1), (x2, y2) = centers[a], centers[b]
                    svg_parts.append(
                        f'<line class="sk" data-eid="{e["id"]}" pathLength="100" '
                        f'x1="{x1 + r:.0f}" y1="{y1:.0f}" x2="{x2 - r:.0f}" y2="{y2:.0f}" '
                        f'stroke="{ink}" stroke-width="5" fill="none"/>'
                    )
        # 审查 Important-1：标题此前被 svg_parts 返回路径静默丢弃
        sents = list(st.get("sentences") or [])
        return (
            heading() + f'<svg class="st-svg" style="left:0;top:0;" '
            f'width="{w:.0f}" height="{h:.0f}">{"".join(svg_parts)}</svg>'
            + (note(sents[0], h - 66, w - 96, 26) if sents else "")
        )

    if kind == "flow":
        parts.append(heading())
        steps = list(st.get("steps") or [])
        n = max(len(steps), 1)
        gap = 48.0
        sw = min(360.0, (w * 0.92 - (n - 1) * gap) / n)
        sh = 156.0
        sy = h * 0.32
        start_x = (w - (n * sw + (n - 1) * gap)) / 2
        centers2: list[tuple[float, float]] = [
            (start_x + sw / 2 + j * (sw + gap), sy) for j in range(n)
        ]
        for e in elems:
            if e.get("part") == "step" and e.get("idx", 0) < len(centers2):
                step = steps[e["idx"]]
                cx, syj = centers2[e["idx"]]
                label = _html_escape(step["label"])
                fs_lab = min(36.0, max(16.0, (sw - 44) / max(_char_units(step["label"]), 1.0)))
                badge_cx, badge_cy = cx - sw / 2 + 4, syj + 4
                parts.append(
                    f'<g class="node" data-eid="{e["id"]}">'
                    f'<rect x="{cx - sw / 2:.0f}" y="{syj:.0f}" width="{sw:.0f}" height="{sh:.0f}" '
                    f'rx="16" pathLength="100" stroke="{ink}" stroke-width="5" fill="{soft}"/>'
                    # 手写风序号：rough 圈徽章 + 数字（随步骤一起生长）
                    f'<circle cx="{badge_cx:.0f}" cy="{badge_cy:.0f}" r="21" pathLength="100" '
                    f'stroke="{accent}" stroke-width="4" fill="none"/>'
                    f'<text x="{badge_cx:.0f}" y="{badge_cy + 9:.0f}" text-anchor="middle" '
                    f'class="num-t">{e["idx"] + 1}</text>'
                    + _icon_el(
                        step.get("icon"),
                        cx,
                        syj + sh * 0.36,
                        min(56.0, sw * 0.26),
                        accent,
                        grow=True,
                    )
                    + f'<text x="{cx:.0f}" y="{syj + sh * 0.74:.0f}" text-anchor="middle" '
                    f'class="node-t" style="font-size:{fs_lab:.1f}px;">{label}</text></g>'
                )
            elif e.get("part") == "arrow":
                a, b = int(e.get("a", 0)), int(e.get("b", 0))
                if a < len(centers2) and b < len(centers2):
                    (x1, _), (x2, _) = centers2[a], centers2[b]
                    yy = sy + sh / 2
                    x_l, x_r = x1 + sw / 2 + 6, x2 - sw / 2 - 6
                    # rough 箭头带箭头头部：箭杆 + V 形头三笔同 g[data-eid]，共用生长进度
                    parts.append(
                        f'<g class="sk" data-eid="{e["id"]}">'
                        f'<line x1="{x_l:.0f}" y1="{yy:.0f}" x2="{x_r:.0f}" y2="{yy:.0f}" '
                        f'pathLength="100" stroke="{accent}" stroke-width="5" fill="none" stroke-linecap="round"/>'
                        f'<line x1="{x_r - 20:.0f}" y1="{yy - 11:.0f}" x2="{x_r:.0f}" y2="{yy:.0f}" '
                        f'pathLength="100" stroke="{accent}" stroke-width="5" fill="none" stroke-linecap="round"/>'
                        f'<line x1="{x_r - 20:.0f}" y1="{yy + 11:.0f}" x2="{x_r:.0f}" y2="{yy:.0f}" '
                        f'pathLength="100" stroke="{accent}" stroke-width="5" fill="none" stroke-linecap="round"/>'
                        f"</g>"
                    )
        # heading div 移出 svg（现状先例，Review Focus 5）
        return (
            f'<svg class="st-svg" style="left:0;top:0;" width="{w:.0f}" height="{h:.0f}">'
            + "".join(p for p in parts if not p.startswith('<div class="st-h"'))
            + "</svg>"
            + "".join(p for p in parts if p.startswith('<div class="st-h"'))
        )

    if kind == "code":
        parts.append(heading())
        lines = list(st.get("lines") or [])
        n_lines = max(len(lines), 1)
        # e2e 目检缺陷5：超宽行被站框裁断 → 字号按最长行自适应（_char_units 口径），
        # 并受站框高度约束（行距压缩），下限 14 保可读性（极长行仍可能溢出，属降级）
        max_units = max((_char_units(l) for l in lines), default=1.0)
        top0 = 132
        pitch_max = (h - top0 - 70) / n_lines
        fs = max(14.0, min(44.0, (w - 168) / max(max_units, 1.0), pitch_max / 1.45))
        pitch = min(fs * 1.75, pitch_max)
        # 手绘双线窗框（静态骨架，无 pathLength 不接动画——title 笔线先例；
        # 映射层加载时自动 rough 化）；行号经 .code-line::before attr(data-ln)
        frame_h = (top0 - 94) + n_lines * pitch + 28
        # 高亮行手绘下划线：静态骨架（无 data-eid/pathLength 不接动画——title
        # 笔线先例），随站显现，映射层 rough 化；高亮行号取 timeline type_hl
        # 元素（id 唯一真源 = timeline，不加新 timeline 契约）
        hl_underlines: list[str] = []
        for k in sorted({e.get("idx") for e in elems if e.get("anim") == "type_hl"}):
            if k >= len(lines):
                continue
            u_y = top0 + k * pitch + fs * 1.45
            u_x2 = min(128 + fs * max(_char_units(str(lines[k])), 2.0), w - 60)
            hl_underlines.append(
                f'<line class="hl-u" x1="128" y1="{u_y:.0f}" x2="{u_x2:.0f}" '
                f'y2="{u_y:.0f}" stroke="{accent}" stroke-width="5" '
                f'stroke-linecap="round" fill="none"/>'
            )
        parts.append(
            f'<svg class="st-svg" style="left:0;top:0;" width="{w:.0f}" height="{h:.0f}">'
            f'<rect x="36" y="94" width="{w - 72:.0f}" height="{frame_h:.0f}" rx="18" '
            f'stroke="{ink}" stroke-width="4" fill="none"/>'
            f'<rect x="46" y="104" width="{w - 92:.0f}" height="{max(frame_h - 20, 30):.0f}" rx="14" '
            f'stroke="{ink}" stroke-width="3" fill="none"/>' + "".join(hl_underlines) + f"</svg>"
        )
        for e in elems:
            if e.get("part") == "line" and e.get("idx", 0) < len(lines):
                idx = e["idx"]
                txt = _html_escape(str(lines[idx])) or " "
                hl = " hl" if e["anim"] == "type_hl" else ""
                parts.append(
                    f'<div class="code-line{hl}" data-eid="{e["id"]}" data-text="{txt}" '
                    f'data-ln="{idx + 1}" '
                    f'style="left:128px;top:{top0 + idx * pitch:.0f}px;'
                    f'font-size:{fs:.1f}px;">&nbsp;</div>'
                )
        return "".join(parts)

    if kind == "metric":
        parts.append(heading())
        # 主题图标（静态骨架随站常显；图标 path 不经映射层，原生手绘风）
        parts.append(
            f'<svg class="st-svg" style="left:0;top:0;" width="{w:.0f}" height="{h:.0f}">'
            + _icon_el("target", w * 0.5, h * 0.24, min(120.0, h * 0.16), accent)
            + "</svg>"
        )
        unit = _html_escape(str(st.get("unit", "")))
        dec = int(st.get("decimals", 0))
        # count 动画终态文本（toFixed(dec)+unit）估宽自适应大字号
        display = f"{float(st.get('value', 0)):.{max(dec, 0)}f}" + str(st.get("unit", ""))
        fs_v = min(200.0, max(60.0, (w - 120) / (0.62 * max(_char_units(display), 1.0))))
        for e in elems:
            if e.get("part") == "value":
                parts.append(
                    f'<div class="m-val" data-eid="{e["id"]}" data-unit="{unit}" data-value="{_html_escape(st.get("value", 0))}" '
                    f'data-dec="{dec}" style="left:{w * 0.5:.0f}px;top:{h * 0.36:.0f}px;'
                    f'font-size:{fs_v:.0f}px;transform:translateX(-50%);">'
                    f"0{unit}</div>"
                )
        sents = list(st.get("sentences") or [])
        if sents:
            parts.append(note(sents[0], h - 62, w - 120, 26, center=True))
        return "".join(parts)

    if kind == "summary":
        # 新增标题行（v1 无标题，Review Focus 5）+ 要点行 rough 对勾图标 + 行距加大
        parts.append(heading())
        pts = list(st.get("points") or [])
        n_pts = max(len(pts), 1)
        top0 = max(h * 0.20, 118.0)
        spacing = min(112.0, max(78.0, (h - top0 - 96) / n_pts))
        for e in elems:
            if e.get("part") == "point" and e.get("idx", 0) < len(pts):
                idx = e["idx"]
                p = pts[idx]
                raw = str(p["text"])
                budget = max(w - 160.0, 120.0)
                fs_pt = min(46.0, budget / max(_char_units(raw), 1.0))
                if fs_pt < 24.0:  # 字号触底仍超宽 → 截断（确定性，不丢上下文）
                    raw = _clip_text(raw, budget / 24.0)
                    fs_pt = 24.0
                # 对勾图标：内联 svg 在 pt-row 内，随行 opacity 一起显现；
                # point.icon 有值用之，否则默认 check（rough 对勾）
                icon_name = p.get("icon")
                d = resolve_icon(icon_name) if isinstance(icon_name, str) else None
                d = d or resolve_icon("check")
                icon_svg = (
                    f'<svg class="wb-icon pt-ic" viewBox="0 0 24 24" width="40" height="40" '
                    f'fill="none" stroke="{accent}" stroke-width="1.8" '
                    f'stroke-linecap="round" stroke-linejoin="round"><path d="{d}"/></svg>'
                )
                parts.append(
                    f'<div class="pt-row" data-eid="{e["id"]}" '
                    f'style="left:48px;top:{top0 + idx * spacing:.0f}px;font-size:{fs_pt:.1f}px;">'
                    f'{icon_svg}<span class="pt-t">{_html_escape(raw)}</span></div>'
                )
        return "".join(parts)

    return "".join(parts)


def _hand_layer(ink: str, accent: str) -> str:
    """画手层（spec §5.5）：#hand 固定视口层 + 内联 SVG 铅笔（纯矢量无位图）。

    笔尖即 #hand 的 transform 原点：SVG 局部 (0,0) 起笔、笔身沿 -y 画再整体
    rotate(45) → 约 45 度握角、笔身伸向右上；层定位全由主 script setFrame
    逐帧写 transform（反目标：无 CSS 动画）。本块经 f-string 拼接（不进主
    script 的 % 模板），造型代码不得含裸 % 字符。
    """
    return (
        f'<div id="hand">'
        f'<svg width="170" height="170" style="overflow:visible;display:block">'
        f'<g transform="rotate(45)" stroke="{ink}" stroke-width="2.5" '
        f'stroke-linejoin="round" stroke-linecap="round">'
        # 笔铅：笔尖钉在原点 (0,0)
        f'<path d="M0,0 L3,-8 L-3,-8 Z" fill="{ink}"/>'
        # 木锥
        f'<path d="M3,-8 L7.5,-30 L-7.5,-30 L-3,-8 Z" fill="#f2c979"/>'
        # 笔杆 + 两条棱线
        f'<path d="M-7.5,-30 L7.5,-30 L7.5,-122 L-7.5,-122 Z" fill="{accent}"/>'
        f'<path d="M-2.5,-31 L-2.5,-121" fill="none" stroke-width="1.4" opacity="0.5"/>'
        f'<path d="M2.5,-31 L2.5,-121" fill="none" stroke-width="1.4" opacity="0.5"/>'
        # 金属箍 + 橡皮
        f'<path d="M-7.5,-122 L7.5,-122 L7.5,-133 L-7.5,-133 Z" fill="#b9b3a6"/>'
        f'<path d="M-7.5,-133 L7.5,-133 L7.5,-146 Q7.5,-152 1.5,-152 '
        f'L-1.5,-152 Q-7.5,-152 -7.5,-146 Z" fill="#e6907f"/>'
        f"</g></svg></div>"
    )


def build_scene_html(
    scene: dict[str, Any],
    boxes: list[dict[str, float]],
    timeline: dict[str, Any],
    theme: str,
    viewport_w: int = 1920,
    viewport_h: int = 1080,
) -> str:
    """确定性 setFrame 页面：无 CSS 动画（反目标），逐帧进度全由 JS 按 t
    计算——相机关键帧插值 + 元素 stroke/fade/type/count 进度（设计 §5.3）。"""
    th = _WB_THEME.get(theme, _WB_THEME["whiteboard"])
    cw, ch = viewport_w * 2, viewport_h * 2
    stations_html: list[str] = []
    for i, stl in enumerate(timeline.get("stations", [])):
        if i >= len(boxes) or i >= len(scene.get("stations", [])):
            break
        body = _station_body(
            scene["stations"][i],
            boxes[i],
            stl["elements"],
            th["accent"],
            th["muted"],
            th["soft"],
            th["ink"],
        )
        b = boxes[i]
        stations_html.append(
            f'<div class="st" style="left:{b["x"]:.0f}px;top:{b["y"]:.0f}px;width:{b["w"]:.0f}px;height:{b["h"]:.0f}px;">'
            f"{body}</div>"
        )
    style = f"""
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ width:{viewport_w}px; height:{viewport_h}px; overflow:hidden;
  background:radial-gradient(circle at 50% 45%, rgba(0,0,0,0) 58%, {th["vignette"]} 100%),
  repeating-linear-gradient(0deg, transparent 0 39px, {th["grid"]} 39px 40px),
  {th["body_bg"]}; font-family:{_FONT_SANS}; }}
#stage {{ position:absolute; left:0; top:0; width:{viewport_w}px; height:{viewport_h}px;
  overflow:hidden; }}
#canvas {{ position:absolute; left:0; top:0; width:{cw}px; height:{ch}px;
  transform-origin:0 0; }}
.st {{ position:absolute; overflow:hidden; }}
.st-svg {{ position:absolute; left:0; top:0; overflow:visible; }}
.st-h {{ position:absolute; left:48px; top:28px; font-size:46px; font-weight:800; color:{th["ink"]}; white-space:nowrap; }}
.t-title {{ position:absolute; font-size:96px; font-weight:900; color:{th["ink"]};
  opacity:0; white-space:nowrap; }}
.t-sub {{ position:absolute; font-size:48px; font-weight:500; color:{th["muted"]};
  opacity:0; white-space:nowrap; }}
.node text {{ font-size:36px; font-weight:700; fill:{th["ink"]}; }}
.node {{ opacity:0; }}
.sk {{ stroke-dasharray:100; stroke-dashoffset:100; }}
.node circle, .node rect {{ stroke-dasharray:100; stroke-dashoffset:100; }}
.node .num-t {{ font-size:24px; font-weight:800; fill:{th["accent"]}; }}
.st-note {{ position:absolute; font-weight:500; color:{th["muted"]}; white-space:nowrap; }}
.code-line {{ position:absolute; font-family:{_FONT_MONO}; font-size:38px;
  line-height:1.6; color:{th["ink"]}; white-space:pre; }}
.code-line.hl {{ color:{th["accent"]}; }}
.code-line::before {{ content:attr(data-ln); position:absolute; left:-88px; top:0; width:64px;
  text-align:right; color:{th["muted"]}; font-size:0.72em; }}
.m-val {{ position:absolute; font-size:180px; font-weight:900; color:{th["accent"]};
  opacity:0; }}
.pt-row {{ position:absolute; font-size:44px; color:{th["ink"]}; opacity:0; white-space:nowrap;
  display:flex; align-items:center; }}
.wb-icon {{ flex:none; }}
.pt-ic {{ margin-right:20px; }}
#hand {{ position:fixed; left:0; top:0; opacity:0; pointer-events:none; }}
"""
    script = """
const TL = %(tl)s;
const EL = {};
TL.stations.forEach(function(s){ s.elements.forEach(function(e){ EL[e.id] = e; }); });
const $els = {};
document.querySelectorAll('[data-eid]').forEach(function(node){
  $els[node.dataset.eid] = node;
});
function clamp01(x){ return x < 0 ? 0 : (x > 1 ? 1 : x); }
function ease(p){ return p < 0.5 ? 4*p*p*p : 1 - Math.pow(-2*p+2, 3)/2; }
var canvasEl = document.getElementById('canvas');
var stNodes = document.querySelectorAll('.st');
// ── 画手跟手层（spec §5.5）：VideoScribe 式笔尖跟随描画 ──
// 每帧在当前站找 pp∈(0,1) 的 grow/stroke 元素，取其第一条带 pathLength 的
// path（rough 多笔画 → 第一条即跟手轨迹），getPointAtLength(pp*总长) 得
// canvas 坐标，再用与 canvasEl transform 同源的 tx/ty/zoom 换算视口坐标
// 定位 #hand；无生长元素或 type/count 类 → 手移出视口右下角外
// （visible=false，帧间跳变无需平滑——逐帧渲染过渡帧自然形成）。
// __roughReady 守卫：rough 替换完成前 getTotalLength 不准（映射层先于本
// script 同步执行完，正常必已 ready，此处防御 undefined）。
var handEl = document.getElementById('hand');
var __handState = {x: %(vw)s + 260, y: %(vh)s + 260, visible: false};
function hideHand(){
  __handState.visible = false;
  __handState.x = %(vw)s + 260;
  __handState.y = %(vh)s + 260;
  if (handEl) {
    handEl.style.opacity = '0';
    handEl.style.transform = 'translate(' + __handState.x + 'px,' + __handState.y + 'px)';
  }
}
function updateHand(t, idx, tx, ty, zoom){
  if (!handEl || !window.__roughReady) { hideHand(); return; }
  var els = (TL.stations[idx] || {}).elements || [];
  var found = null, bestPp = 0;
  for (var i = 0; i < els.length; i++) {
    var e = els[i];
    if (e.anim !== 'grow' && e.anim !== 'stroke') continue;
    var pp = clamp01((t - e.t0) / (e.dur || 0.5));
    if (pp > 0 && pp < 1) { found = e; bestPp = pp; }
  }
  if (!found) { hideHand(); return; }
  var node = $els[found.id];
  if (!node) { hideHand(); return; }
  var path = node.hasAttribute('pathLength') ? node : null;
  if (!path) {
    var cands = node.querySelectorAll('[pathLength]');
    if (cands.length > 0) path = cands[0];
  }
  var total = path ? path.getTotalLength() : 0;
  if (!total) { hideHand(); return; }
  var pt = path.getPointAtLength(bestPp * total);
  var stDiv = node.closest('.st');
  if (!stDiv) { hideHand(); return; }
  // canvas 坐标 = 站容器偏移 + svg 用户坐标；视口换算与 canvasEl transform 同源
  var vx = tx + (stDiv.offsetLeft + pt.x) * zoom;
  var vy = ty + (stDiv.offsetTop + pt.y) * zoom;
  __handState.visible = true;
  __handState.x = vx;
  __handState.y = vy;
  handEl.style.opacity = '1';
  handEl.style.transform = 'translate(' + vx + 'px,' + vy + 'px)';
}
function setFrame(t){
  var cams = TL.camera;
  var idx = 0;
  for (var i = 0; i < cams.length; i++) { if (cams[i].t0 <= t) idx = i; else break; }
  var p = 1;
  if (idx > 0) p = ease(clamp01((t - cams[idx].t0) / (TL.move_dur || 0.7)));
  var cx = cams[idx].cx, cy = cams[idx].cy, zoom = cams[idx].zoom;
  if (idx > 0) {
    var prev = cams[idx-1];
    cx = prev.cx + (cams[idx].cx - prev.cx) * p;
    cy = prev.cy + (cams[idx].cy - prev.cy) * p;
    zoom = prev.zoom + (cams[idx].zoom - prev.zoom) * p;
  }
  var tx = %(vw)s/2 - cx * zoom;
  var ty = %(vh)s/2 - cy * zoom;
  canvasEl.style.transform = 'translate(' + tx + 'px,' + ty + 'px) scale(' + zoom + ')';
  // 聚光灯：焦点站全亮，其余降透明度（逐帧确定性计算，非 CSS 动画）——
  // 镜头边缘露出的相邻站内容退为淡影，避免半截字干扰（e2e 目检缺陷6）
  for (var k = 0; k < stNodes.length; k++) {
    var op = 0.25;
    if (k === idx) op = 0.25 + 0.75 * p;
    else if (idx > 0 && k === idx - 1) op = 1 - 0.75 * p;
    stNodes[k].style.opacity = String(op);
  }
  for (var id in EL) {
    var e = EL[id];
    var node = $els[id];
    if (!node) continue;
    var pp = clamp01((t - e.t0) / (e.dur || 0.5));
    var anim = e.anim;
    if (anim === 'fade') {
      node.style.opacity = pp;
      node.style.transform = 'translateY(' + (8 * (1 - pp)) + 'px)';
    } else if (anim === 'grow' || anim === 'stroke') {
      node.style.opacity = pp <= 0 ? 0 : 1;
      var strokes = node.tagName === 'g'
        ? node.querySelectorAll('[pathLength]') : [node];
      for (var s = 0; s < strokes.length; s++) {
        strokes[s].style.strokeDashoffset = String((1 - pp) * 100);
      }
    } else if (anim === 'type' || anim === 'type_hl') {
      var full = node.dataset.text || '';
      node.textContent = full.slice(0, Math.floor(pp * full.length));
    } else if (anim === 'count') {
      var v = parseFloat(node.dataset.value || '0');
      var d = parseInt(node.dataset.dec || '0', 10);
      node.textContent = (v * pp).toFixed(d) + (node.dataset.unit || '');
    }
  }
  updateHand(t, idx, tx, ty, zoom);
}
window.__setFrame = setFrame;
window.__handPos = function(t){ setFrame(t); return __handState; };
setFrame(0);
""" % {
        "tl": _j(timeline),
        "vw": viewport_w,
        "vh": viewport_h,
    }
    # metric 值走 dataset.value（textContent 模板初值不参与计算）
    stations_block = "".join(stations_html)
    html_doc = (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<style>{style}</style></head><body>"
        # #hand 是 stage 直下 fixed 层（#canvas 的兄弟节点，不吃相机 transform）
        f'<div id="stage"><div id="canvas">{stations_block}</div>'
        f'{_hand_layer(th["ink"], th["accent"])}</div>'
        # rough 块必须在主 script 前：映射层同步完成（__roughReady=true）后，
        # 主 script 末尾 setFrame(0) 才作用于已手绘化的 DOM
        f"{_rough_block()}<script>{script}</script></body></html>"
    )
    return html_doc


def _html_escape(text: str) -> str:
    return _html_mod.escape(str(text), quote=True)


def _char_units(text: str) -> float:
    """等宽字体字符估宽单位（CJK 全角 1.0，其余 0.6）。"""
    return sum(1.0 if ord(c) > 0x2E80 else 0.6 for c in str(text))


def _clean_sentences(raw: Any) -> list[str]:
    """sentences 字符串化过滤空（LLM 字段防御，同 deck 先例）。"""
    if not isinstance(raw, list):
        return []
    return [str(s).strip() for s in raw if str(s).strip()]


def _clean_nodes(raw: Any) -> list[dict[str, Any]]:
    """concept.nodes/flow.steps → [{label: str, say: int>=0}]；非 dict 元素剔除、
    数字 label 归一（Task 1 测试钉死：仅 dict 参与归一）；icon 原值透传
    （白名单校验在 parse_scene）。"""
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
            item: dict[str, Any] = {"label": label, "say": say}
            icon = n.get("icon")
            if icon is not None:
                item["icon"] = icon
            out.append(item)
    return out


def _clean_points(raw: Any) -> list[dict[str, Any]]:
    """summary.points → [{text: str, say: int>=0}]（同 _clean_nodes 契约，
    icon 同样原值透传）。"""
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
            item: dict[str, Any] = {"text": text, "say": say}
            icon = p.get("icon")
            if icon is not None:
                item["icon"] = icon
            out.append(item)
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
            {
                "kind": "title",
                "title": topic,
                "subtitle": "",
                "sentences": [f"今天讲{topic}。", content[:100] or f"关于{topic}的核心内容。"],
            },
            {
                "kind": "summary",
                "points": [{"text": content[:60] or topic, "say": 0}],
                "sentences": [content[:100] or f"以上就是{topic}的核心要点。"],
            },
        ],
    }


def parse_scene(raw: dict | None, topic: str, content: str) -> tuple[dict[str, Any], list[str]]:
    """LLM 场景图 → 白名单校验归一（station clamp 6、kind 白名单剔除、
    node/step/point icon 白名单校验、字段防御）；raw 为 None/空/无有效站
    → title+summary 兜底。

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
        # icon 白名单校验（白板手绘风 Task 2）：非法名剔除并记 note；
        # isinstance 守卫挡 LLM 不可哈希值（dict/list）炸 ICONS.get
        for key in ("nodes", "steps", "points"):
            for item in clean.get(key, ()):
                if "icon" not in item:
                    continue
                icon = item["icon"]
                if isinstance(icon, str) and resolve_icon(icon) is not None:
                    continue
                del item["icon"]
                notes.append(f"station[{i}] icon '{icon}' 非白名单 → 剔除")
        stations.append(clean)

    if not stations:
        fb = _fallback_scene(topic, content)
        notes.append("无有效站点（kind 白名单/空句剔除后为空）→ title+summary 兜底")
        return fb, notes
    return {"theme": theme, "stations": stations}, notes


# ── 逐帧渲染（Task 5）──


def _render_frames_sync(
    html: str, total: float, frames_dir: Path, fps: int, width: int, height: int
) -> int:
    """Playwright 单页常驻逐帧 evaluate+截图（同 karaoke 先例）。返回帧数。"""
    from playwright.sync_api import sync_playwright

    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("f_*.png"):
        old.unlink()
    n_frames = max(1, math.ceil(total * fps))
    tmp_html = frames_dir.parent / "canvas_scene.html"
    tmp_html.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        try:
            page.goto(tmp_html.resolve().as_uri())
            page.wait_for_function("typeof window.__setFrame === 'function'")
            for i in range(n_frames):
                page.evaluate("__setFrame", i / fps)
                page.screenshot(path=str(frames_dir / f"f_{i:05d}.png"))
        finally:
            browser.close()
    return n_frames


async def render_canvas_video(
    html: str,
    total: float,
    out_path: Path,
    frames_dir: Path,
    fps: int = 30,
    width: int = 1920,
    height: int = 1080,
) -> Path:
    """场景 HTML → 逐帧确定性渲染 → image2 合成无声画布 MP4。

    帧号即真相（设计 §4A）：t = i/fps 全由句时长前缀和驱动。Playwright sync
    走 to_thread（不阻断事件循环，同 _render_layers_async 先例）；ffmpeg
    复用 smart_cut._run_ffmpeg。
    """
    import asyncio
    from pathlib import Path as _Path

    out_path = _Path(out_path)
    frames_dir = _Path(frames_dir)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = await asyncio.to_thread(_render_frames_sync, html, total, frames_dir, fps, width, height)
    from capabilities.video.skills.smart_cut import _run_ffmpeg

    cmd = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(fps),
        "-i",
        str(frames_dir / "f_%05d.png"),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    await _run_ffmpeg(cmd)
    return out_path


# ── SFX 规划与合流（Task 6）──

_WB_SFX_LIMIT = 12
_WB_SFX_VOLUME = 0.18
_SFX_DIR_WB = Path(__file__).resolve().parent.parent / "assets" / "sfx"


def plan_whiteboard_sfx(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """时间轴 → SFX 事件（纯函数，设计 §8.4）。

    规则：每次镜头移动（camera[i].t0>0）→ whoosh；每站末（站内最后元素
    t0+dur，且 < total-0.2）→ pop；总数 clamp 12（先保 whoosh 再保 pop）；
    t<0.15 跳过（片头撞人声）。
    """
    total = float(timeline.get("total", 0))
    whoosh: list[dict[str, Any]] = []
    pop: list[dict[str, Any]] = []
    for cam in list(timeline.get("camera") or [])[1:]:
        t = float(cam.get("t0", 0))
        if t >= 0.15:
            whoosh.append({"t": t, "name": "whoosh"})
    for st in timeline.get("stations") or []:
        els = st.get("elements") or []
        if not els:
            continue
        end = max(float(e["t0"]) + float(e["dur"]) for e in els)
        if 0.15 <= end < total - 0.2:
            pop.append({"t": end, "name": "pop"})
    evs = whoosh[:_WB_SFX_LIMIT]
    if len(evs) < _WB_SFX_LIMIT:
        evs += pop[: _WB_SFX_LIMIT - len(evs)]
    return sorted(evs, key=lambda e: e["t"])


async def compose_whiteboard_video(
    canvas_mp4: Path,
    narration: Path,
    sfx_events: list[dict[str, Any]],
    out_path: Path,
    sfx_dir: Path | None = None,
) -> Path:
    """画布无声视频 + 旁白音轨 + SFX 点缀 → 成片 MP4。

    视频流 copy；SFX aformat 48k 立体声 → adelay → volume 0.18 →
    amix duration=first normalize=0（同 _build_sfx_mix 逻辑）；SFX 文件
    缺失跳过、无事件 → 音频直通（降级不阻断）。
    """
    from capabilities.video.skills.smart_cut import _run_ffmpeg

    sfx_dir = Path(sfx_dir) if sfx_dir else _SFX_DIR_WB
    inputs = ["-i", str(canvas_mp4), "-i", str(narration)]
    filters: list[str] = []
    n_sfx = 0
    for ev in sfx_events:
        p = sfx_dir / f"{ev['name']}.wav"
        if not p.is_file():
            continue
        i = 2 + n_sfx
        ms = max(0, int(float(ev["t"]) * 1000))
        filters.append(
            f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"adelay={ms}|{ms},volume={_WB_SFX_VOLUME}[s{i}]"
        )
        inputs += ["-i", str(p)]
        n_sfx += 1
    if n_sfx == 0:
        cmd = [
            "ffmpeg",
            "-y",
            *inputs,
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-shortest",
            str(out_path),
        ]
    else:
        mix_labels = "".join(f"[s{i}]" for i in range(2, 2 + n_sfx))
        fc = (
            ";".join(filters)
            + f";[1:a]{mix_labels}"
            + f"amix=inputs={n_sfx + 1}:duration=first:normalize=0[aout]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            fc,
            "-map",
            "0:v",
            "-map",
            "[aout]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-shortest",
            str(out_path),
        ]
    await _run_ffmpeg(cmd)
    return Path(out_path)
