"""Publish work Skill — 对话内把作品/文案发布到内容平台。

包一层 app.services.publish_service.publish_work，让 LLM 能在对话里直接发布
已生成的作品，或按给定标题+正文发布。默认 auto_submit=False（只填写不提交）。
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field

from app.core.skill_base import Skill
from app.core.skill_registry import register
from app.engine.schemas import Permission

logger = logging.getLogger(__name__)


class PublishWorkInput(BaseModel):
    platform: str = Field(
        ...,
        description="目标平台：xiaohongshu/douyin/weibo/wechat_mp/wechat/kuaishou/zhihu/bilibili",
    )
    artifact_id: str = Field("", description="已有创作产物 ID（ca_xxx）；与 title/content 二选一")
    work_id: str = Field("", description="我的空间作品记录 ID（可选）")
    title: str = Field("", description="标题（无 artifact_id/work_id 时必填）")
    content: str = Field("", description="正文（无 artifact_id/work_id 时必填）")
    tags: list[str] = Field(default_factory=list, description="话题标签")
    auto_submit: bool = Field(
        False,
        description="默认 False：只填写不提交；用户明确要求直接发布才传 True",
    )
    topic: str = Field("", description="选题（可选，用于归因）")


@register
class PublishWorkSkill(Skill):
    node_type = "publish"
    name = "publish_work"
    display_name = "发布作品到平台"
    description = (
        "把已生成的作品/产物或给定文案发布到内容平台（小红书/抖音/微博/公众号等）。"
        "默认 auto_submit=false 只填写不提交（需用户确认）；用户明确说直接发布才传 auto_submit=true。"
        "可用 artifact_id 或 work_id 指向已有作品，也可直接传 title+content。"
    )
    trigger_words = ["发布", "发出去", "发布到", "发小红书", "发抖音", "发微博"]
    input_schema = PublishWorkInput
    skill_permissions = (Permission.NET_HTTP_POST,)

    async def execute(self, inputs: dict[str, Any]) -> dict[str, Any]:
        ctx = inputs.get("_context")
        user_id = getattr(ctx, "user_id", None)
        if not user_id:
            return {"ok": False, "error": "缺少用户身份，无法发布"}
        params = PublishWorkInput.model_validate(
            {k: v for k, v in inputs.items() if k in PublishWorkInput.model_fields}
        )
        from app.services import publish_service

        try:
            return await publish_service.publish_work(
                user_id=str(user_id),
                platform=params.platform,
                artifact_id=params.artifact_id or None,
                work_id=params.work_id or None,
                title=params.title,
                content=params.content,
                tags=params.tags,
                auto_submit=params.auto_submit,
                topic=params.topic or params.title or None,
                source="chat",
            )
        except publish_service.PublishError as e:
            return {"ok": False, "error": str(e)}
