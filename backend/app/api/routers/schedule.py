"""内容日历 API：聚合排期条目与已发布记录。

GET /api/schedule?start=YYYY-MM-DD&end=YYYY-MM-DD&platform=xiaohongshu
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_current_user
from app.api.schemas.common import StandardResponse
from app.services.schedule_service import TZ_SH, build_schedule

router = APIRouter(prefix="/api/schedule", tags=["schedule"])


@router.get("")
async def get_schedule(
    start: str | None = Query(None, description="YYYY-MM-DD，默认今天"),
    end: str | None = Query(None, description="YYYY-MM-DD，默认 start+13 天"),
    platform: str | None = Query(None, description="按平台过滤"),
    user_id: str = Depends(get_current_user),
) -> StandardResponse[dict[str, Any]]:
    today = datetime.now(TZ_SH).date()
    try:
        start_date = date.fromisoformat(start) if start else today
        end_date = date.fromisoformat(end) if end else start_date + timedelta(days=13)
    except ValueError as e:
        raise HTTPException(400, "日期格式应为 YYYY-MM-DD") from e
    if end_date < start_date:
        raise HTTPException(400, "end 不能早于 start")
    data = await build_schedule(user_id, start_date, end_date, platform)
    return StandardResponse(data=data)
