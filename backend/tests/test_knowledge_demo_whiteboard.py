"""knowledge_demo whiteboard mode 分支单测（2026-11-29，Task 7）。"""

import pytest

from capabilities.video.skills.knowledge_demo import (
    KnowledgeDemoInput,
    KnowledgeDemoSkill,
    _WB_PROMPT,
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


def test_wb_prompt_format_safe():
    """注入用 replace（_WB_PROMPT 含字面 JSON 示例，.format 会被花括号炸掉
    —— e2e 实测 KeyError:'"theme"' 教训）。"""
    p = _WB_PROMPT.replace("{content}", "测试内容")
    assert "测试内容" in p and "{content}" not in p
    assert '{"kind": "title"' in p  # LLM 看到的是合法 JSON 示例


def test_wb_prompt_icon_contract():
    from capabilities.video.services.wb_icons import ICONS
    assert '"icon"' in _WB_PROMPT
    assert "bulb" in _WB_PROMPT            # 枚举名清单已注入
    assert "只准用清单内" in _WB_PROMPT


def test_wb_prompt_colloquial_narration():
    assert "口语" in _WB_PROMPT and "完整句" in _WB_PROMPT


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


@pytest.mark.asyncio
async def test_whiteboard_render_failure_falls_back(monkeypatch):
    """设计 §5.5：渲染中途整体失败 → 回退 slides 并记 notes（审查 Important-2）。"""
    import capabilities.video.services.canvas_orchestrator as co
    from capabilities.video.skills import knowledge_demo as kd

    skill = KnowledgeDemoSkill()

    async def fake_slides(parsed, user_id, workflow_id):
        yield {"success": True, "mode": "slides", "degradation": ["FAKE_SLIDES"]}

    async def boom(*a, **k):
        raise RuntimeError("render boom")

    async def fake_tts(sentences, out_dir, voice="x"):
        return [1.0] * len(sentences), []

    monkeypatch.setattr(kd, "_resolve_llm", lambda: None)
    monkeypatch.setattr(kd, "synthesize_sentences", fake_tts)
    monkeypatch.setattr(co, "render_canvas_video", boom)
    monkeypatch.setattr(skill, "_execute_slides", fake_slides)

    chunks = []
    async for c in skill.execute({"topic": "测试主题", "mode": "whiteboard",
                                  "_user_id": "u", "_workflow_id": "w"}):
        chunks.append(c)
    assert chunks[-1]["success"] is True and chunks[-1]["mode"] == "slides"
    assert chunks[-1]["degradation"][0] == "FAKE_SLIDES"
    assert any("回退 slides" in d and "render boom" in d
               for d in chunks[-1]["degradation"])
    assert any(c.get("event") == "whiteboard_render_failed" for c in chunks)
