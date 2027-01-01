"""Skill 智能路由架构。

三层路由策略解决 Skills 数量增长后的 LLM 选择问题：
  A. 两级路由 — system prompt 展示分类摘要，LLM 先选大类再选具体 Skill
  B. trigger_words 预筛 — 关键词匹配缩小候选集，减少 LLM 选择空间
  C. 分组加载 — hot/warm/cold 三档优先级，按需注入 tools schema

新增 Skill 时只需在 .md frontmatter 中设置 category 和 priority：
  ---
  node_type: plan
  name: my_new_skill
  category: create        # 可选，不设则从 node_type 推断
  priority: hot           # 可选，不设则从 category 推断
  ---

不设 category/priority 时自动推断，零配置也能工作。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class SkillCategory(str, Enum):
    CREATE = "create"
    ANALYZE = "analyze"
    OPERATE = "operate"
    AUDIT = "audit"
    DEV = "dev"
    PLATFORM = "platform"


class SkillPriority(str, Enum):
    HOT = "hot"
    WARM = "warm"
    COLD = "cold"


@dataclass(frozen=True)
class CategoryMeta:
    label: str
    icon: str
    description: str
    examples: tuple[str, ...] = ()


CATEGORY_META: dict[SkillCategory, CategoryMeta] = {
    SkillCategory.CREATE: CategoryMeta(
        "创作",
        "🎨",
        "文案/卡片/图文/视频脚本",
        ("compose_card_deck", "generate_video", "card_xiaohongshu"),
    ),
    SkillCategory.ANALYZE: CategoryMeta(
        "分析",
        "🔍",
        "诊断/复盘/数据/竞品分析",
        ("vl_analyze", "comment_insights", "topic_evaluator"),
    ),
    SkillCategory.OPERATE: CategoryMeta(
        "运营", "📊", "画像/排期/热点/策略", ("xhs_search", "content_calendar", "spawn_agent")
    ),
    SkillCategory.AUDIT: CategoryMeta(
        "审核", "🛡", "风险/合规/质量门禁", ("post_scorer", "persona_check", "publish_checklist")
    ),
    SkillCategory.DEV: CategoryMeta(
        "开发", "🛠", "文件/浏览器/工作流", ("file_read", "file_write", "file_edit")
    ),
    SkillCategory.PLATFORM: CategoryMeta(
        "平台",
        "🔌",
        "微信/飞书等外部平台",
        ("wechat_send_text", "feishu_wiki_doc", "wechat_send_file"),
    ),
}

NODE_TYPE_TO_CATEGORY: dict[str, SkillCategory] = {
    "plan": SkillCategory.OPERATE,
    "copywrite": SkillCategory.CREATE,
    "produce": SkillCategory.CREATE,
    "image_gen": SkillCategory.CREATE,
    "audit": SkillCategory.AUDIT,
    "analyze": SkillCategory.ANALYZE,
    "attribute": SkillCategory.ANALYZE,
    "discover": SkillCategory.ANALYZE,
    "search": SkillCategory.OPERATE,
    "publish": SkillCategory.OPERATE,
    "format": SkillCategory.CREATE,
    "caption_hashtag": SkillCategory.CREATE,
    "card_design": SkillCategory.CREATE,
    "social_content": SkillCategory.CREATE,
    "condense": SkillCategory.CREATE,
    "polish": SkillCategory.CREATE,
    "topic_evaluator": SkillCategory.ANALYZE,
    "quality_gate": SkillCategory.AUDIT,
    "dev": SkillCategory.DEV,
    "file": SkillCategory.DEV,
    "workflow": SkillCategory.DEV,
    "browser": SkillCategory.DEV,
    "web": SkillCategory.OPERATE,
    "wechat": SkillCategory.PLATFORM,
    "feishu": SkillCategory.PLATFORM,
    "wechat_send_file": SkillCategory.PLATFORM,
    "wechat_send_text": SkillCategory.PLATFORM,
    "feishu_file_ops": SkillCategory.PLATFORM,
    "feishu_wiki_doc": SkillCategory.PLATFORM,
    "feishu_bitable": SkillCategory.PLATFORM,
    "evolve": SkillCategory.ANALYZE,
}

CATEGORY_DEFAULT_PRIORITY: dict[SkillCategory, SkillPriority] = {
    SkillCategory.CREATE: SkillPriority.HOT,
    SkillCategory.OPERATE: SkillPriority.HOT,
    SkillCategory.ANALYZE: SkillPriority.WARM,
    SkillCategory.AUDIT: SkillPriority.WARM,
    SkillCategory.DEV: SkillPriority.COLD,
    SkillCategory.PLATFORM: SkillPriority.COLD,
}


def infer_category(skill: Any) -> SkillCategory:
    explicit = getattr(skill, "skill_category", "") or ""
    if explicit:
        try:
            return SkillCategory(explicit)
        except ValueError:
            pass
    nt = getattr(skill, "node_type", "") or ""
    return NODE_TYPE_TO_CATEGORY.get(nt, SkillCategory.OPERATE)


def infer_priority(skill: Any, category: SkillCategory | None = None) -> SkillPriority:
    explicit = getattr(skill, "skill_priority", "") or ""
    if explicit:
        try:
            return SkillPriority(explicit)
        except ValueError:
            pass
    cat = category or infer_category(skill)
    return CATEGORY_DEFAULT_PRIORITY.get(cat, SkillPriority.WARM)


@dataclass
class RoutingResult:
    selected_skills: list[Any]
    category_hint: str
    trigger_matched_skills: list[str]
    trigger_matched_categories: list[str]
    total_available: int
    total_selected: int


class SkillRouter:
    """Skill 智能路由器。

    组合三层策略：
    1. C 分组加载 — hot 始终注入，warm 按类别命中注入，cold 仅触发词命中注入
    2. B trigger_words 预筛 — 匹配用户消息的触发词，提升对应类别
    3. A 两级路由 — system prompt 中展示分类摘要，LLM 按类决策
    """

    def __init__(self, max_tools: int = 50, enforce_priority: bool = False) -> None:
        self.max_tools = max_tools
        # 二期：优先级过滤开关。False = 全量注入（当前主链路行为——registry 走
        # CREATION_TYPE_SKILLS 过滤，select_skills 无调用方）；True = hot 恒注入、
        # warm 按类别命中、cold 仅触发词命中，再按 max_tools 截断。
        # 供未来重新接线启用，契约测试锁定两种模式。
        self.enforce_priority = enforce_priority

    def select_skills(
        self,
        all_skills: list[Any],
        user_message: str,
    ) -> RoutingResult:
        """Trigger 匹配 + 分类提示（+ 可选优先级过滤）。

        enforce_priority=False（默认，保持现状）：
            1. 匹配 trigger_words → 标记 triggered Skills
            2. 生成 category_hint（system prompt 里的分类摘要）
        enforce_priority=True：
            3. hot 恒注入；warm 类别命中注入；cold 仅触发词命中注入
            4. 按 max_tools 截断（hot 优先保序）
        """
        msg_lower = user_message.lower()

        skill_info: list[dict[str, Any]] = []
        for s in all_skills:
            cat = infer_category(s)
            pri = infer_priority(s, cat)
            skill_info.append({"skill": s, "category": cat, "priority": pri})

        trigger_matched_names: set[str] = set()
        trigger_matched_cats: set[SkillCategory] = set()
        for info in skill_info:
            triggers = getattr(info["skill"], "trigger_words", []) or []
            matched = False
            for tw in triggers:
                if not tw or not isinstance(tw, str):
                    continue
                tw_lower = tw.lower()
                if tw_lower in msg_lower:
                    matched = True
                    break
                if len(tw_lower) >= 2 and tw_lower in msg_lower:
                    matched = True
                    break
            if not matched:
                for tw in triggers:
                    if not tw or not isinstance(tw, str):
                        continue
                    tw_lower = tw.lower()
                    core_chars = [c for c in tw_lower if c.strip() and "\u4e00" <= c <= "\u9fff"]
                    if len(core_chars) >= 2:
                        overlap = sum(1 for c in core_chars if c in msg_lower)
                        if overlap / len(core_chars) >= 0.6:
                            matched = True
                            break
            if matched:
                trigger_matched_names.add(getattr(info["skill"], "name", ""))
                trigger_matched_cats.add(info["category"])

        category_hint = self._build_category_hint(skill_info, trigger_matched_cats)

        if self.enforce_priority:
            # 选中顺序（P1 修复）：触发命中（任意档位，用户意图直接相关）
            # → hot（主力技能）→ warm 类别命中 → cold 名字命中。
            # 原顺序 hot 在前，而 hot 池可能超过 max_tools（实测 85/140），
            # 会导致触发命中的 warm/cold 技能被 hot 挤出目录。
            triggered = [
                i for i in skill_info if getattr(i["skill"], "name", "") in trigger_matched_names
            ]
            hot = [i for i in skill_info if i["priority"] == SkillPriority.HOT]
            warm_hit = [
                i
                for i in skill_info
                if i["priority"] == SkillPriority.WARM and i["category"] in trigger_matched_cats
            ]
            cold_hit = [
                i
                for i in skill_info
                if i["priority"] == SkillPriority.COLD
                and getattr(i["skill"], "name", "") in trigger_matched_names
            ]
            selected: list[Any] = []
            for group in (triggered, hot, warm_hit, cold_hit):
                for info in group:
                    if info["skill"] not in selected:
                        selected.append(info["skill"])
            selected = selected[: self.max_tools]
            return RoutingResult(
                selected_skills=selected,
                category_hint=category_hint,
                trigger_matched_skills=sorted(trigger_matched_names),
                trigger_matched_categories=[
                    c.value for c in sorted(trigger_matched_cats, key=lambda c: c.value)
                ],
                total_available=len(all_skills),
                total_selected=len(selected),
            )

        return RoutingResult(
            selected_skills=all_skills,
            category_hint=category_hint,
            trigger_matched_skills=sorted(trigger_matched_names),
            trigger_matched_categories=[
                c.value for c in sorted(trigger_matched_cats, key=lambda c: c.value)
            ],
            total_available=len(all_skills),
            total_selected=len(all_skills),
        )

    def _build_category_hint(
        self,
        skill_info: list[dict[str, Any]],
        active_categories: set[SkillCategory],
    ) -> str:
        cat_counts: dict[SkillCategory, int] = {}
        for info in skill_info:
            cat = info["category"]
            cat_counts[cat] = cat_counts.get(cat, 0) + 1

        lines: list[str] = []
        for cat in SkillCategory:
            meta = CATEGORY_META[cat]
            count = cat_counts.get(cat, 0)
            if count == 0:
                continue
            marker = "●" if cat in active_categories else "○"
            lines.append(f"{marker} **{meta.icon} {meta.label}**（{count}个）：{meta.description}")

        if active_categories:
            active_labels = [CATEGORY_META[c].label for c in active_categories]
            lines.append(f"\n> 当前请求可能涉及：{'、'.join(active_labels)}类，已自动加载对应工具")

        return "\n".join(lines)

    MAX_SKILL_COUNT = 150
    MAX_CHARS = 18000
    DESC_COMPACT_MAX = 220

    def build_routing_table(self, selected_skills: list[Any]) -> str:
        if not selected_skills:
            return "- (当前无可用工具，直接回答用户问题)"

        skills = selected_skills[: self.MAX_SKILL_COUNT]
        truncated_count = len(selected_skills) - len(skills)

        grouped: dict[SkillCategory, list[Any]] = {}
        for s in skills:
            cat = infer_category(s)
            grouped.setdefault(cat, []).append(s)

        lines: list[str] = []
        for cat in SkillCategory:
            group = grouped.get(cat, [])
            if not group:
                continue
            meta = CATEGORY_META[cat]
            lines.append(f"\n### {meta.icon} {meta.label}")
            for s in group:
                name = getattr(s, "name", "?")
                display = getattr(s, "display_name", "") or name
                desc = getattr(s, "description", "") or ""
                triggers = getattr(s, "trigger_words", []) or []
                short_desc = desc[:80] + "…" if len(desc) > 80 else desc
                line = f"- **{display}** (`{name}`): {short_desc}"
                if triggers:
                    trigger_str = "、".join(f"「{t}」" for t in triggers[:5])
                    line += f"  — 触发词：{trigger_str}"
                lines.append(line)

        result = "\n".join(lines)

        if len(result) <= self.MAX_CHARS:
            if truncated_count > 0:
                result += (
                    f"\n\n⚠️ Skills truncated: included {len(skills)} of {len(selected_skills)}"
                )
            return result

        result = self._compact_routing_table(skills, grouped)
        if truncated_count > 0:
            total = len(selected_skills)
            included = len(skills)
            result += f"\n\n⚠️ Skills truncated: included {included} of {total}"
        return result

    def _compact_routing_table(
        self,
        skills: list[Any],
        grouped: dict[SkillCategory, list[Any]],
    ) -> str:
        """二叉搜索缩短描述，使路由表字符数 ≤ MAX_CHARS。"""
        lo, hi = 20, 80
        best_lines: list[str] | None = None
        for _ in range(6):
            mid = (lo + hi) // 2
            lines = self._build_routing_lines(grouped, desc_limit=mid, trigger_limit=3)
            text = "\n".join(lines)
            if len(text) <= self.MAX_CHARS:
                best_lines = lines
                hi = mid
            else:
                lo = mid + 1

        if best_lines is not None:
            return "\n".join(best_lines)

        lines = self._build_routing_lines(
            grouped, desc_limit=self.DESC_COMPACT_MAX, trigger_limit=0
        )
        text = "\n".join(lines)
        if len(text) <= self.MAX_CHARS:
            return text

        kept: list[str] = []
        total = 0
        for line in lines:
            if total + len(line) + 1 > self.MAX_CHARS:
                break
            kept.append(line)
            total += len(line) + 1
        return "\n".join(kept)

    def _build_routing_lines(
        self,
        grouped: dict[SkillCategory, list[Any]],
        desc_limit: int = 80,
        trigger_limit: int = 5,
    ) -> list[str]:
        lines: list[str] = []
        for cat in SkillCategory:
            group = grouped.get(cat, [])
            if not group:
                continue
            meta = CATEGORY_META[cat]
            lines.append(f"\n### {meta.icon} {meta.label}")
            for s in group:
                name = getattr(s, "name", "?")
                display = getattr(s, "display_name", "") or name
                desc = getattr(s, "description", "") or ""
                triggers = getattr(s, "trigger_words", []) or []
                short_desc = desc[:desc_limit] + "…" if len(desc) > desc_limit else desc
                line = f"- **{display}** (`{name}`): {short_desc}"
                if triggers and trigger_limit > 0:
                    trigger_str = "、".join(f"「{t}」" for t in triggers[:trigger_limit])
                    line += f"  — 触发词：{trigger_str}"
                lines.append(line)
        return lines

    def build_category_summary_for_system_prompt(
        self,
        all_skills: list[Any],
        active_categories: set[SkillCategory] | None = None,
    ) -> str:
        cat_counts: dict[SkillCategory, int] = {}
        for s in all_skills:
            cat = infer_category(s)
            cat_counts[cat] = cat_counts.get(cat, 0) + 1

        parts: list[str] = []
        for cat in SkillCategory:
            meta = CATEGORY_META[cat]
            count = cat_counts.get(cat, 0)
            if count == 0:
                continue
            active = (active_categories or set()) and cat in (active_categories or set())
            marker = "●" if active else "○"
            parts.append(f"{marker} {meta.icon}{meta.label}({count})")

        return " | ".join(parts)

    COMPACT_DESC_MAX = 50
    COMPACT_CATALOG_MAX_CHARS = 5000

    def build_compact_catalog(
        self, all_skills: list[Any], callable_names: frozenset[str] | None = None
    ) -> str:
        """全量紧凑目录：每个 Skill 一行摘要，按 category 分组。

        用途：注入 system prompt 的 {skill_routing} 占位符，
        让 LLM 看到全部可用工具的一行概览。

        callable_names: tools_schema 中实际可调用的 skill 名集。
            若提供，只列出这些 Skill，保证 catalog 与 tools_schema 一致，
            避免 LLM 看到目录里有但调不了的情况。
        """
        if not all_skills:
            return "- (当前无可用工具)"

        skills_to_list = all_skills
        if callable_names is not None:
            skills_to_list = [s for s in all_skills if getattr(s, "name", "") in callable_names]

        grouped: dict[SkillCategory, list[Any]] = {}
        for s in skills_to_list:
            cat = infer_category(s)
            grouped.setdefault(cat, []).append(s)

        lines: list[str] = []
        for cat in SkillCategory:
            group = grouped.get(cat, [])
            if not group:
                continue
            meta = CATEGORY_META[cat]
            lines.append(f"### {meta.icon} {meta.label}（{len(group)}个）")
            for s in group:
                name = getattr(s, "name", "?")
                display = getattr(s, "display_name", "") or name
                desc = getattr(s, "description", "") or ""
                short = (
                    desc[: self.COMPACT_DESC_MAX] + "…"
                    if len(desc) > self.COMPACT_DESC_MAX
                    else desc
                )
                lines.append(f"- {display}(`{name}`): {short}")
            lines.append("")

        result = "\n".join(lines)
        if len(result) > self.COMPACT_CATALOG_MAX_CHARS:
            result = result[: self.COMPACT_CATALOG_MAX_CHARS] + "\n\n⚠️ 工具目录已截断"
        return result


def _han_bigrams(text: str) -> set[str]:
    chars = [c for c in text if "一" <= c <= "鿿"]
    return {chars[i] + chars[i + 1] for i in range(len(chars) - 1)}


def _name_tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if t}


def search_skills(
    skills: list[Any],
    query: str,
    category: str | SkillCategory | None = None,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    """确定性检索：名称精确 > 触发词 > 描述包含 > 名称 token / 中文二字组重合。"""
    q = (query or "").strip().lower()
    q_tokens = _name_tokens(q)
    cat_filter = category if category else None
    if isinstance(cat_filter, str) and cat_filter:
        try:
            cat_filter = SkillCategory(cat_filter)
        except ValueError:
            cat_filter = None

    results: list[dict[str, Any]] = []
    for skill in skills:
        cat = infer_category(skill)
        if cat_filter is not None and cat != cat_filter:
            continue
        name = (getattr(skill, "name", "") or "").lower()
        desc = (getattr(skill, "description", "") or "").lower()
        triggers = [
            t.lower()
            for t in (getattr(skill, "trigger_words", []) or [])
            if isinstance(t, str) and t
        ]

        score = 0.0
        if q:
            if name == q:
                score += 10
            if q in name or (name and name in q):
                score += 6
            score += 5 * min(3, sum(1 for t in triggers if t in q))
            if q in desc:
                score += 4
            name_tokens = _name_tokens(name)
            if q_tokens and name_tokens:
                score += 3 * len(q_tokens & name_tokens)
            qb = _han_bigrams(q)
            db = _han_bigrams(desc + " " + name + " " + " ".join(triggers))
            if qb and db:
                score += 3 * (len(qb & db) / len(qb))
        else:
            score = 1.0

        if score > 0:
            results.append(
                {
                    "skill": skill,
                    "name": getattr(skill, "name", ""),
                    "category": cat,
                    "score": round(score, 3),
                }
            )

    results.sort(key=lambda r: (-r["score"], r["name"]))
    return results[: max(1, top_k)]
