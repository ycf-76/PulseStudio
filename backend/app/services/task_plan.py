"""任务清单服务（多日定时发布）。

本模块仅保留任务拆解与状态管理，执行降级为标记（不再启动工作流引擎）。

三层模型：
TaskPlan（清单，用户一句话意图）→ TaskItem（逐日子任务）→ TaskRun（单日执行现场）

job 入口 run_task_scan() 由 main.py lifespan 注册（每分钟）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.chat_agent import ChatAgent
from app.config import get_settings
from app.db.models import (
    TaskItem,
    TaskItemStatus,
    TaskPlan,
    TaskPlanStatus,
    TaskRun,
    TaskRunStatus,
)
from app.db.session import AsyncSessionLocal
from app.services import chat_session, publish_service
from app.services.creative_artifact import (
    list_artifacts_for_user,
    load_artifact,
    save_card_draft_artifact,
    to_card_draft,
)
from app.services.notification_bus import notification_bus
from app.services.quality_gate import run_quality_gate

logger = logging.getLogger(__name__)


class GenerationError(RuntimeError):
    """任务清单 generate 模式无头生成失败。"""


class TaskActionError(Exception):
    """确认/重试等条目操作的业务错误（router 映射为 HTTPException）。"""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _build_generation_prompt(item: TaskItem) -> str:
    topic = item.topic or ""
    keyword = item.keyword or ""
    return (
        "请为以下排期选题创作一篇小红书图文笔记并完成卡片草稿：\n"
        f"- 选题：{topic}\n"
        f"- 关键词：{keyword}\n"
        "- 输出要求：标题 + 正文 + 标签 + card_draft（pages 数组，调用现有卡片技能产出）。\n"
        "- 只生成这一条内容，不要发布、不要询问澄清、不要修改其他作品。"
    )


# 后台执行协程强引用池：事件循环对 Task 仅持弱引用，不持强引用可能被 GC 静默回收
_pipeline_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _pipeline_tasks.add(task)
    task.add_done_callback(_pipeline_tasks.discard)


def _quality_issue_messages(report: Any) -> list[str]:
    """从 QualityReport 提取问题摘要（真实模型用 all_issues()，测试替身可能只有 issues）。"""
    issues: list[Any] = []
    all_issues = getattr(report, "all_issues", None)
    if callable(all_issues):
        try:
            issues = list(all_issues() or [])
        except Exception:
            issues = []
    if not issues:
        issues = list(getattr(report, "issues", None) or [])
    msgs: list[str] = []
    for issue in issues:
        if isinstance(issue, dict):
            msg = issue.get("message")
        else:
            msg = getattr(issue, "message", None)
        if msg:
            msgs.append(str(msg))
    return msgs or ["未返回具体问题"]


async def _run_item_pipeline(item_id: str) -> None:
    """后台执行单个已翻转 running 的条目（自开 session；事务由本函数提交）。"""
    try:
        async with AsyncSessionLocal() as db:
            svc = TaskPlanService(db)
            item = await db.get(TaskItem, item_id)
            plan = await db.get(TaskPlan, item.plan_id) if item else None
            if item and plan:
                await svc.execute_running_item(item, plan)
            await db.commit()
    except Exception as e:
        logger.exception(f"[task_plan] pipeline failed item={item_id}: {e}")
        try:
            async with AsyncSessionLocal() as db:
                svc = TaskPlanService(db)
                item = await db.get(TaskItem, item_id)
                plan = await db.get(TaskPlan, item.plan_id) if item else None
                if item and plan and item.status == TaskItemStatus.RUNNING:
                    run = await svc._latest_run(item_id)
                    await svc._fail_item(item, plan, f"执行异常：{e}", run=run)
                    await db.commit()
        except Exception as e2:
            logger.exception(f"[task_plan] pipeline recovery failed item={item_id}: {e2}")


# 上海时区（plan_time 的 HH:MM 按此时区解释）
_TZ_SH = timezone(timedelta(hours=8))

# 每轮最多执行几个到期任务（防积压雪崩）
_SCAN_BATCH_LIMIT = 5

# 过期超过该小时数的条目直接跳过，不补发（防重启后一次性连发积压内容）
_STALE_SKIP_HOURS = 6

_TASK_PIPELINE_DEF_NAME = "定时发布流水线"

_QUALITY_GATE_THRESHOLD = 7.0


def _now() -> datetime:
    return datetime.now(UTC)


# ============================================================================
# 拆解器：用户一句话意图 → 结构化逐日清单
# ============================================================================

_DECOMPOSE_SYSTEM_PROMPT = """你是小红书内容排期助手。把用户的发布意图拆解成逐日清单。

要求：
1. 输出严格 JSON，不要任何其他文字。结构：
{"title": "清单标题", "daily_time": "HH:MM", "total_days": N,
 "items": [{"day_index": 1, "topic": "当天发布主题", "keyword": "搜索关键词"}],
 "warnings": ["需要提醒用户的事项"]}
2. 单词/知识点类清单：每天换不同角度（单词卡/联想记忆/真题例句/易混对比），topic 要具体到当天内容。
3. 禁止编造用户没有给出的条目；用户给了 10 个单词就拆 10 天，每天对应一个。
4. 用户未指定发布时间时 daily_time 用 "09:00"，并在 warnings 里说明。
5. total_days 不超过 60。topic 80 字以内。"""


def _parse_daily_time(value: str | None) -> str:
    """校验 HH:MM，非法回退 09:00。"""
    if not value:
        return "09:00"
    try:
        h, m = value.strip().split(":")
        if 0 <= int(h) <= 23 and 0 <= int(m) <= 59:
            return f"{int(h):02d}:{int(m):02d}"
    except Exception:
        pass
    return "09:00"


def _rule_based_decompose(intent_text: str, daily_time: str) -> dict[str, Any]:
    """dry-run 规则拆解：不调 LLM，按行/分隔符切条目。用于零 token 测试与 LLM 失败降级。"""
    lines = [ln.strip(" \t-•0123456789.、") for ln in intent_text.splitlines()]
    entries = [ln for ln in lines if ln]
    if len(entries) <= 1:
        # 单行内的顿号/逗号/分号列表（中英文均支持）
        single = entries[0] if entries else intent_text.strip()
        normalized = (
            single.replace("；", ";").replace("、", ";").replace("，", ";").replace(",", ";")
        )
        entries = [e.strip() for e in normalized.split(";") if e.strip()]
    warnings: list[str] = []
    if not entries:
        entries = [intent_text.strip()[:80] or "未命名主题"]
        warnings.append("未能从意图中识别出多条目，已按单日任务处理，请手动补充清单")
    items = [
        {"day_index": i + 1, "topic": e[:500], "keyword": e[:200]}
        for i, e in enumerate(entries[:60])
    ]
    return {
        "title": (entries[0][:40] + ("…" if len(entries[0]) > 40 else "")) or "任务清单",
        "daily_time": daily_time,
        "total_days": len(items),
        "items": items,
        "warnings": warnings + ["dry-run 规则拆解结果（未调用 LLM）"],
    }


def _validate_decompose(data: dict[str, Any]) -> list[str]:
    """拆解结果结构性校验，返回错误列表（空 = 合法）。"""
    errors: list[str] = []
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return ["items 为空"]
    if len(items) > 60:
        errors.append("条目数超过 60")
    day_indexes: list[int] = []
    for i, it in enumerate(items):
        di = it.get("day_index")
        topic = str(it.get("topic", "")).strip()
        if not isinstance(di, int) or di < 1:
            errors.append(f"第 {i+1} 条 day_index 非法: {di!r}")
        else:
            day_indexes.append(di)
        if not topic:
            errors.append(f"第 {i+1} 条 topic 为空")
    if day_indexes and sorted(day_indexes) != list(range(1, len(day_indexes) + 1)):
        errors.append("day_index 不连续（必须从 1 开始逐日递增）")
    return errors


async def _call_llm_json(system: str, user: str, timeout: int = 40) -> dict[str, Any] | None:
    """轻量 LLM 调用（OpenAI 兼容协议，同 monitor_agent._classify_with_llm 模式）。

    失败返回 None（调用方降级），不抛异常。
    """
    settings = get_settings()
    api_key = (settings.deepseek_api_key or "").strip()
    base_url = (settings.deepseek_base_url or "https://api.deepseek.com").rstrip("/")
    if not api_key:
        logger.warning("[task_plan] LLM 调用跳过：未配置 deepseek_api_key")
        return None
    payload = {
        "model": settings.deepseek_model_v3 or "deepseek-chat",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.2,
        "max_tokens": 2000,
        "response_format": {"type": "json_object"},
    }
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"]
            return json.loads(text)
    except Exception as e:
        logger.warning(f"[task_plan] LLM 调用失败: {e}")
        return None


async def decompose_intent(
    intent_text: str,
    daily_time: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """把用户意图拆解为逐日清单预览（无副作用，不落库）。

    dry_run=True 时不调 LLM（零 token 测试路径），用规则拆解。
    LLM 失败/校验失败时自动降级规则拆解，并在 warnings 说明。
    """
    dt = _parse_daily_time(daily_time)
    if dry_run:
        return _rule_based_decompose(intent_text, dt)

    result = await _call_llm_json(
        _DECOMPOSE_SYSTEM_PROMPT,
        f"每日发布时间偏好：{dt}\n用户意图：\n{intent_text}",
    )
    if result is not None:
        errors = _validate_decompose(result)
        if not errors:
            result["daily_time"] = _parse_daily_time(result.get("daily_time") or dt)
            return result
        # 校验失败重试一次
        logger.warning(f"[task_plan] 拆解校验失败，重试一次: {errors}")
        result = await _call_llm_json(
            _DECOMPOSE_SYSTEM_PROMPT,
            f"上一次输出未通过校验（错误：{errors}），请修正后重新输出严格 JSON。\n"
            f"每日发布时间偏好：{dt}\n用户意图：\n{intent_text}",
        )
        if result is not None and not _validate_decompose(result):
            result["daily_time"] = _parse_daily_time(result.get("daily_time") or dt)
            return result

    fallback = _rule_based_decompose(intent_text, dt)
    fallback["warnings"] = fallback.get("warnings", []) + [
        "LLM 拆解失败，已降级为规则拆解，请手动核对清单"
    ]
    return fallback


# ============================================================================
# 核心服务
# ============================================================================


class TaskPlanService:
    """任务清单 CRUD + 到期执行 + 挂起处理 + 状态收敛。"""

    def __init__(self, db: AsyncSession):
        self.db = db

    # ---------- 查询 ----------

    async def list_plans(self, user_id: str) -> list[dict[str, Any]]:
        rows = await self.db.scalars(
            select(TaskPlan).where(TaskPlan.user_id == user_id).order_by(TaskPlan.created_at.desc())
        )
        return [self._plan_to_dict(p) for p in rows]

    async def get_plan_detail(self, user_id: str, plan_id: str) -> dict[str, Any] | None:
        plan = await self.db.scalar(
            select(TaskPlan).where(TaskPlan.id == plan_id, TaskPlan.user_id == user_id)
        )
        if not plan:
            return None
        items = await self.db.scalars(
            select(TaskItem).where(TaskItem.plan_id == plan_id).order_by(TaskItem.day_index)
        )
        runs = await self.db.scalars(
            select(TaskRun)
            .where(TaskRun.plan_id == plan_id)
            .order_by(TaskRun.created_at.desc())
            .limit(200)
        )
        run_map: dict[str, dict] = {}
        for r in runs:
            run_map.setdefault(r.task_item_id, self._run_to_dict(r))
        return {
            **self._plan_to_dict(plan),
            "items": [{**self._item_to_dict(it), "latest_run": run_map.get(it.id)} for it in items],
        }

    # ---------- 创建 / 生命周期 ----------

    async def create_plan(
        self,
        user_id: str,
        intent_text: str,
        items: list[dict[str, Any]],
        plan_config: dict[str, Any] | None = None,
        account_id: str | None = None,
        title: str = "",
    ) -> TaskPlan:
        """落库并激活清单（前端已确认过拆解预览）。

        items 为用户编辑后的最终清单：[{day_index, topic, keyword?}]。
        plan_time 按 today + day_index - 1 的 daily_time（Asia/Shanghai）回填。
        """
        config = dict(plan_config or {})
        daily_time = _parse_daily_time(config.get("daily_time"))
        config["daily_time"] = daily_time
        # 默认质量门审核 + 人工确认发布（auto_publish 必须由调用方显式开启）
        config.setdefault("review_mode", "quality_gate")
        config.setdefault("model_settings", {})
        config["model_settings"].setdefault("auto_publish", False)
        config.setdefault("confirm_timeout_min", 30)
        config.setdefault("max_retry", 1)

        plan = TaskPlan(
            user_id=user_id,
            account_id=account_id or None,
            title=(title or intent_text.strip()[:100])[:200],
            intent_text=intent_text,
            status=TaskPlanStatus.ACTIVE,
            plan_config=config,
            total_days=len(items),
        )
        self.db.add(plan)
        await self.db.flush()

        base_date = datetime.now(_TZ_SH).date()
        hh, mm = daily_time.split(":")
        for it in items:
            # 统一按 UTC 落库：SQLite/MySQL DATETIME 会丢 tzinfo，存 UTC 墙上时间后
            # 按 naive=UTC 读取才与 schedule_service / 扫描比较一致（PG timestamptz 不受影响）
            plan_time = (
                datetime(
                    base_date.year,
                    base_date.month,
                    base_date.day,
                    int(hh),
                    int(mm),
                    tzinfo=_TZ_SH,
                )
                + timedelta(days=max(int(it.get("day_index", 1)) - 1, 0))
            ).astimezone(UTC)
            self.db.add(
                TaskItem(
                    plan_id=plan.id,
                    day_index=int(it.get("day_index", 1)),
                    topic=str(it.get("topic", ""))[:500],
                    keyword=(str(it["keyword"])[:200] if it.get("keyword") else None),
                    work_id=(str(it["work_id"])[:64] if it.get("work_id") else None),
                    platform=(str(it["platform"])[:32] if it.get("platform") else None),
                    plan_time=plan_time,
                    status=TaskItemStatus.PENDING,
                )
            )
        await self.db.commit()
        await self.db.refresh(plan)
        logger.info(
            f"[task_plan] plan created: {plan.id}, days={plan.total_days}, "
            f"daily_time={daily_time}, review_mode={config['review_mode']}"
        )
        return plan

    async def pause_plan(self, user_id: str, plan_id: str) -> bool:
        plan = await self.db.scalar(
            select(TaskPlan).where(TaskPlan.id == plan_id, TaskPlan.user_id == user_id)
        )
        if not plan or plan.status != TaskPlanStatus.ACTIVE:
            return False
        plan.status = TaskPlanStatus.PAUSED
        await self.db.commit()
        return True

    async def resume_plan(self, user_id: str, plan_id: str) -> bool:
        plan = await self.db.scalar(
            select(TaskPlan).where(TaskPlan.id == plan_id, TaskPlan.user_id == user_id)
        )
        if not plan or plan.status != TaskPlanStatus.PAUSED:
            return False
        plan.status = TaskPlanStatus.ACTIVE
        await self.db.commit()
        return True

    async def cancel_plan(self, user_id: str, plan_id: str) -> bool:
        """取消清单：pending 条目全部置 cancelled，running 条目保持（执行中不动）。"""
        plan = await self.db.scalar(
            select(TaskPlan).where(TaskPlan.id == plan_id, TaskPlan.user_id == user_id)
        )
        if not plan or plan.status in (TaskPlanStatus.CANCELLED, TaskPlanStatus.COMPLETED):
            return False
        plan.status = TaskPlanStatus.CANCELLED
        await self.db.execute(
            sa_update(TaskItem)
            .where(TaskItem.plan_id == plan_id, TaskItem.status == TaskItemStatus.PENDING)
            .values(status=TaskItemStatus.CANCELLED)
        )
        await self.db.commit()
        return True

    # ---------- 到期执行 ----------

    async def scan_and_execute(self) -> dict[str, int]:
        """捞到期条目：原子翻转 pending→running 并建 TaskRun，派发后台执行协程。

        返回 {"executed": 派发数, "failed": 0, "skipped": 过期跳过数}。
        长耗时执行在 _run_item_pipeline 里自开 session，不占用本次扫描会话。
        """
        result = {"executed": 0, "failed": 0, "skipped": 0}
        now = _now()
        stale_before = now - timedelta(hours=_STALE_SKIP_HOURS)
        # 只扫 active plan 下到期 pending 条目
        rows = await self.db.execute(
            select(TaskItem, TaskPlan)
            .join(TaskPlan, TaskItem.plan_id == TaskPlan.id)
            .where(
                TaskItem.status == TaskItemStatus.PENDING,
                TaskItem.plan_time <= now,
                TaskPlan.status == TaskPlanStatus.ACTIVE,
            )
            .order_by(TaskItem.plan_time)
            .limit(_SCAN_BATCH_LIMIT)
        )
        dispatched: list[str] = []
        for item, plan in rows.all():
            # SQLite/MySQL 可能返回 naive datetime：统一按 UTC 比较，避免 naive/aware 混用
            plan_time = item.plan_time
            if plan_time.tzinfo is None:
                plan_time = plan_time.replace(tzinfo=UTC)
            # 积压过期条目直接跳过，避免停机恢复后一次性连发历史内容
            if plan_time < stale_before:
                flip = await self.db.execute(
                    sa_update(TaskItem)
                    .where(
                        TaskItem.id == item.id,
                        TaskItem.status == TaskItemStatus.PENDING,
                    )
                    .values(status=TaskItemStatus.SKIPPED)
                )
                if flip.rowcount == 1:
                    logger.warning(
                        f"[task_plan] stale item skipped: plan={plan.id} "
                        f"day={item.day_index} plan_time={item.plan_time.isoformat()} "
                        f"(超过 {_STALE_SKIP_HOURS}h 未执行)"
                    )
                    result["skipped"] += 1
                continue

            flip = await self.db.execute(
                sa_update(TaskItem)
                .where(TaskItem.id == item.id, TaskItem.status == TaskItemStatus.PENDING)
                .values(status=TaskItemStatus.RUNNING, workflow_id=item.id)
            )
            if flip.rowcount == 1:
                self.db.add(
                    TaskRun(
                        task_item_id=item.id,
                        plan_id=plan.id,
                        workflow_id=item.id,
                        status=TaskRunStatus.RUNNING,
                    )
                )
                dispatched.append(item.id)

        if dispatched or result["skipped"]:
            await self.db.commit()
        for iid in dispatched:
            _spawn(_run_item_pipeline(iid))
        result["executed"] = len(dispatched)
        return result

    # ---------- 单条执行流水线 ----------

    @staticmethod
    def _resolve_platform(item: TaskItem, plan: TaskPlan) -> str:
        return str(item.platform or (plan.plan_config or {}).get("platform") or "xiaohongshu")

    @staticmethod
    def _review_mode(plan: TaskPlan) -> str:
        mode = str((plan.plan_config or {}).get("review_mode") or "quality_gate")
        return mode if mode in ("quality_gate", "auto", "manual") else "quality_gate"

    @staticmethod
    def _auto_publish_enabled(plan: TaskPlan) -> bool:
        ms = (plan.plan_config or {}).get("model_settings") or {}
        return ms.get("auto_publish") is True

    async def _latest_run(self, item_id: str) -> TaskRun | None:
        return await self.db.scalar(
            select(TaskRun)
            .where(TaskRun.task_item_id == item_id)
            .order_by(TaskRun.created_at.desc())
            .limit(1)
        )

    async def execute_running_item(self, item: TaskItem, plan: TaskPlan) -> bool:
        """执行一个已翻转为 running 的到期条目（work / generate 两路来源）。

        分段提交：长耗时外部调用（LLM 生成、浏览器发布）前先 commit 释放 SQLite 写锁；
        每个终态分支结束前 commit，保证回写不丢。
        """
        run = await self._latest_run(item.id)
        if run is None:
            run = TaskRun(
                task_item_id=item.id,
                plan_id=plan.id,
                workflow_id=item.id,
                status=TaskRunStatus.RUNNING,
            )
            self.db.add(run)
            await self.db.flush()

        platform = self._resolve_platform(item, plan)
        artifact = None
        video_path: str | None = None
        card_draft: dict[str, Any] | None = None

        if item.work_id:
            # ① work 模式：先解析已有作品（抖音 CLI 预检需要 video_path）
            try:
                artifact, pcp = await publish_service._load_work(plan.user_id, item.work_id)
            except publish_service.PublishContentError as e:
                await self._fail_item(item, plan, str(e), run=run)
                await self.db.commit()
                return False
            if artifact is not None:
                artifact_id = artifact.artifact_id
                draft = publish_service.derive_draft_from_artifact(artifact)
                card_draft = to_card_draft(artifact)
            else:
                artifact_id = ""
                draft = publish_service.derive_draft_from_pcp(pcp)
                card_draft = pcp.card_draft if isinstance(pcp.card_draft, dict) else {}
                video_path = pcp.local_video_path or None
            detail = dict(run.detail or {})
            detail["artifact_id"] = artifact_id
            detail["draft"] = draft
            run.detail = detail
            await self.db.commit()

            ok, msg = await publish_service.check_publish_login_state(
                platform, video_path=video_path
            )
            if not ok:
                await self._fail_item(item, plan, msg, run=run, pause_plan=True, no_retry=True)
                await self.db.commit()
                return False
        else:
            # ② generate 模式：先预检登录态（缺登录立即失败暂停，不烧生成 token）
            ok, msg = await publish_service.check_publish_login_state(platform, video_path=None)
            if not ok:
                await self._fail_item(item, plan, msg, run=run, pause_plan=True, no_retry=True)
                await self.db.commit()
                return False
            try:
                artifact_id, draft = await self._generate_content(item, plan, run)
            except GenerationError as e:
                await self._fail_item(item, plan, str(e), run=run)
                await self.db.commit()
                return False
            run.detail = {**(run.detail or {}), "artifact_id": artifact_id, "draft": draft}
            artifact = load_artifact(artifact_id) if artifact_id else None
            card_draft = to_card_draft(artifact) if artifact is not None else dict(draft or {})
            await self.db.commit()

        # ③ 确定性质量门
        if self._review_mode(plan) != "auto":
            has_pages = bool(isinstance(card_draft, dict) and card_draft.get("pages"))
            if not has_pages and item.work_id and not artifact_id:
                # PCP 采集作品通常没有 card_draft：质量门只检查卡片结构，无卡可检 → 跳过
                detail = dict(run.detail or {})
                detail["quality"] = {"skipped": True, "reason": "无 card_draft，跳过卡片质量门"}
                run.detail = detail
                await self.db.commit()
            else:
                report = run_quality_gate(card_draft or {})
                detail = dict(run.detail or {})
                try:
                    detail["quality"] = report.model_dump()
                except Exception:
                    detail["quality"] = {"passed": bool(getattr(report, "passed", False))}
                run.detail = detail
                if not getattr(report, "passed", False):
                    issues = "；".join(_quality_issue_messages(report))
                    await self._fail_item(item, plan, f"质量门未通过：{issues}"[:200], run=run)
                    await self.db.commit()
                    return False
                await self.db.commit()

        # ④ 发布决策
        want_auto = (
            self._auto_publish_enabled(plan)
            and self._review_mode(plan) != "manual"
            and bool(get_settings().automation_enabled)
        )
        if not want_auto:
            detail = dict(run.detail or {})
            detail["awaiting_since"] = datetime.now(UTC).isoformat()
            run.detail = detail
            run.status = TaskRunStatus.AWAITING_CONFIRMATION
            self.db.add(run)
            await self.db.commit()  # 先落库再通知（通知失败不回滚状态）
            await self._notify_feishu_or_fallback(
                plan,
                f"排期待确认（Day {item.day_index}）",
                f"「{plan.title}」Day {item.day_index} 已生成草稿，请到内容日历确认发布：{item.topic}",
            )
            await notification_bus.publish(
                "task_plan_event",
                {
                    "kind": "awaiting_confirmation",
                    "plan_id": plan.id,
                    "item_id": item.id,
                    "topic": item.topic,
                },
                user_id=plan.user_id,
            )
            return True

        # ⑤ 自动发布 + 回写（发布前无未提交事务，避免长事务占用 SQLite 写锁）
        result = await self._publish_for_item(
            item, plan, run, artifact_id=artifact_id, draft=draft, auto_submit=True
        )
        detail = dict(run.detail or {})
        detail["publish"] = result
        run.detail = detail
        if result.get("status") == "submitted":
            item.status = TaskItemStatus.PUBLISHED
            plan.published_days += 1
            run.status = TaskRunStatus.SUCCEEDED
            run.finished_at = _now()
            self.db.add(item)
            self.db.add(plan)
            self.db.add(run)
            await self._maybe_complete_plan(plan)
            await self.db.commit()
            return True

        await self._fail_item(
            item,
            plan,
            f"发布失败：{result.get('message') or result.get('status') or '未知原因'}",
            run=run,
        )
        await self.db.commit()
        return False

    async def _publish_for_item(
        self,
        item: TaskItem,
        plan: TaskPlan,
        run: TaskRun,
        *,
        artifact_id: str,
        draft: dict[str, Any],
        auto_submit: bool,
    ) -> dict[str, Any]:
        """调统一发布服务；按（条目, 平台）幂等：该 run 已有同平台 submitted 回执则直接返回。"""
        platform = self._resolve_platform(item, plan)
        detail = run.detail or {}
        prev = detail.get("publish")
        if (
            isinstance(prev, dict)
            and prev.get("status") == "submitted"
            and prev.get("platform") == platform
        ):
            return prev
        try:
            res = await publish_service.publish_work(
                user_id=plan.user_id,
                platform=platform,
                artifact_id=artifact_id or None,
                work_id=item.work_id or None,
                title=draft.get("title") or item.topic,
                content=draft.get("content") or "",
                tags=draft.get("tags") or [],
                auto_submit=auto_submit,
                account_id=plan.account_id,
                workflow_id=item.id,
                topic=item.topic,
                source="task_plan",
            )
            return res if isinstance(res, dict) else {"status": "failed", "message": "发布返回异常"}
        except publish_service.AutomationDisabledError as e:
            return {
                "ok": False,
                "platform": platform,
                "status": "awaiting_manual",
                "message": str(e),
                "url": "",
                "note_id": "",
                "screenshot_base64": "",
            }
        except Exception as e:  # noqa: BLE001 - 发布异常统一转失败回执
            logger.exception(f"[task_plan] publish failed item={item.id}: {e}")
            return {
                "ok": False,
                "platform": platform,
                "status": "failed",
                "message": str(e),
                "url": "",
                "note_id": "",
                "screenshot_base64": "",
            }

    async def _generate_content(
        self, item: TaskItem, plan: TaskPlan, run: TaskRun
    ) -> tuple[str, dict[str, Any]]:
        """到期无头生成内容（generate 模式）。返回 (artifact_id, draft)。"""
        try:
            await chat_session.ensure_session(
                session_id=item.id,
                user_id=plan.user_id,
                title=f"[排期] {(item.topic or '')[:40]}",
            )
        except Exception as e:  # noqa: BLE001 - 会话落库失败不阻断生成
            logger.warning(f"[task_plan] ensure_session failed: {e}")

        cfg = plan.plan_config or {}
        timeout = float(cfg.get("generation_timeout_sec") or 300)
        prompt = _build_generation_prompt(item)
        try:
            agent = ChatAgent()
            result = await asyncio.wait_for(
                agent.process(
                    message=prompt,
                    session_id=item.id,
                    user_id=plan.user_id,
                    account_id=plan.account_id or "",
                    workflow_id=item.id,
                    creation_type=cfg.get("creation_type") or "image_text",
                    auto_approve=True,
                    extra_system_prompt=(
                        "你正在执行任务清单的定时生成：只产出这一条内容的卡片草稿，不要发布、不要提问。"
                    ),
                ),
                timeout=timeout,
            )
        except Exception as e:  # 包含 TimeoutError
            raise GenerationError(f"生成失败：{e}") from e

        run.detail = {
            **(run.detail or {}),
            "generation": {"status": getattr(result, "status", "unknown"), "session_id": item.id},
        }
        if result.status != "agent_output":
            msg = f"生成未完成（{result.status}）：{(result.message or '')[:120]}"
            await self._write_generation_messages(item, prompt, result.message or msg, None)
            raise GenerationError(msg)

        output_data = result.output.output if result.output else {}
        if not isinstance(output_data, dict):
            output_data = {}

        artifact_id = ""
        try:
            found = await list_artifacts_for_user(plan.user_id, limit=1, session_id=item.id)
            if found:
                artifact_id = str(found[0].get("artifact_id") or "")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[task_plan] list artifacts failed: {e}")
        if not artifact_id and isinstance(output_data.get("card_draft"), dict):
            try:
                artifact_id = await save_card_draft_artifact(
                    user_id=plan.user_id,
                    card_draft=output_data["card_draft"],
                    session_id=item.id,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[task_plan] save card draft artifact failed: {e}")
        if not artifact_id:
            await self._write_generation_messages(
                item, prompt, result.message or "未产出草稿", None
            )
            raise GenerationError("生成未产出卡片草稿")

        artifact = load_artifact(artifact_id)
        draft = publish_service.derive_draft_from_artifact(artifact) if artifact is not None else {}
        await self._write_generation_messages(
            item,
            prompt,
            result.message or (output_data.get("summary") or "已生成草稿"),
            output_data.pop("_world_state_snapshot", None),
        )
        return artifact_id, draft

    async def _write_generation_messages(
        self, item: TaskItem, prompt: str, reply: str, creative_state: dict | None
    ) -> None:
        """把无头生成的 user 指令与 assistant 结果写入 ChatSession（失败只记日志）。"""
        try:
            await chat_session.add_message(item.id, "user", prompt)
            await chat_session.add_message(
                item.id,
                "assistant",
                reply or "已生成草稿",
                agent_meta={"source": "task_plan", "workflow_status": "completed"},
                creative_state=creative_state,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[task_plan] write generation messages failed: {e}")

    # ---------- 运行状态收敛 ----------

    async def sync_running_runs(self) -> dict[str, int]:
        """把已终态条目对应的 running run 收敛到终态（避免悬挂）。"""
        result = {"published": 0, "failed": 0, "unchanged": 0}
        runs = (
            await self.db.scalars(select(TaskRun).where(TaskRun.status == TaskRunStatus.RUNNING))
        ).all()
        now = _now()
        for run in runs:
            item = await self.db.get(TaskItem, run.task_item_id)
            if item is None:
                continue
            if item.status == TaskItemStatus.PUBLISHED:
                run.status = TaskRunStatus.SUCCEEDED
                run.finished_at = now
                result["published"] += 1
            elif item.status == TaskItemStatus.FAILED:
                run.status = TaskRunStatus.FAILED
                run.finished_at = now
                result["failed"] += 1
            elif item.status in (TaskItemStatus.SKIPPED, TaskItemStatus.CANCELLED):
                run.status = TaskRunStatus.SKIPPED
                run.finished_at = now
                result["failed"] += 1
            else:
                result["unchanged"] += 1
        if result["published"] or result["failed"]:
            await self.db.commit()
        return result

    async def _maybe_complete_plan(self, plan: TaskPlan) -> None:
        """所有条目终态后置 completed。"""
        pending_cnt = await self.db.scalar(
            select(TaskItem.id)
            .where(
                TaskItem.plan_id == plan.id,
                TaskItem.status.in_(
                    [
                        TaskItemStatus.PENDING,
                        TaskItemStatus.RUNNING,
                    ]
                ),
            )
            .limit(1)
        )
        if not pending_cnt:
            plan.status = TaskPlanStatus.COMPLETED

    async def _fail_item(
        self,
        item: TaskItem,
        plan: TaskPlan,
        reason: str,
        run: TaskRun | None = None,
        pause_plan: bool = False,
        no_retry: bool = False,
    ) -> None:
        """失败处理：当日重试一次（30 分钟后重扫），超限置 failed 并通知。

        no_retry=True 时跳过重试直接失败（账号/登录态缺失、重启中断等重试不会自愈的场景）。
        连续 2 日失败或显式要求 → plan 自动暂停 + 通知（防持续烧 token）。
        """
        config = plan.plan_config or {}
        max_retry = int(config.get("max_retry", 1))
        if not no_retry and item.retry_count < max_retry:
            # 回置 pending，30 分钟后重扫；本次 run 记为失败（否则悬挂的 run 会被反复收敛/超时扫到）
            item.retry_count += 1
            item.status = TaskItemStatus.PENDING
            item.plan_time = _now() + timedelta(minutes=30)
            item.last_error = {"reason": reason[:500], "at": _now().isoformat()}
            if run is not None:
                run.status = TaskRunStatus.FAILED
                run.failure_reason = reason[:500]
                run.finished_at = _now()
            logger.warning(
                f"[task_plan] item retry {item.retry_count}/{max_retry}: "
                f"plan={plan.id} day={item.day_index} reason={reason[:120]}"
            )
            return

        item.status = TaskItemStatus.FAILED
        item.last_error = {"reason": reason[:500], "at": _now().isoformat()}
        plan.failed_days += 1
        if run:
            run.status = TaskRunStatus.FAILED
            run.failure_reason = reason[:500]
            run.finished_at = _now()

        should_pause = pause_plan or plan.failed_days >= 2
        if should_pause and plan.status == TaskPlanStatus.ACTIVE:
            plan.status = TaskPlanStatus.PAUSED
        await self._notify_feishu_or_fallback(
            plan,
            f"定时任务失败（Day {item.day_index}）",
            f"清单「{plan.title}」Day {item.day_index} 执行失败：{reason[:300]}\n"
            + ("连续失败已达 2 天，清单已自动暂停。" if should_pause else "将在下个周期重试。"),
        )
        logger.error(
            f"[task_plan] item failed: plan={plan.id} day={item.day_index} reason={reason[:200]}"
        )

    # ---------- 挂起工作流处理（审核三档 + 服务端渲染） ----------

    async def handle_paused_workflows(self) -> dict[str, int]:
        """paused workflow handling is now a no-op (no workflow engine)."""
        return {"auto_passed": 0, "rendered": 0, "card_sent": 0, "timeout": 0, "unchanged": 0}

    async def handle_card_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        """card action handling is now a no-op (no workflow engine)."""
        return {"success": False, "message": "workflow engine not available in this project"}

    async def _send_confirm_card(
        self, run: TaskRun, plan: TaskPlan, node: str, state_values: dict
    ) -> bool:
        """发飞书确认卡片（三按钮：确认发布/打回重做/跳过本条）。

        卡片回调（card.action.trigger）在 api/routers/feishu_bot.py 处理。
        未配置飞书或发送失败返回 False（调用方降级处理）。
        """
        settings = get_settings()
        if not (settings.feishu_app_id and settings.feishu_app_secret):
            return False
        open_id = (plan.plan_config or {}).get("feishu_open_id")
        if not open_id:
            return False
        try:
            from capabilities.messaging.adapters.feishu import FeishuClient
            from capabilities.rpa.feishu_agent_bridge import BlockKitBuilder

            node_outputs = state_values.get("node_outputs") or {}
            copy_out = node_outputs.get("copywrite") or {}
            item = await self.db.get(TaskItem, run.task_item_id)
            day_index = item.day_index if item else 0
            card = BlockKitBuilder.task_confirm_card(
                plan_title=plan.title,
                day_index=day_index,
                node=node,
                title=str(copy_out.get("title") or plan.title)[:50],
                content_preview=str(copy_out.get("content") or "")[:150],
                value={
                    "biz": "task_plan",
                    "workflow_id": run.workflow_id or "",
                    "task_item_id": run.task_item_id,
                    "plan_id": plan.id,
                },
            )
            client = FeishuClient(
                app_id=settings.feishu_app_id,
                app_secret=settings.feishu_app_secret,
            )
            await client.send_card(open_id, card, receive_id_type="open_id")
            return True
        except Exception as e:
            logger.warning(f"[task_plan] send confirm card failed: {e}")
            return False

    async def _notify_feishu_or_fallback(self, plan: TaskPlan, title: str, message: str) -> None:
        """飞书文本通知，不可达时降级站内 SSE 通知。"""
        settings = get_settings()
        open_id = (plan.plan_config or {}).get("feishu_open_id")
        if settings.feishu_app_id and settings.feishu_app_secret and open_id:
            try:
                from capabilities.messaging.adapters.feishu import FeishuClient

                client = FeishuClient(
                    app_id=settings.feishu_app_id,
                    app_secret=settings.feishu_app_secret,
                )
                await client.send_text(
                    open_id, f"【{title}】\n{message}", receive_id_type="open_id"
                )
                return
            except Exception as e:
                logger.warning(f"[task_plan] feishu notify failed, fallback to SSE: {e}")
        await notification_bus.publish(
            "task_plan_event",
            {"plan_id": plan.id, "title": title, "message": message},
            user_id=plan.user_id,
        )

    # ---------- 重启恢复 ----------

    async def recover_orphans(self, min_age_minutes: int = 45) -> dict[str, int]:
        """孤儿回收：把 running 且创建超过 min_age_minutes 仍未收敛的条目按失败策略处理。

        启动恢复（recover_on_startup）传 min_age_minutes=0（进程内没有正在执行的协程，
        任何 RUNNING run 都必然是上次遗留）；扫描周期兜底用默认 45 分钟。
        """
        result = {"converged": 0, "requeued": 0}
        cutoff = _now() - timedelta(minutes=max(min_age_minutes, 0))
        runs = (
            await self.db.scalars(select(TaskRun).where(TaskRun.status == TaskRunStatus.RUNNING))
        ).all()
        for run in runs:
            created = run.created_at
            if created is None:
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if created >= cutoff:
                continue
            item = await self.db.get(TaskItem, run.task_item_id)
            plan = await self.db.get(TaskPlan, run.plan_id)
            if not item or not plan or item.status != TaskItemStatus.RUNNING:
                continue
            await self._fail_item(item, plan, "进程重启，执行中断", run=run)
            result["converged"] += 1
            if item.status == TaskItemStatus.PENDING:
                result["requeued"] += 1
        if result["converged"]:
            await self.db.commit()
        return result

    # ---------- 条目确认 / 重试 ----------

    async def _item_detail(self, item: TaskItem) -> dict[str, Any]:
        run = await self._latest_run(item.id)
        return {
            **self._item_to_dict(item),
            "latest_run": self._run_to_dict(run) if run else None,
        }

    async def _load_item_for_user(
        self, user_id: str, plan_id: str, item_id: str
    ) -> tuple[TaskPlan, TaskItem]:
        plan = await self.db.get(TaskPlan, plan_id)
        if plan is None or plan.user_id != user_id:
            raise TaskActionError(404, "清单不存在")
        item = await self.db.get(TaskItem, item_id)
        if item is None or item.plan_id != plan_id:
            raise TaskActionError(404, "条目不存在")
        return plan, item

    async def confirm_item(
        self, user_id: str, plan_id: str, item_id: str, action: str
    ) -> dict[str, Any]:
        """处理待确认条目的 approve / reject / skip。"""
        if action not in ("approve", "reject", "skip"):
            raise TaskActionError(400, "action 必须是 approve/reject/skip")
        plan, item = await self._load_item_for_user(user_id, plan_id, item_id)
        run = await self._latest_run(item.id)
        now = _now()
        now_iso = now.isoformat()

        if action == "approve":
            if run is None:
                raise TaskActionError(409, "当前条目不在待确认状态")
            detail = dict(run.detail or {})
            prev = detail.get("publish")
            # 幂等：已成功发布过的条目直接返回（即使 run 已是 succeeded）
            if isinstance(prev, dict) and prev.get("status") == "submitted":
                return await self._item_detail(item)
            if run.status != TaskRunStatus.AWAITING_CONFIRMATION:
                raise TaskActionError(409, "当前条目不在待确认状态")

            draft = dict(detail.get("draft") or {})
            if not draft.get("title") or not draft.get("content"):
                art_id = str(detail.get("artifact_id") or "")
                artifact = load_artifact(art_id) if art_id else None
                if artifact is not None:
                    derived = publish_service.derive_draft_from_artifact(artifact)
                    draft = {**derived, **{k: v for k, v in draft.items() if v}}

            platform = self._resolve_platform(item, plan)
            try:
                result = await self._publish_for_item(
                    item,
                    plan,
                    run,
                    artifact_id=str(detail.get("artifact_id") or ""),
                    draft=draft,
                    auto_submit=True,
                )
            except Exception as e:  # noqa: BLE001
                result = {
                    "ok": False,
                    "platform": platform,
                    "status": "failed",
                    "message": str(e),
                    "url": "",
                    "note_id": "",
                    "screenshot_base64": "",
                }

            detail = dict(run.detail or {})
            detail["publish"] = result
            confirmation = dict(detail.get("confirmation") or {})
            confirmation.update({"action": "approve", "at": now_iso, "by": "web"})
            detail["confirmation"] = confirmation
            if result.get("status") == "submitted":
                item.status = TaskItemStatus.PUBLISHED
                plan.published_days += 1
                run.status = TaskRunStatus.SUCCEEDED
                run.finished_at = now
                run.detail = detail
                self.db.add(item)
                self.db.add(plan)
                self.db.add(run)
                await self._maybe_complete_plan(plan)
                await self.db.commit()
                return await self._item_detail(item)

            # 发布失败 / awaiting_manual：保持待确认，允许再次 approve 或 reject/skip
            detail["awaiting_since"] = now_iso
            run.detail = detail
            self.db.add(run)
            await self.db.commit()
            return await self._item_detail(item)

        if action == "reject":
            if run is None or run.status != TaskRunStatus.AWAITING_CONFIRMATION:
                raise TaskActionError(409, "当前条目不在待确认状态")
            detail = dict(run.detail or {})
            confirmation = dict(detail.get("confirmation") or {})
            confirmation.update({"action": "reject", "at": now_iso, "by": "web"})
            detail["confirmation"] = confirmation
            run.detail = detail
            await self._fail_item(item, plan, "人工打回", run=run)
            await self.db.commit()
            return await self._item_detail(item)

        # skip
        if run is None or run.status != TaskRunStatus.AWAITING_CONFIRMATION:
            raise TaskActionError(409, "当前条目不在待确认状态")
        item.status = TaskItemStatus.SKIPPED
        run.status = TaskRunStatus.SKIPPED
        run.finished_at = now
        self.db.add(run)
        self.db.add(item)
        await self.db.commit()
        return await self._item_detail(item)

    async def retry_item(self, user_id: str, plan_id: str, item_id: str) -> dict[str, Any]:
        """重试失败条目：重置为 pending，等待下一轮扫描拾取。"""
        _plan, item = await self._load_item_for_user(user_id, plan_id, item_id)
        if item.status != TaskItemStatus.FAILED:
            raise TaskActionError(409, "只有失败条目可以重试")
        item.status = TaskItemStatus.PENDING
        item.plan_time = _now()
        item.retry_count = 0
        item.last_error = None
        self.db.add(item)
        await self.db.commit()
        return await self._item_detail(item)

    # ---------- 序列化 ----------

    @staticmethod
    def _plan_to_dict(p: TaskPlan) -> dict[str, Any]:
        return {
            "id": p.id,
            "title": p.title,
            "intent_text": p.intent_text,
            "status": p.status.value,
            "account_id": p.account_id,
            "plan_config": p.plan_config or {},
            "total_days": p.total_days,
            "published_days": p.published_days,
            "failed_days": p.failed_days,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }

    @staticmethod
    def _item_to_dict(it: TaskItem) -> dict[str, Any]:
        return {
            "id": it.id,
            "day_index": it.day_index,
            "topic": it.topic,
            "keyword": it.keyword,
            "work_id": it.work_id,
            "platform": it.platform,
            "plan_time": it.plan_time.isoformat() if it.plan_time else None,
            "status": it.status.value,
            "retry_count": it.retry_count,
            "last_error": it.last_error,
            "workflow_id": it.workflow_id,
        }

    @staticmethod
    def _run_to_dict(r: TaskRun) -> dict[str, Any]:
        return {
            "id": r.id,
            "status": r.status.value,
            "workflow_id": r.workflow_id,
            "failure_reason": r.failure_reason,
            "detail": r.detail or {},
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }


# 「定时发布流水线」definition id 进程内缓存
_PIPELINE_DEF_CACHE: str | None = None


# ============================================================================
# 调度 job 入口（main.py lifespan 注册，模式同 workflow_cleanup.cleanup_stale_workflows）
# ============================================================================


async def expire_awaiting_confirmations() -> dict[str, int]:
    """待确认超时收敛：超过 confirm_timeout_min 未处理的按打回处理并通知。"""
    expired = 0
    now = _now()
    try:
        async with AsyncSessionLocal() as db:
            svc = TaskPlanService(db)
            runs = (
                await db.scalars(
                    select(TaskRun).where(TaskRun.status == TaskRunStatus.AWAITING_CONFIRMATION)
                )
            ).all()
            for run in runs:
                detail = run.detail or {}
                raw = detail.get("awaiting_since")
                if not raw:
                    continue
                try:
                    since = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if since.tzinfo is None:
                    since = since.replace(tzinfo=UTC)
                item = await db.get(TaskItem, run.task_item_id)
                plan = await db.get(TaskPlan, run.plan_id)
                if not item or not plan:
                    continue
                timeout_min = int((plan.plan_config or {}).get("confirm_timeout_min") or 30)
                if now - since < timedelta(minutes=timeout_min):
                    continue
                await svc._fail_item(item, plan, "待确认超时未处理", run=run)
                expired += 1
            if expired:
                await db.commit()
    except Exception as e:  # noqa: BLE001
        logger.exception(f"[task_plan] expire_awaiting_confirmations failed: {e}")
    return {"expired": expired}


async def run_task_scan() -> dict[str, int]:
    """每分钟执行：到期任务扫描执行 → 运行状态收敛 → 待确认超时 → 挂起工作流处理。

    自开 session（AsyncSessionLocal），不依赖请求上下文。
    """
    result: dict[str, int] = {}
    try:
        async with AsyncSessionLocal() as db:
            svc = TaskPlanService(db)
            result.update(await svc.scan_and_execute())
            sync = await svc.sync_running_runs()
            result["sync_published"] = sync["published"]
            result["sync_failed"] = sync["failed"]
            # 周期孤儿回收兜底：超过 45 分钟仍 RUNNING 的条目按失败策略收口，防永久卡 running
            orphans = await svc.recover_orphans(min_age_minutes=45)
            result["orphan_converged"] = orphans["converged"]
            result["orphan_requeued"] = orphans["requeued"]
            result["expired"] = (await expire_awaiting_confirmations())["expired"]
            paused = await svc.handle_paused_workflows()
            for k, v in paused.items():
                result[f"paused_{k}"] = v
    except Exception as e:
        logger.exception(f"[task_plan] scan job failed: {e}")
    if any(v for v in result.values()):
        logger.info(f"[task_plan] scan: {result}")
    return result


async def recover_on_startup() -> None:
    """lifespan 启动时收敛重启前 in-flight 的任务（不阻塞启动）。

    启动时进程内不存在正在执行的任务协程，DB 里任何 RUNNING run 都必然遗留 → min_age=0 全量收口。
    """
    try:
        async with AsyncSessionLocal() as db:
            await TaskPlanService(db).recover_orphans(min_age_minutes=0)
    except Exception as e:
        logger.warning(f"[task_plan] recover_on_startup failed: {e}")
