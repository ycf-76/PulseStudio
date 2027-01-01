"""knowledge_demo skill（Task 8）——句时长聚合/say_at 解析/TTS 降级/注册。

对应计划 Task 8；LLM 编排路径由 Task 9 端到端覆盖，此处聚焦纯函数
与可 mock 的 TTS 降级链（Review Focus 3/5）。
"""

from pathlib import Path  # noqa: F401 — fake_synth/断言使用

import pytest

from capabilities.video.skills.knowledge_demo import (
    aggregate_page_durations,
    apply_say_at,
    apply_sentence_gaps,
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
                "name": "chart",
                "t0": 0.45,
                "dur": 1.2,
                "y0": 0,
                "png": "c.png",
                "type": "wipe-v",
                "say_at": 1,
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
        [
            {
                "name": "bar",
                "t0": 0.45,
                "dur": 1.2,
                "y0": 0,
                "png": "b.png",
                "type": "wipe-v",
                "say_at": 1,
            }
        ]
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
    durs, notes = await kd.synthesize_sentences(["好句一", "坏句", "好句二"], tmp_path, voice="x")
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
    slides = [
        {
            "title": "T",
            "bullets": [],
            "blocks": {
                "chart": {"kind": "line", "anim": "component", "data": [{"label": "x", "value": 1}]}
            },
        }
    ]
    layers = [
        [
            {"name": "bg", "t0": 0, "dur": 0, "y0": 0, "png": "bg.png"},
            {"name": "chart", "t0": 0.45, "dur": 1.2, "y0": 0, "x": 0, "type": "component"},
        ]
    ]
    notes = await kd._wire_components(slides, layers, tmp_path, 1920, 1080)
    assert notes
    assert layers[0][1]["type"] != "component"
    assert layers[0][1]["type"] in ("wipe-h", "wipe-v", "enter")


# ── Task 6：TTS pitch/rate 透传 + whiteboard 专属句间 gap ──


def test_apply_sentence_gaps():
    durs = [1.0, 2.0, 3.0]
    assert apply_sentence_gaps(durs, 0.35) == [1.35, 2.35, 3.0]  # 末句豁免
    assert apply_sentence_gaps([1.0, 0.0], 0.35) == [1.35, 0.0]  # 失败句豁免
    assert apply_sentence_gaps(durs, 0) == durs  # slides 路径


def test_apply_sentence_gaps_pure():
    """纯函数：不改入参（brief Step 1 钉死语义 + 无副作用）。"""
    durs = [1.0, 2.0]
    out = apply_sentence_gaps(durs, 0.35)
    assert durs == [1.0, 2.0] and out == [1.35, 2.0]
    assert apply_sentence_gaps([2.0], 0.35) == [2.0]  # 单句 = 末句豁免
    assert apply_sentence_gaps([], 0.35) == []


@pytest.mark.asyncio
async def test_synthesize_sentences_writes_gap(tmp_path, monkeypatch):
    """whiteboard：sentence_gap>0 → 非末句/非失败句 durs 加 gap + gaps.json。"""
    import json

    from capabilities.video.skills import knowledge_demo as kd

    async def fake_synth(text, output_path, voice):
        if "坏句" in text:
            raise RuntimeError("tts down")
        Path(output_path).write_bytes(b"x")

    async def fake_probe(p):
        return 1.0

    monkeypatch.setattr(kd, "_synthesize_sentence", fake_synth)
    monkeypatch.setattr(kd, "_probe_sentence_duration", fake_probe)
    durs, notes = await kd.synthesize_sentences(
        ["句一", "坏句", "句三"], tmp_path, voice="x", sentence_gap=0.35
    )
    assert durs == [1.35, 0.0, 1.0]  # 失败句豁免、末句豁免
    assert notes and "坏句" in notes[0]
    assert json.loads((tmp_path / "gaps.json").read_text(encoding="utf-8")) == {"0": 0.35}


@pytest.mark.asyncio
async def test_slides_untouched_defaults(tmp_path, monkeypatch):
    """Review Focus 2：默认调用不带非默认 rate/pitch；gap=0 不产出 gaps.json。"""
    from capabilities.video.skills import knowledge_demo as kd

    captured = {}

    async def fake_synth(text, output_path, voice, rate="+0%", pitch="+0Hz"):
        captured.update(voice=voice, rate=rate, pitch=pitch)
        Path(output_path).write_bytes(b"x")

    async def fake_probe(p):
        return 1.5

    monkeypatch.setattr(kd, "_synthesize_sentence", fake_synth)
    monkeypatch.setattr(kd, "_probe_sentence_duration", fake_probe)
    durs, notes = await kd.synthesize_sentences(["句子"], tmp_path, voice="x")
    assert captured["rate"] == "+0%" and captured["pitch"] == "+0Hz"
    assert durs == [1.5] and notes == []
    assert not (tmp_path / "gaps.json").exists()


@pytest.mark.asyncio
async def test_synthesize_sentence_passes_rate_pitch(tmp_path, monkeypatch):
    """透传链：_synthesize_sentence 的 rate/pitch 透传 tts_edge.synthesize。"""
    import app.agents.prompts.scripts.tts_edge as tts_edge
    from capabilities.video.skills import knowledge_demo as kd

    captured = {}

    async def fake_synth(**kw):
        captured.update(kw)
        return Path(kw["output_path"])

    monkeypatch.setattr(tts_edge, "synthesize", fake_synth)
    await kd._synthesize_sentence("句", tmp_path / "a.mp3", "x", rate="-8%", pitch="+10Hz")
    assert captured["text"] == "句" and captured["voice"] == "x"
    assert captured["rate"] == "-8%" and captured["pitch"] == "+10Hz"


@pytest.mark.asyncio
async def test_make_silence_mp3_nonpositive_returns_none(tmp_path):
    """seconds<=0 → 返回 None（调用方跳过），不产生文件。"""
    from capabilities.video.skills import knowledge_demo as kd

    out = await kd._make_silence_mp3(tmp_path / "sil.mp3", 0, tmp_path / "ref.mp3")
    assert out is None and not (tmp_path / "sil.mp3").exists()


@pytest.mark.asyncio
async def test_probe_audio_profile_fallback(tmp_path):
    """ref 不可探测 → 回退 (24000, mono)（edge-tts 默认输出规格）。"""
    from capabilities.video.skills import knowledge_demo as kd

    assert await kd._probe_audio_profile(tmp_path / "missing.mp3") == (24000, "mono")


@pytest.mark.asyncio
async def test_make_silence_mp3_aligns_ref(tmp_path):
    """真实 ffmpeg：静音 mp3 采样率/声道对齐 ref（16k≠回退值 24k → 探测生效）。"""
    import asyncio
    import subprocess

    import av

    from capabilities.video.adapters.html_to_video import resolve_ffmpeg
    from capabilities.video.skills import knowledge_demo as kd

    exe = resolve_ffmpeg()
    if not exe:
        pytest.skip("ffmpeg 不可用")
    ref = tmp_path / "ref.mp3"

    def _gen():
        subprocess.run(
            [
                exe,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=16000",
                "-ac",
                "1",
                "-t",
                "0.5",
                str(ref),
            ],
            capture_output=True,
            check=True,
        )

    await asyncio.to_thread(_gen)
    sil = tmp_path / "sil.mp3"
    out = await kd._make_silence_mp3(sil, 0.35, ref)
    assert out == sil and sil.is_file() and sil.stat().st_size > 0
    with av.open(str(sil)) as c:
        a = c.streams.audio[0]
        assert int(a.rate) == 16000
        assert a.layout.name == "mono"
