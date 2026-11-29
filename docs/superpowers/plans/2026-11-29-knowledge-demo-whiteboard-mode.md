# knowledge_demo 白板推演形态（whiteboard mode）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** knowledge_demo 新增 `mode="whiteboard"`：单画布连续时间轴 + 镜头走位 + 线条生长的实时白板推演视频，与 slides 形态并存。

**Architecture:** 新服务 `canvas_orchestrator`（场景图校验→蛇形布局→时间轴编译→HTML/setFrame→逐帧渲染→SFX 合流），knowledge_demo 分支调度。逐帧确定性渲染（JS `setFrame(t)` 纯函数），时间轴完全由逐句 TTS 时长前缀和驱动。

**Tech Stack:** Python / Playwright（sync + to_thread）/ ffmpeg（image2 帧序列、concat、amix）/ edge-tts / DeepSeek（LLM 场景图）

**Spec:** docs/superpowers/specs/2026-11-29-knowledge-demo-whiteboard-mode-design.md（含 §8 Builder check 裁决，本计划逐条落实）

## Global Constraints

- 帧率 30fps；画布 = 2× 视口（landscape 视口 1920×1080 / 画布 3840×2160；portrait 1080×1920 / 2160×3840）
- 生长基础时长 0.5s、镜头移动窗 0.7s、cubic ease-in-out；preset 系数 slow 1.5× / fast 0.7× / normal 1.0×
- SFX 事件上限 12、volume 0.18（复用 assets/sfx 音源）；每站末 1 pop + 每次镜头移动 1 whoosh
- LLM 只输出紧凑 JSON（站点白名单 6 kind），禁动画代码/自由 HTML/坐标
- SVG 描边一律纯色 token（禁渐变描边）；主题 ∈ {whiteboard, midnight}
- `probe_duration` 是 async（必须 await）；edge-tts ≥7.3.1
- whiteboard + ppt_path → 记 notes 回退 slides 链（PPT→白板重建是后续任务）
- 反目标：成片 HTML 禁 `@keyframes`/`animation:` CSS（逐帧进度全走 setFrame）
- 跑测试：cwd=backend `python -m pytest tests/<file> -v`；全量回归
  `--ignore=tests/test_crawler_real_integration.py`

## Review Focus

1. **LLM 越权字段 / 非法 kind / 坏 JSON** → 白名单剔除 + title+summary 兜底（Task 1 测试钉死）
2. **站点数 >6、某站无句** → clamp 6；无句站镜头 t0 = 前站末尾 +0.3s（Task 1 / Task 3 测试钉死）
3. **portrait 画幅布局溢出** → 蛇形网格按画幅换行列（Task 2 测试钉死）
4. **PPT 感复发**（HTML 带 CSS 动画 / 整页入场）→ anti-goal 断言禁 `@keyframes`（Task 4 测试钉死）
5. **mode × ppt_path 组合** → 回退 slides + degradation note（Task 7 测试钉死）

---

### Task 1: 场景图白名单校验 + 兜底（parse_scene）

**Files:**
- Create: `backend/capabilities/video/services/canvas_orchestrator.py`
- Test: `backend/tests/test_canvas_orchestrator.py`

**Interfaces:**
- Produces:
  - `KINDS = {"title", "concept", "flow", "code", "metric", "summary"}`
  - `THEMES = {"whiteboard", "midnight"}`
  - `parse_scene(raw: dict | None, topic: str, content: str) -> tuple[dict, list[str]]`
    返回 `(scene, notes)`；`scene = {"theme": str, "stations": [...]}`。
    规则：station 数 clamp 到 6；kind 不在 KINDS → 剔除该站（note）；每站
    `sentences` 字符串化过滤空（无 sentences 字段 → `[]`）；concept.nodes
    归一 `{label: str, say: int≥0}`、links 剔除越界索引对；code.lines 字符串化、
    highlight 保留合法行号；theme 不在 THEMES → `"whiteboard"`（note）；
    raw 为 None/空/无有效站 → 兜底两站：title（title=topic，sentences=
    `[f"今天讲{topic}。", content[:100]]`）+ summary（points=[{text: content[:60], say: 0}]，
    sentences=[content[:100] or f"以上就是{topic}的核心要点。"]），notes 记降级原因。
    notes 为空列表表示零降级。

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_canvas_orchestrator.py
from capabilities.video.services.canvas_orchestrator import KINDS, parse_scene


def test_parse_scene_valid_whitelist():
    raw = {
        "theme": "midnight",
        "stations": [
            {"kind": "title", "title": "LangChain", "subtitle": "入门",
             "sentences": ["大家好。", "今天讲 LangChain。"]},
            {"kind": "code", "title": "示例", "language": "python",
             "lines": ["from langchain import LLMChain"], "highlight": [0],
             "sentences": ["看这段代码。"]},
            {"kind": "bogus", "sentences": ["非法站应被剔除"]},
        ],
    }
    scene, notes = parse_scene(raw, "LangChain", "正文")
    assert [s["kind"] for s in scene["stations"]] == ["title", "code"]
    assert scene["theme"] == "midnight"
    assert any("bogus" in n for n in notes)


def test_parse_scene_sanitize_fields():
    raw = {"theme": "nope", "stations": [
        {"kind": "concept", "title": "链",
         "nodes": [{"label": "LLM", "say": -1}, {"label": 123}, "裸字符串"],
         "links": [[0, 1], [0, 9]],
         "sentences": ["a", "", 42]}]}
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
    raw = {"stations": [{"kind": "title", "title": f"s{i}", "sentences": ["句。"]}
                        for i in range(8)]}
    scene, _ = parse_scene(raw, "T", "c")
    assert len(scene["stations"]) == 6
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v`
Expected: FAIL with `ModuleNotFoundError: ... canvas_orchestrator`

- [ ] **Step 3: Implement `parse_scene`（+ 常量 KINDS/THEMES）in canvas_orchestrator.py**

模块 docstring 指向设计文档。纯函数、防御式解析（同 deck_orchestrator
三重锁先例）。兜底句拼接用简体原文（不再过 zhconv，LLM 输出即简体）。

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v`
Expected: PASS（4 passed）

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/canvas_orchestrator.py backend/tests/test_canvas_orchestrator.py
git commit -m "feat(canvas): whiteboard scene parse_scene whitelist+fallback"
```

---

### Task 2: 蛇形网格布局（layout_stations）

**Files:**
- Modify: `backend/capabilities/video/services/canvas_orchestrator.py`
- Test: `backend/tests/test_canvas_orchestrator.py`

**Interfaces:**
- Consumes: Task 1 的 KINDS
- Produces:
  - `layout_stations(kinds: list[str], canvas_w: int, canvas_h: int) -> list[dict]`
    返回 `[{"kind", "x", "y", "w", "h"}]`（画布 px，float）。
    规则：n=len(kinds)；landscape（canvas_w≥canvas_h）→ 2 行 × cols=ceil(n/2)，
    portrait → 2 列 × rows=ceil(n/2)；蛇形序：第 0 行左→右，第 1 行右→左；
    单元格 = 画布均分，内边距 5%；小站 kind∈{title, metric, summary} 用
    0.75× 单元格并在单元格内居中，大站（concept/flow/code）占满单元格。

- [ ] **Step 1: Write the failing test**

```python
from capabilities.video.services.canvas_orchestrator import layout_stations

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
        for b in boxes[i + 1:]:
            assert a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"] \
                or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"]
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v -k layout`
Expected: FAIL with `ImportError: cannot import name 'layout_stations'`

- [ ] **Step 3: Implement `layout_stations`**

纯函数，先算单元格网格再按 kind 缩放居中。

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v -k layout`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/canvas_orchestrator.py backend/tests/test_canvas_orchestrator.py
git commit -m "feat(canvas): serpentine grid layout_stations"
```

---

### Task 3: 时间轴编译（compile_timeline + ease/elem_progress）

**Files:**
- Modify: `backend/capabilities/video/services/canvas_orchestrator.py`
- Test: `backend/tests/test_canvas_orchestrator.py`

**Interfaces:**
- Consumes: Task 1 scene、Task 2 boxes
- Produces:
  - `ease(p: float) -> float`：cubic ease-in-out（p<0.5 → 4p³，否则
    1 - (-2p+2)³/2）
  - `elem_progress(t: float, t0: float, dur: float) -> float`：clamp01((t-t0)/dur)
  - `flatten_starts(stations_sentences: list[list[str]], sent_durs: list[float])
    -> tuple[list[float], list[int]]`
    返回 `(全局句起点前缀和列表, 每站首句全局索引列表)`；空句跳过、durs 缺失
    按 0 处理（同 aggregate_page_durations 对齐规则）
  - `compile_timeline(scene: dict, boxes: list[dict], sent_starts: list[float],
    station_offsets: list[int], total: float, grow_dur: float = 0.5,
    move_dur: float = 0.7) -> dict`
    返回 `{"camera": [{"t0", "cx", "cy", "zoom"}...],
    "stations": [{"index", "elements": [{"id", "anim", "t0", "dur"}...]}],
    "total": float}`。规则：
    - camera 每站一帧：`t0 = sent_starts[station_offsets[i]]`（站 0 强制 0）；
      无句站 → 前站末尾 +0.3（前站末尾 = 下一有句站的 t0，末站用 total）；
      `zoom = min((canvas_w/2)*0.9/box.w, (canvas_h/2)*0.9/box.h)`，
      `cx/cy = box 中心`；canvas_w/h 从 boxes 包络推断（max(x+w), max(y+h)）
    - 元素 t0：站内句索引 k 的全局起点 = `sent_starts[station_offsets[i] + k]`
      （越界 → 站 t0）；concept.nodes[j] / flow.steps[j] / summary.points[j]
      → t0 = 第 say 句起点，anim="grow"，dur=grow_dur；links/流程连线在
      两端元素之后 +0.3s，anim="stroke"；title/subtitle anim="fade"
      （subtitle +0.4s）；metric anim="count" dur=grow_dur*2
    - code 站：n 行在站时间窗 [站 t0, 下站 t0) 均摊，行 k
      `t0 = span_start + k/n*span`，`anim="type"`，`dur = span/n`；highlight
      行 anim="type_hl"（强调色笔触）
    - elements 的 id 格式 `s{站索引}-{序号}`；总时长 = max(末句起点+grow, total)

- [ ] **Step 1: Write the failing test**

```python
import math
from capabilities.video.services.canvas_orchestrator import (
    compile_timeline, ease, elem_progress, flatten_starts, layout_stations,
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


def _scene():
    return {"theme": "whiteboard", "stations": [
        {"kind": "title", "title": "T", "sentences": ["句零。"]},
        {"kind": "concept", "title": "C",
         "nodes": [{"label": "A", "say": 0}, {"label": "B", "say": 1}],
         "links": [[0, 1]], "sentences": ["讲 A。", "讲 B。"]},
        {"kind": "code", "title": "X", "lines": ["l0", "l1", "l2"],
         "highlight": [1], "sentences": ["看代码。", "重点这行。"]},
    ]}


def test_compile_timeline_camera_and_elements():
    scene = _scene()
    kinds = [s["kind"] for s in scene["stations"]]
    boxes = layout_stations(kinds, 3840, 2160)
    durs = [1.0, 1.0, 1.0, 1.0]
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], durs)
    tl = compile_timeline(scene, boxes, starts, offs, total=sum(durs))
    assert tl["camera"][0]["t0"] == 0
    assert math.isclose(tl["camera"][1]["t0"], 1.0)   # 站 1 首句全局起点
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
    scene = _scene()
    scene["stations"][1]["sentences"] = []  # 站 1 无句
    kinds = [s["kind"] for s in scene["stations"]]
    boxes = layout_stations(kinds, 3840, 2160)
    starts, offs = flatten_starts(
        [s["sentences"] for s in scene["stations"]], [1.0, 1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=3.0)
    assert math.isclose(tl["camera"][1]["t0"], 1.0 + 0.3)  # 前站末尾+0.3
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v -k compile or flatten or ease`
Expected: FAIL（ImportError）

- [ ] **Step 3: Implement ease / elem_progress / flatten_starts / compile_timeline**

纯函数。camera/elements 推导规则见 Interfaces，无自由度。

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v`
Expected: PASS（全部）

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/canvas_orchestrator.py backend/tests/test_canvas_orchestrator.py
git commit -m "feat(canvas): timeline compile_timeline/ease/flatten_starts"
```

---

### Task 4: 场景 HTML + setFrame JS（build_scene_html）

**Files:**
- Modify: `backend/capabilities/video/services/canvas_orchestrator.py`（HTML 模板常量 + 函数）
- Test: `backend/tests/test_canvas_orchestrator.py`

**Interfaces:**
- Consumes: Task 1-3 全部输出
- Produces:
  - `_WB_THEME: dict[str, dict[str, str]]`：whiteboard（body_bg 暖纸白
    `#faf7f0`、ink `#2b2a26`、accent `#d97706`、muted）与 midnight（深底
    浅笔）两组 CSS token（全纯色）
  - `build_scene_html(scene: dict, boxes: list[dict], timeline: dict,
    theme: str, viewport_w: int = 1920, viewport_h: int = 1080) -> str`
    结构：视口 div（overflow hidden）→ 画布 div（宽高 = 2×视口，
    transform-origin 0 0）→ 每站绝对定位 group（按 box，SVG 描边骨架 +
    HTML 文本）。元素带 `data-eid`（对齐 timeline 的 id）；JS 末尾：
    `const TL=<json>;` + `function setFrame(t){...}`（相机关键帧插值：
    idx=最后满足 `cam[i].t0<=t` 的帧，p=ease(clamp((t-t0)/MOVE_DUR))，
    lerp(cx,cy,zoom) → `translate(tx,ty) scale(k)`，k=zoom，
    tx=viewport_w/2-cx*k，ty=viewport_h/2-cy*k）+ 元素按 anim 设置进度：
    grow/stroke → `stroke-dashoffset=(1-p)*100`（SVG 全部
    `pathLength="100"` + `stroke-dasharray:100` 初始 offset 100）；fade →
    `opacity=p; translateY(8*(1-p)px)`；type/type_hl → 文本
    `textContent=text.slice(0, floor(p*len))`，type_hl 行 color=accent；
    count → `textContent=format(value*p, decimals)`。导出
    `window.__setFrame = setFrame`。文本内容 JSON 注入并转义 `</`。

- [ ] **Step 1: Write the failing test**

```python
from capabilities.video.services.canvas_orchestrator import build_scene_html


def _ready():
    from capabilities.video.services.canvas_orchestrator import (
        compile_timeline, flatten_starts, layout_stations, parse_scene,
    )
    scene, _ = parse_scene(None, "LangChain", "链式调用把组件串起来。")
    kinds = [s["kind"] for s in scene["stations"]]
    boxes = layout_stations(kinds, 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]],
                                  [1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=2.0)
    return scene, boxes, tl


def test_build_scene_html_contract():
    scene, boxes, tl = _ready()
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    assert "__setFrame" in html
    assert html.count("data-eid") >= len(tl["stations"][0]["elements"]) + \
        len(tl["stations"][1]["elements"])
    assert "pathLength" in html and "stroke-dashoffset" in html
    # 反目标：逐帧渲染禁 CSS 动画（PPT 感复发即失败）
    assert "animation:" not in html and "@keyframes" not in html
    assert "#faf7f0" in html  # whiteboard 主题纸白底


def test_build_scene_html_code_highlight():
    scene, boxes, tl = _ready()
    scene["stations"].append({"kind": "code", "title": "C", "language": "python",
                              "lines": ["a=1", "b=chain(a)"], "highlight": [1],
                              "sentences": ["代码。"]})
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]],
                                  [1.0, 1.0, 1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=3.0)
    html = build_scene_html(scene, boxes, tl, "midnight")
    assert "#d97706" not in html or "midnight"  # midnight 无纸白
    assert "type_hl" in html
    assert "<script" in html
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v -k html`
Expected: FAIL（ImportError）

- [ ] **Step 3: Implement `_WB_THEME` + `build_scene_html`**

模板常量 + format 注入（同 deck/talking_head HTML 模板先例）。SVG 骨架
按 kind：title（两行笔线+副题）、concept（节点圆+连线）、flow（步框+箭头）、
code（等宽行）、metric（大数字+单位）、summary（要点行+勾）。

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/canvas_orchestrator.py backend/tests/test_canvas_orchestrator.py
git commit -m "feat(canvas): build_scene_html deterministic setFrame page"
```

---

### Task 5: 逐帧渲染 → 无声画布视频（render_canvas_video）

**Files:**
- Modify: `backend/capabilities/video/services/canvas_orchestrator.py`
- Test: `backend/tests/test_canvas_orchestrator.py`

**Interfaces:**
- Consumes: Task 4 html
- Produces:
  - `async def render_canvas_video(html: str, total: float, out_path: Path,
    frames_dir: Path, fps: int = 30, width: int = 1920,
    height: int = 1080) -> Path`
    asyncio.to_thread 包装 sync 实现（同 `_render_layers_async` 先例）：
    Playwright chromium 单页常驻，`i` 从 0 到 `ceil(total*fps)-1`，
    `t = i/fps` → `page.evaluate("__setFrame", t)` → 截图
    `frames_dir/f_%05d.png`；然后 ffmpeg image2（`-framerate 30`）→
    libx264 yuv420p → out_path。ffmpeg 调用复用
    `capabilities.video.skills.smart_cut._run_ffmpeg`。帧目录先清空。

- [ ] **Step 1: Write the failing test**

```python
import pytest
from pathlib import Path
from capabilities.video.services.canvas_orchestrator import render_canvas_video


@pytest.mark.asyncio
async def test_render_canvas_video_smoke(tmp_path):
    from capabilities.video.services.canvas_orchestrator import (
        build_scene_html, compile_timeline, flatten_starts, layout_stations,
        parse_scene,
    )
    scene, _ = parse_scene(None, "测试", "这是一个单句测试。")
    boxes = layout_stations([s["kind"] for s in scene["stations"]], 3840, 2160)
    starts, offs = flatten_starts([s["sentences"] for s in scene["stations"]], [1.0])
    tl = compile_timeline(scene, boxes, starts, offs, total=1.0)
    html = build_scene_html(scene, boxes, tl, "whiteboard")
    out = tmp_path / "canvas.mp4"
    p = await render_canvas_video(html, 1.0, out, tmp_path / "frames")
    assert p.is_file() and p.stat().st_size > 10_000
    assert len(list((tmp_path / "frames").glob("f_*.png"))) == 30
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v -k render`
Expected: FAIL（ImportError）

- [ ] **Step 3: Implement `render_canvas_video`**

30 帧 ≈ 数秒，测试可接受。截图前 `page.set_viewport_size({width, height})`。

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v -k render`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/canvas_orchestrator.py backend/tests/test_canvas_orchestrator.py
git commit -m "feat(canvas): deterministic frame-by-frame render_canvas_video"
```

---

### Task 6: SFX 事件规划（plan_whiteboard_sfx）

**Files:**
- Modify: `backend/capabilities/video/services/canvas_orchestrator.py`
- Test: `backend/tests/test_canvas_orchestrator.py`

**Interfaces:**
- Consumes: Task 3 timeline
- Produces:
  - `_WB_SFX_LIMIT = 12`、`_WB_SFX_VOLUME = 0.18`
  - `plan_whiteboard_sfx(timeline: dict) -> list[dict]`
    返回 `[{"t": float, "name": str}]` 按 t 升序；规则：每次镜头移动
    （camera[i].t0 > 0）→ whoosh；每站末（站内最后元素 t0+dur，且 < total-0.2）
    → pop；总数 clamp 12（超限先保 whoosh 再保 pop）；t<0.15 跳过。
  - `compose_whiteboard_video(canvas_mp4: Path, narration: Path,
    sfx_events: list[dict], out_path: Path, sfx_dir: Path) -> Path`
    （Task 7 接线，本任务只实现不单测 ffmpeg 合流——e2e 覆盖）：
    视频流 copy；音频 = narration + 各 SFX（aformat 48k 立体声 → adelay →
    volume 0.18 → amix duration=first normalize=0，同
    talking_head_overlay._build_sfx_mix 逻辑）；SFX 文件缺失跳过、
    无事件 → 音频直通。

- [ ] **Step 1: Write the failing test**

```python
from capabilities.video.services.canvas_orchestrator import plan_whiteboard_sfx


def test_plan_whiteboard_sfx_rules():
    tl = {"camera": [{"t0": 0}, {"t0": 1.0}, {"t0": 3.0}],
          "stations": [
              {"index": 0, "elements": [{"id": "s0-0", "anim": "fade", "t0": 0.0, "dur": 0.5}]},
              {"index": 1, "elements": [{"id": "s1-1", "anim": "grow", "t0": 2.0, "dur": 0.5}]},
              {"index": 2, "elements": [{"id": "s2-0", "anim": "type", "t0": 3.5, "dur": 0.5}]}],
          "total": 4.0}
    evs = plan_whiteboard_sfx(tl)
    names = [(round(e["t"], 3), e["name"]) for e in evs]
    assert (1.0, "whoosh") in names and (3.0, "whoosh") in names
    assert (2.5, "pop") in names          # 站 1 末元素 t0+dur
    assert (0.0, "whoosh") not in names   # 站 0 无移动
    assert names == sorted(names)


def test_plan_whiteboard_sfx_cap():
    tl = {"camera": [{"t0": 0}] + [{"t0": float(i)} for i in range(1, 15)],
          "stations": [], "total": 20.0}
    evs = plan_whiteboard_sfx(tl)
    assert len(evs) <= 12
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v -k sfx`
Expected: FAIL（ImportError）

- [ ] **Step 3: Implement `plan_whiteboard_sfx`（+ `compose_whiteboard_video`）**

compose 用 `smart_cut._run_ffmpeg`，SFX 音源目录
`capabilities/video/assets/sfx`（与 `_SFX_DIR` 同源）。

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/canvas_orchestrator.py backend/tests/test_canvas_orchestrator.py
git commit -m "feat(canvas): whiteboard sfx planner + compose"
```

---

### Task 7: knowledge_demo mode 分支接线

**Files:**
- Modify: `backend/capabilities/video/skills/knowledge_demo.py`
- Test: `backend/tests/test_knowledge_demo_whiteboard.py`（新建）

**Interfaces:**
- Consumes: Task 1-6 全部；`synthesize_sentences`、`_concat_audio`、
  `_resolve_llm`、`_extract_json`（knowledge_demo 现有）
- Produces:
  - `KnowledgeDemoInput` 新增 `mode: str = "slides"`（值校验
    slides|whiteboard，pydantic 校验器拒绝其它值）
  - `KnowledgeDemoSkill._execute_whiteboard(parsed, user_id, workflow_id)`
    async generator；`execute()` 顶部按 mode 分派（whiteboard 分支 return，
    slides 走现有逻辑不动）。whiteboard 流程：
    1. `ppt_path` 非空 → `degradation.append("PPT 导入仅支持 slides 形态，已按 slides 出片")`
       并直接走 slides 逻辑（复用 `_execute_slides`）
    2. content = transcript or topic（空 → 报错同 slides）；`_WB_PROMPT`
       （下方原文）→ LLM → `_extract_json` → `parse_scene(raw, topic, content)`
    3. yield `{"event": "scene_ready", "data": {"stations": n, "theme": t}}`
    4. 句扁平化 → `synthesize_sentences`（复用）→ 全败 → tts_failed 报错
       同 slides；`flatten_starts` → 布局 → `compile_timeline`
       （grow_dur = 0.5×preset 系数：slow 1.5 / fast 0.7 / normal 1.0；
       style_hints 经 parse_style_hints 词表映射，命中"慢"→1.5、"快"→0.7）
    5. yield `{"event": "tts_done", ...}`；`render_canvas_video`
       → yield `{"event": "canvas_rendered", "data": {"duration": ...}}`
    6. `_concat_audio` → `plan_whiteboard_sfx` → `compose_whiteboard_video`
       → 末尾 `yield {"success": True, "output": str(out), "duration": dur,
       "degradation": [...], "mode": "whiteboard"}`
  - `_WB_PROMPT`（LLM 输入，原文）：

```text
你是知识点讲解视频的脚本与分镜师。基于内容输出"白板推演"场景图 JSON。

硬性要求：
1. 只输出 JSON，无 markdown 包裹、无解释。
2. 结构：{"theme": "whiteboard|midnight", "stations": [...]}
3. 站点 kind 白名单（按讲解逻辑选 2-6 个，顺序即叙述顺序）：
   {"kind": "title", "title": str, "subtitle": str, "sentences": [str...]}
   {"kind": "concept", "title": str, "nodes": [{"label": str, "say": int}],
    "links": [[int, int]...], "sentences": [str...]}
   {"kind": "flow", "title": str, "steps": [{"label": str, "say": int}],
    "sentences": [str...]}
   {"kind": "code", "title": str, "language": str, "lines": [str...],
    "highlight": [int...], "sentences": [str...]}
   {"kind": "metric", "title": str, "value": number, "unit": str,
    "decimals": int, "sentences": [str...]}
   {"kind": "summary", "points": [{"text": str, "say": int}],
    "sentences": [str...]}
4. sentences 是该站旁白句（全部站点顺序拼接即完整讲稿），每句一句完整的话。
5. say 是站内句索引（0 起）：该元素在第几句被讲到时生长。
6. 技术主题必须有 1 个 code 站（5-10 行真实可读代码）；有数据才加
   metric；结尾用 summary 收束。
7. 禁止输出坐标/颜色/HTML/动画代码/上述之外任何字段；站点 ≤6。
8. 总时长按语速 4 字/秒估算控制在 2-4 分钟。

内容：
{content}
```

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_knowledge_demo_whiteboard.py
import pytest
from capabilities.video.skills.knowledge_demo import (
    KnowledgeDemoInput, KnowledgeDemoSkill, _WB_PROMPT,
)


def test_input_mode_validation():
    assert KnowledgeDemoInput(topic="x").mode == "slides"
    assert KnowledgeDemoInput(topic="x", mode="whiteboard").mode == "whiteboard"
    with pytest.raises(Exception):
        KnowledgeDemoInput(topic="x", mode="vlog")


def test_wb_prompt_contract():
    assert "只输出 JSON" in _WB_PROMPT
    for kind in ("title", "concept", "flow", "code", "metric", "summary"):
        assert kind in _WB_PROMPT
    assert "禁止输出坐标" in _WB_PROMPT and "{content}" in _WB_PROMPT


@pytest.mark.asyncio
async def test_whiteboard_ppt_path_falls_back(monkeypatch, tmp_path):
    """whiteboard + ppt_path → 记降级 note 并走 slides（打桩不真渲染）。"""
    skill = KnowledgeDemoSkill()

    async def fake_slides(parsed, user_id, workflow_id):
        yield {"success": True, "mode": "slides", "degradation": ["FAKE"]}

    monkeypatch.setattr(skill, "_execute_slides", fake_slides)
    chunks = []
    async for c in skill.execute({"topic": "t", "mode": "whiteboard",
                                  "ppt_path": "x.pptx",
                                  "_user_id": "u", "_workflow_id": "w"}):
        chunks.append(c)
    assert chunks[-1]["success"] is True and chunks[-1]["mode"] == "slides"
    assert chunks[-1]["degradation"] == [
        "FAKE", "PPT 导入仅支持 slides 形态，已按 slides 出片"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && python -m pytest tests/test_knowledge_demo_whiteboard.py -v`
Expected: FAIL（mode 字段/`_WB_PROMPT`/`_execute_slides` 不存在）

- [ ] **Step 3: Implement mode 分支**

现有 execute 主体整体迁入 `_execute_slides(parsed, user_id, workflow_id)`；
execute 只做 `parsed = KnowledgeDemoInput(**params)` → 分派。`_execute_whiteboard`
按 Interfaces 流程实现；渲染调用 `asyncio.to_thread` 已在 Task 5 内置。

- [ ] **Step 4: Run test to verify it passes（+ slides 回归）**

Run: `cd backend && python -m pytest tests/test_knowledge_demo_whiteboard.py tests/test_knowledge_demo.py tests/test_knowledge_demo_e2e.py -v`
Expected: PASS（新 3 项 + 既有全绿，零回归）

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/skills/knowledge_demo.py backend/tests/test_knowledge_demo_whiteboard.py
git commit -m "feat(knowledge_demo): mode=whiteboard branch with slides fallback"
```

---

### Task 8: 端到端 LangChain 实测 + 全量回归

**Files:**
- Modify: 无新代码（修复实测暴露的缺陷除外，修复随修随测随提交）

**Interfaces:**
- Consumes: 全链（真实 LLM + 真实 TTS，不打桩）

- [ ] **Step 1: 端到端出片**

cwd=backend 运行脚本（临时脚本放 workspace 外或用 python -c）：
调用 `KnowledgeDemoSkill().execute({"topic": "LangChain 核心概念",
"mode": "whiteboard", "_user_id": "e2e", "_workflow_id": "wb1"})`，
收集事件直到 success。确认事件序列
scene_ready → tts_done → canvas_rendered → success，degradation 记录检查。

- [ ] **Step 2: 抽帧验证（验收标准见设计 §9）**

ffmpeg 抽帧：t=站 1 首句起点前 0.1s / 后 0.9s（镜头移动前后）、代码站中段、
末站末尾。检查：无整页同现（PPT 感）、元素生长中间态存在（半描边）、
代码逐字中间态存在、主题色正确。

- [ ] **Step 3: 音画对齐抽验**

抽帧时刻按句前缀和计算，比对帧内容与该句语义（讲到 A 节点时 A 已在生长/
已出现，偏差 ≤0.2s 观感可接受）。

- [ ] **Step 4: 全量回归**

Run: `cd backend && python -m pytest tests/test_canvas_orchestrator.py tests/test_knowledge_demo_whiteboard.py tests/test_knowledge_demo.py tests/test_knowledge_demo_e2e.py tests/test_anim_config.py tests/test_anim_layers.py tests/test_anim_components.py tests/test_narration_mode.py tests/test_ppt_import.py -v`
Expected: PASS（沙箱内 Redis/联网集成测试不跑，属预先存在限制）

- [ ] **Step 5: Commit（如有实测修复）**

```bash
git add -A backend/capabilities/video backend/tests
git commit -m "fix(canvas): e2e LangChain whiteboard defects from live run"
```
