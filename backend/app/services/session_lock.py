"""会话回合锁：同一 session 同时只处理一个 agent 回合。

单进程用模块级 set 做原子占位（事件循环内无 await，天然互斥）；
多进程用 Redis SET NX EX 做跨进程互斥。Redis 不可用时降级为进程内锁，
不阻断对话；释放时只删除自己 token 对应的 key，避免误删别的进程的锁。
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from app.cache import redis_client

logger = logging.getLogger(__name__)

_PREFIX = "pulse:session:turn:"
_DEFAULT_TTL = 900

# 原子 compare-and-delete：避免 GET 与 DEL 之间锁过期、被其他进程抢到后误删。
_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

# 原子续期：只续自己 token 对应的锁，锁已易主则返回 0 并停止续期。
_RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
"""

# session_id -> 正在处理；进程内互斥，不跨进程。
_ACTIVE: set[str] = set()


class SessionTurnLock:
    """按 session_id 的回合锁。acquire 非阻塞，拿不到返回 False。"""

    def __init__(
        self,
        session_id: str,
        ttl: int = _DEFAULT_TTL,
        renew_interval: float | None = None,
    ) -> None:
        self.session_id = session_id
        self._key = f"{_PREFIX}{session_id}"
        self._token = uuid.uuid4().hex
        self._ttl = ttl
        self._renew_interval = (
            renew_interval if renew_interval is not None else max(30.0, ttl / 3)
        )
        self._renew_task: asyncio.Task | None = None
        self._held = False

    async def acquire(self) -> bool:
        if not self.session_id:
            return True
        if self.session_id in _ACTIVE:
            return False
        _ACTIVE.add(self.session_id)
        self._held = True

        if not redis_client.is_connected:
            return True

        try:
            ok = await redis_client._backend().set(
                self._key, self._token, nx=True, ex=self._ttl
            )
        except Exception as exc:  # noqa: BLE001 - Redis 故障不能阻断对话
            logger.warning(
                "[session-lock] redis acquire failed, process-local only: %s", exc
            )
            return True

        if not ok:
            _ACTIVE.discard(self.session_id)
            self._held = False
            return False

        self._start_renew()
        return True

    def _start_renew(self) -> None:
        """定期续期 Redis key，避免视频/口播长回合超过 TTL 后失去互斥。"""

        async def _renew() -> None:
            while self._held:
                await asyncio.sleep(self._renew_interval)
                if not self._held:
                    return
                try:
                    renewed = await redis_client._backend().eval(
                        _RENEW_SCRIPT,
                        1,
                        self._key,
                        self._token,
                        self._ttl,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 续期失败交给 TTL 兜底
                    logger.debug("[session-lock] renew failed: %s", exc)
                    continue
                if not renewed:
                    logger.warning(
                        "[session-lock] lock lost, stop renewing: %s", self.session_id
                    )
                    return

        self._renew_task = asyncio.create_task(
            _renew(), name=f"session-lock-renew-{self.session_id}"
        )

    async def release(self) -> None:
        if not self._held:
            return
        self._held = False
        if self._renew_task is not None:
            self._renew_task.cancel()
            self._renew_task = None
        _ACTIVE.discard(self.session_id)

        if not redis_client.is_connected:
            return
        try:
            await redis_client._backend().eval(
                _RELEASE_SCRIPT, 1, self._key, self._token
            )
        except Exception as exc:  # noqa: BLE001 - 锁会随 TTL 过期
            logger.debug("[session-lock] redis release failed: %s", exc)
