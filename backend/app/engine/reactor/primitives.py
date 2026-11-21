"""Reactor thin primitives: one function, one input, one output.

Each primitive wraps an existing Skill or direct API call into a minimal,
composable unit that the ReactorSession's ReAct loop can dispatch.
No prompt templates, no fallback logic, no orchestration — just raw capability.

Three domains:
  Domain 1 — File ops (reactor-native): read/write/edit/bash/glob/grep
  Domain 2 — Platform API (XHS-specific): search/publish/image_gen/image_analyze
  Domain 3 — LLM reasoning (universal): llm_generate
"""

from __future__ import annotations

import inspect
import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any

from pydantic import ValidationError
from pydantic_core import PydanticUndefined

from app.engine.schemas import Permission

logger = logging.getLogger(__name__)

_MEM_ADDR_RE = re.compile(r"0x[0-9A-Fa-f]{4,}")


def _sanitize_error_text(text: str) -> str:
    """抹掉异常文本里的对象内存地址（防 LLM 把「有个对象」误读成链路故障）。"""
    return _MEM_ADDR_RE.sub("0x…", text)


def _field_type_name(finfo: Any) -> str:
    """字段注解 → prompt 友好类型名（bool 判定须先于 int：bool 是 int 子类）。"""
    ann = getattr(finfo, "annotation", None)
    if ann is None:
        return "str"
    if getattr(ann, "__origin__", None) is list:
        return "list"
    if ann is bool or (isinstance(ann, type) and issubclass(ann, bool)):
        return "bool"
    if ann is int or (isinstance(ann, type) and issubclass(ann, int)):
        return "int"
    if ann is float or (isinstance(ann, type) and issubclass(ann, float)):
        return "float"
    return "str"


def _schema_param_spec(schema_cls: Any) -> list[dict[str, Any]]:
    """input_schema → [{name, type, required, description}]；无 schema 返回 []。"""
    fields = dict(getattr(schema_cls, "model_fields", None) or {})
    spec: list[dict[str, Any]] = []
    for fname, finfo in fields.items():
        spec.append(
            {
                "name": fname,
                "type": _field_type_name(finfo),
                "required": getattr(finfo, "default", PydanticUndefined) is PydanticUndefined,
                "description": (getattr(finfo, "description", "") or "").strip(),
            }
        )
    return spec


def _skill_input_error(
    skill_name: str,
    schema_cls: Any,
    received: dict[str, Any],
    err: ValidationError,
) -> dict[str, Any]:
    """把 Pydantic 校验失败翻译成 LLM 可执行的修复指令。

    为什么不用 str(err)：Pydantic 原文会带 input_value={'…': <object at 0x…>}，
    LLM 读到的是「框架往里塞了个对象然后坏了」，于是把「我漏了字段」误判成
    「链路 bug」并放弃重试（2026-10-29 某搜索技能五连败实测）。
    这里只取 loc/msg/type，并把该技能的全部字段规格一并返回。
    """
    issues: list[dict[str, Any]] = []
    for item in err.errors():
        loc = item.get("loc") or ()
        issues.append(
            {
                "field": ".".join(str(p) for p in loc) or "(root)",
                "reason": str(item.get("msg") or ""),
                "type": str(item.get("type") or ""),
            }
        )

    spec = _schema_param_spec(schema_cls)
    required = [p["name"] for p in spec if p["required"]]
    missing = [i["field"] for i in issues if i["type"] == "missing"]
    received_keys = sorted(k for k in received if not k.startswith("_") and k != "llm")

    if missing:
        head = f"missing required field(s): {', '.join(missing)}"
    else:
        head = "; ".join(f"{i['field']}: {i['reason']}" for i in issues) or "invalid arguments"

    example = {p["name"]: f"<{p['type']}>" for p in spec if p["required"]}
    error = (
        f"skill {skill_name} rejected your arguments — {head}. "
        f"required fields: {', '.join(required) or '(none)'}; "
        f"you passed: {', '.join(received_keys) or '(nothing)'}. "
        f"Retry with: "
        f'{{"skill": "{skill_name}", "arguments": {json.dumps(example, ensure_ascii=False)}}}'
    )
    return {
        "ok": False,
        "error": error,
        "missing_fields": missing,
        "invalid_fields": issues,
        "received_fields": received_keys,
        "expected_params": spec,
        "retryable": True,
        "hint": "这是参数问题，不是系统故障：按 expected_params 补齐字段后重试，不要原样重发。",
    }


class Primitive(ABC):
    """Thin primitive base class.

    Unlike Skill, a Primitive:
    - Has no prompt template, no fallback, no internal orchestration
    - Does one thing and returns a dict
    - Is composable: the LLM decides which primitives to call in what order
    """

    name: str = ""
    description: str = ""
    required_permissions: list[Permission] = []

    @abstractmethod
    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError

    def info(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "required_permissions": [p.value for p in self.required_permissions],
        }


# ============================================================================
# Domain 1: File operations (reactor-native)
# ============================================================================


class FileReadPrimitive(Primitive):
    name = "file_read"
    description = (
        "读取文件内容。输入 path（相对当前工作目录 cwd），"
        "可选 offset（起始行号）和 limit（最多读取行数）。"
        "返回文件内容、行数、文件大小。"
    )
    required_permissions = [Permission.FILE_READ]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        # 内核核心实现（file_ops_core），不再 import 技能层
        import asyncio as _aio

        from app.engine.reactor.file_ops_core import read_file

        return await _aio.to_thread(
            read_file, kwargs.get("path", ""), kwargs.get("offset", 0), kwargs.get("limit", 200)
        )


class FileWritePrimitive(Primitive):
    name = "file_write"
    description = "写入文件（原子写入，不会写到一半崩溃）。" "输入 path 和 content。返回写入结果。"
    required_permissions = [Permission.FILE_WRITE]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        import asyncio as _aio

        from app.engine.reactor.file_ops_core import write_file

        return await _aio.to_thread(write_file, kwargs.get("path", ""), kwargs.get("content", ""))


class FileEditPrimitive(Primitive):
    name = "file_edit"
    description = (
        "精确替换文件中的文本片段。"
        "输入 path、old_string、new_string。"
        "old_string 必须在文件中唯一匹配，否则拒绝替换。"
    )
    required_permissions = [Permission.FILE_WRITE]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        import asyncio as _aio

        from app.engine.reactor.file_ops_core import edit_file

        return await _aio.to_thread(
            edit_file,
            kwargs.get("path", ""),
            kwargs.get("old_string", ""),
            kwargs.get("new_string", ""),
        )


class BashPrimitive(Primitive):
    name = "bash"
    description = (
        "执行 shell 命令。白名单限制：git/ls/cat/head/tail/wc/find/grep/glob/ffmpeg 等"
        "（不含 python/node/npm）。只读命令由 Python 原生实现，跨平台一致。"
        "输入 command，可选 cwd（相对当前工作目录，默认当前工作目录）和 timeout（超时秒数，默认15）。"
        "返回 stdout、stderr、exit_code。"
    )
    required_permissions = [Permission.BASH_EXEC]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.tools.dev_tools import BashSkill

        return await BashSkill().execute(kwargs)


class GlobPrimitive(Primitive):
    name = "glob"
    description = (
        "按模式搜索文件路径。输入 pattern（如 **/*.py, src/**/*.tsx），"
        "可选 path（相对当前工作目录 cwd 的根，默认 .）和 limit（最大匹配数）。返回文件路径列表。"
    )
    required_permissions = [Permission.FILE_READ]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.tools.dev_tools import GlobSkill

        return await GlobSkill().execute(kwargs)


class GrepPrimitive(Primitive):
    name = "grep"
    description = (
        "按正则搜索文件内容。输入 pattern（正则表达式）和 path（相对当前工作目录 cwd 的文件或目录），"
        "可选 glob（文件名过滤）、ignore_case、max_matches。返回匹配行。"
    )
    required_permissions = [Permission.FILE_READ]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.tools.dev_tools import GrepSkill

        return await GrepSkill().execute(kwargs)


# ============================================================================
# Domain 2: Platform API — 已迁移至 skill_call
# ============================================================================
# XhsSearchPrimitive  → skill_call(搜索类技能)
# ImageGenPrimitive   → skill_call(生图类技能)
# ImageReadPrimitive  → skill_call(skill="file_read") + base64
# ImageAnalyzePrimitive → skill_call(图片理解类技能)
#
# 这些业务能力不再作为内核 Primitive，统一走 SkillCallPrimitive 桥接。
# 如需恢复，在 capabilities/ 下注册对应 Skill 即可。


# ============================================================================
# Domain 3: LLM reasoning (universal)
# ============================================================================


class LLMGeneratePrimitive(Primitive):
    name = "llm_generate"
    description = (
        "调用大语言模型生成文本。可用于任何文本任务："
        "文案撰写、内容分析、合规审核、翻译、规划、代码生成等。"
        "输入 prompt（你构造的提示词），可选 max_tokens（默认2000）、"
        "temperature（默认0.7）。返回生成的文本和 token 用量。"
    )
    required_permissions = []

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.engine.factory import get_deepseek_llm

        prompt = kwargs.get("prompt", "")
        max_tokens = kwargs.get("max_tokens", 2000)
        temperature = kwargs.get("temperature", 0.7)

        if not prompt:
            return {"ok": False, "error": "prompt is required"}

        llm = get_deepseek_llm(temperature=temperature)
        if llm is None:
            return {"ok": False, "error": "LLM unavailable (no API key or adapter)"}

        try:
            result = await llm.chat(
                messages=[{"role": "user", "content": prompt}],
            )
            return {
                "ok": True,
                "text": result.get("content", ""),
                "reasoning_content": result.get("reasoning_content"),
                "token_usage": result.get("token_usage", 0),
            }
        except Exception as e:
            logger.exception("[llm_generate] LLM call failed")
            return {"ok": False, "error": str(e)}


class ViralScorePrimitive(Primitive):
    name = "viral_score"
    description = (
        "对搜索结果做爆款因子评分（纯规则计算，0 LLM token 消耗）。"
        "输入 results（搜索结果列表）。返回带评分指标的结果和排序。"
    )
    required_permissions = []

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.tools.viral_analyzer import analyze_viral

        results = kwargs.get("results", [])
        if not results:
            return {"ok": False, "error": "results is required and must be non-empty"}

        try:
            scored = analyze_viral(results)
            return {"ok": True, "results": scored}
        except Exception as e:
            logger.exception("[viral_score] analysis failed")
            return {"ok": False, "error": str(e)}


class ContentCheckPrimitive(Primitive):
    name = "content_check"
    description = (
        "内容合规检查（纯规则，0 LLM token 消耗）。"
        "输入 text（待检查文本）。返回是否通过和具体问题列表。"
    )
    required_permissions = []

    _SENSITIVE_PATTERNS: list[str] = [
        "包治百病",
        "根治",
        "特效药",
        "投资回报",
        "稳赚不赔",
        "年化收益",
        "包过",
        "代考",
    ]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        text = kwargs.get("text", "")
        if not text:
            return {"ok": True, "passed": True, "issues": []}

        issues: list[dict[str, str]] = []
        for pattern in self._SENSITIVE_PATTERNS:
            if pattern in text:
                issues.append(
                    {
                        "type": "sensitive_word",
                        "pattern": pattern,
                        "severity": "high",
                    }
                )

        return {
            "ok": True,
            "passed": len(issues) == 0,
            "issues": issues,
        }


class SkillCallPrimitive(Primitive):
    """调用平台技能（Skill）——对话 ReAct 入口与 Skill 体系的唯一桥（P0-1）。

    背景：reactor 原有 13 个基础工具够不到 SkillRegistry 里的业务技能，
    内核由此把 SkillRegistry 的全部技能暴露给 LLM：
    LLM 输出 {"name": "skill_call", "arguments": {"skill": "技能名",
    "arguments": {...}}} → 这里解析 class → 注入 user_id/workflow_id → execute。
    技能选择与专属用法指引由系统提示的「可用技能」段提供
    （来自各技能的 usage_hint，内核零业务知识）。

    - skill 返回 dict 原样作为 observation；抛错按 {"ok": False, "error"} 返回，
      让 ReAct 循环可以观察失败并换路（降级/重试），不中断循环。
    """

    name = "skill_call"
    description = (
        "调用平台技能（完整业务能力）。技能清单与各技能的专属用法说明"
        "见系统提示的「可用技能」一节，参数以该技能的 input schema 为准。"
        "返回技能执行结果或错误信息（error 时可换参数重试）。"
    )
    required_permissions = []

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.core.skill_registry import (
            ensure_builtin_skills_registered,
            get_skill_class_by_name,
        )
        from app.engine.schemas import WorkflowContext

        ensure_builtin_skills_registered()

        skill_name = (kwargs.get("skill") or "").strip()
        arguments = kwargs.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        user_id = str(kwargs.get("_user_id") or "")
        workflow_id = str(kwargs.get("_workflow_id") or "")

        if not skill_name:
            _fallback_name = (kwargs.get("name") or "").strip()
            if _fallback_name and _fallback_name != "skill_call":
                skill_name = _fallback_name
                logger.info(f"[skill_call] promoted kwargs.name='{_fallback_name}' → skill_name")

        if not skill_name:
            return {
                "ok": False,
                "error": 'skill_call requires \'skill\' (skill name). Correct format: {"name": "skill_call", "arguments": {"skill": "技能名", "arguments": {该技能参数}}}. The skill name must come from the available skills list in your context, not invented.',
            }
        if not user_id:
            return {"ok": False, "error": "skill_call missing user context (_user_id)"}

        try:
            skill_cls = get_skill_class_by_name(skill_name, user_id=user_id)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if skill_cls is None:
            return {
                "ok": False,
                "error": f"unknown skill: {skill_name}",
                "did_you_mean": self._did_you_mean(skill_name, user_id, kwargs),
                "hint": "技能名见系统提示「可用技能」清单；也可先调 find_skills 检索",
            }

        # 空探针：技能有必填参数但本次一个都没给 → 不执行，只回参数说明书。
        # 为什么：目录（一层）剥掉了独立参数行，LLM 首调常只报技能名（
        # 2026-10-29 实测连续多轮空参数失败）。若照样执行，必然以校验失败
        # 结束、白白消耗一轮迭代；直接返回 expected_params 相当于把「读
        # SKILL.md」这一步做进框架，与 skills.md 的承诺一致。
        # 全可选 schema（如 .md 驱动的四字段技能）不走此分支：空参数是合法调用。
        _spec = _schema_param_spec(getattr(skill_cls, "input_schema", None))
        _required = [p for p in _spec if p["required"]]
        if _required and not arguments:
            logger.info(
                "[skill_call] probe call for %s (no arguments, %d required) → returning spec only",
                skill_name,
                len(_required),
            )
            return {
                "ok": True,
                "probe": True,
                "skill": skill_name,
                "note": (
                    "未执行：该技能有必填参数，但本次调用没有提供 arguments。"
                    "请按 required_params 补齐后重新调用 skill_call。"
                ),
                "required_params": _required,
                "expected_params": _spec,
            }

        skill = skill_cls()
        inputs: dict[str, Any] = dict(arguments)
        turn_id = str(kwargs.get("_turn_id") or "")
        inputs["_context"] = WorkflowContext(
            workflow_id=workflow_id,
            node_id="reactor_skill_call",
            user_id=user_id,
            account_id="",
        )
        inputs["_workflow_id"] = workflow_id
        if turn_id:
            inputs["_turn_id"] = turn_id

        if "llm" not in inputs or inputs["llm"] is None:
            from app.engine.factory import get_deepseek_llm

            _llm = get_deepseek_llm(model="deepseek-chat")
            if _llm is not None:
                inputs["llm"] = _llm
            else:
                logger.warning(
                    "[skill_call] get_deepseek_llm(model='deepseek-chat') returned None; "
                    "skill %s may fail with 'LLM not available'",
                    skill_name,
                )

        try:
            raw = skill.execute(inputs)
            if inspect.isasyncgen(raw):
                result = None
                async for chunk in raw:
                    result = chunk
                if result is None:
                    result = {"ok": True, "message": "async generator yielded nothing"}
            else:
                result = await raw
        except ValidationError as e:
            logger.warning(
                "[skill_call] skill %s input validation failed: %s", skill_name, e.errors()
            )
            return _skill_input_error(
                skill_name, getattr(skill_cls, "input_schema", None), arguments, e
            )
        except Exception as e:
            logger.exception("[skill_call] skill %s failed", skill_name)
            return {
                "ok": False,
                "error": _sanitize_error_text(
                    f"skill {skill_name} failed: {type(e).__name__}: {e}"
                ),
            }

        if not isinstance(result, dict):
            result = {"ok": True, "value": result}
        result.setdefault("ok", True)
        result["_skill"] = skill_name
        return result

    @staticmethod
    def _did_you_mean(
        skill_name: str, user_id: str, kwargs: dict[str, Any]
    ) -> list[dict[str, str]]:
        """未命中技能的近似候选：池优先、全局注册表补齐，最多 5 条。

        dispatch 期间的权威技能池/用户身份经 ContextVar 传入（不进 tool args），
        kwargs 同名私有键仅作单测直调兜底。只读，不执行任何技能。
        """
        from app.core.skill_registry import SkillRegistry
        from app.engine.protocol.skill_context import current_skill_pool, current_user_id
        from app.tools.skill_router import search_skills

        ctx_pool = current_skill_pool.get()
        pool = list(ctx_pool) if ctx_pool else list(kwargs.get("_skill_pool") or [])
        ctx_user_id = current_user_id.get()
        uid = str(ctx_user_id or kwargs.get("_user_id") or user_id or "")

        candidates: list[Any] = []
        seen: set[str] = set()
        for skill in pool:
            name = str(getattr(skill, "name", "") or "")
            if name and name not in seen:
                seen.add(name)
                candidates.append(skill)
        try:
            for cls in SkillRegistry.instance().iter_skill_classes(user_id=uid):
                name = str(getattr(cls, "name", "") or "")
                if not name or name in seen:
                    continue
                seen.add(name)
                try:
                    candidates.append(cls())
                except Exception:
                    candidates.append(cls)
        except Exception:
            logger.debug("[skill_call] global skill lookup failed for suggestions")

        try:
            matches = search_skills(candidates, skill_name, top_k=5)
        except Exception:
            logger.debug("[skill_call] suggestion search failed for %s", skill_name)
            return []
        return [
            {
                "name": r["name"],
                "description": str(getattr(r["skill"], "description", "") or "")[:80],
            }
            for r in matches
        ]


_FIND_SKILLS_DESC_MAX = 400
_FIND_SKILLS_OUTPUT_MAX = 3000
_FIND_SKILLS_GLOBAL_TOP_K = 3
# category-only 模式下前 30 条附带的描述上限（spec §4.3：80 字以内）
_FIND_SKILLS_CATEGORY_DESC_MAX = 80


class FindSkillsPrimitive(Primitive):
    """按需检索技能（渐进式披露的 L2 发现工具）。

    目录（L0/L1）只列名字与截断描述；LLM 不确定该用哪个技能时调本工具，
    拿到完整描述、usage_hint 和必填参数后再用 skill_call 执行。
    检索顺序：当前会话技能池优先，不足时兜底全局注册表（最多补 3 条），
    每条结果标 source=pool/global，池内同名优先。只读，不执行任何技能。
    """

    name = "find_skills"
    description = (
        "按关键词检索可用技能（只读，不执行）。先搜当前会话技能池（source=pool），"
        "不足时兜底检索全部已注册技能（source=global，最多补 3 条）；"
        "top_k 控制返回条数（默认 8，上限 15）。"
        "返回技能名、类别、来源、完整描述、用法提示和必填参数。"
        "不确定该用哪个技能时先调它；不传 query 时返回各类别数量与代表技能，"
        "只传 category 时列出该类别全部技能（前 30 个附描述）。"
        "确定目标后用 skill_call 调用。"
    )
    required_permissions = []

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.engine.protocol.skill_context import current_skill_pool, current_user_id
        from app.tools.skill_router import search_skills

        query = str(kwargs.get("query") or "").strip()
        category = str(kwargs.get("category") or "").strip()
        try:
            top_k = int(kwargs.get("top_k") or 8)
        except (TypeError, ValueError):
            top_k = 8
        top_k = max(1, min(15, top_k))
        # 权威上下文经 ContextVar 传入（不进 tool args）；kwargs 兜底供单测直调。
        ctx_pool = current_skill_pool.get()
        pool = list(ctx_pool) if ctx_pool else list(kwargs.get("_skill_pool") or [])
        ctx_user_id = current_user_id.get()
        user_id = ctx_user_id if ctx_user_id else str(kwargs.get("_user_id") or "")

        if not query and not category:
            return self._category_digest(pool)
        if not query:
            # 只给 category：返回该类全部技能名（前 30 个附描述），不做 query 检索
            return self._category_listing(pool, category)

        matched: list[dict[str, Any]] = []
        seen: set[str] = set()
        for hit in search_skills(pool, query, category, top_k):
            entry = self._entry(hit, "pool", seen)
            if entry is not None:
                matched.append(entry)

        # 池内优先：池里出现过的名字（即便本次未命中）不再以 global 身份补位。
        seen.update(str(getattr(s, "name", "") or "") for s in pool)

        if len(matched) < top_k:
            from app.core.skill_registry import SkillRegistry

            global_skills: list[Any] = []
            for cls in SkillRegistry.instance().iter_skill_classes(user_id):
                try:
                    instance = cls()
                except Exception:
                    logger.debug("[find_skills] instantiate global skill failed: %r", cls)
                    continue
                gname = str(getattr(instance, "name", "") or "")
                if gname and gname not in seen:
                    global_skills.append(instance)
            for hit in search_skills(global_skills, query, category, _FIND_SKILLS_GLOBAL_TOP_K):
                entry = self._entry(hit, "global", seen)
                if entry is not None:
                    matched.append(entry)

        # 总输出上限：从末尾丢弃条目，保留高分结果。
        kept: list[dict[str, Any]] = []
        used = 0
        for entry in matched:
            size = len(json.dumps(entry, ensure_ascii=False))
            if kept and used + size > _FIND_SKILLS_OUTPUT_MAX:
                break
            kept.append(entry)
            used += size
        matched = kept

        if not matched:
            return {
                "ok": True,
                "query": query,
                "matched": [],
                "total_matched": 0,
                "hint": (
                    "未命中，可换关键词或用 "
                    "category=create/analyze/operate/audit/dev/platform 过滤后重试。"
                ),
            }

        return {
            "ok": True,
            "query": query,
            "matched": matched,
            "total_matched": len(matched),
            "hint": (
                "source=pool 为当前会话技能池，source=global 为全局兜底（最多 3 条）。"
                "确定目标后用 skill_call 调用。"
            ),
        }

    @staticmethod
    def _entry(hit: dict[str, Any], source: str, seen: set[str]) -> dict[str, Any] | None:
        skill = hit.get("skill")
        name = str(hit.get("name") or getattr(skill, "name", "") or "")
        if not name or name in seen:
            return None
        seen.add(name)

        description = str(getattr(skill, "description", "") or "").strip()
        if len(description) > _FIND_SKILLS_DESC_MAX:
            description = description[: _FIND_SKILLS_DESC_MAX - 1] + "…"

        cat = hit.get("category")
        category = str(getattr(cat, "value", cat) or "")

        entry: dict[str, Any] = {
            "name": name,
            "category": category,
            "source": source,
            "description": description,
            "required_params": [
                p
                for p in _schema_param_spec(getattr(skill, "input_schema", None))
                if p.get("required")
            ],
            "score": hit.get("score", 0),
        }
        hint = (getattr(skill, "usage_hint", "") or "").strip()
        if hint:
            entry["usage_hint"] = hint
        return entry

    @staticmethod
    def _category_listing(pool: list[Any], category: str) -> dict[str, Any]:
        """只给 category：列出该类全部技能名（hot 优先，前 30 个附 80 字描述）。

        spec §4.3：不传 query 但给了 category 时，模型需要一个可扫读的全类清单，
        而不是 search_skills 的 top_k 截断（那会按名字序返回，丢掉 hot 技能）。
        """
        from app.tools.skill_router import (
            SkillCategory,
            SkillPriority,
            infer_category,
            infer_priority,
        )

        try:
            cat = SkillCategory(category)
        except ValueError:
            valid = "/".join(c.value for c in SkillCategory)
            return {
                "ok": True,
                "query": "",
                "category": category,
                "matched": [],
                "total_matched": 0,
                "hint": f"未知类别：{category}。有效值：{valid}。",
            }

        skills = [s for s in pool if infer_category(s) == cat]
        order = {SkillPriority.HOT: 0, SkillPriority.WARM: 1, SkillPriority.COLD: 2}
        skills.sort(
            key=lambda s: (
                order.get(infer_priority(s, cat), 9),
                str(getattr(s, "name", "") or ""),
            )
        )

        matched: list[dict[str, Any]] = []
        for idx, skill in enumerate(skills):
            entry: dict[str, Any] = {
                "name": str(getattr(skill, "name", "") or ""),
                "category": cat.value,
                "source": "pool",
            }
            if idx < 30:
                desc = str(getattr(skill, "description", "") or "").strip()
                if len(desc) > _FIND_SKILLS_CATEGORY_DESC_MAX:
                    desc = desc[: _FIND_SKILLS_CATEGORY_DESC_MAX - 1] + "…"
                entry["description"] = desc
            matched.append(entry)

        total = len(matched)
        return {
            "ok": True,
            "query": "",
            "category": cat.value,
            "matched": matched,
            "total_matched": total,
            "hint": f"已列出全部 {total} 个名称，前 30 个附描述；可用 query 缩小范围。",
        }

    @staticmethod
    def _category_digest(pool: list[Any]) -> dict[str, Any]:
        from app.tools.skill_router import CATEGORY_META, SkillCategory, infer_category

        counts = {cat.value: 0 for cat in SkillCategory}
        names_by_cat: dict[SkillCategory, list[str]] = {}
        for skill in pool:
            cat = infer_category(skill)
            key = getattr(cat, "value", "")
            if key not in counts:
                continue
            counts[key] += 1
            name = str(getattr(skill, "name", "") or "")
            if name:
                names_by_cat.setdefault(cat, []).append(name)

        # examples：CATEGORY_META 代表技能 ∩ 当前池，不足 3 个用该类池内技能补足。
        # 池内无该类技能时不出现该 key（不宣传池外技能）。
        examples: dict[str, list[str]] = {}
        for cat in SkillCategory:
            names = names_by_cat.get(cat) or []
            if not names:
                continue
            name_set = set(names)
            picked = [n for n in CATEGORY_META[cat].examples if n in name_set]
            for name in names:
                if len(picked) >= 3:
                    break
                if name not in picked:
                    picked.append(name)
            examples[cat.value] = picked[:3]

        return {
            "ok": True,
            "categories": counts,
            "examples": examples,
            "hint": (
                "未提供 query：以上是当前会话技能池的分类数量与代表技能。"
                "用 query 检索具体技能，或用 category 列出该类全部技能。"
            ),
        }


class AskUserQuestionPrimitive(Primitive):
    """LLM 主动向用户提问——澄清决策权的主体（Layer 1）。

    和 Claude Code 的 AskUserQuestion 工具对齐：
    - LLM 自己决定什么时候拿不准需要问
    - 调这个工具，框架自动暂停循环、保存状态、发射 SSE 事件
    - 用户回答后，答案作为 observation 回喂 LLM，循环继续

    返回值复用现有 _awaiting_clarification 信号格式，
    _dispatch 中已有的暂停/保存/SSE 发射逻辑完全复用。
    """

    name = "ask_user_question"
    description = (
        "当你不确定用户的创作偏好时，主动向用户提问。"
        "传入 questions 列表（每个含 question + options），"
        "系统会暂停执行、向用户展示选项卡片、等用户回答后继续。"
        "只在真正拿不准时使用——用户已经明确表达过偏好时不要重复问。"
        "一次最多问 3 个最关键的问题。"
    )
    required_permissions = []

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        from app.agents.clarification_schema import (
            ClarificationBatch,
            ClarificationQuestion,
            ClarifyOption,
            QuestionType,
        )

        questions_raw = kwargs.get("questions", [])
        if not questions_raw or not isinstance(questions_raw, list):
            return {"ok": False, "error": "ask_user_question requires 'questions' list"}

        title = kwargs.get("title", "创作偏好确认")
        skill = kwargs.get("skill", "")

        clarification_questions: list[ClarificationQuestion] = []
        for i, q in enumerate(questions_raw):
            if not isinstance(q, dict):
                continue
            options_raw = q.get("options", [])
            options: list[ClarifyOption] = []
            for opt in options_raw:
                if isinstance(opt, dict):
                    # value 缺失时回退 label，保证选项值唯一——
                    # 否则所有选项 value 同为 ""，前端单选会整列全选
                    label = str(opt.get("label", ""))
                    value = str(opt.get("value", "") or label)
                    if not value:
                        value = f"option_{len(options)}"
                    options.append(
                        ClarifyOption(
                            label=label,
                            value=value,
                            description=str(opt.get("description", "")),
                            preview_url=str(opt.get("preview_url", "")),
                        )
                    )
                elif isinstance(opt, str):
                    options.append(ClarifyOption(label=opt, value=opt))
            qt_raw = q.get("type", "single_choice")
            try:
                qt = QuestionType(qt_raw)
            except ValueError:
                qt = QuestionType.single_choice
            clarification_questions.append(
                ClarificationQuestion(
                    id=q.get("id", f"q_{i}"),
                    source_skill=skill,
                    question=str(q.get("question", "")),
                    type=qt,
                    options=options,
                    required=q.get("required", True),
                    default=q.get("default", ""),
                )
            )

        if not clarification_questions:
            return {"ok": False, "error": "no valid questions provided"}

        batch = ClarificationBatch(
            batch_id=kwargs.get("batch_id", "ask_0"),
            title=title,
            description=kwargs.get("description", ""),
            questions=clarification_questions,
            batch_index=0,
            total_batches=1,
        )

        return {
            "_awaiting_clarification": True,
            "_clarification_prompt": title,
            "_clarification_skill": skill,
            "_clarification_arguments": kwargs.get("arguments", {}),
            "_clarification_batches": [batch.model_dump()],
        }


class WorkEditPrimitive(Primitive):
    name = "work_edit"
    description = (
        "修改用户当前正在查看的作品内容（仅草稿可用，采集/已发布作品是只读的）。"
        "只提交需要改的字段：title（标题）、content_text（正文）、"
        "tags（话题数组）、images（图片URL数组）、cover_img_url（封面）。"
        "未提交的字段保持原样，整体替换而非追加。"
        "写的是独立覆盖层，原始采集快照不动，随时可回溯。"
        "返回 work_patch（前端据此就地刷新作品，无需再次读取）。"
        "作品不是草稿时返回 ok=false，此时如实告诉用户当前是只读分析，不要声称已修改。"
    )
    required_permissions = [Permission.WORK_WRITE]

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        user_id = str(kwargs.get("_user_id") or "").strip()
        work_id = str(kwargs.get("work_id") or "").strip()
        if not user_id:
            return {"ok": False, "error": "缺少用户上下文，无法写入作品"}
        if not work_id:
            return {"ok": False, "error": "缺少作品上下文（work_id），无法定位要修改的作品"}

        raw: dict[str, Any] = {}
        for field in ("title", "content_text", "tags", "images", "cover_img_url"):
            value = kwargs.get(field)
            if value is not None:
                raw[field] = value
        if not raw:
            return {"ok": False, "error": "没有需要修改的字段"}

        from app.services.work_content_edit import (
            ContentEditRejected,
            apply_content_edit,
            normalize_edit,
            read_record_edit,
            save_record_edit,
        )

        try:
            edit = normalize_edit(raw)
        except ValueError as exc:
            return {"ok": False, "error": f"字段不合法：{exc}"}
        if not edit:
            return {"ok": False, "error": "没有需要修改的字段"}

        try:
            record = await save_record_edit(user_id, work_id, edit, require_status="draft")
        except LookupError as exc:
            return {"ok": False, "error": str(exc)}
        except ContentEditRejected as exc:
            return {
                "ok": False,
                "error": str(exc),
                "hint": "该作品是采集/已发布内容，本次对话只能做只读分析；要改内容请让用户先存为草稿。",
            }

        applied = apply_content_edit(
            {
                "title": record.title,
                "content_text": record.content_text,
                "tags": record.tags,
                "images": record.images,
                "cover_img_url": record.cover_img_url,
            },
            read_record_edit(record),
        )
        return {
            "ok": True,
            "content_status": record.content_status,
            "work_patch": {"work_id": work_id, "fields": edit, "applied": applied},
            "message": "已写入草稿覆盖层，原始快照保持不变",
        }


# ============================================================================
# All primitives registry
# ============================================================================

ALL_PRIMITIVES: list[Primitive] = [
    FileReadPrimitive(),
    FileWritePrimitive(),
    FileEditPrimitive(),
    BashPrimitive(),
    GlobPrimitive(),
    GrepPrimitive(),
    LLMGeneratePrimitive(),
    ViralScorePrimitive(),
    ContentCheckPrimitive(),
    SkillCallPrimitive(),
    FindSkillsPrimitive(),
    AskUserQuestionPrimitive(),
    WorkEditPrimitive(),
]

PRIMITIVES_BY_NAME: dict[str, Primitive] = {p.name: p for p in ALL_PRIMITIVES}
