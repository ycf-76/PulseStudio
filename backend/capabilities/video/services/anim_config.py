"""动画四级自定义配置（知识点动态演示，设计文档 how-11）。

四级配置优先级从低到高：L1 节奏预设 preset → L2 类型映射 override
（anim_map）→ L3 元素级参数（随块注入 slides.json，planner 消费）→
L4 会话级自然语言意图（parse_style_hints 词表映射到 L1/L2）。
自定义只到参数/枚举层，不开放代码（设计反目标同源）；解析失败
静默回退默认值，不阻断。
"""

from __future__ import annotations

from typing import Any

# L1 节奏预设 — normal 对齐 deck_orchestrator v1 常量（向后兼容基线）
PRESETS: dict[str, dict[str, float]] = {
    "slow": {"enter_dur": 0.55, "stagger": 0.60, "wipe_dur": 1.8, "count_dur": 2.2},
    "normal": {"enter_dur": 0.30, "stagger": 0.35, "wipe_dur": 1.2, "count_dur": 1.5},
    "fast": {"enter_dur": 0.18, "stagger": 0.22, "wipe_dur": 0.8, "count_dur": 1.0},
}

# L4 词表 — 键 → 映射（命中即应用；全部纯字符串包含匹配，无 LLM）
_PRESET_HINTS = {
    "slow": ("慢", "舒缓", "从容"),
    "fast": ("快", "利落", "紧凑", "节奏快"),
}
_ANIM_MAP_HINTS = {
    ("chart-bar", "wipe-v"): ("自底向上", "向上生长", "从下往上", "柱状图生长"),
    ("chart-bar", "wipe-h"): ("从左到右", "逐根出现"),
    ("chart-line", "wipe-h"): ("从左到右画", "逐段画", "曲线生长"),
    ("metric", "count"): ("数字滚动", "数字增长"),
    ("flow", "step"): ("逐个", "蹦出来", "依次点亮", "逐节点"),
}


def resolve_anim_config(
    preset: str = "normal",
    overrides: dict[str, Any] | None = None,
) -> dict[str, float]:
    """合并 L1 preset + L2/L3 overrides（键级覆盖）。

    未知 preset → 静默回退 normal（解析失败不阻断，how-11）。
    """
    cfg = dict(PRESETS.get(preset) or PRESETS["normal"])
    cfg.update(overrides or {})
    return cfg


def parse_style_hints(text: str) -> dict[str, Any]:
    """L4 自然语言风格意图 → L1/L2 参数映射（纯词表，零 LLM）。

    无法解析 → 返回 {}（调用方静默回退默认值）。
    """
    if not text or not text.strip():
        return {}
    hints: dict[str, Any] = {}
    for preset, words in _PRESET_HINTS.items():
        if any(w in text for w in words):
            hints["preset"] = preset
            break
    anim_map: dict[str, str] = {}
    for (block, anim), words in _ANIM_MAP_HINTS.items():
        if any(w in text for w in words):
            anim_map[block] = anim
    if anim_map:
        hints["anim_map"] = anim_map
    return hints
