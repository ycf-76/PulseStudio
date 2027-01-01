"""studio_project：beat 片段渲染 / 缓存键 / concat 导出 / 快照 / 缩略图。"""

import json
import subprocess

from capabilities.video.adapters.html_to_video import resolve_ffmpeg
from capabilities.video.adapters.studio_assets import probe_duration
from capabilities.video.services.studio_workspace import create_workspace, save_timeline


def _make_ws_with_timeline(film_id: str, tmp_path):
    """隔离到 tmp：create_workspace 的输出根重定向，测试跨运行幂等。"""
    import capabilities.video.services.studio_workspace as sw

    sw._STUDIO_ROOT = tmp_path / film_id
    ws = create_workspace(film_id)
    tl = {
        "fps": 8,
        "duration": 2.0,
        "canvas": {"w": 320, "h": 568},
        "params": {"accent": "#ff0000"},
        "speech": [
            {"start": 0.0, "end": 1.0, "text": "第一句", "words": []},
            {"start": 1.0, "end": 2.0, "text": "第二句", "words": []},
        ],
        "beats": [
            {
                "id": "b1",
                "t_start": 0.0,
                "t_end": 1.0,
                "title": "a",
                "visual_task": "x",
                "triggers": [],
            },
            {
                "id": "b2",
                "t_start": 1.0,
                "t_end": 2.0,
                "title": "b",
                "visual_task": "y",
                "triggers": [],
            },
        ],
    }
    save_timeline(ws, tl)
    return ws, tl


def _make_aac_source(path, dur: float = 2.0) -> None:
    subprocess.run(
        [
            resolve_ffmpeg(),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={dur}:size=320x568:rate=8",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={dur}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def _make_scene(ws) -> None:
    (ws["scene"] / "index.html").write_text(
        '<img id="p" style="position:absolute;left:0;top:0;width:10px;height:10px;background:#00f">'
        '<script>window.seekTo=(t)=>{document.getElementById("p").style.left=(t*100)+"px";};'
        "window.seekTo(0);</script>",
        encoding="utf-8",
    )


def test_load_source_reads_source_json(tmp_path):
    from capabilities.video.services.studio_project import load_source

    ws, _ = _make_ws_with_timeline("proj_src1", tmp_path)
    src = ws["inputs"] / "src.mp4"
    _make_aac_source(src)
    (ws["analysis"] / "source.json").write_text(
        json.dumps({"video_path": str(src)}), encoding="utf-8"
    )
    assert load_source(ws) == str(src)


def test_render_beat_fragment_and_cache_key(tmp_path):
    """beat 片段：时长精确（ceil 帧数）；缓存键随 params/speech/素材 stat 变化。"""
    from capabilities.video.services.studio_project import beat_cache_key, render_beat

    ws, tl = _make_ws_with_timeline("proj_beat1", tmp_path)
    _make_scene(ws)
    src = ws["inputs"] / "src.mp4"
    _make_aac_source(src)
    (ws["analysis"] / "source.json").write_text(
        json.dumps({"video_path": str(src)}), encoding="utf-8"
    )

    frag = render_beat(ws, tl, "b1")
    assert frag.is_file() and frag.name == "beat_b1.mp4"
    # 1s beat，fps=8 → ceil(1*8)=8 帧，视频时长 = 8/8 = 1s（seam 帧数精确）
    assert abs(probe_duration(str(frag)) - 8 / 8) < 1 / 8 + 0.05
    meta = json.loads((ws["beats"] / "beat_b1.meta.json").read_text(encoding="utf-8"))
    assert meta["key"] == beat_cache_key(tl, tl["beats"][0], ws)
    # 缓存命中：force=False 直接返回已有片段
    assert render_beat(ws, tl, "b1") == frag

    k0 = beat_cache_key(tl, tl["beats"][0], ws)
    # 改全局 params → key 变
    tl2 = {**tl, "params": {"accent": "#00ff00"}}
    assert beat_cache_key(tl2, tl["beats"][0], ws) != k0
    # 改本 beat 覆盖的 speech → key 变；改另一 beat 的 speech → key 不变
    tl3 = {**tl, "speech": [{**tl["speech"][0], "text": "改了"}, tl["speech"][1]]}
    assert beat_cache_key(tl3, tl["beats"][0], ws) != k0
    tl4 = {**tl, "speech": [tl["speech"][0], {**tl["speech"][1], "text": "改了"}]}
    assert beat_cache_key(tl4, tl["beats"][0], ws) == k0
    # 素材引用：文件内容变化（size/mtime）→ key 变
    (ws["assets"] / "gen").mkdir(parents=True, exist_ok=True)
    img = ws["assets"] / "gen" / "a.png"
    img.write_bytes(b"x")
    beat_a = {**tl["beats"][0], "params": {"pic": "../assets/gen/a.png"}}
    tl5 = {**tl, "beats": [beat_a, tl["beats"][1]]}
    k1 = beat_cache_key(tl5, beat_a, ws)
    img.write_bytes(b"yy")
    assert beat_cache_key(tl5, beat_a, ws) != k1
    # 不存在的相对引用：key 稳定（记缺失标记，不抛异常）
    beat_ghost = {**tl["beats"][0], "params": {"pic": "../assets/gen/ghost.png"}}
    tl6 = {**tl, "beats": [beat_ghost, tl["beats"][1]]}
    assert beat_cache_key(tl6, beat_ghost, ws)
    # 未知 beat id → 报错
    try:
        render_beat(ws, tl, "nope")
        raise AssertionError("should raise")
    except KeyError:
        pass


def _make_fragment(path, color: str, dur: float = 1.0) -> None:
    """编码参数与 render_beat 产物一致的伪片段（免 Chromium 造 concat/导出夹具）。"""
    subprocess.run(
        [
            resolve_ffmpeg(),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color={color}:size=320x568:rate=8:duration={dur}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={dur}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def test_concat_export_thumbs(tmp_path):
    """concat 按 order 流复制；export 版本自增 + 快照落盘；缩略图逐 beat 抽帧。"""
    from capabilities.video.services.studio_project import (
        beat_thumbs,
        concat_beats,
        export_project,
    )

    ws, tl = _make_ws_with_timeline("proj_exp1", tmp_path)
    for bid, color in (("b1", "red"), ("b2", "blue")):
        _make_fragment(ws["beats"] / f"beat_{bid}.mp4", color)
    tl = {**tl, "order": ["b2", "b1"]}
    save_timeline(ws, tl)

    out = concat_beats(ws, tl, ws["exports"] / "tmp.mp4")
    assert out.is_file()
    assert abs(probe_duration(str(out)) - 2.0) < 0.1  # 乱序 concat 生效且总时长 = Σ片段

    exp = export_project(ws, tl)
    assert exp["version"] == 1
    v1 = ws["exports"] / "v1"
    assert (v1 / "final.mp4").is_file()
    snap = json.loads((v1 / "timeline.snapshot.json").read_text(encoding="utf-8"))
    assert snap["order"] == ["b2", "b1"]
    assert export_project(ws, tl)["version"] == 2  # 版本自增

    thumbs = beat_thumbs(ws, tl)
    assert set(thumbs) == {"b1", "b2"} and all(p.is_file() for p in thumbs.values())


def test_concat_missing_fragment_skipped_and_export_empty_raises(tmp_path):
    from capabilities.video.services.studio_project import concat_beats, export_project

    ws, tl = _make_ws_with_timeline("proj_exp2", tmp_path)
    _make_fragment(ws["beats"] / "beat_b1.mp4", "red")
    out = concat_beats(ws, tl, ws["exports"] / "tmp.mp4")  # b2 缺片段 → 跳过
    assert abs(probe_duration(str(out)) - 1.0) < 0.1
    try:
        export_project(ws, {**tl, "beats": []})  # 无任何片段 → 报错
        raise AssertionError("should raise")
    except RuntimeError:
        pass
