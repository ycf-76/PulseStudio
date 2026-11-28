"""动画组件库兜底（知识点动态演示）— 见 components.py。"""

from capabilities.video.services.anim_components.components import (
    COMPONENTS,
    render_component_clip,
    validate_params,
)

__all__ = ["COMPONENTS", "render_component_clip", "validate_params"]
