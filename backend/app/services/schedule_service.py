"""内容日历聚合服务：排期条目（TaskItem）+ 已发布记录（PublishedContentPerformance）。

只读聚合，不建表。按 Asia/Shanghai 归日；排期发布产生的 PCP（workflow_id == item.id）
合并回报期条目，不重复成条。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from app.db.models import (
    PublishedContentPerformance,
    TaskItem,
    TaskItemStatus,
    TaskPlan,
    TaskRun,
    TaskRunStatus,
)
from app.db.session import AsyncSessionLocal

TZ_SH = timezone(timedelta(hours=8))


def to_sh(dt: datetime) -> datetime:
    """UTC / naive(按 UTC 解释) → Asia/Shanghai。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(TZ_SH)


def group_by_day(
    entries: list[dict[str, Any]], start_date: date, end_date: date
) -> list[dict[str, Any]]:
    """按条目自带的 date 字段分组到 start_date..end_date 的每一天。"""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        buckets.setdefault(str(entry.get("date") or ""), []).append(entry)
    days: list[dict[str, Any]] = []
    cursor = start_date
    while cursor <= end_date:
        iso = cursor.isoformat()
        items = sorted(
            buckets.get(iso, []),
            key=lambda e: (str(e.get("time") or ""), str(e.get("id") or "")),
        )
        days.append({"date": iso, "items": items})
        cursor += timedelta(days=1)
    return days


async def build_schedule(
    user_id: str, start_date: date, end_date: date, platform: str | None = None
) -> dict[str, Any]:
    start_utc = datetime(
        start_date.year, start_date.month, start_date.day, tzinfo=TZ_SH
    ).astimezone(UTC)
    next_day = end_date + timedelta(days=1)
    end_utc = datetime(next_day.year, next_day.month, next_day.day, tzinfo=TZ_SH).astimezone(UTC)

    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            select(TaskItem, TaskPlan)
            .join(TaskPlan, TaskItem.plan_id == TaskPlan.id)
            .where(
                TaskPlan.user_id == user_id,
                TaskItem.plan_time >= start_utc,
                TaskItem.plan_time < end_utc,
            )
        )
        item_rows = rows.all()
        item_ids = [item.id for item, _plan in item_rows]
        latest_runs: dict[str, TaskRun] = {}
        if item_ids:
            run_rows = await db.scalars(
                select(TaskRun)
                .where(TaskRun.task_item_id.in_(item_ids))
                .order_by(TaskRun.created_at.desc(), TaskRun.id.desc())
            )
            for run in run_rows.all():
                latest_runs.setdefault(run.task_item_id, run)

        scheduled: list[dict[str, Any]] = []
        for item, plan in item_rows:
            resolved = str(
                item.platform or (plan.plan_config or {}).get("platform") or "xiaohongshu"
            )
            if platform and resolved != platform:
                continue
            run = latest_runs.get(item.id)
            detail = dict(run.detail or {}) if run is not None else {}
            publish = detail.get("publish") if isinstance(detail.get("publish"), dict) else {}
            status = (
                "awaiting_confirmation"
                if (run is not None and run.status == TaskRunStatus.AWAITING_CONFIRMATION)
                else item.status.value
            )
            sh_time = to_sh(item.plan_time)
            error = ""
            if item.status == TaskItemStatus.FAILED and isinstance(item.last_error, dict):
                error = str(item.last_error.get("reason") or "")
            scheduled.append(
                {
                    "kind": "scheduled",
                    "id": item.id,
                    "item_id": item.id,
                    "plan_id": plan.id,
                    "platform": resolved,
                    "date": sh_time.date().isoformat(),
                    "time": sh_time.strftime("%H:%M"),
                    "topic": item.topic,
                    "status": status,
                    "artifact_id": str(detail.get("artifact_id") or ""),
                    "url": str(publish.get("url") or ""),
                    "error": error,
                }
            )

        pcp_rows = await db.scalars(
            select(PublishedContentPerformance).where(
                PublishedContentPerformance.user_id == user_id,
                PublishedContentPerformance.published_at.is_not(None),
                PublishedContentPerformance.published_at >= start_utc,
                PublishedContentPerformance.published_at < end_utc,
            )
        )
        pcp_list = pcp_rows.all()

    entry_by_item_id = {e["item_id"]: e for e in scheduled}
    published: list[dict[str, Any]] = []
    for pcp in pcp_list:
        if platform and pcp.platform != platform:
            continue
        if pcp.published_at is None:
            continue
        sh_time = to_sh(pcp.published_at)
        metrics = {
            "likes": int(pcp.collected_likes or 0),
            "collects": int(pcp.collected_collects or 0),
            "comments": int(pcp.collected_comments or 0),
            "shares": int(pcp.collected_shares or 0),
        }
        linked = entry_by_item_id.get(str(pcp.workflow_id or ""))
        if linked is not None and linked["status"] == "published":
            linked.update(metrics)
            if not linked.get("url"):
                linked["url"] = ""
            continue
        published.append(
            {
                "kind": "published",
                "id": pcp.id,
                "platform": pcp.platform,
                "date": sh_time.date().isoformat(),
                "time": sh_time.strftime("%H:%M"),
                "title": pcp.title or pcp.topic or "",
                "published_at": sh_time.isoformat(),
                "url": str(linked.get("url") or "") if linked else "",
                **metrics,
            }
        )

    all_entries = scheduled + published
    days = group_by_day(all_entries, start_date, end_date)
    today_iso = datetime.now(TZ_SH).date().isoformat()
    today = [e for d in days if d["date"] == today_iso for e in d["items"]]
    upcoming = sorted(
        [
            e
            for d in days
            if d["date"] > today_iso
            for e in d["items"]
            if e["kind"] == "scheduled"
        ],
        key=lambda e: (e["date"], e["time"], e["id"]),
    )
    return {"days": days, "today": today, "upcoming": upcoming}
