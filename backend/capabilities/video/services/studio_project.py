"""Studio 项目态：beat 片段渲染 / 缓存键 / concat 导出 / 快照 / 缩略图。

编辑操作全部零 LLM：beat 片段缓存键 = beat 内容 + 全局 params + 覆盖的
speech 段 + 被引用素材文件 stat 的 hash——改什么重渲什么，其余 beat 直接
复用缓存片段。

工作区扩展布局（studio_workspace 已建目录）：
  beats/beat_<id>.mp4        单 beat 渲染片段（含各自音轨切片）
  beats/beat_<id>.meta.json  {"key": <缓存键>, "rendered_at": <iso>}
  exports/v<N>/final.mp4     正式导出版本（按 timeline.order 流复制 concat）
  exports/v<N>/timeline.snapshot.json  导出时的正式快照

场景渲染路径注入 window.__TIMELINE__（file:// 下 fetch 不可用），预览路径
场景自行 fetch('../analysis/timeline.json')——两条通道见 studio_render /
studio_preview。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from capabilities.video.adapters.html_to_video import resolve_ffmpeg
from capabilities.video.adapters.studio_render import render_scene

# 片段编码音频参数必须全项目统一，concat -c copy 才能流复制无缝
_AUDIO_ARGS = ["-ar", "44100", "-ac", "2"]

# 从 JSON 字符串提取相对引用（../assets/... 等）——截到空白/引号前
_ASSET_REF_RE = re.compile(r"\.\./[^\s\"']+")


def load_source(ws: dict) -> str:
    """读 analysis/source.json 的 video_path（创作期由 video_studio skill 落盘）。"""
    p = Path(ws["analysis"]) / "source.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    video_path = data.get("video_path")
    if not video_path:
        raise RuntimeError(f"analysis/source.json 缺少 video_path：{p}")
    return str(video_path)


def beat_len(tl: dict, beat: dict) -> float:
    return float(beat["t_end"]) - float(beat["t_start"])


def _n_frames(tl: dict, beat: dict) -> int:
    return max(1, math.ceil(beat_len(tl, beat) * float(tl["fps"])))


def _canon_json(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _beat_speech_slice(tl: dict, beat: dict) -> list[dict]:
    """与 beat 时间窗 [t_start,t_end) 有交集的 speech 段（缓存键口径）。"""
    t0 = float(beat["t_start"])
    t1 = float(beat["t_end"])
    out = []
    for seg in tl.get("speech", []):
        if not isinstance(seg, dict):
            continue
        s, e = seg.get("start"), seg.get("end")
        if isinstance(s, (int, float)) and isinstance(e, (int, float)) and s < t1 and e > t0:
            out.append(seg)
    return out


def _asset_stats(ws: dict, blob: str) -> list[list[object]]:
    """blob（JSON 文本）里出现的 ../ 相对引用 → 工作区根 resolve；
    存在的文件记 [rel, size, mtime_ns]（内容变化必改 stat），缺失记缺失标记。
    相对引用的宿主目录是 scene/，故 ../ 即工作区根。"""
    root = Path(ws["scene"]).resolve().parent
    seen: list[list[object]] = []
    for ref in sorted(set(_ASSET_REF_RE.findall(blob))):
        rel = ref[3:]  # 去掉 ../，相对工作区根
        p = (root / rel).resolve()
        try:
            if p.is_file():
                st = p.stat()
                seen.append([rel, st.st_size, st.st_mtime_ns])
            else:
                seen.append([rel, "missing"])
        except OSError:
            seen.append([rel, "missing"])
    return seen


def beat_cache_key(tl: dict, beat: dict, ws: dict) -> str:
    """单 beat 片段缓存键：16 位 hex 前缀即可（哈希碰撞域远大于项目规模）。"""
    payload = {
        "beat": beat,
        "params": tl.get("params"),
        "canvas": tl.get("canvas"),
        "fps": tl.get("fps"),
        "speech": _beat_speech_slice(tl, beat),
    }
    blob = _canon_json(payload)
    h = hashlib.sha256()
    h.update(blob.encode("utf-8"))
    for item in _asset_stats(ws, blob):
        h.update(_canon_json(item).encode("utf-8"))
    return h.hexdigest()[:16]


def _slice_audio(src: str, t_start: float, dur: float, out_path: Path) -> Path:
    """从源音视频切出 [t_start, t_start+dur) 音轨（aac 统一参数，片段可拼接）。

    口播必有音轨；切片失败直接抛（静音兜底留给调用方按需处理）。
    """
    ffmpeg = resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg not available (PATH / imageio-ffmpeg / FFMPEG_PATH)")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-ss",
        f"{t_start:.3f}",
        "-t",
        f"{dur:.3f}",
        "-i",
        str(src),
        "-vn",
        "-c:a",
        "aac",
        *_AUDIO_ARGS,
        str(out_path),
    ]
    with tempfile.TemporaryDirectory() as td:
        log = Path(td) / "ffmpeg.log"
        with open(log, "wb") as f:
            proc = subprocess.run(
                cmd,
                stdout=f,
                stderr=f,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        text = log.read_text(encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"beat 音轨切片失败: {text[-400:]}")
    return out_path


def _silence_audio(dur: float, out_path: Path) -> Path:
    """定长静音（无限 anullsrc 必须配 -t，教训同 studio_render._encode_video）。"""
    ffmpeg = resolve_ffmpeg()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-t",
        f"{dur:.3f}",
        "-i",
        "anullsrc=r=44100:cl=stereo",
        "-c:a",
        "aac",
        *_AUDIO_ARGS,
        str(out_path),
    ]
    subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    return out_path


def render_beat(ws: dict, tl: dict, beat_id: str, force: bool = False) -> Path:
    """渲染/复用单 beat 片段，返回 beats/beat_<id>.mp4。

    force=False 且缓存键一致且片段存在 → 直接返回（改什么重渲什么的另一半）。
    Raises:
        KeyError: beat_id 不存在；RuntimeError: 音源缺失或渲染/切片失败。
    """
    beat = next((b for b in tl["beats"] if b.get("id") == beat_id), None)
    if beat is None:
        raise KeyError(f"beat 不存在：{beat_id}")

    frag_path = Path(ws["beats"]) / f"beat_{beat_id}.mp4"
    meta_path = Path(ws["beats"]) / f"beat_{beat_id}.meta.json"
    key = beat_cache_key(tl, beat, ws)

    if not force and frag_path.is_file() and meta_path.is_file():
        try:
            if json.loads(meta_path.read_text(encoding="utf-8")).get("key") == key:
                return frag_path
        except (json.JSONDecodeError, OSError):
            pass  # meta 损坏按缓存未命中处理

    n_frames = _n_frames(tl, beat)
    dur = n_frames / float(tl["fps"])
    # 音源：优先混音轨（创作期已混好则最准），否则创作期源视频
    mixed = Path(ws["out"]) / "audio_mixed.m4a"
    src_audio = str(mixed) if mixed.is_file() else load_source(ws)
    cache_dir = Path(ws[".cache"])
    audio_slice = cache_dir / f"beat_audio_{beat_id}.m4a"
    try:
        _slice_audio(src_audio, float(beat["t_start"]), dur, audio_slice)
    except RuntimeError:
        _silence_audio(dur, audio_slice)

    frames_dir = cache_dir / "render" / f"beat_{beat_id}"
    render_scene(
        Path(ws["scene"]) / "index.html",
        frames_dir,
        duration=dur,
        fps=int(tl["fps"]),
        width=int(tl["canvas"]["w"]),
        height=int(tl["canvas"]["h"]),
        audio_path=str(audio_slice),
        out_video=frag_path,
        time_offset=float(beat["t_start"]),
        inject=tl,
    )
    meta_path.write_text(
        json.dumps(
            {"key": key, "rendered_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return frag_path
