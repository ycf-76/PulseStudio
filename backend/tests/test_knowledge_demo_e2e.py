"""端到端小样（Task 9）：动画层（bg + wipe-v + count 帧序列）+ 伪 TTS 音轨
→ narration_ready 成片，ffprobe 验证时长与音轨。

覆盖 _build_layers_cmd v2 全部三种动画路径的真 ffmpeg 合成 + mux 链。
"""

import json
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


def _make_frames(frames_dir: Path, seconds: float = 2.0, rate: int = 15) -> None:
    frames_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=1920x1080:rate={rate}:duration={seconds}",
            str(frames_dir / "f_%04d.png"),
        ],
        check=True,
        capture_output=True,
    )


def _probe(fp: Path) -> dict:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(fp),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(r.stdout)


@pytest.mark.asyncio
async def test_e2e_one_page_three_elements(tmp_path):
    from capabilities.video.skills.talking_head_overlay import (
        TalkingHeadOverlaySkill,
    )

    png = tmp_path / "l0.png"
    _make_png(png)
    frames = tmp_path / "num_frames"
    _make_frames(frames, 2.0)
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
                    {"name": "bg", "t0": 0, "dur": 0, "y0": 0, "png": str(png)},
                    {
                        "name": "bar",
                        "t0": 0.5,
                        "dur": 1.2,
                        "y0": 0,
                        "x": 0,
                        "png": str(png),
                        "type": "wipe-v",
                    },
                    {
                        "name": "metric",
                        "t0": 2.0,
                        "dur": 1.5,
                        "y0": 0,
                        "x": 0,
                        "type": "count",
                        "frames_dir": str(frames),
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
    info = _probe(fp)
    streams = [s["codec_type"] for s in info["streams"]]
    assert "video" in streams and "audio" in streams
    dur = float(info["format"]["duration"])
    assert 3.5 <= dur <= 4.5
