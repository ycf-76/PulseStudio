def test_preview_server_serves_scene(tmp_path):
    from capabilities.video.services.studio_preview import StudioPreviewServer

    scene = tmp_path / "scene"
    scene.mkdir()
    (scene / "index.html").write_text("<html><body>hi</body></html>", encoding="utf-8")
    ws = {"scene": scene}
    srv = StudioPreviewServer(ws)
    url = srv.start()
    import urllib.request

    body = urllib.request.urlopen(url + "scene/index.html").read().decode("utf-8")
    assert "hi" in body
    assert srv.url_for("scene/assets/x.png").startswith(url.rstrip("/"))
    srv.stop()


def test_preview_serves_workspace_root(tmp_path):
    """编辑期：预览根改为工作区根，场景页可 fetch ../analysis/timeline.json（G6 零渲染热更）。"""
    from capabilities.video.services.studio_preview import StudioPreviewServer

    scene = tmp_path / "scene"
    scene.mkdir()
    (scene / "index.html").write_text("<html>scene</html>", encoding="utf-8")
    ana = tmp_path / "analysis"
    ana.mkdir()
    (ana / "timeline.json").write_text('{"fps": 30}', encoding="utf-8")
    srv = StudioPreviewServer({"scene": scene})
    base = srv.start()
    import urllib.request

    assert "scene" in urllib.request.urlopen(base + "scene/index.html").read().decode()
    tl = urllib.request.urlopen(base + "analysis/timeline.json").read().decode()
    assert '"fps": 30' in tl
    assert srv.scene_url().endswith("/scene/")
    srv.stop()
