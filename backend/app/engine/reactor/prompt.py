"""Reactor system prompt for the ReAct loop.

Prompt is assembled from modular template files under templates/:
  - base.md        : identity, tools, workflow, output format, rules
  - domain_xhs.md  : 小红书 domain knowledge (swap for other domains)
  - discipline.md  : clarification + hallucination discipline
  - skills.md      : skill catalog (injected only when skills exist)

Adding a new domain or rule = adding a new .md file, zero edits to existing ones.
Inspired by Codex's prompt/templates/ architecture: each concern is an
independent template file, Python side renders with variable substitution.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic_core import PydanticUndefined

from app.engine.reactor.primitives import ALL_PRIMITIVES
from app.tools.skill_router import CATEGORY_META, SkillCategory, infer_category

TEMPLATES_DIR = Path(__file__).parent / "templates"

# 参数描述截断长度（字段说明）：保持 80 字，仅用于参数层
_DESC_MAX_CHARS = 80
# 目录层技能描述截断长度：需要完整保留「做什么 + 当用户…时使用」
_DESC_CATALOG_MAX_CHARS = 160
# 目录「必填」行的截断长度：必填字段是硬约束必须前置，但不能把目录撑爆
_REQUIRED_MAX_CHARS = 160
# 「当用户…时使用」片段（保留触发语料，兼容全角/半角句读）
_WHEN_TO_USE_RE = re.compile(r"当用户[^。；;]{0,150}?时使用")


def _load_template(name: str) -> str:
    """Load a prompt template file from templates/ directory."""
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def build_tool_descriptions() -> str:
    """Auto-generate tool descriptions from registered primitives."""
    sections: list[str] = []
    for p in ALL_PRIMITIVES:
        perms = ""
        if p.required_permissions:
            perm_str = ", ".join(perm.value for perm in p.required_permissions)
            perms = f" [requires: {perm_str}]"
        sections.append(f"- {p.name}{perms} — {p.description}")
    return "\n".join(sections)


def _field_type_name(finfo) -> str:
    """把字段注解映射为 prompt 友好的类型名（bool 判定须先于 int：bool 是 int 子类）。"""
    ann = finfo.annotation
    if ann is None:
        return "str"
    origin = getattr(ann, "__origin__", None)
    if origin is list:
        return "list"
    if ann is bool or (isinstance(ann, type) and issubclass(ann, bool)):
        return "bool"
    if ann is int or (isinstance(ann, type) and issubclass(ann, int)):
        return "int"
    if ann is float or (isinstance(ann, type) and issubclass(ann, float)):
        return "float"
    return "str"


def _render_schema_params(schema_cls, truncate: bool = True) -> str | None:
    """渲染 input_schema 为单行参数说明（不含「参数: 」前缀）。

    返回 None = 渲染失败（保留技能条目但不列参数）；
    返回 "" = schema 无字段（技能不接收参数）。
    truncate=False 用于二层 skill_doc（完整描述，不截断）。
    """
    try:
        fields = dict(getattr(schema_cls, "model_fields", None) or {})
    except Exception:
        return None
    parts: list[str] = []
    for fname, finfo in fields.items():
        fdesc = (finfo.description or "").strip()
        is_required = finfo.default is PydanticUndefined
        part = f"{fname}:{_field_type_name(finfo)}"
        if fdesc:
            part += f" — {fdesc[:_DESC_MAX_CHARS] if truncate else fdesc}"
        if not is_required:
            part += " (可选)"
        parts.append(part)
    return ", ".join(parts)


def _render_required_params(schema_cls, max_chars: int = _REQUIRED_MAX_CHARS) -> str:
    """只渲染「必填」字段为单行（`keyword:str — 说明`），无必填返回空串。

    为什么必填要单独进目录：目录层为控体积把独立参数行整体剥到了二层
    skill_doc，但 skill_doc 只在调用之后才到——含必填字段的技能因此第一次
    调用注定参数缺失（2026-10-29 实测连续多轮空参数失败）。必填是「不写就
    100% 失败」的硬约束，必须前置到目录；可选字段仍留在二层。
    """
    try:
        fields = dict(getattr(schema_cls, "model_fields", None) or {})
    except Exception:
        return ""
    parts: list[str] = []
    for fname, finfo in fields.items():
        if getattr(finfo, "default", PydanticUndefined) is not PydanticUndefined:
            continue
        fdesc = (finfo.description or "").strip()
        part = f"{fname}:{_field_type_name(finfo)}"
        if fdesc:
            part += f" — {fdesc[:_DESC_MAX_CHARS]}"
        parts.append(part)
    line = ", ".join(parts)
    return line[:max_chars]


def build_skill_doc(skill) -> str:
    """二层渐进披露（P2-2）：单技能完整说明，随 skill_call 首次返回。

    目录（一层）只保留 name + desc + 纪律 hint + 必填参数；
    完整参数 schema 与字段说明在此层披露，LLM 首调出错时
    可据此立即修正（等价 Claude Code「调用前读 SKILL.md」）。
    """
    lines: list[str] = []
    hint = (getattr(skill, "usage_hint", "") or "").strip()
    if hint:
        lines.append(hint)
    schema_cls = getattr(skill, "input_schema", None)
    params = _render_schema_params(schema_cls, truncate=False) if schema_cls is not None else None
    if params:
        lines.append(f"参数: {params}")
    return "\n".join(lines)


def _truncate_desc(desc: str, limit: int = _DESC_CATALOG_MAX_CHARS) -> str:
    """目录层描述截断：句子感知 + 保留「当用户…时使用」片段。

    关键不变量：
    - 任何被截断的条目以 `…` 结尾；
    - 原描述含「当用户…时使用」且片段长度 ≤ limit 时，结果必须包含该片段
      （触发语料是模型匹配用户措辞的依据，硬切会直接切掉它）。
    """
    text = re.sub(r"\s+", " ", (desc or "").strip())
    if len(text) <= limit:
        return text
    match = _WHEN_TO_USE_RE.search(text)
    if match:
        clause = match.group(0)
        if len(clause) >= limit:
            return clause[: limit - 1] + "…"
        prefix = text[: match.start()].rstrip("、，,;； ")
        # 预留 1 字给结尾的 `…`，保证结果长度不超过 limit
        room = max(0, limit - len(clause) - 1)
        prefix = prefix[:room].rstrip("、，,;； ")
        return (prefix + clause) + "…"
    cut = max(text.rfind("。", 0, limit), text.rfind("；", 0, limit), text.rfind(";", 0, limit))
    # cut 是标点下标，text[:cut+1] 含标点；再追加 `…` 前须确认总长 <= limit
    if cut >= 40 and cut + 2 <= limit:
        return text[: cut + 1] + "…"
    return text[: limit - 1] + "…"


def _append_usage_hint(lines: list[str], hint: str, indent: str) -> None:
    """逐行追加 usage_hint（跳过空行），统一缩进。"""
    for hl in (hint or "").splitlines():
        hl = hl.strip()
        if hl:
            lines.append(f"{indent}{hl}")


def build_skill_catalog(
    skills: list | None,
    core_skill_names: list[str] | None = None,
) -> str:
    """从 session._skills 生成分层技能目录（L0 分类摘要 + 常驻 + L1 名单）。

    skills 为 ReactorSession._skills（SkillRegistry 各 node_type 的实例/类）。
    返回空字符串表示无技能可用（不改写 prompt）。

    结构：
    - L0 分类摘要：每类数量 + CATEGORY_META.examples 代表技能
    - L0 常驻技能：core_skill_names ∩ 技能池，展开截断描述 + 必填 + usage_hint
    - L1 其他技能：按类别只列名字；usage_hint 作为纪律行保留（安全约束）
    """
    if not skills:
        return ""
    named_skills = [s for s in skills if getattr(s, "name", "")]
    if not named_skills:
        return ""
    core_names = set(core_skill_names or [])

    grouped: dict[SkillCategory, list] = {}
    for s in named_skills:
        grouped.setdefault(infer_category(s), []).append(s)

    lines: list[str] = [
        "### 技能分类（不确定用哪个时，先调 find_skills 检索；find_skills 是工具，不要放进 skill_call）"
    ]
    for cat in SkillCategory:
        group = grouped.get(cat) or []
        if not group:
            continue
        meta = CATEGORY_META[cat]
        # 示例必须取自当前技能池：filtered 会话不得宣传池外技能；
        # 池内交集不足 3 个时用该类池内技能补足（保持池内注册顺序）。
        category_names = [getattr(s, "name", "") for s in group]
        pool_name_set = set(category_names)
        examples = [n for n in meta.examples if n in pool_name_set]
        if len(examples) < 3:
            for name in category_names:
                if len(examples) >= 3:
                    break
                if name not in examples:
                    examples.append(name)
        lines.append(
            f"- {meta.icon} {meta.label}({cat.value})：{len(group)} 个，如 {'、'.join(examples)}"
        )

    core_skills = [s for s in named_skills if getattr(s, "name", "") in core_names]
    if core_skills:
        lines.append("")
        lines.append("### 常驻技能（直接可用）")
        for s in core_skills:
            name = getattr(s, "name", "")
            desc = _truncate_desc(getattr(s, "description", "") or "")
            lines.append(f"- {name} — {desc}")
            schema_cls = getattr(s, "input_schema", None)
            required_line = _render_required_params(schema_cls) if schema_cls is not None else ""
            if required_line:
                lines.append(f"  必填: {required_line}")
            _append_usage_hint(lines, getattr(s, "usage_hint", "") or "", "  ")

    other_skills = [s for s in named_skills if getattr(s, "name", "") not in core_names]
    if other_skills:
        lines.append("")
        lines.append("### 其他技能（按类别列出；不确定时先调 find_skills）")
        other_grouped: dict[SkillCategory, list] = {}
        for s in other_skills:
            other_grouped.setdefault(infer_category(s), []).append(s)
        for cat in SkillCategory:
            group = other_grouped.get(cat) or []
            if not group:
                continue
            meta = CATEGORY_META[cat]
            names = "、".join(getattr(s, "name", "") for s in group)
            lines.append(f"**{meta.icon} {meta.label}（{len(group)}）**：{names}")
            for s in group:
                hint = (getattr(s, "usage_hint", "") or "").strip()
                if not hint:
                    continue
                lines.append(f"  - {getattr(s, 'name', '')} 用法说明：")
                _append_usage_hint(lines, hint, "    ")

    return "\n".join(lines)


def build_skill_catalog_section(
    skills: list | None,
    core_skill_names: list[str] | None = None,
) -> str:
    """完整「可用技能」段（分层目录 + skill_call/find_skills 用法）；无技能返回空串。

    Rendered from templates/skills.md — adding/changing skill protocol
    rules = editing that file, zero edits to Python.
    """
    catalog = build_skill_catalog(skills, core_skill_names)
    if not catalog:
        return ""
    return "\n" + _load_template("skills.md").format(skill_catalog=catalog)


def build_design_context_block(
    user_message: str = "",
    creation_type: str | None = None,
) -> str:
    """动态设计系统块（P2-3）：不进 system prompt，由调用方以独立
    消息注入（如 _build_initial_messages 的第二条 system 消息）。

    system prompt 因此完全静态 → 多轮对话间 LLM 前缀缓存可命中
    （动态内容挪到缓存前缀之外的动态区）。
    """
    if not (user_message or creation_type):
        return ""
    try:
        from app.agents.prompts.references.design_system_injector import build_design_system_block

        return (
            build_design_system_block(
                user_message=user_message,
                creation_type=creation_type,
                mode="summary",
            )
            or ""
        )
    except Exception:
        return ""


def get_reactor_system_prompt(
    skills: list | None = None,
    user_message: str = "",
    creation_type: str | None = None,
    core_skill_names: list[str] | None = None,
) -> str:
    """Build the full system prompt by assembling modular template files.

    Templates loaded from templates/ directory (Codex-style architecture):
      base.md        — identity, tools, workflow, output format, rules
      domain_xhs.md  — 小红书 domain knowledge
      discipline.md  — clarification + hallucination discipline
      skills.md      — skill catalog (only when skills exist)

    Adding a new domain or rule = adding a new .md file + one append line.
    Zero edits to existing template files or Python code.

    P2-3：system prompt 不再拼接 design 动态块（由 build_design_context_block
    单独构建、调用方注入动态区）；user_message/creation_type 参数保留仅为
    签名兼容，不参与组装。

    渐进式披露：core_skill_names 由能力层（agents 装配处）注入，本文件不
    硬编码任何业务技能名（engine 纯净度契约）。
    """
    tool_descriptions = build_tool_descriptions()
    parts: list[str] = [
        _load_template("base.md").format(tool_descriptions=tool_descriptions),
        _load_template("domain_xhs.md"),
        _load_template("discipline.md"),
    ]

    catalog_section = build_skill_catalog_section(skills, core_skill_names)
    if catalog_section:
        parts.append(catalog_section)

    return "\n\n".join(parts)
