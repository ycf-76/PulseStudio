"""whiteboard 场景图校验/布局/时间轴 单测（2026-11-29，Task 1-3）。"""

from capabilities.video.services.canvas_orchestrator import (
    KINDS, layout_stations, parse_scene,
)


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
