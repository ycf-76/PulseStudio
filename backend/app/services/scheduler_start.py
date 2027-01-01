"""启动进程内 APScheduler（仅持单实例锁的进程）。"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def ensure_scheduler_started(owned: bool) -> bool:
    """Start the process-local APScheduler once, only in the lock-owning worker.

    2026-12-06 修复：`pool_startup()` 被注释后，main.py 里注册的
    performance/task_plan/loop_state 任务从未真正 start()。这里统一启动。
    """
    if not owned:
        return False
    from capabilities.pool_monitor.scheduler import scheduler

    if not getattr(scheduler, "running", False):
        scheduler.start()
        logger.info("[scheduler] APScheduler started (scheduler-owned process)")
    return True
