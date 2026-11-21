"""dispatch 期间的权威上下文（ContextVar）。

为什么不用 tool args 传技能池：
- 技能池是活对象列表，进入 args 后 Guardian 的 `str(arguments)` 会膨胀
  （实测 14k+ 字符直接触发 DENY），HttpTransport 也无法 JSON 序列化；
- 池与用户身份是「后端已知的会话事实」，模型不应能通过 arguments 伪造。

因此 `_dispatch` 只在真正执行工具（transport.call）期间 set 这两个
ContextVar，结束/异常时 reset；primitive 在 execute 内读取，args 保持干净。
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

current_skill_pool: ContextVar[list[Any]] = ContextVar("current_skill_pool", default=[])
current_user_id: ContextVar[str] = ContextVar("current_user_id", default="")
