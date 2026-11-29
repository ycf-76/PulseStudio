"""whiteboard 场景图校验/布局/时间轴 单测（2026-11-29，Task 1-3）。"""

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
