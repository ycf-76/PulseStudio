# backend/tests/test_wb_icons.py
import math
import re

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


_D_TOKEN = re.compile(r"[MLCZ]|-?\d+\.?\d*")


def _iter_subpath_endpoints(d: str):
    """解析 d 串，返回每个子路径的 (起点, 终点) 坐标对。"""
    tokens = _D_TOKEN.findall(d)
    subpaths = []
    start = end = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "M":
            if start is not None:
                subpaths.append((start, end))
            start = (float(tokens[i + 1]), float(tokens[i + 2]))
            end = start
            i += 3
        elif tok == "L":
            end = (float(tokens[i + 1]), float(tokens[i + 2]))
            i += 3
        elif tok == "C":
            end = (float(tokens[i + 5]), float(tokens[i + 6]))
            i += 7
        else:  # "Z" 或裸数字：非法 d 串
            raise AssertionError(f"unexpected token {tok!r} in d string")
    if start is not None:
        subpaths.append((start, end))
    return subpaths


def test_no_closed_subpaths_and_gap_at_least_03():
    # 手绘约定：所有子路径不闭合，首尾缺口 >= 0.3（容差防浮点误差）
    for name, d in ICONS.items():
        assert "Z" not in d, f"icon {name!r} 使用了闭合指令 Z"
        for start, end in _iter_subpath_endpoints(d):
            gap = math.dist(start, end)
            assert gap >= 0.3 - 1e-9, (
                f"icon {name!r} 子路径缺口 {gap:.3f} < 0.3 "
                f"(start={start}, end={end})"
            )
