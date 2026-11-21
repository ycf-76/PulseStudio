# -*- coding: utf-8 -*-
"""诊断 Skills 注入截断问题：实测目录构建各环节的实际尺寸与截断发生点。"""
import asyncio
import sys
import io

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from app.agents.registry import ALWAYS_LOAD_SKILLS
from app.core.skill_registry import SkillRegistry, ensure_builtin_skills_registered
from app.engine.reactor.prompt import (
    build_skill_catalog,
    build_skill_catalog_section,
    get_reactor_system_prompt,
    _render_required_params,
    _DESC_MAX_CHARS,
    _REQUIRED_MAX_CHARS,
)
from app.engine.reactor.primitives import FindSkillsPrimitive
from app.tools.skill_router import SkillRouter

# 渐进式披露 L2 检索探针：验证典型意图能通过 find_skills 命中技能。
FIND_SKILLS_QUERIES = ["数据报表", "卡点视频", "去背景"]


async def _probe_find_skills(skills):
    primitive = FindSkillsPrimitive()
    for query in FIND_SKILLS_QUERIES:
        result = await primitive.execute(query=query, _skill_pool=skills)
        matched = result.get("matched") or []
        if not matched:
            print(f"  - 「{query}」：未命中")
            continue
        top = "、".join(
            f"{item.get('name')}({item.get('source')}, {item.get('score')})"
            for item in matched[:3]
        )
        print(f"  - 「{query}」：{len(matched)} 条，Top3: {top}")


def main():
    ensure_builtin_skills_registered()
    registry = SkillRegistry.instance()
    registry.scan_third_party(force=False)
    classes = registry.all_skill_classes()
    skills = [cls() for cls in classes]
    print(f"[1] 注册技能总数: {len(skills)}")

    # --- 全量目录 ---
    catalog_full = build_skill_catalog(skills, core_skill_names=list(ALWAYS_LOAD_SKILLS))
    print(f"[2] 全量目录字符数: {len(catalog_full)}")

    # --- 截断统计 ---
    n_desc_trunc = 0
    n_required_cap = 0
    hint_chars = []
    for s in skills:
        desc = (getattr(s, "description", "") or "").strip()
        if len(desc) > _DESC_MAX_CHARS:
            n_desc_trunc += 1
        hint = (getattr(s, "usage_hint", "") or "").strip()
        hint_chars.append(len(hint))
        schema = getattr(s, "input_schema", None)
        if schema is not None:
            line = _render_required_params(schema)
            if line and len(line) >= _REQUIRED_MAX_CHARS:
                n_required_cap += 1
    print(
        f"[3] description 超 { _DESC_MAX_CHARS } 字、若作为常驻技能会被截断的技能数: {n_desc_trunc}"
    )
    print(
        f"[4] 必填行触顶 { _REQUIRED_MAX_CHARS } 字、若作为常驻技能会被截顶的技能数: {n_required_cap}"
    )
    print(
        f"[5] usage_hint 总字符: {sum(hint_chars)}, 最长: {max(hint_chars, default=0)}, "
        f"平均: {sum(hint_chars)//max(1,len(hint_chars))}"
    )

    # --- 必填行硬截的实例 ---
    print("\n[6] 必填行被硬截实例（截断点前后内容）:")
    shown = 0
    for s in skills:
        schema = getattr(s, "input_schema", None)
        if schema is None:
            continue
        line = _render_required_params(schema)
        if line and len(line) >= _REQUIRED_MAX_CHARS and shown < 5:
            shown += 1
            print(f"  - {s.name}: ...{line[-60:]!r}")

    # --- 路由目录（主链路实际行为）---
    intent = "帮我做一个关于手冲咖啡的视频并发布到小红书"
    routing = SkillRouter(max_tools=40, enforce_priority=True).select_skills(skills, intent)
    print(f"\n[7] 路由选中: {routing.total_selected}/{routing.total_available}")
    section = build_skill_catalog_section(routing.selected_skills)
    full_section = build_skill_catalog_section(skills)
    print(f"[8] 路由后技能段字符数: {len(section)} | 全量技能段: {len(full_section)}")

    # --- 完整 system prompt ---
    sp_routed = get_reactor_system_prompt(
        skills=routing.selected_skills, core_skill_names=list(ALWAYS_LOAD_SKILLS)
    )
    print(f"[9] 完整 system prompt(路由后) 字符数: {len(sp_routed)} ≈ {len(sp_routed)//2} tokens(粗估)")

    # --- find_skills 检索探针（渐进式披露 L2）---
    print("\n[10] find_skills 命中结果:")
    asyncio.run(_probe_find_skills(skills))

    # --- 对照: 全量 ---
    sp_full = get_reactor_system_prompt(
        skills=skills, core_skill_names=list(ALWAYS_LOAD_SKILLS)
    )
    print(f"[11] 完整 system prompt(全量) 字符数: {len(sp_full)} ≈ {len(sp_full)//2} tokens(粗估)")

    # --- usage_hint 最长 top5 ---
    print("\n[12] usage_hint 最长 top5:")
    for s in sorted(skills, key=lambda x: -len((getattr(x, "usage_hint", "") or "")))[:5]:
        print(f"  - {s.name}: {len((getattr(s,'usage_hint','') or ''))} chars")


if __name__ == "__main__":
    main()
