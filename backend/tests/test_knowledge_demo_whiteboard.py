"""knowledge_demo whiteboard mode 分支单测（2026-11-29，Task 7）。

Task 8（2026-11-30）：whiteboard 接线——preset→gap/rate 映射提前到 TTS 前、
synthesize_sentences 签名扩展（Task 6 裁定）、gaps.json 驱动静音拼接。
"""

import pytest

from capabilities.video.skills.knowledge_demo import (
    _WB_PROMPT,
    KnowledgeDemoInput,
    KnowledgeDemoSkill,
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
    assert "bulb" in _WB_PROMPT  # 枚举名清单已注入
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
    async for c in skill.execute(
        {
            "topic": "t",
            "mode": "whiteboard",
            "ppt_path": "x.pptx",
            "_user_id": "u",
            "_workflow_id": "w",
        }
    ):
        chunks.append(c)
    assert chunks[-1]["success"] is True and chunks[-1]["mode"] == "slides"
    assert chunks[-1]["degradation"] == ["FAKE", "PPT 导入仅支持 slides 形态，已按 slides 出片"]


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

    async def fake_tts(sentences, out_dir, voice="x", **kw):
        return [1.0] * len(sentences), []

    monkeypatch.setattr(kd, "_resolve_llm", lambda: None)
    monkeypatch.setattr(kd, "synthesize_sentences", fake_tts)
    monkeypatch.setattr(co, "render_canvas_video", boom)
    monkeypatch.setattr(skill, "_execute_slides", fake_slides)

    chunks = []
    async for c in skill.execute(
        {"topic": "测试主题", "mode": "whiteboard", "_user_id": "u", "_workflow_id": "w"}
    ):
        chunks.append(c)
    assert chunks[-1]["success"] is True and chunks[-1]["mode"] == "slides"
    assert chunks[-1]["degradation"][0] == "FAKE_SLIDES"
    assert any("回退 slides" in d and "render boom" in d for d in chunks[-1]["degradation"])
    assert any(c.get("event") == "whiteboard_render_failed" for c in chunks)


# ── Task 8：whiteboard 接线（句间 gap + 语速 + gaps.json 静音拼接）──


def test_synthesize_sentences_signature_extends_rate_pitch():
    """Task 6 裁定：synthesize_sentences 签名扩展 rate/pitch（默认零变化）。"""
    import inspect

    from capabilities.video.skills import knowledge_demo as kd

    p = inspect.signature(kd.synthesize_sentences).parameters
    assert p["rate"].default == "+0%"
    assert p["pitch"].default == "+0Hz"


@pytest.mark.asyncio
async def test_synthesize_sentences_forwards_rate_pitch(tmp_path, monkeypatch):
    """非默认 rate/pitch 在循环内透传 _synthesize_sentence。"""
    from capabilities.video.skills import knowledge_demo as kd

    captured = {}

    async def fake_synth(text, out, voice="zh-CN-XiaoxiaoNeural", rate="+0%", pitch="+0Hz"):
        captured.update(voice=voice, rate=rate, pitch=pitch)
        return out

    async def fake_probe(path):
        return 1.0

    monkeypatch.setattr(kd, "_synthesize_sentence", fake_synth)
    monkeypatch.setattr(kd, "_probe_sentence_duration", fake_probe)
    durs, notes = await kd.synthesize_sentences(
        ["句一", "句二"], tmp_path, "vx", rate="-8%", pitch="+2Hz"
    )
    assert captured == {"voice": "vx", "rate": "-8%", "pitch": "+2Hz"}
    assert durs == [1.0, 1.0] and notes == []


async def _run_whiteboard(
    monkeypatch, preset: str, gaps_payload, wid: str = "w"
) -> tuple[dict, list, dict]:
    """驱动 _execute_whiteboard 全链（打桩 LLM/TTS/渲染/拼接），返回
    (tts_kwargs, concat_parts, final_chunk)。gaps_payload 为 None 时不写
    gaps.json（模拟 v1/旧产物），为 "{}" 时写空文件（全豁免场景）。
    wid 隔离 scope 输出目录（防跨测试 gaps.json 残留）。"""
    import capabilities.video.services.canvas_orchestrator as co
    from capabilities.video.skills import knowledge_demo as kd

    skill = KnowledgeDemoSkill()
    captured: dict = {}
    concat_parts: list = []

    async def fake_tts(sentences, out_dir, voice="zh-CN-XiaoxiaoNeural", **kw):
        captured.update(kw)
        captured["voice"] = voice
        out_dir.mkdir(parents=True, exist_ok=True)
        for i in range(len(sentences)):
            (out_dir / f"n_{i:03d}.mp3").write_bytes(b"ID3fake")
        if gaps_payload is not None:
            (out_dir / "gaps.json").write_text(gaps_payload, encoding="utf-8")
        return [1.0] * len(sentences), []

    async def fake_noop(*a, **k):
        return None

    async def fake_silence(path, seconds, ref):
        assert seconds > 0 and ref.is_file()
        path.write_bytes(b"ID3sil")
        return path

    async def fake_concat(parts, out_path):
        captured["concat_copy_called"] = True

    async def fake_concat_reenc(parts, out_path):
        captured["concat_reenc_called"] = True
        concat_parts.extend(parts)

    monkeypatch.setattr(kd, "_resolve_llm", lambda: None)
    monkeypatch.setattr(kd, "synthesize_sentences", fake_tts)
    monkeypatch.setattr(kd, "_make_silence_mp3", fake_silence)
    monkeypatch.setattr(kd, "_concat_audio", fake_concat)
    monkeypatch.setattr(kd, "_concat_audio_reencoded", fake_concat_reenc)
    monkeypatch.setattr(co, "render_canvas_video", fake_noop)
    monkeypatch.setattr(co, "compose_whiteboard_video", fake_noop)

    chunks = []
    async for c in skill.execute(
        {
            "topic": "测试主题",
            "mode": "whiteboard",
            "preset": preset,
            "_user_id": "u",
            "_workflow_id": wid,
        }
    ):
        chunks.append(c)
    return captured, concat_parts, chunks[-1]


@pytest.mark.asyncio
async def test_whiteboard_concat_uses_reencoded_path(monkeypatch):
    """whiteboard 拼接走重编码路径（音画同步，Review Focus 3）：
    _concat_audio_reencoded 被调、copy 版 _concat_audio 不被调。"""
    captured, _, final = await _run_whiteboard(
        monkeypatch,
        "normal",
        gaps_payload='{"0": 0.35}',
        wid="w-reenc",
    )
    assert final["success"] is True
    assert captured.get("concat_reenc_called") is True
    assert captured.get("concat_copy_called", False) is False


@pytest.mark.asyncio
async def test_concat_audio_reencoded_uses_lame_transcode(tmp_path, monkeypatch):
    """_concat_audio_reencoded：多段 → decode→libmp3lame 重编码（48k，采样
    率/声道取自首段 profile），concat.txt 驱动；单段 → 直接复制（无转码）。"""
    import capabilities.video.skills.smart_cut as sc
    from capabilities.video.skills import knowledge_demo as kd

    a = tmp_path / "n_000.mp3"
    b = tmp_path / "sil_000.mp3"
    a.write_bytes(b"ID3a")
    b.write_bytes(b"ID3b")

    async def fake_profile(ref):
        return 24000, "mono"

    cmds: list[list[str]] = []

    async def fake_ffmpeg(cmd):
        cmds.append(cmd)

    monkeypatch.setattr(sc, "_run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(kd, "_probe_audio_profile", fake_profile)

    out = tmp_path / "narration.mp3"
    await kd._concat_audio_reencoded([a, b], out)
    cmd = cmds[-1]
    assert "-c:a" in cmd and cmd[cmd.index("-c:a") + 1] == "libmp3lame"
    assert cmd[cmd.index("-b:a") + 1] == "48k"
    assert cmd[cmd.index("-ar") + 1] == "24000"
    assert cmd[cmd.index("-ac") + 1] == "1"
    assert "-c" not in cmd or "copy" not in cmd[cmd.index("-i") + 2 :]
    list_file = tmp_path / "concat.txt"
    assert "n_000.mp3" in list_file.read_text(encoding="utf-8")
    assert "sil_000.mp3" in list_file.read_text(encoding="utf-8")

    # 单段：直接复制，不转码
    single = tmp_path / "single.mp3"
    await kd._concat_audio_reencoded([a], single)
    assert single.read_bytes() == b"ID3a"
    assert len(cmds) == 1  # 无新 ffmpeg 调用


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "preset,gap,rate",
    [
        ("slow", 0.5, "-10%"),
        ("normal", 0.35, "-8%"),
        ("fast", 0.2, "-4%"),
    ],
)
async def test_whiteboard_wires_gap_and_rate(monkeypatch, preset, gap, rate):
    """brief Step 1：_execute_whiteboard 调 synthesize_sentences 传
    sentence_gap/rate（preset 解析提到 TTS 前，spec §5.6）。"""
    captured, _, final = await _run_whiteboard(
        monkeypatch,
        preset,
        gaps_payload='{"0": 0.35, "1": 0.35}',
        wid="w-gap",
    )
    assert final["success"] is True and final["mode"] == "whiteboard"
    assert captured["sentence_gap"] == gap
    assert captured["rate"] == rate


@pytest.mark.asyncio
async def test_whiteboard_concat_inserts_silence_by_gaps(monkeypatch):
    """gaps.json 有条目 → 拼接 [n_000, sil, n_001, sil, n_002]
    （fallback 场景 3 句：title 2 句 + summary 1 句）。gaps.json 有条目 →
    静音经 _concat_audio_reencoded 重编码拼接（音画同步）。"""
    _, parts, final = await _run_whiteboard(
        monkeypatch,
        "normal",
        gaps_payload='{"0": 0.35, "1": 0.35}',
        wid="w-sil",
    )
    assert final["success"] is True
    assert [p.name for p in parts] == [
        "n_000.mp3",
        "sil_000.mp3",
        "n_001.mp3",
        "sil_001.mp3",
        "n_002.mp3",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, "{}"])
async def test_whiteboard_concat_without_gaps_is_v1(monkeypatch, payload):
    """gaps.json 缺失/空 → 组装与 v1 一致（无静音插入）；拼接统一走重编码。"""
    _, parts, final = await _run_whiteboard(monkeypatch, "normal", payload, wid="w-v1")
    assert final["success"] is True
    assert [p.name for p in parts] == ["n_000.mp3", "n_001.mp3", "n_002.mp3"]


@pytest.mark.asyncio
async def test_whiteboard_concat_with_broken_gaps_falls_back_to_v1(monkeypatch):
    """终审 Finding 4：gaps.json 损坏（合法 JSON 但形状非 object，dict()
    转 dict 抛 TypeError）→ 静默回退 v1 组装（无静音插入），拼接仍走
    重编码路径成功出片（不 copy、不抛错）。"""
    captured, parts, final = await _run_whiteboard(
        monkeypatch, "normal", gaps_payload="[1,2]", wid="w-bad"
    )
    assert final["success"] is True and final["mode"] == "whiteboard"
    assert [p.name for p in parts] == ["n_000.mp3", "n_001.mp3", "n_002.mp3"]
    assert captured.get("concat_reenc_called") is True
    assert captured.get("concat_copy_called", False) is False
