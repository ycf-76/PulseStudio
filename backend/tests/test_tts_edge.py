"""tts_edge 单测（Task 6）——只测签名/透传打桩，不跑真实合成（碰网络）。"""

import inspect
from pathlib import Path

import pytest


def test_synthesize_accepts_pitch():
    from app.agents.prompts.scripts.tts_edge import synthesize

    assert "pitch" in inspect.signature(synthesize).parameters


def test_synthesize_pitch_default_neutral():
    """默认 pitch="+0Hz"（edge-tts 自身中性默认值）→ slides 路径行为不变。"""
    from app.agents.prompts.scripts.tts_edge import synthesize

    params = inspect.signature(synthesize).parameters
    assert params["pitch"].default == "+0Hz"
    assert params["rate"].default == "+0%"
    assert params["volume"].default == "+0%"


@pytest.mark.asyncio
async def test_synthesize_passes_pitch_to_communicate(tmp_path, monkeypatch):
    """pitch 透传 edge_tts.Communicate（打桩，不真合成）。"""
    import app.agents.prompts.scripts.tts_edge as tts_edge

    captured = {}

    class FakeCommunicate:
        def __init__(self, text, voice, **kw):
            captured.update(text=text, voice=voice, **kw)

        async def save(self, out):
            Path(out).write_bytes(b"x")

    monkeypatch.setattr(tts_edge.edge_tts, "Communicate", FakeCommunicate)
    out = await tts_edge.synthesize("你好", tmp_path / "a.mp3", pitch="+12Hz")
    assert out == tmp_path / "a.mp3"
    assert (tmp_path / "a.mp3").is_file()
    assert captured["pitch"] == "+12Hz"
    assert captured["rate"] == "+0%" and captured["volume"] == "+0%"
