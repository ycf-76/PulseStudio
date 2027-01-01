"""whiteboard 场景图校验/布局/时间轴 单测（2026-11-29，Task 1-3）。"""

from capabilities.video.services.canvas_orchestrator import (
    KINDS,
    layout_stations,
    parse_scene,
)


def test_parse_scene_valid_whitelist():
    raw = {
        "theme": "midnight",
        "stations": [
            {
                "kind": "title",
                "title": "LangChain",
                "subtitle": "入门",
                "sentences": ["大家好。", "今天讲 LangChain。"],
            },
            {
                "kind": "code",
                "title": "示例",
                "language": "python",
                "lines": ["from langchain import LLMChain"],
                "highlight": [0],
                "sentences": ["看这段代码。"],
            },
            {"kind": "bogus", "sentences": ["非法站应被剔除"]},
        ],
    }
    scene, notes = parse_scene(raw, "LangChain", "正文")
    assert [s["kind"] for s in scene["stations"]] == ["title", "code"]
    assert scene["theme"] == "midnight"
    assert any("bogus" in n for n in notes)


def test_parse_scene_sanitize_fields():
    raw = {
        "theme": "nope",
        "stations": [
            {
                "kind": "concept",
                "title": "链",
                "nodes": [{"label": "LLM", "say": -1}, {"label": 123}, "裸字符串"],
                "links": [[0, 1], [0, 9]],
                "sentences": ["a", "", 42],
            }
        ],
    }
    scene, notes = parse_scene(raw, "T", "正文")
    st = scene["stations"][0]
    assert st["nodes"] == [{"label": "LLM", "say": 0}, {"label": "123", "say": 0}]
    assert st["links"] == [[0, 1]]
    assert st["sentences"] == ["a", "42"]
    assert scene["theme"] == "whiteboard"  # 非法主题 → 默认


def test_parse_scene_fallback():
    scene, notes = parse_scene(None, "LangChain", "链式调用把组件串起来。")
    assert [s["kind"] for s in scene["stations"]] == ["title", "summary"]
    assert all(s["sentences"] for s in scene["stations"])
    assert notes and "兜底" in notes[0]
    scene2, _ = parse_scene({"stations": [{"kind": "code", "lines": ["x"]}]}, "T", "c")
    assert scene2["stations"][0]["kind"] == "title"  # 无句站被剔除 → 兜底


def test_parse_scene_clamp_six():
    raw = {
        "stations": [{"kind": "title", "title": f"s{i}", "sentences": ["句。"]} for i in range(8)]
    }
    scene, _ = parse_scene(raw, "T", "c")
    assert len(scene["stations"]) == 6


# ── Task 2: layout_stations ──

K5 = ["title", "concept", "flow", "code", "summary"]


def test_layout_landscape_serpentine():
    boxes = layout_stations(K5, 3840, 2160)
    assert len(boxes) == 5
    assert [b["kind"] for b in boxes] == K5
    for b in boxes:  # 全部在画布内
        assert 0 <= b["x"] and b["x"] + b["w"] <= 3840
        assert 0 <= b["y"] and b["y"] + b["h"] <= 2160
    # 无重叠（两两间隙 ≥0）
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert (
                a["x"] + a["w"] <= b["x"]
                or b["x"] + b["w"] <= a["x"]
                or a["y"] + a["h"] <= b["y"]
                or b["y"] + b["h"] <= a["y"]
            )
    # 蛇形：第 0 行 [title, concept, flow] 左→右；第 1 行 [code, summary] 右→左
    assert boxes[0]["x"] < boxes[1]["x"] < boxes[2]["x"]
    assert boxes[2]["y"] < boxes[3]["y"]
    assert boxes[3]["x"] > boxes[4]["x"]


def test_layout_big_small_kinds():
    boxes = layout_stations(K5, 3840, 2160)
    by = {b["kind"]: b for b in boxes}
    assert by["code"]["w"] > by["title"]["w"]  # 大站占满格，小站 0.75×


def test_layout_portrait():
    boxes = layout_stations(K5, 2160, 3840)
    for b in boxes:
        assert 0 <= b["x"] and b["x"] + b["w"] <= 2160
        assert 0 <= b["y"] and b["y"] + b["h"] <= 3840
    assert boxes[0]["y"] < boxes[2]["y"]  # 纵向蛇形


# ── Task 3: compile_timeline ──

import math

from capabilities.video.services.canvas_orchestrator import (
    compile_timeline,
    ease,
    elem_progress,
    flatten_starts,
)


def test_ease_and_progress():
    assert ease(0) == 0 and ease(1) == 1
    assert abs(ease(0.5) - 0.5) < 1e-9
    assert elem_progress(-1, 0, 1) == 0
    assert elem_progress(5, 0, 1) == 1
    assert math.isclose(elem_progress(0.5, 0, 1), 0.5)


def test_flatten_starts():
    starts, offs = flatten_starts([["a", "b"], ["c"]], [1.0, 2.0, 3.0])
    assert offs == [0, 2]
    assert starts[0] == 0.0 and math.isclose(starts[1], 1.0) and math.isclose(starts[2], 3.0)


def _scene3():
    return {
        "theme": "whiteboard",
        "stations": [
            {"kind": "title", "title": "T", "sentences": ["句零。"]},
            {
                "kind": "concept",
                "title": "C",
                "nodes": [{"label": "A", "say": 0}, {"label": "B", "say": 1}],
                "links": [[0, 1]],
                "sentences": ["讲 A。", "讲 B。"],
            },
            {
                "kind": "code",
                "title": "X",
                "lines": ["l0", "l1", "l2"],
                "highlight": [1],
                "sentences": ["看代码。", "重点这行。"],
            },
        ],
    }


def test_compile_timeline_camera_and_elements():
    scene = _scene3()
    kinds = [s["kind"] for s in scene["stations"]]
    boxes = layout_stations(kinds, 3840, 2160)
    durs = [1.0, 1.0, 1.0, 1.0]
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], durs)
    tl = compile_timeline(scene, boxes, starts, offs, total=sum(durs))
    assert tl["camera"][0]["t0"] == 0
    assert tl["move_dur"] == 0.7  # preflight ruling：JS 插值窗随输出携带
    assert math.isclose(tl["camera"][1]["t0"], 1.0)  # 站 1 首句全局起点
    assert math.isclose(tl["camera"][2]["t0"], 3.0)
    st1 = tl["stations"][1]["elements"]
    n_a = next(e for e in st1 if e["id"] == "s1-0")
    n_b = next(e for e in st1 if e["id"] == "s1-1")
    assert math.isclose(n_a["t0"], 1.0) and math.isclose(n_b["t0"], 2.0)
    link = next(e for e in st1 if e["anim"] == "stroke")
    assert math.isclose(link["t0"], n_b["t0"] + 0.3)
    # code 行均摊在站窗 [3.0, 4.0)
    st2 = tl["stations"][2]["elements"]
    t0s = [e["t0"] for e in st2]
    assert t0s == sorted(t0s) and len({round(t, 6) for t in t0s}) == 3
    assert any(e["anim"] == "type_hl" for e in st2)
    assert tl["total"] >= 4.0


def test_compile_timeline_station_without_sentences():
    scene = _scene3()
    scene["stations"][1]["sentences"] = []  # 站 1 无句
    kinds = [s["kind"] for s in scene["stations"]]
    boxes = layout_stations(kinds, 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0, 1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=3.0)
    assert math.isclose(tl["camera"][1]["t0"], 1.0 + 0.3)  # 前站末尾+0.3


# ── Task 4: build_scene_html ──

from capabilities.video.services.canvas_orchestrator import build_scene_html


def _ready():
    scene, _ = parse_scene(None, "LangChain", "链式调用把组件串起来。")
    kinds = [s["kind"] for s in scene["stations"]]
    boxes = layout_stations(kinds, 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=2.0)
    return scene, boxes, tl


def test_build_scene_html_contract():
    scene, boxes, tl = _ready()
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    assert "__setFrame" in html
    n_elems = sum(len(s["elements"]) for s in tl["stations"])
    assert html.count("data-eid") >= n_elems
    assert "pathLength" in html and "stroke-dashoffset" in html
    # 反目标：逐帧渲染禁 CSS 动画（PPT 感复发即失败）
    assert "animation:" not in html and "@keyframes" not in html
    assert "#faf7f0" in html  # whiteboard 主题纸白底


def test_build_scene_html_code_highlight():
    scene, boxes, tl = _ready()
    scene["stations"].append(
        {
            "kind": "code",
            "title": "C",
            "language": "python",
            "lines": ["a=1", "b=chain(a)"],
            "highlight": [1],
            "sentences": ["代码。"],
        }
    )
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0, 1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=3.0)
    html = build_scene_html(scene, boxes, tl, "midnight")
    assert "#faf7f0" not in html  # midnight 无纸白（preflight ruling 修正废断言）
    assert "type_hl" in html
    assert "<script" in html


# ── Task 5: render_canvas_video ──

import pytest

from capabilities.video.services.canvas_orchestrator import render_canvas_video


@pytest.mark.asyncio
async def test_render_canvas_video_smoke(tmp_path):
    scene, _ = parse_scene(None, "测试", "这是一个单句测试。")
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=1.0)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    out = tmp_path / "canvas.mp4"
    p = await render_canvas_video(html, 1.0, out, tmp_path / "frames")
    assert p.is_file() and p.stat().st_size > 1_000
    frames = sorted((tmp_path / "frames").glob("f_*.png"))
    assert len(frames) == 30
    # 内容生长证据：末帧信息量 > 首帧（纯色纸底高压缩，mp4 体积不是有效指标）
    assert frames[-1].stat().st_size > frames[0].stat().st_size


# ── Task 6: plan_whiteboard_sfx ──

from capabilities.video.services.canvas_orchestrator import plan_whiteboard_sfx


def test_plan_whiteboard_sfx_rules():
    tl = {
        "camera": [{"t0": 0}, {"t0": 1.0}, {"t0": 3.0}],
        "stations": [
            {"index": 0, "elements": [{"id": "s0-0", "anim": "fade", "t0": 0.0, "dur": 0.5}]},
            {"index": 1, "elements": [{"id": "s1-1", "anim": "grow", "t0": 2.0, "dur": 0.5}]},
            {"index": 2, "elements": [{"id": "s2-0", "anim": "type", "t0": 3.5, "dur": 0.5}]},
        ],
        "total": 4.0,
    }
    evs = plan_whiteboard_sfx(tl)
    names = [(round(e["t"], 3), e["name"]) for e in evs]
    assert (1.0, "whoosh") in names and (3.0, "whoosh") in names
    assert (2.5, "pop") in names  # 站 1 末元素 t0+dur
    assert (0.0, "whoosh") not in names  # 站 0 无移动
    assert names == sorted(names)


def test_plan_whiteboard_sfx_cap():
    tl = {
        "camera": [{"t0": 0}] + [{"t0": float(i)} for i in range(1, 15)],
        "stations": [],
        "total": 20.0,
    }
    evs = plan_whiteboard_sfx(tl)
    assert len(evs) <= 12


def test_build_scene_html_concept_flow_e2e_defect():
    """e2e 实测 NameError: ink —— concept/flow 分支此前无单测覆盖。"""
    scene, _ = parse_scene(
        {
            "theme": "whiteboard",
            "stations": [
                {"kind": "title", "title": "T", "sentences": ["开场。"]},
                {
                    "kind": "concept",
                    "title": "C",
                    "nodes": [{"label": "A", "say": 0}, {"label": "B", "say": 0}],
                    "links": [[0, 1]],
                    "sentences": ["讲 A。"],
                },
                {
                    "kind": "flow",
                    "title": "F",
                    "steps": [{"label": "S1", "say": 0}, {"label": "S2", "say": 0}],
                    "sentences": ["流程。"],
                },
            ],
        },
        "T",
        "c",
    )
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0, 1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=3.0)
    html = build_scene_html(scene, boxes, tl, "whiteboard")  # 不抛 NameError
    assert html.count("data-eid") >= 4


def test_station_geometry_box_relative():
    """e2e 抽帧目检缺陷：SVG 形状必须是站内相对坐标（此前用画布绝对坐标
    导致节点双重偏移出框）；标题不得竖排（nowrap）。"""
    scene, _ = parse_scene(
        {
            "theme": "whiteboard",
            "stations": [
                {"kind": "title", "title": "T", "sentences": ["开场。"]},
                {
                    "kind": "concept",
                    "title": "C",
                    "nodes": [{"label": "A", "say": 0}, {"label": "B", "say": 0}],
                    "links": [[0, 1]],
                    "sentences": ["讲 A。"],
                },
                {
                    "kind": "flow",
                    "title": "F",
                    "steps": [{"label": "S1", "say": 0}],
                    "sentences": ["流程。"],
                },
                {"kind": "code", "title": "X", "lines": ["l"], "sentences": ["代码。"]},
                {"kind": "summary", "points": [{"text": "p", "say": 0}], "sentences": ["总结。"]},
            ],
        },
        "T",
        "c",
    )
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts(
        [s["sentences"] for s in scene["stations"]], [1.0, 1.0, 1.0, 1.0, 1.0]
    )
    tl = compile_timeline(scene, boxes, starts, offs, total=5.0)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    import re

    # 站点容器应锚定在站点框原点（box-relative 布局）
    assert 'class="st" style="left:' in html
    # concept 在第 1 行第 2 列：节点圆心必须是站内相对坐标（< box.w ≈ 1152）
    circles = re.findall(r'<circle cx="(\d+)"', html)
    assert circles and all(float(cx) < boxes[1]["w"] for cx in circles), circles
    # 文本不竖排：标题类 div 必须 nowrap
    assert ".st-h" in html and "nowrap" in html


import re


def test_station_clip_no_bleed():
    """e2e 目检：相邻站内容渗入视口边缘 — 站点容器必须裁剪越框内容。"""
    scene, _ = parse_scene(None, "T", "c")
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=2.0)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    assert re.search(r"\.st \{[^}]*overflow:hidden", html), "站点容器必须裁剪越框内容"


def _wb_scene_6(code_lines: list[str]) -> tuple[dict, list, dict]:
    """6 站场景（cols=3 → cell 1280，code 站框宽 ≈1152）。"""
    scene, _ = parse_scene(
        {
            "theme": "whiteboard",
            "stations": [
                {"kind": "title", "title": "T", "sentences": ["开场。"]},
                {
                    "kind": "concept",
                    "title": "C",
                    "nodes": [{"label": "A", "say": 0}],
                    "links": [],
                    "sentences": ["概念。"],
                },
                {
                    "kind": "code",
                    "title": "X",
                    "language": "python",
                    "lines": code_lines,
                    "sentences": ["代码。"],
                },
                {
                    "kind": "flow",
                    "title": "F",
                    "steps": [{"label": "S1", "say": 0}],
                    "sentences": ["流程。"],
                },
                {
                    "kind": "metric",
                    "title": "M",
                    "value": 42,
                    "unit": "%",
                    "decimals": 0,
                    "sentences": ["指标。"],
                },
                {"kind": "summary", "points": [{"text": "p", "say": 0}], "sentences": ["总结。"]},
            ],
        },
        "T",
        "c",
    )
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0] * 6)
    tl = compile_timeline(scene, boxes, starts, offs, total=6.0)
    return scene, boxes, tl


def test_code_line_font_autofit():
    """e2e 目检缺陷5：超宽代码行被站框裁断（内容丢失）——字号必须按最长行自适应缩小。"""
    from capabilities.video.services.canvas_orchestrator import _char_units

    long_line = (
        'prompt = ChatPromptTemplate.from_messages([("system", ' '"你是一个乐于助人的中文助手")])'
    )
    scene, boxes, tl = _wb_scene_6([long_line, "short = 1"])
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    fs_list = [
        float(v)
        for v in re.findall(r'class="code-line[^"]*" data-eid[^>]*font-size:([\d.]+)px', html)
    ]
    assert fs_list, "code-line 必须携带内联 font-size"
    assert all(f < 38.0 for f in fs_list), fs_list
    # 拟合保证：最长行估宽 ≤ 可用宽（站框宽 - 两侧 48 边距）
    longest = max(_char_units(l) for l in scene["stations"][2]["lines"])
    usable = boxes[2]["w"] - 96
    assert max(fs_list) * longest <= usable + 1e-6, (max(fs_list), longest, usable)


def test_nonfocus_station_dim():
    """e2e 目检缺陷6：镜头落定后左右边缘露出相邻站半截内容——非焦点站
    必须由 setFrame 按 t 确定性降透明度（聚光灯），禁 CSS 动画。"""
    scene, boxes, tl = _wb_scene_6(["a=1"])
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    # Task 3 起有两个 script 块（rough 注入块在前），主 script 恒为最后一块
    script = html.split("<script>")[-1]
    assert "querySelectorAll('.st')" in script, "必须缓存站点容器 NodeList"
    assert "0.25" in script, "非焦点站必须有降透明度逻辑"
    assert re.search(r"k\s*===\s*idx", script), "透明度必须按相机焦点索引计算"


def test_concept_heading_rendered():
    """审查 Important-1：concept 站 title 被 svg_parts 返回路径静默丢弃
    （heading 追加进 parts 但 return 只拼 svg_parts/html_parts）。"""
    scene, _ = parse_scene(
        {
            "theme": "whiteboard",
            "stations": [
                {
                    "kind": "concept",
                    "title": "核心概念",
                    "nodes": [{"label": "A", "say": 0}],
                    "links": [],
                    "sentences": ["讲 A。"],
                },
            ],
        },
        "T",
        "c",
    )
    boxes = layout_stations(["concept"], 3840, 2160)
    starts, offs = flatten_starts([["讲 A。"]], [1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=2.0)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    assert '<div class="st-h" style="left:48px;top:28px;">核心概念</div>' in html


# ── 白板手绘风增强 Task 2: parse_scene icon 白名单 ──


def test_parse_scene_icon_whitelist():
    scene, notes = parse_scene(
        {
            "theme": "whiteboard",
            "stations": [
                {
                    "kind": "concept",
                    "title": "T",
                    "sentences": ["a"],
                    "nodes": [
                        {"label": "N1", "say": 0, "icon": "bulb"},
                        {"label": "N2", "say": 1, "icon": "不存在的"},
                    ],
                }
            ],
        },
        "t",
        "c",
    )
    nodes = scene["stations"][0]["nodes"]
    assert nodes[0]["icon"] == "bulb"
    assert "icon" not in nodes[1]
    assert any("icon" in n and "非白名单" in n for n in notes)


def test_parse_scene_no_icon_field_absent():
    scene, _ = parse_scene(
        {
            "theme": "whiteboard",
            "stations": [
                {
                    "kind": "flow",
                    "title": "T",
                    "sentences": ["a"],
                    "steps": [{"label": "S", "say": 0}],
                }
            ],
        },
        "t",
        "c",
    )
    assert "icon" not in scene["stations"][0]["steps"][0]


# ── 白板手绘风增强 Task 3: rough.js vendored 注入 + 纸纹主题 ──


def _mini_scene():
    return {
        "theme": "whiteboard",
        "stations": [
            {"kind": "title", "title": "T", "sentences": ["开场。"]},
            {
                "kind": "concept",
                "title": "C",
                "nodes": [{"label": "A", "say": 0}, {"label": "B", "say": 1}],
                "links": [[0, 1]],
                "sentences": ["讲 A。", "讲 B。"],
            },
        ],
    }


def _mini_boxes():
    return layout_stations([s["kind"] for s in _mini_scene()["stations"]], 3840, 2160)


def _mini_timeline():
    scene = _mini_scene()
    boxes = _mini_boxes()
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0, 1.0, 1.0])
    return compile_timeline(scene, boxes, starts, offs, total=2.0)


def test_inject_rough_script():
    html = build_scene_html(_mini_scene(), _mini_boxes(), _mini_timeline(), "whiteboard")
    assert "<script src" not in html  # 零网络依赖
    assert "rough" in html and "</script>" in html
    assert html.count("<script>") >= 2  # 主 script + rough 独立块
    assert "@keyframes" not in html  # 反目标铁律
    # 插入顺序：rough 块先同步跑完置 __roughReady，主 script 末尾 setFrame(0)
    # 才作用于手绘化 DOM（顺序回归即手绘形状吃不到帧动画契约）
    assert html.index("__roughReady") < html.index("setFrame(0)")


def test_rough_seed_never_zero():
    """审查 Important-1：eidSeed 初值 1 → 任何输入（含空 eid——title 静态笔线
    的 .st-svg 容器与 line 均无 data-eid）seed 恒 ≥1。vendored rough.js 的
    PRNG 在 seed=0 时回退 Math.random，多笔画 z(t) 对 seed 0 也不做 +1，
    会退化成跨页面加载不可复现。"""
    html = build_scene_html(_mini_scene(), _mini_boxes(), _mini_timeline(), "whiteboard")
    m = re.search(r"function eidSeed\(id\)\{ var s=(\d+);", html)
    assert m, "映射层必须存在 eidSeed 哈希函数"
    assert int(m.group(1)) >= 1, "eidSeed 初值必须 ≥1（0 会触发 Math.random 回退）"


def test_paper_texture_tokens():
    html = build_scene_html(_mini_scene(), _mini_boxes(), _mini_timeline(), "whiteboard")
    assert "repeating-linear-gradient" in html  # 淡格线
    assert "radial-gradient" in html  # vignette


# ── 白板手绘风增强 Task 4: _station_body 各 kind 排版重做 ──


def _scene_with_icons():
    return {
        "theme": "whiteboard",
        "stations": [
            {
                "kind": "concept",
                "title": "核心概念",
                "nodes": [
                    {"label": "A", "say": 0, "icon": "bulb"},
                    {"label": "B", "say": 1, "icon": "gear"},
                ],
                "links": [[0, 1]],
                "sentences": ["讲 A。", "讲 B。"],
            },
        ],
    }


def _scene_summary():
    return {
        "theme": "whiteboard",
        "stations": [
            {
                "kind": "summary",
                "title": "本节要点",
                "points": [{"text": "要点一", "say": 0}, {"text": "要点二", "say": 1}],
                "sentences": ["总结一下。"],
            },
        ],
    }


def _scene_metric_code():
    return {
        "theme": "whiteboard",
        "stations": [
            {
                "kind": "metric",
                "title": "增长",
                "value": 42,
                "unit": "%",
                "decimals": 0,
                "sentences": ["增长四成。"],
            },
            {
                "kind": "code",
                "title": "示例",
                "language": "python",
                "lines": ["a = 1", "b = a + 1"],
                "highlight": [1],
                "sentences": ["看代码。", "重点这行。"],
            },
        ],
    }


def _wb_ready(scene):
    """沿 _mini_boxes/_mini_timeline 模式：scene → (boxes, timeline)。"""
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    n_sent = sum(len(s["sentences"]) for s in scene["stations"])
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0] * n_sent)
    tl = compile_timeline(scene, boxes, starts, offs, total=float(n_sent))
    return boxes, tl


def test_concept_station_icon_and_density():
    # scene 含 icon="bulb" 的 node → HTML 出现该 path 引用；标题存在
    scene = _scene_with_icons()
    boxes, tl = _wb_ready(scene)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    assert "wb-icon" in html  # 图标统一 class（渲染层包 <g class="wb-icon">）
    assert "st-h" in html  # concept 站标题（v1 缺陷1 回归钉）


def test_icon_path_growth_only_for_grow_hosts():
    """终审 Finding 1（spec §5.2）：图标 pathLength 生长入场——grow/stroke
    宿主（concept 节点/flow 步骤）的 wb-icon path 带 pathLength="100" 与
    dasharray/offset 初始样式，随宿主同 pp 逐笔生长；静态上下文
    （title/metric 常显、summary fade 行）不带——否则 dashoffset:100
    无宿主 pp 驱动会永久隐藏。"""
    scene = {
        "theme": "whiteboard",
        "stations": [
            {"kind": "title", "title": "T", "sentences": ["开场。"]},
            {
                "kind": "concept",
                "title": "C",
                "nodes": [{"label": "A", "say": 0, "icon": "bulb"}],
                "sentences": ["讲 A。"],
            },
            {
                "kind": "flow",
                "title": "F",
                "steps": [{"label": "S1", "say": 0, "icon": "gear"}],
                "sentences": ["流程。"],
            },
            {"kind": "metric", "title": "M", "value": 42, "unit": "%", "sentences": ["指标。"]},
            {
                "kind": "summary",
                "title": "S",
                "points": [{"text": "要点", "say": 0, "icon": "check"}],
                "sentences": ["总结。"],
            },
        ],
    }
    boxes, tl = _wb_ready(scene)
    html = build_scene_html(scene, boxes, tl, "whiteboard")

    def icon_paths(seg: str) -> list[str]:
        """站段内 wb-icon 容器的 path 元素（站段静态 HTML 中仅图标含 path）。"""
        out: list[str] = []
        for m in re.finditer(r'class="wb-icon[^"]*"', seg):
            pm = re.compile(r"<path [^>]*/>").search(seg, m.end())
            if pm:
                out.append(pm.group(0))
        return out

    segs = html.split('<div class="st"')
    assert len(segs) == 6  # 前缀 + 5 站（与 scene 顺序一致：确定性渲染）
    title_seg, concept_seg, flow_seg, metric_seg, summary_seg = segs[1:]
    for seg, kind in [(concept_seg, "concept"), (flow_seg, "flow")]:
        paths = icon_paths(seg)
        assert paths, f"{kind} 站应有 wb-icon path"
        for p in paths:
            assert 'pathLength="100"' in p and "stroke-dasharray" in p, (kind, p)
    for seg, kind in [(title_seg, "title"), (metric_seg, "metric"), (summary_seg, "summary")]:
        paths = icon_paths(seg)
        assert paths, f"{kind} 站应有 wb-icon path"
        for p in paths:
            assert "pathLength" not in p, (kind, p)


def test_summary_station_has_heading():
    scene = _scene_summary()
    boxes, tl = _wb_ready(scene)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    # summary 站新增标题行（v1 无标题）
    assert html.count('class="st-h"') >= 1


def test_metric_code_mechanisms_preserved():
    scene = _scene_metric_code()
    boxes, tl = _wb_ready(scene)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    assert "data-value" in html and "data-unit" in html and "data-dec" in html
    assert "data-text" in html and "code-line hl" in html


def test_code_highlight_underline_and_new_css():
    """plan Step 3 剩余项：高亮行手绘下划线；style 块新增 class
    （行号/注释小字/序号/对勾/图标）随本次改动加入，缺则手绘风元素裸奔。"""
    scene = _scene_metric_code()
    boxes, tl = _wb_ready(scene)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    assert 'class="hl-u"' in html  # 高亮行手绘下划线（静态骨架，映射层 rough 化）
    assert ".code-line::before" in html  # 行号（data-ln）
    assert ".st-note" in html  # 注释小字
    assert ".node .num-t" in html  # 手写序号（特异度需压过 .node text 36px）
    assert ".pt-ic" in html  # 对勾图标
    assert ".wb-icon" in html  # 图标统一 class（CSS 规则）


# ── 白板手绘风增强 Task 5: 画手跟手层 ──


def test_hand_layer_and_viewport_mapping():
    html = build_scene_html(_mini_scene(), _mini_boxes(), _mini_timeline(), "whiteboard")
    assert 'id="hand"' in html
    assert "__handPos" in html
    assert "getPointAtLength" in html
    # 视口换算必须用相机 tx/ty/zoom（Review Focus 4）：换算表达式出现在 JS 里
    assert "tx" in html and "zoom" in html  # canvasEl.transform 同源变量
    # 更强断言：换算表达式必须出现在主 script 的画手 JS 里（拦住"手层不用
    # 同源 tx/ty/zoom 换算"类回归——canvasEl transform 之外另起炉灶即失败）
    script = html.split("<script>")[-1]
    assert "getPointAtLength" in script
    assert "tx + (" in script and "ty + (" in script
    # 结构：手层是 stage 直下层级（在 #canvas 之后，不吃相机 transform）
    assert html.index('id="stage"') < html.index('id="canvas"') < html.index('id="hand"')
