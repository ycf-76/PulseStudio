# backend/tests/test_wb_icons.py
from capabilities.video.services.wb_icons import ICONS, resolve_icon

def test_icon_library_size():
    assert len(ICONS) >= 30

def test_resolve_icon_known_and_unknown():
    assert resolve_icon("bulb") is not None
    assert resolve_icon("不存在") is None
    assert resolve_icon("") is None

def test_icon_paths_are_svg_d_strings():
    # d 串冒烟：以 M 开头、含绘图指令、无尖括号（是 path 数据不是元素）
    for d in list(ICONS.values())[:5]:
        assert d.startswith("M") and "<" not in d
