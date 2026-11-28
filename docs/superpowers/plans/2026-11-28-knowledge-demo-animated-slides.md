# 知识点动态演示视频 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增"知识点动态演示视频"产出类型：全屏动画幻灯片（wipe 揭示/图表生长/数字滚动/逐节点点亮 + 组件兜底）配逐句 TTS 讲解音频，支持四级动画自定义与现有 PPT 导入。

**Architecture:** 扩展现有 N5 ffmpeg 层系统（`_build_layers_cmd` 纯函数）新增动画类型与层输入形态；`deck_orchestrator` 零 LLM 规划器升级 v2（结构化块→层定义）；新 `knowledge_demo` skill 串链 LLM 脚本→逐句 TTS→句时长驱动编排；PPT 走保真/重排两级导入。

**Tech Stack:** Python 3.11+、ffmpeg 滤镜链、Playwright（渲染/screencast）、edge-tts→piper、PyMuPDF、python-pptx、pytest

**Spec:** `docs/superpowers/specs/2026-11-28-knowledge-demo-animated-slides-design.md`

## Global Constraints

- `_build_layers_cmd` 保持纯函数：参数→ffmpeg 命令一一对应，快照可测
- xfade 转场样式轮换 / 触发翻页 offset 契约不变；层 t0 = 页内相对时刻
- 降级链：新动画类型失败 → fade/enter → 整页，不阻断出片
- LLM 只输出紧凑 JSON 与枚举 anim 值，禁止生成 HTML/JS 动画代码
- 不跑 whisper：句时间戳来自逐句 TTS 合成时长（TTS 音频 whisper 误听率高，10.20 实证）
- 新增依赖仅 `PyMuPDF`、`python-pptx`（pip）；LibreOffice 为可选外部依赖
- 用户自定义只到参数/枚举层，不开放自定义代码
- 禁止 Ken Burns 呼吸式缓动
- `knowledge_demo` 默认横屏 1920x1080（可配竖屏）；现有竖屏口播管线行为不变
- 测试命令一律在 `backend/` 目录下运行：`python -m pytest tests/<file> -v`

## Review Focus

1. **短页入场溢出**（页时长 e_i < 层 t0+dur）→ t0 必须 clamp，元素仍完整入场而非整页无字 — Task 1 Step 1 的 `test_short_page_clamps_t0`
2. **旧 slides.json 回归**（无 anim/新字段）→ 层规划与 ffmpeg 命令输出与现状完全一致 — Task 3 Step 1 的 `test_v2_backward_compatible_with_v1`
3. **单句 TTS 失败**→ 跳过失败句、时长并入下一句，降级事件标记，不阻断 — Task 8 Step 1 的 `test_sentence_tts_failure_degrades`
4. **soffice 未安装**→ 返回结构化错误（提示提供 PDF/页图片），不抛裸异常 — Task 6 Step 1 的 `test_soffice_missing_returns_structured_error`
5. **页-句数不匹配**（LLM 输出页数与句分配不符）→ 按页数 clamp 对齐并发降级事件 — Task 8 Step 1 的 `test_pages_sentences_mismatch_clamps`

---

### Task 1: `_build_layers_cmd` 扩展 — 层契约 v2 + wipe 动画

**Files:**
- Modify: `backend/capabilities/video/skills/talking_head_overlay.py:877-978`（`_build_layers_cmd`）
- Test: `backend/tests/test_anim_layers_cmd.py`（新建）

**Interfaces:**
- Consumes: 现有 `_build_layers_cmd(pages, output_path, durations, fps=30, width, height, td=_XFADE_TD) -> tuple[list[str], dict]`（不改签名）
- Produces: 层字典 v2 契约（后续所有任务依赖）：
  `{name, t0, dur, y0, png, type="enter", x=0}`；`type ∈ {"enter","wipe-h","wipe-v","count","component"}`；
  `count` 层额外带 `frames_dir`（含透明前导帧）；`component` 层额外带 `clip`（MP4 路径）与 `t0` 起播。
  旧键 `{name, t0, dur, y0, png}` 缺省 `type="enter", x=0` 行为与现状逐字节一致。

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_anim_layers_cmd.py
"""_build_layers_cmd v2：wipe/x-y 扩展的纯函数快照测试。"""
from capabilities.video.skills.talking_head_overlay import _build_layers_cmd

PAGE = [{"name": "bg", "t0": 0.0, "dur": 0.0, "y0": 0, "png": "bg.png"}]

def _cmd(layers, dur=4.0):
    cmd, meta = _build_layers_cmd([layers], "out.mp4", [dur], width=1920, height=1080)
    return " ".join(cmd), meta

def test_old_layer_dict_byte_identical():
    """旧键层（无 type/x）命令与 v1 一致：fade alpha + overlay y 表达式。"""
    ly = {"name": "b1", "t0": 0.45, "dur": 0.4, "y0": 60, "png": "b1.png"}
    s, _ = _cmd(PAGE + [ly])
    assert "fade=t=in:st=0.45:d=0.40:alpha=1" in s
    assert "overlay=0:" in s

def test_wipe_h_crop_expression():
    ly = {"name": "chart", "t0": 1.0, "dur": 1.5, "y0": 0, "x": 100,
          "png": "chart.png", "type": "wipe-h"}
    s, _ = _cmd(PAGE + [ly])
    # 水平揭示：crop 宽度随 t 生长 + overlay x 固定锚点
    assert "crop=" in s and "min(1" in s
    assert "overlay=100:" in s

def test_wipe_v_crop_expression():
    ly = {"name": "bar", "t0": 0.8, "dur": 1.2, "y0": 0,
          "png": "bar.png", "type": "wipe-v"}
    s, _ = _cmd(PAGE + [ly])
    # 垂直揭示：crop 高度随 t 生长（自底向上）
    assert "crop=" in s

def test_short_page_clamps_t0():
    """Review Focus 1：页 1.0s、层 t0=0.8/dur=0.6 → clamp 后仍完整入场。"""
    ly = {"name": "late", "t0": 0.8, "dur": 0.6, "y0": 0, "png": "l.png"}
    s, _ = _cmd(PAGE + [ly], dur=1.0)
    st = float(s.split("fade=t=in:st=")[1].split(":")[0])
    assert st + 0.6 <= 1.0 + _XFADE_TD  # clamp 到页末前完成

def test_enter_x_anchor():
    ly = {"name": "n1", "t0": 0.5, "dur": 0.4, "y0": 0, "x": 300, "png": "n.png"}
    s, _ = _cmd(PAGE + [ly])
    assert "overlay=300:" in s
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_anim_layers_cmd.py -v`（cwd=backend）
Expected: FAIL — `x`/`type` 键被忽略（`overlay=100:` 断言失败），`test_short_page_clamps_t0` 失败

- [ ] **Step 3: Implement in `talking_head_overlay.py`**

改 `_build_layers_cmd` 层循环（L912-937）：读 `ly.get("type", "enter")` 与
`ly.get("x", 0)`。`enter` 沿用现 fade+y 表达式（overlay x 用 `x` 值）；
`wipe-h` 用 crop 宽度表达式
`crop=w='iw*min(1\,(t-{tg})/{d})':h=ih:x=0:y=0`，`wipe-v` 用 crop 高度表达式
（y 锚底：`y='ih-ih*min(1\,(t-{tg})/{d})'`）；其余页间 xfade 链不动。
短页 clamp：`tg = min(t0, max(0, e_i - dur))`（e_i = 页时长 + td）。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_anim_layers_cmd.py tests/test_talking_head_overlay.py -v`
Expected: PASS（新测试 + 现有 overlay 回归全绿）

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/skills/talking_head_overlay.py backend/tests/test_anim_layers_cmd.py
git commit -m "feat: 层契约v2——_build_layers_cmd 支持 wipe-h/wipe-v/x锚点与短页t0 clamp"
```

---

### Task 2: count 帧层 + 组件视频层输入

**Files:**
- Modify: `backend/capabilities/video/skills/talking_head_overlay.py`（`_build_layers_cmd` 输入收集段 L956-959）
- Test: `backend/tests/test_anim_layers_cmd.py`（追加）

**Interfaces:**
- Consumes: Task 1 层契约 v2
- Produces: `count` 层（`frames_dir` 指向 `f_%04d.png` 序列，帧已含透明前导，
  帧率=fps 覆盖整页时长）→ image2 视频流输入；`component` 层（`clip` MP4）→
  直接视频输入 + `setpts=PTS+{t0}/TB` 延迟起播 + `overlay enable='gte(t,{t0})'`。

- [ ] **Step 1: Write the failing test（追加到 test_anim_layers_cmd.py）**

```python
def _cmd_layers(layers, dur=4.0):
    cmd, meta = _build_layers_cmd([layers], "out.mp4", [dur], width=1920, height=1080)
    return cmd, " ".join(cmd)

def test_count_layer_uses_image2_input():
    ly = {"name": "num", "t0": 0.5, "dur": 1.5, "y0": 0, "x": 40,
          "type": "count", "frames_dir": "num_frames"}
    cmd, s = _cmd_layers(PAGE + [ly])
    assert "-framerate" in cmd and any("num_frames/f_%04d.png" in a for a in cmd)
    assert "overlay=40:" in s

def test_component_layer_uses_clip_input():
    ly = {"name": "curve", "t0": 0.6, "dur": 2.0, "y0": 0,
          "type": "component", "clip": "curve.mp4"}
    cmd, s = _cmd_layers(PAGE + [ly])
    assert any("curve.mp4" in a for a in cmd)
    assert "setpts=PTS" in s and "enable=" in s
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_anim_layers_cmd.py -v`
Expected: FAIL — count/component 层仍走 `-loop 1 -i png` 路径

- [ ] **Step 3: Implement**

`_build_layers_cmd` 输入收集循环（L956-959）按层 `type` 分派：`count` →
`["-framerate", str(fps), "-t", f"{ei:.2f}", "-i", str(frames_dir, "f_%04d.png")]`；
`component` → `["-i", clip]` + 滤镜段 `setpts=PTS+{t0}/TB`、
`overlay=...:enable='gte(t,{t0})'`；`enter/wipe` 保持 `-loop 1 -t ei -i png`。
输入序号 `g` 递增逻辑与页-层对应关系不变。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_anim_layers_cmd.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/skills/talking_head_overlay.py backend/tests/test_anim_layers_cmd.py
git commit -m "feat: 层契约v2——count帧序列层与component视频层输入"
```

---

### Task 3: slides.json 结构化块 + 规划器 v2 + 渲染扩展

**Files:**
- Modify: `backend/capabilities/video/services/deck_orchestrator.py`（`_slide_layers_plan` L283 → 新增 `_slide_layers_plan_v2`；`render_deck_layers` L671 扩展；`_slide_html` L389 扩展 SVG 块）
- Modify: `backend/capabilities/video/skills/talking_head_overlay.py:2348`（调用点换 v2）
- Test: `backend/tests/test_anim_planner_v2.py`（新建）

**Interfaces:**
- Consumes: Task 1/2 层契约 v2
- Produces:
  - slides.json 元素扩展（向后兼容）：slide 可选 `blocks`：
    `chart: {kind: "line"|"bar", data: [{label, value}...]}`、
    `flow: {steps: [{label}...], connectors: [{from, to}...]}`、
    `metric: {value: float, unit: str, decimals: int}`、每元素可选
    `say_at: int`（页内句索引）与 `anim: "enter"|"wipe-h"|"wipe-v"|"count"`
  - `_slide_layers_plan_v2(slide, anim_cfg) -> list[dict]`：纯函数，anim 推断
    （chart-line→wipe-h、chart-bar→wipe-v、metric→count、flow→节点 enter+
    连线 wipe-h），LLM 显式 anim 覆盖推断（how-2）
  - `render_deck_layers_v2(slides, out_dir, width=1920, height=1080, theme,
    anim_cfg) -> list[list[dict]]`：Playwright 逐层 PNG（SVG 块走
    `_slide_html` 新增块模板）；metric→count 帧序列目录（Playwright 逐值
    截图 15fps，样式与主题一致，how-4）；flow 节点带 x/y 锚点
  - `_slide_layers_plan_v1(slide)`（旧函数改名保留）供回归

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_anim_planner_v2.py
"""规划器 v2：anim 推断、结构化块、向后兼容——全纯函数测试。"""
from capabilities.video.services.deck_orchestrator import (
    _slide_layers_plan_v1, _slide_layers_plan_v2,
)

CFG = {"preset": "normal", "enter_dur": 0.4, "stagger": 0.35, "wipe_dur": 1.2}

def test_v2_backward_compatible_with_v1():
    """Review Focus 2：旧 slides（title+bullets）v2 输出与 v1 完全一致。"""
    old = {"title": "T", "bullets": ["a", "b"], "slide_type": "points"}
    assert _slide_layers_plan_v2(old, CFG) == _slide_layers_plan_v1(old)

def test_chart_bar_infers_wipe_v():
    sl = {"title": "T", "bullets": [],
          "blocks": {"chart": {"kind": "bar", "data": [{"label": "A", "value": 3}]}}}
    plan = _slide_layers_plan_v2(sl, CFG)
    assert [ly["type"] for ly in plan if ly["name"].startswith("chart")] == ["wipe-v"]

def test_chart_line_infers_wipe_h_and_llm_override_wins():
    sl = {"title": "T", "bullets": [],
          "blocks": {"chart": {"kind": "line", "data": [{"label": "x", "value": 1}],
                                "anim": "enter"}}}
    plan = _slide_layers_plan_v2(sl, CFG)
    assert [ly["type"] for ly in plan if ly["name"].startswith("chart")] == ["enter"]

def test_flow_node_layers_with_xy_anchor():
    sl = {"title": "T", "bullets": [],
          "blocks": {"flow": {"steps": [{"label": "s1"}, {"label": "s2"}]}}}
    plan = _slide_layers_plan_v2(sl, CFG)
    nodes = [ly for ly in plan if ly["name"].startswith("flow_node")]
    assert len(nodes) == 2 and all("x" in ly and "y" in ly for ly in nodes)
    # stagger 递增（say_at 缺省走 stagger 规则）
    assert nodes[1]["t0"] > nodes[0]["t0"]

def test_metric_count_layer():
    sl = {"title": "T", "bullets": [],
          "blocks": {"metric": {"value": 87.5, "unit": "%", "decimals": 1}}}
    plan = _slide_layers_plan_v2(sl, CFG)
    assert plan[-1]["type"] == "count"

def test_say_at_maps_to_t0():
    sl = {"title": "T", "bullets": [], 
          "blocks": {"flow": {"steps": [{"label": "s1", "say_at": 2}]}}}
    plan = _slide_layers_plan_v2(sl, CFG)
    assert plan[-1]["say_at"] == 2

def test_element_level_param_override():
    """L3 自定义：元素块内 dur 覆盖 preset 默认入场时长。"""
    sl = {"title": "T", "bullets": [],
          "blocks": {"chart": {"kind": "bar", "dur": 2.0,
                                "data": [{"label": "A", "value": 3}]}}}
    plan = _slide_layers_plan_v2(sl, CFG)
    assert [ly["dur"] for ly in plan if ly["name"].startswith("chart")] == [2.0]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_anim_planner_v2.py -v`
Expected: FAIL — `_slide_layers_plan_v2` 未定义

- [ ] **Step 3: Implement planner + render + SVG 模板**

- `deck_orchestrator.py`：旧 `_slide_layers_plan` 改名 `_slide_layers_plan_v1`
  （内部引用同步），新增 `_slide_layers_plan_v2(slide, anim_cfg)`：v1 结果为
  基底，`blocks` 存在时追加块层（chart→单整块层 wipe、flow→逐节点层
  含网格布点 x/y + 连线层、metric→count 层）；元素 `anim` 显式值优先。
- `_slide_html` 扩展：`chart/flow/metric` 主题化 SVG/CSS 模板（复用
  `_DECK_THEMES` 变量；bar=矩形+标签、line=折线 SVG path、flow=节点框+
  连线、metric=渐变大数字——样式沿用现有 emphasis number 渐变字）。
- `render_deck_layers_v2`：包装 `render_deck_layers` 的 Playwright 循环——
  块层用 `only_layer` 机制逐层截图；metric 层改为逐值截图帧序列
  （`f_%04d.png`，15fps，帧含透明前导覆盖 [0,t0]）。
- `talking_head_overlay.py:2348` 调用点换 `render_deck_layers_v2`（anim_cfg
  从 skill 输入解析，缺省 normal）。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_anim_planner_v2.py tests/test_deck_orchestrator.py tests/test_anim_layers_cmd.py -v`
Expected: PASS（含 v1 回归）

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/deck_orchestrator.py backend/capabilities/video/skills/talking_head_overlay.py backend/tests/test_anim_planner_v2.py
git commit -m "feat: 规划器v2——结构化块(chart/flow/metric)零LLM动画规划与主题SVG渲染"
```

---

### Task 4: 用户自定义动画四级配置

**Files:**
- Create: `backend/capabilities/video/services/anim_config.py`
- Test: `backend/tests/test_anim_config.py`（新建）

**Interfaces:**
- Consumes: Task 3 `anim_cfg` 字典形态
- Produces:
  - `PRESETS: dict[str, dict]` — `slow/normal/fast` 三档，含
    `enter_dur/stagger/wipe_dur/count_dur`（normal: 0.4/0.35/1.2/1.5）
  - `resolve_anim_config(preset: str = "normal", overrides: dict | None = None) -> dict`
    — 合并 L1 preset + L2/L3 overrides（键级覆盖），未知 preset → normal
  - `parse_style_hints(text: str) -> dict` — L4 自然语言 → L1/L2 映射
    （词表：如 "慢"→preset slow、"快"→fast、"自底向上/向上生长"→
    chart-bar→wipe-v、"逐个/蹦出来"→stagger 加大）；无法解析 → `{}`

- [ ] **Step 1: Write the failing test**

```python
from capabilities.video.services.anim_config import (
    PRESETS, resolve_anim_config, parse_style_hints,
)

def test_presets_differ():
    assert PRESETS["fast"]["enter_dur"] < PRESETS["normal"]["enter_dur"] < PRESETS["slow"]["enter_dur"]

def test_unknown_preset_falls_back_normal():
    assert resolve_anim_config("nope") == resolve_anim_config("normal")

def test_override_merges():
    cfg = resolve_anim_config("normal", {"wipe_dur": 2.0})
    assert cfg["wipe_dur"] == 2.0 and cfg["stagger"] == PRESETS["normal"]["stagger"]

def test_style_hints_slow_and_upward():
    hints = parse_style_hints("数字滚动慢一点，柱状图自底向上生长")
    assert hints.get("preset") == "slow"
    assert hints.get("anim_map", {}).get("chart-bar") == "wipe-v"

def test_unparseable_hints_return_empty():
    assert parse_style_hints("天气不错") == {}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_anim_config.py -v`
Expected: FAIL — 模块不存在

- [ ] **Step 3: Implement**

纯词表匹配（`str in text` 扫描，无 LLM）；`PRESETS` 三档默认值表；
`anim_map` 键为块类型（`chart-bar/chart-line/metric/flow`）。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_anim_config.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/anim_config.py backend/tests/test_anim_config.py
git commit -m "feat: 动画四级自定义——preset表/override合并/自然语言词表映射"
```

---

### Task 5: 组件库兜底（曲线绘制/连接线描边 screencast）

**Files:**
- Create: `backend/capabilities/video/services/anim_components/__init__.py`
- Create: `backend/capabilities/video/services/anim_components/components.py`
- Test: `backend/tests/test_anim_components.py`（新建）

**Interfaces:**
- Consumes: Task 2 `component` 层（`clip` MP4 输入）
- Produces:
  - `COMPONENTS: dict[str, dict]` — `{"curve_draw": {...param schema}, "connector_draw": {...}}`；
    参数 schema 字段（均必填标注）：curve_draw `{points: [[x,y]...], color, width, speed}`；
    connector_draw `{path: [[x,y]...], color, speed}`
  - `validate_params(name: str, params: dict) -> list[str]`（错误列表，空=合法）
  - `async render_component_clip(name: str, params: dict, out_path: Path, fps: int = 30, width: int = 1920, height: int = 1080) -> Path`
    — 预置 HTML 模板（SVG stroke-dashoffset 动画，`animation-duration` 由
    speed 推导）→ Playwright screencast → MP4；异常向上抛由调用方降级

- [ ] **Step 1: Write the failing test**

```python
import pytest
from capabilities.video.services.anim_components.components import (
    COMPONENTS, validate_params,
)

def test_registry_has_two_components():
    assert set(COMPONENTS) == {"curve_draw", "connector_draw"}

def test_validate_params_missing_field():
    errs = validate_params("curve_draw", {"points": [[0, 0], [100, 100]]})
    assert any("color" in e for e in errs)

def test_validate_params_unknown_component():
    assert validate_params("nope", {}) != []

@pytest.mark.asyncio
async def test_render_clip_smoke(tmp_path):
    from capabilities.video.services.anim_components.components import render_component_clip
    out = tmp_path / "curve.mp4"
    clip = await render_component_clip(
        "curve_draw",
        {"points": [[100, 500], [600, 300], [1100, 400]], "color": "#7C5CFF", "width": 4, "speed": 1.0},
        out,
    )
    assert clip.is_file() and clip.stat().st_size > 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_anim_components.py -v`
Expected: FAIL — 模块不存在

- [ ] **Step 3: Implement**

HTML 模板内嵌字符串（SVG `<path>` + CSS `stroke-dashoffset` 动画）；
screencast 用 `page.screenshot` 逐帧（复用现有 Playwright sync 模式 +
`asyncio.to_thread` 包装，与 `render_deck_layers` 同构）→ image2 序列 →
ffmpeg 合成（复用 `smart_cut._run_ffmpeg`）。渲染失败异常向上抛。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_anim_components.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/anim_components backend/tests/test_anim_components.py
git commit -m "feat: 动画组件库兜底——curve_draw/connector_draw参数化screencast"
```

---

### Task 6: 现有 PPT 兼容导入

**Files:**
- Create: `backend/capabilities/video/services/ppt_import.py`
- Test: `backend/tests/test_ppt_import.py`（新建）
- 依赖安装（并入本任务）：`pip install PyMuPDF python-pptx`

**Interfaces:**
- Consumes: 无（独立模块）
- Produces:
  - `find_soffice() -> str | None`（PATH + Windows 常见安装位置探测）
  - `pptx_to_pdf(src: Path, out_dir: Path) -> Path`（soffice headless，超时 120s）
  - `pdf_to_images(pdf: Path, out_dir: Path, scale: float = 2.0) -> list[Path]`
    （PyMuPDF 逐页渲染 PNG）
  - `pptx_to_slides(src: Path) -> dict`（python-pptx →
    `{"slides": [{"title", "bullets", "blocks"?}...], "theme": "midnight"}`
    重排模式结构）
  - `import_ppt(src: Path, out_dir: Path, restyle: bool = False) -> dict`
    — 统一入口：`{"mode": "images", "images": [...]} | {"mode": "slides", "slides_json": dict}`；
    失败返回 `{"error": "...", "hint": "提供 PDF 或逐页图片"}`（不抛异常）

- [ ] **Step 1: Write the failing test**

```python
from pathlib import Path
from capabilities.video.services.ppt_import import (
    find_soffice, import_ppt, pptx_to_slides, pdf_to_images,
)

def test_soffice_missing_returns_structured_error(tmp_path, monkeypatch):
    """Review Focus 4：soffice 不可用 → 结构化错误 + hint，不抛异常。"""
    monkeypatch.setattr("capabilities.video.services.ppt_import.find_soffice", lambda: None)
    fake = tmp_path / "a.pptx"; fake.write_bytes(b"x")
    r = import_ppt(fake, tmp_path)
    assert "error" in r and "PDF" in r["hint"]

def test_pptx_to_slides_extracts_title_bullets(tmp_path):
    from pptx import Presentation
    prs = Presentation(); slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "标题"; slide.placeholders[1].text_frame.text = "要点一"
    p = tmp_path / "t.pptx"; prs.save(p)
    data = pptx_to_slides(p)
    assert data["slides"][0]["title"] == "标题"
    assert any("要点一" in b for b in data["slides"][0]["bullets"])

def test_pdf_to_images(tmp_path):
    import fitz
    doc = fitz.open(); doc.new_page(width=1920, height=1080)
    p = tmp_path / "t.pdf"; doc.save(str(p)); doc.close()
    imgs = pdf_to_images(p, tmp_path)
    assert len(imgs) == 1 and imgs[0].is_file()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_ppt_import.py -v`
Expected: FAIL — 模块不存在（先 `pip install PyMuPDF python-pptx`）

- [ ] **Step 3: Implement**

`find_soffice`：`shutil.which("soffice")` + Windows 注册表跳过、直接探测
`C:/Program Files/LibreOffice/program/soffice.exe` 等常见路径；
`import_ppt` 分派 restyle 分支；所有外部调用包 try/except → 结构化错误。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_ppt_import.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/services/ppt_import.py backend/tests/test_ppt_import.py
git commit -m "feat: PPT兼容导入——保真(pptx→pdf→png)/重排(pptx→slides.json)两级路线"
```

---

### Task 7: `_execute_narration` 分支（纯动画讲解合成）

**Files:**
- Modify: `backend/capabilities/video/skills/talking_head_overlay.py`（`OverlayInput` L1561 扩展；`_execute_pip` L1915 前新增 `_execute_narration` 分支）
- Test: `backend/tests/test_narration_mode.py`（新建）

**Interfaces:**
- Consumes: Task 1-3 层系统；现有 `_slides_to_video`、`_plan_sfx`
- Produces:
  - `OverlayInput` 新字段：`narration_mode: bool = False`、
    `narration_audio: str | None = None`、`page_durations: list[float] | None`
  - 分支路由：`narration_mode=True` → 跳过画中画合成，产出
    slides 动画视频 + narration 音轨 mux + SFX 点缀；
    事件序列 `narration_start → narration_ready`（含 final_path）

- [ ] **Step 1: Write the failing test**

```python
"""narration 分支：给定 slides 图 + 音频 → 合成出带音轨成片（集成 smoke）。"""
import struct, subprocess
import pytest

def _make_wav(path, seconds=4.0, rate=16000):
    n = int(rate * seconds)
    with open(path, "wb") as f:
        f.write(b"RIFF"); f.write(struct.pack("<I", 36 + n * 2)); f.write(b"WAVE")
        f.write(b"fmt "); f.write(struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16))
        f.write(b"data"); f.write(struct.pack("<I", n * 2))
        f.write(b"".join(struct.pack("<h", int(8000 * (i % 32 < 16) - 4000)) for i in range(n)))

@pytest.mark.asyncio
async def test_narration_mode_muxes_audio(tmp_path):
    from capabilities.video.skills.talking_head_overlay import TalkingHeadOverlaySkill
    import json
    # 1 页 3 元素层定义直接喂 layers（跳过渲染，聚焦合成链）
    layer_png = tmp_path / "l0.png"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=1920x1080",
                    "-frames:v", "1", str(layer_png)], check=True, capture_output=True)
    wav = tmp_path / "n.wav"; _make_wav(wav, 4.0)
    skill = TalkingHeadOverlaySkill()
    events = []
    async for ev in skill.execute({
        "narration_mode": True, "narration_audio": str(wav),
        "layers_direct": [[{"name": "bg", "t0": 0, "dur": 0, "y0": 0, "png": str(layer_png)}]],
        "page_durations": [4.0], "width": 1920, "height": 1080,
    }):
        events.append(ev)
    final = [e for e in events if e.get("event") == "narration_ready"]
    assert final and Path(final[0]["data"]["final_path"]).is_file()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_narration_mode.py -v`
Expected: FAIL — `narration_mode` 字段不存在

- [ ] **Step 3: Implement**

`OverlayInput` 加字段；`execute` 入口路由：`narration_mode=True` →
`_execute_narration(parsed)`：`layers_direct`（测试注入口，正常路径由
Task 8 传 v2 渲染结果）→ `_slides_to_video`（durations=page_durations）→
ffmpeg mux 音轨（`-i slides.mp4 -i narration -c:v copy -c:a aac -shortest`）→
SFX 混入（复用 `_plan_sfx`，音量 0.2）→ `narration_ready` 事件。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_narration_mode.py tests/test_anim_layers_cmd.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/skills/talking_head_overlay.py backend/tests/test_narration_mode.py
git commit -m "feat: narration_mode分支——无真人纯动画讲解合成与音轨mux"
```

---

### Task 8: knowledge_demo skill（编排：脚本→逐句 TTS→narration）

**Files:**
- Create: `backend/capabilities/video/skills/knowledge_demo.py`
- Test: `backend/tests/test_knowledge_demo.py`（新建）

**Interfaces:**
- Consumes: Task 3 `render_deck_layers_v2`/`generate_deck_slides` 扩展、Task 4 `resolve_anim_config`/`parse_style_hints`、Task 5 组件、Task 6 `import_ppt`、Task 7 `narration_mode`
- Produces:
  - `KnowledgeDemoInput(BaseModel)`：`topic: str = ""`、`transcript: str = ""`、
    `ppt_path: str = ""`、`preset: str = "normal"`、`style_hints: str = ""`、
    `restyle: bool = False`、`voice: str = "zh-CN-XiaoxiaoNeural"`、
    `aspect: str = "landscape"`（1920x1080；"portrait"→1080x1920）、
    `deck_theme: str = "auto"`、`max_slides: int = 8`
  - `aggregate_page_durations(pages_sentences: list[list[dict]], sent_durs: list[float]) -> list[float]`
    纯函数：页时长 = 该页句时长之和
  - `apply_say_at(layers_pages: list[list[dict]], page_sentence_starts: list[list[float]],
    page_durations: list[float]) -> list[list[dict]]` 纯函数：层 `say_at`
    （页内句索引）→ 层 `t0` = 句起始 − 页起点（clamp 到页末 − dur；
    无 say_at 层保持规划期 stagger t0）— 音画同步命门，落在这里
  - `@register class KnowledgeDemoSkill(Skill)`：node_type="produce"、
    name="knowledge_demo"、trigger_words=["知识点演示","动画讲解","演示ppt","课件视频","讲解动画"]
  - 一期闸门策略：同 talking_head_demo 先例 auto_confirm 直通（deck 确认
    停点复用 cut_plan 闸门模式，留后续升级，不在本期）

- [ ] **Step 1: Write the failing test**

```python
"""knowledge_demo：句时长聚合纯函数 + TTS 降级 + 页句失配 clamp。"""
import pytest
from capabilities.video.skills.knowledge_demo import aggregate_page_durations

SENTS = [{"text": "a"}, {"text": "b"}, {"text": "c"}]

def test_aggregates_page_durations():
    pages = [[SENTS[0]], [SENTS[1], SENTS[2]]]
    assert aggregate_page_durations(pages, [1.0, 2.0, 3.0]) == [1.0, 5.0]

def test_pages_sentences_mismatch_clamps():
    """Review Focus 5：页数 > 句数组 → 按 min 对齐不崩。"""
    pages = [[SENTS[0]], [SENTS[1]], [SENTS[2]], [SENTS[0]]]
    assert len(aggregate_page_durations(pages, [1.0, 2.0, 3.0])) == 3

@pytest.mark.asyncio
async def test_sentence_tts_failure_degrades(tmp_path, monkeypatch):
    """Review Focus 3：单句 TTS 失败 → 时长并入下一句，继续合成。"""
    from capabilities.video.skills import knowledge_demo as kd
    async def fake_synth(text, output_path, voice):
        if "坏句" in text:
            raise RuntimeError("tts down")
        return None  # 调用方用 ffprobe 实测时长
    monkeypatch.setattr(kd, "_synthesize_sentence", fake_synth)
    durs, notes = await kd.synthesize_sentences(
        ["好句一", "坏句", "好句二"], tmp_path, voice="x")
    assert len(durs) == 3 and durs[1] == 0.0 and notes  # 失败句 0 + 降级标记

def test_skill_registered():
    from app.core.skill_registry import get_skill  # 按 registry 实际取用 API
    assert get_skill("knowledge_demo") is not None

def test_apply_say_at_resolves_t0():
    """say_at=1（第 2 句）句起点 2.0s、页起点 1.0s → 层 t0=1.0；越界 clamp。"""
    from capabilities.video.skills.knowledge_demo import apply_say_at
    layers = [[{"name": "bg", "t0": 0, "dur": 0, "y0": 0, "png": "bg.png"},
               {"name": "chart", "t0": 0.45, "dur": 1.2, "y0": 0, "png": "c.png",
                "type": "wipe-v", "say_at": 1}]]
    starts = [[0.0, 2.0]]          # 页 0：句 0 起点 0.0、句 1 起点 2.0（页内相对）
    durs = [4.0]
    out = apply_say_at(layers, starts, durs)
    assert out[0][1]["t0"] == 2.0  # 句起点即页内相对（页起点已减）
    assert out[0][0]["t0"] == 0    # 无 say_at 层不动
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_knowledge_demo.py -v`
Expected: FAIL — 模块不存在

- [ ] **Step 3: Implement skill 编排**

`knowledge_demo.py`：
- `_synthesize_sentence(text, out_path, voice)`：包 `tts_edge.synthesize`；
  `synthesize_sentences()` 循环逐句调用 + `ffprobe` 实测时长，失败句
  dur=0 并入降级 notes
- `execute()` 流程：resolve_owner → anim_cfg（Task 4）→ ppt_path 存在走
  `import_ppt`（Task 6；images 模式 → LLM 按页图 PyMuPDF 提取文本 + 页序
  分配每页 sentences 数组；slides 模式走原生路径）→ LLM 大纲分页（每页
  sentences 数组 + blocks，复用 `generate_deck_slides` 的 LLM 调用模式扩展
  prompt）→ `synthesize_sentences` → `aggregate_page_durations` →
  页内句起点 offsets → `render_deck_layers_v2` → component 块调
  `render_component_clip` 产出 clip 层，**失败 → 降级该元素为 wipe/enter 层
  并记入降级 notes**（Task 5 异常向上抛，在此接住）→ `apply_say_at` →
  `TalkingHeadOverlaySkill.execute({narration_mode: True, layers_direct,
  page_durations, narration_audio, ...})` → 透传 `_user_id/_workflow_id`
  （同 talking_head_demo 先例）；降级 notes 汇入最终事件

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_knowledge_demo.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/capabilities/video/skills/knowledge_demo.py backend/tests/test_knowledge_demo.py
git commit -m "feat: knowledge_demo skill——脚本→逐句TTS→句时长驱动动画编排"
```

---

### Task 9: 端到端小样 + 全量回归

**Files:**
- Test: `backend/tests/test_knowledge_demo_e2e.py`（新建，集成级）

**Interfaces:**
- Consumes: Task 1-8 全部产物
- Produces: 端到端 smoke 证据——1 页 3 元素（bg + chart-bar wipe-v + metric
  count）+ 4s 伪 TTS → 成片文件存在、时长 ≈ 4s、含音轨

- [ ] **Step 1: Write the e2e test**

```python
"""端到端小样：动画层 + 伪 TTS 音轨 → narration_ready 成片。"""
import struct, subprocess, json
from pathlib import Path
import pytest

@pytest.mark.asyncio
async def test_e2e_one_page_three_elements(tmp_path):
    from capabilities.video.skills.talking_head_overlay import TalkingHeadOverlaySkill
    # 伪 TTS wav（4s 正弦）与三张层 PNG（_make_wav helper 从
    # test_narration_mode.py 复制为本地函数，勿跨测试文件 import）
    # layers_direct: bg(enter) + bar(wipe-v, dur=1.2) + num(count frames_dir)
    ...  # count 帧序列用 ffmpeg 生成 60 帧渐变 PNG
    async for ev in skill.execute({...}):
        events.append(ev)
    final = [e for e in events if e.get("event") == "narration_ready"]
    assert final and Path(final[0]["data"]["final_path"]).is_file()
    # ffprobe 验证时长 3.5-4.5s、含音频流
```

- [ ] **Step 2: Run test to verify it passes**

Run: `python -m pytest tests/test_knowledge_demo_e2e.py -v`
Expected: PASS

- [ ] **Step 3: 全量回归**

Run: `python -m pytest tests/ -v -x`（cwd=backend）
Expected: 全绿（现有 talking_head/deck/overlay 测试无回归）

- [ ] **Step 4: Commit**

```bash
git add backend/tests/test_knowledge_demo_e2e.py
git commit -m "test: knowledge_demo端到端小样——动画层+伪TTS合成验证"
```
