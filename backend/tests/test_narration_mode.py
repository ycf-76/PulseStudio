"""narration_mode 分支（Task 7）：给定 slides 层 + 音频 → 合成出带音轨成片。

集成 smoke：真 ffmpeg 合成（层 PNG 由 lavfi 色块生成，音频为正弦 wav），
聚焦 narration 合成链本身（层渲染由 Task 8 注入 layers_direct，渲染层
已有独立测试覆盖）。
"""

import struct
import subprocess
from pathlib import Path

import pytest


def _make_wav(path: Path, seconds: float = 4.0, rate: int = 16000) -> None:
    n = int(rate * seconds)
    with open(path, "wb") as f:
        f.write(b"RIFF")
        f.write(struct.pack("<I", 36 + n * 2))
        f.write(b"WAVE")
        f.write(b"fmt ")
        f.write(struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16))
        f.write(b"data")
        f.write(struct.pack("<I", n * 2))
        f.write(b"".join(struct.pack("<h", int(8000 * (i % 32 < 16) - 4000)) for i in range(n)))


def _make_png(path: Path, color: str = "blue") -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=1920x1080",
            "-frames:v",
            "1",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


@pytest.mark.asyncio
async def test_narration_mode_muxes_audio(tmp_path):
    from capabilities.video.skills.talking_head_overlay import (
        TalkingHeadOverlaySkill,
    )

    layer_png = tmp_path / "l0.png"
    _make_png(layer_png)
    wav = tmp_path / "n.wav"
    _make_wav(wav, 4.0)
    skill = TalkingHeadOverlaySkill()
    events = []
    async for ev in skill.execute(
        {
            "narration_mode": True,
            "narration_audio": str(wav),
            "layers_direct": [
                [
                    {"name": "bg", "t0": 0, "dur": 0, "y0": 0, "png": str(layer_png)},
                    {
                        "name": "chart",
                        "t0": 0.5,
                        "dur": 1.0,
                        "y0": 0,
                        "x": 0,
                        "png": str(layer_png),
                        "type": "wipe-v",
                    },
                ]
            ],
            "page_durations": [4.0],
            "width": 1920,
            "height": 1080,
        }
    ):
        events.append(ev)
    final = [e for e in events if e.get("event") == "narration_ready"]
    assert final, events
    fp = Path(final[0]["data"]["final_path"])
    assert fp.is_file()
    # ffprobe 验证含音频流
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "csv=p=0",
            str(fp),
        ],
        capture_output=True,
        text=True,
    )
    assert "audio" in probe.stdout


@pytest.mark.asyncio
async def test_narration_mode_requires_layers(tmp_path):
    from capabilities.video.skills.talking_head_overlay import (
        TalkingHeadOverlaySkill,
    )

    wav = tmp_path / "n.wav"
    _make_wav(wav, 1.0)
    skill = TalkingHeadOverlaySkill()
    events = []
    async for ev in skill.execute(
        {
            "narration_mode": True,
            "narration_audio": str(wav),
        }
    ):
        events.append(ev)
    assert events and events[0].get("success") is False
