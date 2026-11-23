"""场景本地预览静态服务（Studio Preview Server）。

职责：把 workspace 的 scene 目录以静态文件方式托管在 127.0.0.1 上，
供 P0 spike 起预览给用户实时看场景画面。
  - 服务只做静态托管；场景页实时预览的播放循环（rAF 调 seekTo）属场景代码职责
  - 仅标准库 http.server/functools/threading，bind 127.0.0.1 不暴露局域网
  - 无风格常量（颜色/字体/动效参数不在此模块）
"""

from __future__ import annotations

import functools
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class StudioPreviewServer:
    """把 workspace 根目录静态托管在 http://127.0.0.1:<port>/ 上。

    编辑期场景按参数化契约 fetch('../analysis/timeline.json') 取字幕/参数/
    素材路径（G6 零渲染热更）——托管根必须是工作区根而非 scene 目录。
    port=0 时由系统分配实际端口，start() 从 server.server_address 读回。
    """

    def __init__(self, ws: dict, port: int = 0):
        if "scene" not in ws:
            raise ValueError("workspace 缺少 scene 键，无法启动预览服务")
        scene = Path(ws["scene"])
        if not scene.is_dir():
            raise ValueError(f"场景目录不存在：{scene}")
        # Windows 中文路径：给 http.server 的 directory 传 str 绝对路径
        self._directory = str(scene.resolve().parent)
        self._port = port
        self._httpd = None
        self._thread = None
        self._base = None

    def start(self) -> str:
        """启动静态服务，返回 http://127.0.0.1:<port>/。"""
        handler = functools.partial(SimpleHTTPRequestHandler, directory=self._directory)
        self._httpd = ThreadingHTTPServer(("127.0.0.1", self._port), handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        self._base = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        return self._base + "/"

    def scene_url(self) -> str:
        """场景首页 URL（托管根为工作区根，场景在 scene/ 子路径下）。"""
        if self._base is None:
            raise RuntimeError("预览服务未启动")
        return self._base + "/scene/"

    def stop(self) -> None:
        """停服务（幂等：未 start 或已 stop 时调用不炸）。"""
        if self._httpd is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
        self._httpd = None
        self._thread = None
        self._base = None

    def url_for(self, rel: str) -> str:
        """把 scene 目录下的相对路径转成预览 URL。"""
        return f"{self._base}/{rel.lstrip('/')}"
