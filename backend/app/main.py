"""FastAPI 应用入口。
仅搭建骨架：CORS 中间件 + 路由注册 + lifespan。
具体业务逻辑在后续 Phase 实现。
"""

import asyncio
import logging
import mimetypes
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

# Windows 注册表把 .svg 映射为 image/svg（非标准 MIME），浏览器会拒绝渲染 <img> 中的 SVG。
# 显式注册标准 MIME，保证 /outputs 下的矢量图产物可被前端直接展示。
mimetypes.add_type("image/svg+xml", ".svg")

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect as _sa_inspect
from sqlalchemy import select as _sa_select
from sqlalchemy import text as _sa_text
from sqlalchemy.exc import OperationalError as _SAOperationalError
from sqlalchemy.exc import TimeoutError as _SATimeoutError
from starlette.middleware.base import BaseHTTPMiddleware

import app.db.models  # noqa: F401 — ensure all ORM models registered with Base.metadata
from app.api.routers import (
    accounts,
    agents,
    assets,
    auth,
    browser,
    cards,
    chat,
    chat_agent,
    chat_file,
    chat_folder,
    chat_session,
    config,
    creative_artifact,
    dashboard,
    douyin,
    feedback,
    feishu_bot,
    feishu_docs,
    feishu_oauth,
    governance,
    internal,
    mcp_bridge,
    memory,
    models,
    my_works,
    obsidian,
    plugins,
    profile,
    proxy,
    quality_gate,
    reactor,
    search,
    side_session,
    skills,
    sse,
    studio_projects,
    topic_pool,
    video_assets,
    workflows,
    workspace,
)
from app.config import get_settings
from app.db.session import Base, engine

settings = get_settings()

from app.logging_conf import setup_logging

setup_logging(app_level=settings.log_level)

logger = logging.getLogger(__name__)

# ===== Redis 分发模式：视频任务事件 SSE 桥 =====
# 独立 worker 进程（app/worker.py）把任务完成/失败事件 XADD 到事件流，
# API 进程由此协程消费并回推 sse_bus 给前端（docs/Redis队列与多进程容量改造方案.md §6.2）。
_EVENT_STREAM = "pulse:events:video"
_EVENT_GROUP = "sse-bridge"


async def _video_sse_bridge() -> None:
    from app.cache import redis_client
    from app.services.sse_bus import sse_bus

    backend = redis_client._backend()
    try:
        await backend.xgroup_create(_EVENT_STREAM, _EVENT_GROUP, id="0", mkstream=True)
    except Exception as e:
        if "BUSYGROUP" not in str(e):
            logger.warning(f"[sse-bridge] 消费组创建失败：{e}")
            return
    logger.info("[sse-bridge] 启动：pulse:events:video → sse_bus")
    consumer = f"api-{os.getpid()}"
    while True:
        try:
            results = await backend.xreadgroup(
                _EVENT_GROUP, consumer, {_EVENT_STREAM: ">"}, count=20, block=3000
            )
            for _stream, messages in results or []:
                for msg_id, fields in messages:
                    try:
                        import json

                        payload = json.loads(
                            fields.get("payload", "{}")
                            if isinstance(fields.get("payload", "{}"), str)
                            else fields["payload"].decode("utf-8")
                        )
                        status = payload.pop("status", "succeeded")
                        workflow_id = payload.pop("workflow_id", "") or payload.get(
                            "storyboard_id", ""
                        )
                        event_type = (
                            "video_job_succeeded" if status == "succeeded" else "video_job_failed"
                        )
                        await sse_bus.publish(workflow_id, event_type, payload)
                    except Exception as e:
                        logger.warning(f"[sse-bridge] 事件处理失败（忽略）：{e}")
                    finally:
                        try:
                            mid = msg_id if isinstance(msg_id, str) else msg_id.decode()
                            await backend.xack(_EVENT_STREAM, _EVENT_GROUP, mid)
                        except Exception:
                            pass
        except asyncio.CancelledError:
            logger.info("[sse-bridge] 已停止")
            return
        except Exception as e:
            logger.warning(f"[sse-bridge] 消费异常：{e}")
            await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """应用生命周期：启动时初始化DB，关闭时释放资源。"""
    _health: list[tuple[str, bool, str]] = []

    def _hstep(name: str, ok: bool, detail: str = "") -> None:
        _health.append((name, ok, detail))

    from app.banner import print_banner

    print_banner()

    # OS 原生沙箱：给 workspace/产物目录打 Low 可写标签 + .env 打 NR 标签，
    # 并做一次真实探测（能否起 Low 完整性子进程）。探测不通过时 bash 工具
    # 自动降级为普通子进程，不阻断启动。
    if settings.sandbox_enabled:
        try:
            from app.sandbox import init_sandbox, sandbox_available

            summary = await asyncio.to_thread(init_sandbox)
            ok = await asyncio.to_thread(sandbox_available)
            logger.info(
                "[sandbox] init: writable=%s secrets=%s probe=%s",
                summary["writable_roots"],
                summary["protected_secrets"],
                "ok" if ok else "unavailable (bash 降级为普通子进程)",
            )
            _hstep("Sandbox", ok, "low_integrity" if ok else "degraded")
        except Exception as e:  # noqa: BLE001 - 非 Windows / 缺 pywin32 时不阻断启动
            logger.warning(f"[sandbox] init skipped: {e}")
            _hstep("Sandbox", False, str(e))
    else:
        logger.info("[sandbox] disabled by SANDBOX_ENABLED=false")
        _hstep("Sandbox", True, "disabled")

    # 启动时自动创建表
    logger.debug("Initializing database tables...")
    pool_owner_id = ""
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            try:
                cols = await conn.run_sync(
                    lambda sync: _sa_inspect(sync).get_columns("chat_sessions")
                )
                if not any(c["name"] == "folder_id" for c in cols):
                    await conn.execute(
                        _sa_text(
                            "ALTER TABLE chat_sessions ADD COLUMN folder_id VARCHAR(100) NOT NULL DEFAULT ''"
                        )
                    )
                    logger.info("Added chat_sessions.folder_id column")
            except Exception as e2:
                logger.warning(f"chat_sessions.folder_id column check skipped: {e2}")
            try:
                cols = await conn.run_sync(
                    lambda sync: _sa_inspect(sync).get_columns("topic_pool_items")
                )
                if not any(c["name"] == "owner_user_id" for c in cols):
                    await conn.execute(
                        _sa_text(
                            "ALTER TABLE topic_pool_items "
                            "ADD COLUMN owner_user_id VARCHAR(128) NOT NULL DEFAULT ''"
                        )
                    )
                    logger.info("Added topic_pool_items.owner_user_id column")
                # MySQL 不支持 CREATE INDEX IF NOT EXISTS，改为先查索引再按需创建
                existing_indexes = await conn.run_sync(
                    lambda sync: _sa_inspect(sync).get_indexes("topic_pool_items")
                )
                index_names = {idx.get("name") for idx in existing_indexes}
                for name, columns in (
                    ("ix_topic_pool_owner_user_id", "(owner_user_id)"),
                    ("ix_topic_pool_owner_created", "(owner_user_id, created_at)"),
                ):
                    if name in index_names:
                        continue
                    await conn.execute(
                        _sa_text(f"CREATE INDEX {name} ON topic_pool_items {columns}")
                    )
                    logger.info(f"Created index {name} on topic_pool_items")
                owner = (
                    await conn.execute(
                        _sa_text(
                            "SELECT u.id FROM users u "
                            "LEFT JOIN (SELECT user_id, COUNT(*) AS cnt FROM "
                            "published_content_performance GROUP BY user_id) p "
                            "ON p.user_id = u.id "
                            "ORDER BY COALESCE(p.cnt, 0) DESC, u.created_at ASC LIMIT 1"
                        )
                    )
                ).first()
                if owner:
                    pool_owner_id = str(owner[0])
                    result = await conn.execute(
                        _sa_text(
                            "UPDATE topic_pool_items SET owner_user_id = :owner "
                            "WHERE owner_user_id IS NULL OR owner_user_id = ''"
                        ),
                        {"owner": str(owner[0])},
                    )
                    if result.rowcount:
                        logger.info(
                            f"Backfilled topic_pool_items.owner_user_id -> {owner[0]} "
                            f"({result.rowcount} rows)"
                        )
            except Exception as e2:
                logger.warning(f"topic_pool_items.owner_user_id check skipped: {e2}")
            # 共享域改造：把存量行内的收藏/浏览状态搬进 topic_pool_user_states。
            # 只搬「有收藏或有浏览」的行，NOT EXISTS 保证重启重复执行幂等。
            # 注意：is_hidden 是 NOT NULL 且无库级默认值，raw INSERT 必须显式给 0，
            # 否则 MySQL 严格模式会报 1364（Field 'is_hidden' doesn't have a default value）。
            try:
                result = await conn.execute(
                    _sa_text(
                        "INSERT INTO topic_pool_user_states "
                        "(user_id, item_id, is_favorited, view_count, is_hidden) "
                        "SELECT i.owner_user_id, i.id, i.is_favorited, i.view_count, 0 "
                        "FROM topic_pool_items i "
                        "WHERE i.owner_user_id <> '' "
                        "AND (i.is_favorited = TRUE OR i.view_count > 0) "
                        "AND NOT EXISTS ("
                        "  SELECT 1 FROM topic_pool_user_states s "
                        "  WHERE s.user_id = i.owner_user_id AND s.item_id = i.id"
                        ")"
                    )
                )
                if result.rowcount:
                    logger.info(
                        f"Backfilled topic_pool_user_states ({result.rowcount} rows)"
                    )
            except Exception as e3:
                logger.warning(f"topic_pool_user_states backfill skipped: {e3}")
            try:
                cols = await conn.run_sync(lambda sync: _sa_inspect(sync).get_columns("task_items"))
                names = {c["name"] for c in cols}
                if "work_id" not in names:
                    await conn.execute(
                        _sa_text("ALTER TABLE task_items ADD COLUMN work_id VARCHAR(64)")
                    )
                    logger.info("Added task_items.work_id column")
                if "platform" not in names:
                    await conn.execute(
                        _sa_text("ALTER TABLE task_items ADD COLUMN platform VARCHAR(32)")
                    )
                    logger.info("Added task_items.platform column")
            except Exception as e4:
                logger.warning(f"task_items columns check skipped: {e4}")
        logger.info("Database tables ready")
        _hstep("DB tables", True)
    except Exception as e:
        logger.warning(f"Database init skipped: {e}")
        _hstep("DB tables", False, str(e))

    # 产物目录用户隔离：把没有归属的历史顶层产物搬进主用户目录（一次性、幂等）
    if pool_owner_id:
        try:
            from app.db.models import User
            from app.db.session import AsyncSessionLocal
            from app.services.output_index import migrate_legacy_outputs

            async with AsyncSessionLocal() as session:
                all_user_ids = list((await session.scalars(_sa_select(User.id))).all())
            migrate_legacy_outputs(pool_owner_id, all_user_ids)
            _hstep("outputs isolation", True)
        except Exception as e:
            logger.warning(f"outputs isolation migration skipped: {e}")
            _hstep("outputs isolation", False, str(e))

    # 初始化 LangSmith 追踪（设置环境变量，LangGraph 运行自动上报）
    if settings.langchain_tracing_v2 and settings.langchain_api_key:
        import os

        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = settings.langchain_api_key
        os.environ["LANGCHAIN_PROJECT"] = settings.langchain_project
        os.environ["LANGCHAIN_ENDPOINT"] = settings.langchain_endpoint
        # 国内网络优化：增大超时 + 重试，避免 SSL 写超时
        os.environ.setdefault("LANGCHAIN_TIMEOUT", "60")
        # 限制单次上报大小（5MB），避免大 trace 上传失败
        os.environ.setdefault("LANGCHAIN_MAX_PAYLOAD_SIZE", "5242880")
        # 服务密钥只有写入权限，不做读取验证（list_projects/list_sessions 会 403）
        # LangSmith SDK 会在后台异步上报，失败时自动重试
        logger.info(
            f"LangSmith tracing enabled: project={settings.langchain_project}, "
            f"endpoint={settings.langchain_endpoint}"
        )
        _hstep("LangSmith", True)
    else:
        logger.debug(
            "LangSmith tracing disabled (set LANGCHAIN_TRACING_V2=true + LANGCHAIN_API_KEY to enable)"
        )
        _hstep("LangSmith", True, "disabled")

    logger.debug("[lifespan] step 2: skipped (no MCP clients)")
    _hstep("MCP clients", True, "n/a")

    # 初始化多平台内容源（Reddit / HackerNews / 小红书）
    logger.debug("[lifespan] step 3: init content sources...")
    # 预热共享 SSL 上下文：httpx 新建 client 时会在事件循环里同步加载系统证书库，
    # Windows 上单次要 3~11 秒。启动阶段先建好，避免首次搜索被这段开销拖住。
    try:
        from capabilities.content_search.sources.base import get_ssl_context

        await get_ssl_context()
        _hstep("SSL context", True)
    except Exception as e:
        logger.warning(f"SSL context warm-up failed: {e}")
        _hstep("SSL context", False, str(e))

    try:
        from capabilities.content_search.sources.manager import init_sources, source_manager

        await init_sources()
        logger.info(
            f"Content sources initialized: "
            f"platforms={source_manager.list_platforms()}, "
            f"default={source_manager._default_platform}"
        )
        _hstep("Content sources", True)
    except Exception as e:
        logger.warning(f"Content sources init failed: {e}")
        _hstep("Content sources", False, str(e))

    # 选题池智能监控模块（与主服务同进程，不开独立端口）
    # 建表 + 注册 APScheduler 定时任务 + 启动水位检查（池<50 立即抓取）
    # 路由注册在模块顶层（与其他 router 一起），这里只管生命周期
    logger.debug("[lifespan] step 4: init pool monitor...")
    try:
        from capabilities.pool_monitor.main import pool_startup

        # await pool_startup()  # temporarily disabled: Tavily API rate-limited
        logger.debug("Pool monitor module skipped (Tavily rate-limited)")
        _hstep("Pool monitor", True, "disabled")
    except Exception as e:
        logger.warning(f"Pool monitor init failed: {e}")
        _hstep("Pool monitor", False, str(e))

    # 反馈闭环定时任务（T+7 回采 + 权重校准）
    # 多进程部署：APScheduler 与 WeChat 恢复经 Redis 锁单实例运行（方案 §7.2）
    # Redis 需先于锁连接（锁依赖 Redis 判定单实例归属）
    logger.debug("[lifespan] step 4.4: init Redis cache (before scheduler locks)...")
    try:
        from app.cache import redis_client

        await redis_client.connect()
        mode = "Redis" if redis_client.is_connected else "in-memory fallback"
        logger.info(f"Cache initialized ({mode})")
    except Exception as e:
        logger.warning(f"Redis cache init failed: {e}")

    from app.services.scheduler_lock import SchedulerLock

    _scheduler_lock = SchedulerLock("scheduler")
    _wechat_lock = SchedulerLock("wechat")
    _scheduler_owned = await _scheduler_lock.try_acquire()

    logger.debug("[lifespan] step 4.5: init performance collector scheduler...")
    try:
        if not _scheduler_owned:
            logger.info("Scheduler held by another process, skip performance collector")
            _hstep("Perf collector", True, "delegated to lock holder")
        else:
            from app.services.performance_collector import (
                calibrate_weights,
                collect_performance_7d,
            )
            from app.services.obsidian_sync import obsidian_sync_all
            from capabilities.pool_monitor.scheduler import scheduler

            scheduler.add_job(
                collect_performance_7d,
                "cron",
                hour=3,
                minute=0,
                id="collect_performance_7d",
                replace_existing=True,
            )
            scheduler.add_job(
                obsidian_sync_all,
                "cron",
                hour=3,
                minute=30,
                id="obsidian_sync_all",
                replace_existing=True,
            )
            scheduler.add_job(
                calibrate_weights,
                "cron",
                day_of_week="mon",
                hour=4,
                minute=0,
                id="calibrate_weights",
                replace_existing=True,
            )
            logger.info("Performance collector scheduler registered")
            _hstep("Perf collector", True)
    except Exception as e:
        logger.warning(f"Performance collector scheduler init failed: {e}")
        _hstep("Perf collector", False, str(e))

    # 任务清单定时扫描：到期任务执行 + 挂起工作流处理（审核三档/服务端渲染）
    # 四期：技能热加载 watcher（配置默认关；开启后 .md 增删改无需重启）
    logger.debug("[lifespan] step 4.6: init skill hot reload watcher...")
    try:
        from app.config import get_settings
        from app.services.skill_hot_reload import start as start_skill_watcher

        if getattr(get_settings(), "skill_hot_reload", False):
            start_skill_watcher()
            _hstep("Skill hot reload", True, "watching")
        else:
            _hstep("Skill hot reload", True, "disabled")
    except Exception as e:
        logger.warning(f"Skill hot reload init failed: {e}")
        _hstep("Skill hot reload", False, str(e))

    # 任务清单定时扫描：到期任务执行 + 挂起工作流处理（审核三档/服务端渲染）
    logger.debug("[lifespan] step 4.7: init task plan scheduler...")
    try:
        if not _scheduler_owned:
            logger.info("Scheduler held by another process, skip task plan scheduler")
            _hstep("Task plan scan", True, "delegated to lock holder")
        else:
            from apscheduler.triggers.interval import IntervalTrigger

            from app.services.task_plan import recover_on_startup, run_task_scan
            from capabilities.pool_monitor.scheduler import scheduler

            # 启动时收敛重启前 in-flight 的任务
            await recover_on_startup()
            scheduler.add_job(
                run_task_scan,
                IntervalTrigger(minutes=1),
                id="task_plan_scan",
                name="任务清单定时扫描",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            logger.info("Task plan scheduler registered (every 1 min)")
            _hstep("Task plan scan", True)
    except Exception as e:
        logger.warning(f"Task plan scheduler init failed: {e}")
        _hstep("Task plan scan", False, str(e))

    # loop_state 过期清理：用户不确认的暂停态文件此前会永久留盘。
    # 启动时先清一次（多 worker 重复执行也无害），再注册每小时任务。
    logger.debug("[lifespan] step 4.8: cleanup expired loop states...")
    try:
        from app.engine.reactor.loop_state import cleanup_expired_loop_states

        _removed = cleanup_expired_loop_states()
        _hstep("Loop state cleanup", True, f"removed {_removed}")
    except Exception as e:
        logger.warning(f"Loop state cleanup failed: {e}")
        _hstep("Loop state cleanup", False, str(e))

    try:
        if not _scheduler_owned:
            logger.info("Scheduler held by another process, skip loop state cleanup scheduler")
            _hstep("Loop state cleanup scheduler", True, "delegated to lock holder")
        else:
            from apscheduler.triggers.interval import IntervalTrigger

            from app.engine.reactor.loop_state import cleanup_expired_loop_states
            from capabilities.pool_monitor.scheduler import scheduler

            scheduler.add_job(
                cleanup_expired_loop_states,
                IntervalTrigger(hours=1),
                id="loop_state_cleanup",
                name="loop_state 过期清理",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            logger.info("Loop state cleanup scheduler registered (every 1 hour)")
            _hstep("Loop state cleanup scheduler", True)
    except Exception as e:
        logger.warning(f"Loop state cleanup scheduler init failed: {e}")
        _hstep("Loop state cleanup scheduler", False, str(e))

    # 任务已注册，真正启动调度器（仅持锁进程；此前 pool_startup 被注释后从未启动）
    try:
        from app.services.scheduler_start import ensure_scheduler_started

        ensure_scheduler_started(_scheduler_owned)
        _hstep("APScheduler", True, "started" if _scheduler_owned else "delegated")
    except Exception as e:
        logger.warning(f"APScheduler start failed: {e}")
        _hstep("APScheduler", False, str(e))

    # 初始化 Redis 缓存
    logger.debug("[lifespan] step 5: init Redis cache...")
    try:
        from app.cache import redis_client

        await redis_client.connect()
        mode = "Redis" if redis_client.is_connected else "in-memory fallback"
        logger.info(f"Cache initialized ({mode})")
        _hstep("Redis cache", True, mode)
    except Exception as e:
        logger.warning(f"Redis cache init failed: {e}")
        _hstep("Redis cache", False, str(e))

    # Phase 5.6: 同步插件到数据库（扫描 plugins/builtin/ + plugins/third_party/ → upsert DB）
    logger.debug("[lifespan] step 5.6: sync all plugins (builtin + third_party) to DB...")
    try:
        from app.core.sync_builtin_plugins import sync_all_plugins_to_db

        sync_result = await sync_all_plugins_to_db()
        logger.info(
            f"✅ Plugins synced: "
            f"{sync_result['synced']}/{sync_result['scanned']} upserted, "
            f"{sync_result['skipped']} unchanged"
        )
        _hstep("Plugin sync", True, f"{sync_result['synced']}/{sync_result['scanned']}")
    except Exception as e:
        logger.warning(f"Plugins sync failed: {e} (plugin list may be incomplete)")
        _hstep("Plugin sync", False, str(e))

    # 飞书集成：验证配置并初始化适配器
    logger.debug("[lifespan] step 5.8: init Feishu integration...")
    try:
        if settings.feishu_app_id and settings.feishu_app_secret:
            from capabilities.messaging.adapters.feishu import FeishuClient

            _feishu_client = FeishuClient(
                app_id=settings.feishu_app_id,
                app_secret=settings.feishu_app_secret,
            )
            logger.info(
                f"✅ Feishu integration ready: app_id={settings.feishu_app_id[:6]}..., "
                f"bitable={'configured' if settings.feishu_bitable_app_token else 'not configured'}"
            )
            _hstep("Feishu", True)
        else:
            logger.debug(
                "Feishu integration disabled (set FEISHU_APP_ID + FEISHU_APP_SECRET to enable)"
            )
            _hstep("Feishu", True, "disabled")
    except Exception as e:
        logger.warning(f"Feishu integration init failed: {e}")
        _hstep("Feishu", False, str(e))

    logger.debug("[lifespan] step 5.9: auto-restore WeChat bot engines...")
    try:
        if not await _wechat_lock.try_acquire():
            logger.info("WeChat engines held by another process, skip restore")
            _hstep("WeChat restore", True, "delegated to lock holder")
        else:
            from app.rpa.wechat_bot_engine import _CREDENTIALS_DIR, get_wechat_engine

            _wx_cred_path = Path(_CREDENTIALS_DIR)
            _wx_restored = 0
            for _cred_file in _wx_cred_path.glob(".wechat_credentials_*.json"):
                _wx_uid = _cred_file.stem.replace(".wechat_credentials_", "")
                try:
                    _wx_eng = get_wechat_engine(_wx_uid)
                    await _wx_eng.start()
                    if _wx_eng.is_logged_in:
                        _wx_restored += 1
                        logger.info(f"[lifespan] ✅ WeChat engine restored: user={_wx_uid}")
                    else:
                        logger.debug(f"[lifespan] WeChat engine not logged in: user={_wx_uid}")
                except Exception as _wx_e:
                    logger.warning(f"[lifespan] WeChat engine restore failed for {_wx_uid}: {_wx_e}")
            if _wx_restored > 0:
                logger.info(f"✅ WeChat bot engines restored: {_wx_restored}")
                _hstep("WeChat restore", True, f"{_wx_restored} engines")
            else:
                logger.debug("No WeChat bot engines to restore (normal if not configured)")
                _hstep("WeChat restore", True, "none")
    except Exception as e:
        logger.warning(f"WeChat auto-restore failed: {e}")
        _hstep("WeChat restore", False, str(e))

    # step 6: 预热 LLM adapter + Skill 注册（消除首次请求 3-4s 冷启动）
    try:
        from app.core.skill_registry import SkillRegistry, ensure_builtin_skills_registered

        ensure_builtin_skills_registered()
        SkillRegistry.instance().scan_third_party()
        logger.debug("[lifespan] step 6: Skill registry warmed up")
        _hstep("Skill warmup", True)
    except Exception as _skill_warm_err:
        logger.warning(f"[lifespan] Skill warmup skipped: {_skill_warm_err}")
        _hstep("Skill warmup", False, str(_skill_warm_err))

    # 模型分配缓存预热（智能体 / 技能的模型选择）
    try:
        from app.services.model_assignment import load_all_assignments

        await load_all_assignments()
        _hstep("Model assignment warmup", True)
    except Exception as _assign_err:
        logger.warning(f"[lifespan] Model assignment warmup skipped: {_assign_err}")
        _hstep("Model assignment warmup", False, str(_assign_err))

    try:
        from app.engine.factory import get_deepseek_llm

        _warm_llm = get_deepseek_llm(model="deepseek-chat")
        if _warm_llm is not None:
            logger.debug("[lifespan] step 6: LLM adapter warmed up (deepseek-chat)")
            _hstep("LLM warmup", True, "deepseek-chat")
        else:
            logger.debug(
                "[lifespan] step 6: LLM adapter warmup skipped (no API key or circuit open)"
            )
            _hstep("LLM warmup", True, "skipped")
    except Exception as _llm_warm_err:
        logger.warning(f"[lifespan] LLM warmup skipped: {_llm_warm_err}")
        _hstep("LLM warmup", False, str(_llm_warm_err))

    try:
        from app.engine.factory import get_deepseek_llm

        _warm_r1 = get_deepseek_llm(model="deepseek-reasoner")
        if _warm_r1 is not None:
            logger.debug("[lifespan] step 6: LLM adapter warmed up (deepseek-reasoner)")
            _hstep("LLM R1 warmup", True)
    except Exception as _llm_r1_warm_err:
        logger.warning(f"[lifespan] LLM R1 warmup skipped: {_llm_r1_warm_err}")
        _hstep("LLM R1 warmup", False, str(_llm_r1_warm_err))

    # step 6.5: AI 视频工坊 Worker（异步任务层消费循环 + 启动恢复）
    # 设计依据：docs/VIDEO_ARCHITECTURE_ALIGNMENT_MIGRATION_PLAN.md §4（D1/D6）
    #           + docs/Redis队列与多进程容量改造方案.md §6.3（backend 分流）
    _bridge_task: asyncio.Task | None = None
    try:
        if settings.queue_backend == "redis":
            # redis 模式：重任务由独立 worker 进程（python -m app.worker）消费，
            # API 进程只跑 SSE 桥，把 worker 事件回推前端
            _bridge_task = asyncio.create_task(_video_sse_bridge(), name="video-sse-bridge")
            logger.info("Video worker: external process mode (redis queue) + SSE bridge")
            _hstep("Video worker", True, "external (redis) + sse bridge")
        else:
            from app.services.sse_bus import sse_bus
            from capabilities.video.services.video_handlers import register_default_handlers
            from capabilities.video.services.video_worker import video_worker

            async def _on_video_job_event(outcome: str, job: dict) -> None:
                """Video Worker 任务完成/失败 → 推送 SSE 事件给前端。"""
                workflow_id = job.get("storyboard_id") or job.get("user_id", "")
                event_type = (
                    "video_job_succeeded" if outcome == "succeeded" else "video_job_failed"
                )
                payload = {
                    "job_id": job["id"],
                    "job_type": job.get("job_type"),
                    "shot_id": job.get("shot_id"),
                    "storyboard_id": job.get("storyboard_id"),
                    "status": outcome,
                    "result_asset_id": job.get("result_asset_id"),
                    "result_url": job.get("result_url"),
                    "error": job.get("error_message") if outcome == "failed" else None,
                }
                try:
                    await sse_bus.publish(workflow_id, event_type, payload)
                    logger.info(f"[video_worker] SSE 推送: {event_type} (job={job['id']})")
                except Exception as e:
                    logger.warning(f"[video_worker] SSE 推送失败（忽略）: {e}")

            video_worker.on_event = _on_video_job_event
            register_default_handlers(video_worker)
            await video_worker.start()
            logger.info(f"Video worker started (handlers={video_worker.registered_types})")
            _hstep("Video worker", True, ",".join(video_worker.registered_types))
    except Exception as _vw_err:
        logger.warning(f"[lifespan] video worker init failed: {_vw_err}")
        _hstep("Video worker", False, str(_vw_err))

    # step 7: 内置 Playwright 浏览器客户端（G3）——不再依赖外部 QR Worker 进程。
    # 浏览器功能（navigate/snapshot/click 等）同进程内直接调用 Playwright。
    try:
        from app.tools.browser.client import get_browser_client

        _browser_client = get_browser_client()
        if await _browser_client._ensure_initialized():
            logger.info("Built-in Playwright browser client ready")
            _hstep("Browser (Playwright)", True)
        else:
            logger.warning(
                "[lifespan] ⚠️ Built-in Playwright browser init failed (will lazy-init on first use)"
            )
            _hstep("Browser (Playwright)", True, "lazy")
    except Exception as _browser_init_err:
        logger.warning(f"[lifespan] Built-in browser init failed: {_browser_init_err}")
        _hstep("Browser (Playwright)", False, str(_browser_init_err))

    # step 8: 通用浏览器自动化（G4）——审计 sink 注入 + MCP token 初始化
    try:
        import secrets as _secrets

        from app.api.routers.browser import install_audit_sink, set_generated_mcp_token

        install_audit_sink()
        if not settings.mcp_browser_token:
            _tok = _secrets.token_urlsafe(24)
            set_generated_mcp_token(_tok)
            logger.debug(
                "MCP_BROWSER_TOKEN not set; generated for /api/mcp/browser "
                f"(set MCP_BROWSER_TOKEN in .env to pin): {_tok}"
            )
        _hstep("Browser MCP", True)
    except Exception as _browser_err:
        logger.warning(f"[lifespan] browser automation init failed: {_browser_err}")
        _hstep("Browser MCP", False, str(_browser_err))

    logger.debug("[lifespan] all steps done, entering yield")

    _ok = sum(1 for _, ok, _ in _health if ok)
    _fail = len(_health) - _ok
    _lines = [f"{'✅' if ok else '❌'} {name:<20s} {detail}" for name, ok, detail in _health]
    logger.info(
        f"\n{'='*60}\n"
        f"  STARTUP HEALTH REPORT  {_ok}/{len(_health)} ok, {_fail} failed\n"
        f"{'='*60}\n" + "\n".join(f"  {l}" for l in _lines) + f"\n{'='*60}"
    )

    # 事件循环阻塞看门狗：服务"整体无响应"（连 /health 都超时）时，
    # 靠猜定位成本极高。这里周期性测量事件循环延迟，超阈值就把
    # 所有任务的调用栈打进日志，下次冻结可以直接看到是谁堵住了循环。
    _lag_task = asyncio.create_task(_event_loop_watchdog())

    # WAL checkpoint 后台任务：SQLite 下自动 checkpoint 会在写者 commit 里
    # 同步执行，WAL 满阈值且读标记推不动时会把每次写的持门时间放大一个量级。
    # 这里改成写门之外定期 PASSIVE checkpoint，写提交只负责写 WAL 帧。
    _wal_task = asyncio.create_task(_wal_checkpoint_loop())

    yield

    _lag_task.cancel()
    _wal_task.cancel()

    # 关闭 SSE 桥与单实例锁
    if _bridge_task is not None and not _bridge_task.done():
        _bridge_task.cancel()
        try:
            await _bridge_task
        except asyncio.CancelledError:
            pass
    try:
        await _scheduler_lock.release()
        await _wechat_lock.release()
    except Exception as e:
        logger.warning(f"Scheduler lock release failed: {e}")

    # 关闭资源
    # 内置 Playwright 浏览器客户端
    try:
        from app.tools.browser.client import get_browser_client

        _bc = get_browser_client()
        await _bc.shutdown()
        logger.info("Built-in Playwright browser client shutdown")
    except Exception as e:
        logger.warning(f"Browser client shutdown failed: {e}")
    # 关闭 Redis 连接
    try:
        from app.cache import redis_client

        await redis_client.close()
        logger.info("Redis connection closed")
    except Exception as e:
        logger.warning(f"Redis close failed: {e}")
    # 选题池调度器关闭
    try:
        from capabilities.pool_monitor.main import pool_shutdown

        pool_shutdown()
    except Exception as e:
        logger.warning(f"Pool monitor shutdown failed: {e}")
    try:
        from capabilities.content_search.sources.manager import source_manager

        await source_manager.close_all()
    except Exception as e:
        logger.warning(f"Content sources close failed: {e}")
    # AI 视频工坊 Worker 停止（先于引擎 dispose，避免任务写库报连接已关）
    try:
        from capabilities.video.services.video_worker import video_worker

        await video_worker.stop()
    except Exception as e:
        logger.warning(f"Video worker shutdown failed: {e}")
    # 记忆写是写后置批处理，退出前先排空队列，避免进程结束时丢掉已入队的写
    try:
        from app.services.agent_memory import flush_memory_queue

        await flush_memory_queue()
    except Exception as e:
        logger.warning(f"Memory queue flush failed: {e}")
    await engine_dispose()


async def engine_dispose() -> None:
    """关闭数据库引擎连接池。"""
    from app.db.session import engine, write_engine

    await engine.dispose()
    if write_engine is not engine:
        await write_engine.dispose()


app = FastAPI(
    title=settings.app_name,
    description="多智能体小红书创作平台后端服务",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    import traceback

    tb = traceback.format_exc()
    logger.error(f"Unhandled exception on {request.method} {request.url}: {exc}\n{tb}")
    return JSONResponse(
        status_code=500,
        content={"detail": f"Internal Server Error: {str(exc)}", "traceback": tb},
    )


@app.exception_handler(_SATimeoutError)
async def db_pool_timeout_handler(request: Request, exc: Exception):
    """连接池借连接超时 → 503，让客户端按 Retry-After 快速重试。

    默认池超时 30s 期间用户只能干等，最后还吃 500。改成过载时快速失败：
    给出可重试语义，前端/网关可据此退避重试，而不是把请求打成硬错误。
    """
    logger.warning(f"[db] pool timeout on {request.method} {request.url}: {exc}")
    return JSONResponse(
        status_code=503,
        content={"detail": "服务繁忙，请稍后重试"},
        headers={"Retry-After": "2"},
    )


@app.exception_handler(_SAOperationalError)
async def db_operational_error_handler(request: Request, exc: Exception):
    """SQLite 写锁冲突 → 503；其余数据库操作错误仍按 500 处理。"""
    if "locked" in str(exc).lower():
        stmt = getattr(exc, "statement", None)
        stmt = " ".join(str(stmt).split())[:200] if stmt else "<unknown>"
        logger.warning(
            f"[db] database locked on {request.method} {request.url}: {exc} | stmt={stmt}"
        )
        return JSONResponse(
            status_code=503,
            content={"detail": "服务繁忙，请稍后重试"},
            headers={"Retry-After": "1"},
        )
    import traceback

    tb = traceback.format_exc()
    logger.error(f"[db] operational error on {request.method} {request.url}: {exc}\n{tb}")
    return JSONResponse(
        status_code=500,
        content={"detail": f"Internal Server Error: {str(exc)}", "traceback": tb},
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """API 限流中间件，基于 Redis 滑动窗口计数器。

    规则：每个 user_id 每分钟最多 RATE_LIMIT_PER_MINUTE 次请求。
    未登录用户按 IP 限流。
    高频接口（chat、SSE、workflow）豁免限流——这些接口有自己的治理层控制。
    """

    RATE_LIMIT_PER_MINUTE = 600
    WINDOW_SECONDS = 60

    RATE_LIMIT_EXEMPT_PATHS = {
        "/health",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/v1/plugins",
        "/api/v1/plugins/installed",
        "/api/v1/skills",
        "/api/v1/config",
        "/api/feishu/webhook",
    }
    RATE_LIMIT_EXEMPT_PREFIXES = (
        "/api/v1/plugins",
        "/api/v1/skills",
        "/api/v1/config",
        "/api/v1/reactor",
        "/api/sse/",
        "/api/chat/sessions",
        "/api/chat/completions",
        "/api/v1/chat/agent",
        "/api/v1/chat/sessions",
    )

    async def dispatch(self, request: Request, call_next):
        # DEV: 登录暂停期间跳过限流，避免所有请求共享同一 IP 桶导致误限
        return await call_next(request)

        if request.url.path in self.RATE_LIMIT_EXEMPT_PATHS:
            return await call_next(request)
        for prefix in self.RATE_LIMIT_EXEMPT_PREFIXES:
            if request.url.path.startswith(prefix):
                return await call_next(request)

        from app.cache import redis_client

        user_id = None
        auth_header = request.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            try:
                from app.security import verify_jwt

                payload = verify_jwt(auth_header[7:])
                user_id = payload.get("sub")
            except Exception:
                pass

        limit_key = (
            f"ratelimit:user:{user_id}"
            if user_id
            else f"ratelimit:ip:{request.client.host if request.client else 'unknown'}"
        )

        try:
            count = await redis_client.incr(limit_key)
            if count == 1:
                await redis_client.expire(limit_key, self.WINDOW_SECONDS)

            if count > self.RATE_LIMIT_PER_MINUTE:
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": f"请求过于频繁，请稍后再试（限制：{self.RATE_LIMIT_PER_MINUTE}次/分钟）"
                    },
                )
        except Exception:
            pass

        response = await call_next(request)
        return response


class RequestLogMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if "feishu" in request.url.path or request.url.path == "/":
            logger.info(
                f"[RequestLog] {request.method} {request.url.path} from {request.client.host if request.client else '?'}"
            )
        return await call_next(request)


app.add_middleware(RequestLogMiddleware)
app.add_middleware(RateLimitMiddleware)


async def _event_loop_watchdog(interval_s: float = 10.0) -> None:
    """周期性测量事件循环延迟；明显卡顿则打印所有任务的调用栈。

    背景：多次出现「后端整体无响应、/health 都超时」的冻结事故，
    根因都是某个同步调用堵住了事件循环。看门狗把"卡在哪一行"
    直接写进日志，避免事后靠猜。
    """
    import traceback

    while True:
        try:
            await asyncio.sleep(interval_s)
            t0 = asyncio.get_running_loop().time()
            # 让出一次循环：回来时的偏差就是事件循环被阻塞的时长
            await asyncio.sleep(0)
            lag = (asyncio.get_running_loop().time() - t0) * 1000
            if lag > 3000:
                logger.warning(f"[watchdog] event loop lag {lag:.0f}ms — 可能发生阻塞")
            if lag > 15000:
                logger.error(f"[watchdog] event loop 严重阻塞 ({lag:.0f}ms)，转储任务栈：")
                import linecache

                dumped = 0
                for task in asyncio.all_tasks():
                    if task is asyncio.current_task() or task.done():
                        continue
                    stack = task.get_stack()
                    if not stack:
                        continue
                    parts = []
                    for f in stack[-6:]:
                        src = linecache.getline(f.f_code.co_filename, f.f_lineno).strip()
                        parts.append(
                            f"    {f.f_code.co_filename}:{f.f_lineno} in {f.f_code.co_name} | {src[:90]}"
                        )
                    if parts:
                        logger.error(
                            f"[watchdog] ── task [{task.get_name()}]:\n" + "\n".join(parts)
                        )
                        dumped += 1
                logger.error(f"[watchdog] 转储完成，共 {dumped} 个挂起任务带栈帧")
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("[watchdog] 异常")
            await asyncio.sleep(interval_s)


async def _wal_checkpoint_loop(interval_s: float = 0.0) -> None:
    """周期性在写门之外做 SQLite WAL checkpoint。

    自动 checkpoint 在写者 commit 内同步执行，WAL 满阈值时每次写都要付
    一次推进代价；SSE 长读事务又让最老读标记推不动，导致写门被持续放大。
    这里用 PASSIVE 模式（不阻塞读者、拿不到写锁立即返回）在后台摊平。

    间隔可用 WAL_CKPT_INTERVAL 环境变量覆盖（秒），<=0 表示关闭该任务。
    实测（50 并发、同一库）：间隔 0/5s 时 WAL 帧持续堆积，wal-index 满后
    写者 commit 内部被迫做阻塞 checkpoint，单条语句从 ~12ms 涨到 200ms+，
    写门 hold 从 35ms 涨到 700ms，p50 从 3.8s 劣化到 53s；1s 间隔即可稳定。
    """
    from app.db.session import checkpoint_wal, is_sqlite

    if interval_s <= 0:
        interval_s = float(os.environ.get("WAL_CKPT_INTERVAL", "1"))
    if interval_s <= 0 or not is_sqlite:
        return
    while True:
        try:
            await asyncio.sleep(interval_s)
            await checkpoint_wal()
        except asyncio.CancelledError:
            return
        except Exception:
            logger.debug("[wal] checkpoint loop error", exc_info=True)


@app.get("/health", tags=["系统"])
async def health_check() -> dict[str, str]:
    from app.cache import redis_client

    cache_status = "redis" if redis_client.is_connected else "fallback"
    return {"status": "ok", "app": settings.app_name, "cache": cache_status}


# ===== 路由注册 =====
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(chat_agent.router)
app.include_router(chat_session.router)
app.include_router(side_session.router)
app.include_router(chat_file.router)
app.include_router(chat_folder.router)
app.include_router(search.router)
app.include_router(sse.router)
app.include_router(profile.router)  # 用户画像 API (D18 创作者画像)
app.include_router(config.router)
app.include_router(obsidian.router)  # Obsidian 双向集成（出站同步 + 配置）
app.include_router(skills.router)
app.include_router(agents.router)
app.include_router(assets.router)
app.include_router(video_assets.router)
app.include_router(studio_projects.router)
app.include_router(proxy.router)
app.include_router(topic_pool.router)
app.include_router(memory.router)
app.include_router(my_works.router)
app.include_router(accounts.router)  # 平台账号管理 API（账号绑定 + 作品数据回收）
app.include_router(douyin.router)  # 抖音官方 CLI API（扫码授权 + dry-run/confirm 双闸门发布）
app.include_router(workspace.router)
app.include_router(plugins.router)  # Plugin system API (v2.0)
app.include_router(governance.router)  # Governance Stats API
from app.api.routers import wechat_bot

app.include_router(wechat_bot.router)  # WeChat Bot API (v6.0 - iLink协议)
from app.api.routers import feishu_bot

app.include_router(feishu_bot.router)  # Feishu Bot API (飞书集成)
app.include_router(feishu_oauth.router)  # Feishu OAuth user account binding
app.include_router(feishu_docs.router)  # 飞书云文档网页组件鉴权（右侧栏活文档展示）
app.include_router(reactor.router)  # Reactor mode API (ReAct loop + thin primitives)
app.include_router(browser.router)  # Generic browser automation API (G4: domains + audit)
app.include_router(browser.mcp_router)  # External MCP Server /api/mcp/browser (G4)
from app.api.routers import schedule, task_plan

app.include_router(task_plan.router)  # Task Plan API (多日定时发布)
app.include_router(schedule.router)  # 内容日历聚合 API

app.include_router(creative_artifact.router)  # CreativeArtifact API (统一创作对象)
app.include_router(quality_gate.router)  # 共享质量门禁 API (P1-3)
app.include_router(dashboard.router)  # 数据看板 API (P0-2)
app.include_router(cards.router)  # 卡片 DSL HTTP 服务（图文渲染链路）
app.include_router(feedback.router)  # 用户反馈 API（点赞/点踩/重试）
app.include_router(internal.router)  # 内部端点：能力服务进度事件回推（五期-C）
app.include_router(models.router)  # BYOK 动态模型管理 API
app.include_router(workflows.router)  # 平台发布适配器 API（小红书/微博/公众号）
app.include_router(mcp_bridge.router)  # MCP 桥接 API（浏览器扩展中转）

# 挂载 uploads 目录为静态文件服务（选题池封面图/详情图 + 用户头像）
_upload_dir = Path(os.environ.get("UPLOAD_DIR", "uploads"))
_upload_dir.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(_upload_dir)), name="uploads")

# 挂载 outputs 目录：平台产物（卡片图/视频）以 /outputs/<相对路径> 对外暴露
# 与 output_index 使用同一套解析逻辑，保证「扫描到的产物」与「静态可访问路径」指向同一目录
from app.services.output_index import output_root as _resolve_output_root

_outputs_dir = _resolve_output_root()
if _outputs_dir is not None:
    app.mount("/outputs", StaticFiles(directory=str(_outputs_dir)), name="outputs")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)