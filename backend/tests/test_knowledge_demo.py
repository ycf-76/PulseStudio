"""knowledge_demo skill（Task 8）——句时长聚合/say_at 解析/TTS 降级/注册。

对应计划 Task 8；LLM 编排路径由 Task 9 端到端覆盖，此处聚焦纯函数
与可 mock 的 TTS 降级链（Review Focus 3/5）。
"""

import pytest

from capabilities.video.skills.knowledge_demo import (
    aggregate_page_durations,
    apply_say_at,
)

SENTS = [{"text": "a"}, {"text": "b"}, {"text": "c"}]


def test_aggregates_page_durations():
    pages = [[SENTS[0]], [SENTS[1], SENTS[2]]]
    assert aggregate_page_durations(pages, [1.0, 2.0, 3.0]) == [1.0, 5.0]


def test_pages_sentences_mismatch_clamps():
    """Review Focus 5：页数 > 句数组 → 按 min 对齐不崩。"""
    pages = [[SENTS[0]], [SENTS[1]], [SENTS[2]], [SENTS[0]]]
    assert len(aggregate_page_durations(pages, [1.0, 2.0, 3.0])) == 3


def test_apply_say_at_resolves_t0():
    """say_at=1（第 2 句）句起点 2.0s（页内相对）→ 层 t0=2.0；无 say_at 层不动。"""
    layers = [
        [
            {"name": "bg", "t0": 0, "dur": 0, "y0": 0, "png": "bg.png"},
            {
                "name": "chart", "t0": 0.45, "dur": 1.2, "y0": 0,
                "png": "c.png", "type": "wipe-v", "say_at": 1,
            },
        ]
    ]
    starts = [[0.0, 2.0]]
    durs = [4.0]
    out = apply_say_at(layers, starts, durs)
    assert out[0][1]["t0"] == 2.0
    assert out[0][0]["t0"] == 0


def test_apply_say_at_clamps_short_page():
    """say_at 句起点 3.5 + dur 1.2 > 页 4.0 → clamp 到 2.8 完整入场。"""
    layers = [
        [{"name": "bar", "t0": 0.45, "dur": 1.2, "y0": 0, "png": "b.png",
          "type": "wipe-v", "say_at": 1}]
    ]
    out = apply_say_at(layers, [[0.0, 3.5]], [4.0])
    assert out[0][0]["t0"] == pytest.approx(2.8)


@pytest.mark.asyncio
async def test_sentence_tts_failure_degrades(tmp_path, monkeypatch):
    """Review Focus 3：单句 TTS 失败 → 该句时长 0.0 + 降级标记，继续合成。"""
    from capabilities.video.skills import knowledge_demo as kd

    async def fake_synth(text, output_path, voice):
        if "坏句" in text:
            raise RuntimeError("tts down")
        return None

    monkeypatch.setattr(kd, "_synthesize_sentence", fake_synth)
    monkeypatch.setattr(kd, "_probe_sentence_duration", lambda p: 1.5)
    durs, notes = await kd.synthesize_sentences(
        ["好句一", "坏句", "好句二"], tmp_path, voice="x"
    )
    assert len(durs) == 3
    assert durs[1] == 0.0
    assert notes and "坏句" in notes[0]


def test_skill_registered():
    from app.core.skill_registry import ensure_builtin_skills_registered, get_skill_class_by_name

    ensure_builtin_skills_registered()
    assert get_skill_class_by_name("knowledge_demo") is not None
