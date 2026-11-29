"""knowledge_demo skill（Task 8）——句时长聚合/say_at 解析/TTS 降级/注册。

对应计划 Task 8；LLM 编排路径由 Task 9 端到端覆盖，此处聚焦纯函数
与可 mock 的 TTS 降级链（Review Focus 3/5）。
"""

import pytest
from pathlib import Path  # noqa: F401 — fake_synth/断言使用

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

    async def fake_probe(p):
        return 1.5

    monkeypatch.setattr(kd, "_probe_sentence_duration", fake_probe)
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


# ── 最终审查修复（C1/I1/I2/C3b）──


@pytest.mark.asyncio
async def test_probe_runs_in_thread_not_loop(tmp_path, monkeypatch):
    """C1：probe 必须跑在线程（asyncio.run 在事件循环内必挂）。"""
    from capabilities.video.skills import knowledge_demo as kd

    async def fake_probe_duration(path):
        """与真实签名一致：async def probe_duration（silence_detect L271）。"""
        return 1.5

    async def fake_synth(text, output_path, voice):
        Path(output_path).write_bytes(b"x")

    monkeypatch.setattr(kd, "_synthesize_sentence", fake_synth)
    monkeypatch.setattr(
        "capabilities.video.adapters.silence_detect.probe_duration",
        fake_probe_duration,
    )
    # 真文件（probe 被 mock，不依赖 ffprobe）
    f = tmp_path / "n_000.mp3"
    f.write_bytes(b"x")
    durs, notes = await kd.synthesize_sentences(["好句"], tmp_path, voice="x")
    assert durs == [1.5], f"durs={durs} notes={notes}"
    assert not notes
    assert Path(f).is_file()


def test_empty_sentences_do_not_drift():
    """I1：空句不消耗句时长下标、不产生起点条目。"""
    from capabilities.video.skills.knowledge_demo import page_sentence_offsets

    pages = [[{"text": "a"}, {"text": ""}, {"text": "b"}]]
    assert aggregate_page_durations(pages, [1.0, 2.0]) == [3.0]
    assert page_sentence_offsets(pages, [1.0, 2.0]) == [[0.0, 1.0]]


def test_pad_page_durations():
    """I2：无句页补默认时长，页数与层数对齐。"""
    from capabilities.video.skills.knowledge_demo import _pad_page_durations

    assert _pad_page_durations([1.0, 2.0], 4, 3.0) == [1.0, 2.0, 3.0, 3.0]
    assert _pad_page_durations([1.0, 2.0, 3.0], 2, 3.0) == [1.0, 2.0]


@pytest.mark.asyncio
async def test_wire_components_failure_falls_back(tmp_path, monkeypatch):
    """C3b：组件渲染失败 → 层回写 wipe-h，不留无 clip 的 component 层。"""
    import capabilities.video.services.anim_components.components as comp
    from capabilities.video.skills import knowledge_demo as kd

    async def boom(*a, **k):
        raise RuntimeError("ffmpeg down")

    monkeypatch.setattr(comp, "render_component_clip", boom)
    slides = [{"title": "T", "bullets": [],
               "blocks": {"chart": {"kind": "line", "anim": "component",
                                     "data": [{"label": "x", "value": 1}]}}}]
    layers = [[
        {"name": "bg", "t0": 0, "dur": 0, "y0": 0, "png": "bg.png"},
        {"name": "chart", "t0": 0.45, "dur": 1.2, "y0": 0, "x": 0,
         "type": "component"},
    ]]
    notes = await kd._wire_components(
        slides, layers, tmp_path, 1920, 1080
    )
    assert notes
    assert layers[0][1]["type"] != "component"
    assert layers[0][1]["type"] in ("wipe-h", "wipe-v", "enter")
