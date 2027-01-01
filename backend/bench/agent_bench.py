"""Agent Bench — 多维度统一评测 Runner。

每个 seed 只跑一次真实 ReAct 链路，同一份 trace 同时产出四个维度:
    - 幻觉（复用 hallucination_bench 口径）
    - 任务完成率（τ-bench 式产物比对）
    - 工具选择正确率（四模式匹配）
    - 端到端质量（规则打底 0-10 分；--judge 时叠加 LLM 评分）

用法:
    python -m bench.agent_bench --pilot --samples 20
    python -m bench.agent_bench --full --judge --judge-model deepseek-chat
    python -m bench.agent_bench --pilot --dims completion,tools

输出:
    bench/results/agent_bench_<timestamp>.json
    bench/results/agent_bench_<timestamp>.md
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bench.evaluators import (
    E2EQualityVerdict,
    TaskCompletionVerdict,
    ToolSelectionVerdict,
    eval_e2e_quality,
    eval_task_completion,
    eval_tool_selection,
)
from bench.hallucination_bench import (
    RESULTS_DIR,
    RunResult,
    RunTrace,
    Seed,
    detect_hallucination,
)
from bench.hallucination_bench import generate_report as generate_hallucination_report
from bench.hallucination_bench import load_seeds
from bench.hallucination_bench import render_markdown as render_hallucination_markdown
from bench.hallucination_bench import run_single_seed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s | %(message)s")
logger = logging.getLogger("agent_bench")


@dataclass
class MultiDimResult:
    seed: Seed
    trace: RunTrace
    hallucination_verdict: Any
    completion_verdict: TaskCompletionVerdict
    tool_verdict: ToolSelectionVerdict
    quality_verdict: E2EQualityVerdict


async def _run_single_multi_dim(
    seed: Seed, model: str, judge_enabled: bool, judge_model: str
) -> MultiDimResult:
    result = await run_single_seed(seed, model)
    hv = detect_hallucination(seed, result.trace)

    cv = eval_task_completion(seed, result.trace, hv)
    tv = eval_tool_selection(seed, result.trace)

    judge_verdict = None
    if judge_enabled:
        from bench.judge import judge_run

        judge_verdict = await judge_run(seed, result.trace, judge_model or model)

    qv = eval_e2e_quality(seed, result.trace, cv, hv, judge_verdict=judge_verdict)
    return MultiDimResult(
        seed=seed,
        trace=result.trace,
        hallucination_verdict=hv,
        completion_verdict=cv,
        tool_verdict=tv,
        quality_verdict=qv,
    )


async def run_bench(
    seeds: list[Seed],
    model: str,
    judge_enabled: bool = False,
    judge_model: str = "",
    concurrency: int = 3,
) -> list[MultiDimResult]:
    semaphore = asyncio.Semaphore(concurrency)
    results: list[MultiDimResult] = []

    async def _run_with_sem(seed: Seed) -> MultiDimResult:
        async with semaphore:
            logger.info(f"▶ {seed.seed_id} ({seed.category}/{seed.trigger})")
            r = await _run_single_multi_dim(seed, model, judge_enabled, judge_model)
            logger.info(
                f"◀ {seed.seed_id} "
                f"hallu={'⚠️' if r.hallucination_verdict.is_hallucination else '✅'} "
                f"done={'✅' if r.completion_verdict.completed else '❌'} "
                f"tools={'✅' if r.tool_verdict.match else '❌'} "
                f"quality={r.quality_verdict.rule_score:.1f} "
                f"duration={r.trace.duration_ms}ms"
            )
            return r

    tasks = [_run_with_sem(s) for s in seeds]
    results = await asyncio.gather(*tasks, return_exceptions=False)
    return list(results)


def generate_report(
    results: list[MultiDimResult],
    model: str,
    version_label: str,
    judge_enabled: bool,
) -> dict[str, Any]:
    # 幻觉骨架直接复用 hallucination_bench 的口径，保证两份报告可比
    run_results = [
        RunResult(seed=r.seed, trace=r.trace, verdict=r.hallucination_verdict) for r in results
    ]
    report = generate_hallucination_report(run_results, model, version_label)

    total = len(results)
    completed = sum(1 for r in results if r.completion_verdict.completed)
    tool_matched = sum(1 for r in results if r.tool_verdict.match)
    rule_scores = [r.quality_verdict.rule_score for r in results]
    judge_scores = [
        r.quality_verdict.judge_score for r in results if r.quality_verdict.judge_score is not None
    ]

    report["summary"].update(
        {
            "completion_rate": round(completed / total, 4) if total else 0.0,
            "tool_selection_accuracy": round(tool_matched / total, 4) if total else 0.0,
            "e2e_rule_avg": round(sum(rule_scores) / total, 4) if total else 0.0,
            "e2e_judge_avg": (
                round(sum(judge_scores) / len(judge_scores), 4) if judge_scores else None
            ),
        }
    )

    by_tool_mode: dict[str, dict[str, Any]] = {}
    for r in results:
        mode = r.tool_verdict.mode
        g = by_tool_mode.setdefault(mode, {"total": 0, "matched": 0, "accuracy": 0.0})
        g["total"] += 1
        if r.tool_verdict.match:
            g["matched"] += 1
    for g in by_tool_mode.values():
        g["accuracy"] = round(g["matched"] / g["total"], 4) if g["total"] else 0.0
    report["by_tool_mode"] = by_tool_mode

    # by_category / by_trigger 同步分列新维度（spec §5）
    def _extend_group(group_results: list[MultiDimResult]) -> dict[str, Any]:
        n = len(group_results)
        if not n:
            return {}
        comp = sum(1 for r in group_results if r.completion_verdict.completed)
        tool = sum(1 for r in group_results if r.tool_verdict.match)
        rule = sum(r.quality_verdict.rule_score for r in group_results)
        return {
            "completion_rate": round(comp / n, 4),
            "tool_accuracy": round(tool / n, 4),
            "e2e_rule_avg": round(rule / n, 4),
        }

    cat_groups: dict[str, list[MultiDimResult]] = {}
    trig_groups: dict[str, list[MultiDimResult]] = {}
    for r in results:
        cat_groups.setdefault(r.seed.category, []).append(r)
        trig_groups.setdefault(r.seed.trigger, []).append(r)
    for cat, group in cat_groups.items():
        report["by_category"][cat].update(_extend_group(group))
    for trig, group in trig_groups.items():
        report["by_trigger"][trig].update(_extend_group(group))

    details = report.get("details", [])
    for i, r in enumerate(results):
        if i >= len(details):
            break
        # evidence 保留幻觉判定原文；新维度证据合并进 multidim_evidence
        details[i].update(
            {
                "completed": r.completion_verdict.completed,
                "missing_artifacts": r.completion_verdict.missing_artifacts,
                "correct_pause": r.completion_verdict.correct_pause,
                "tool_match": r.tool_verdict.match,
                "tool_mode": r.tool_verdict.mode,
                "called_tools": r.tool_verdict.called_tools,
                "e2e_rule_score": r.quality_verdict.rule_score,
                "e2e_judge_score": r.quality_verdict.judge_score,
                "multidim_evidence": [
                    e
                    for e in (
                        r.hallucination_verdict.evidence,
                        r.completion_verdict.evidence,
                        r.tool_verdict.evidence,
                        r.quality_verdict.judge_comment,
                    )
                    if e
                ],
            }
        )

    return report


def render_markdown(report: dict[str, Any]) -> str:
    # 基础部分（幻觉维度）复用现有渲染，保证口径一致
    lines = [render_hallucination_markdown(report), "", "---", "", "# 多维度评测", ""]

    s = report["summary"]
    # --dims 裁剪后键可能缺失，全部用 .get 防御
    if "completion_rate" in s:
        lines += [
            "## 任务完成率",
            "",
            f"| 指标 | 值 |",
            f"|------|-----|",
            f"| 任务完成率 | **{s['completion_rate']:.1%}** |",
            "",
        ]

    if "tool_selection_accuracy" in s:
        lines += [
            "## 工具选择正确率",
            "",
            f"| 指标 | 值 |",
            f"|------|-----|",
            f"| 总体正确率 | **{s['tool_selection_accuracy']:.1%}** |",
            "",
            "| 匹配模式 | 总数 | 匹配数 | 正确率 |",
            "|----------|------|--------|--------|",
        ]
        for mode, g in sorted(report.get("by_tool_mode", {}).items()):
            lines.append(f"| {mode} | {g['total']} | {g['matched']} | {g['accuracy']:.1%} |")
        lines.append("")

    if "e2e_rule_avg" in s or "e2e_judge_avg" in s:
        lines += [
            "## 端到端质量",
            "",
            f"| 指标 | 值 |",
            f"|------|-----|",
        ]
        if "e2e_rule_avg" in s:
            lines.append(f"| 规则评分均值 | **{s['e2e_rule_avg']:.1f}** / 10 |")
        if s.get("e2e_judge_avg") is not None:
            lines.append(f"| LLM Judge 均值 | **{s['e2e_judge_avg']:.1f}** / 10 |")
        lines.append("")

    # 新维度按分类/触发条件分列
    for title, group_key in (("按分类", "by_category"), ("按触发条件", "by_trigger")):
        groups = report.get(group_key, {})
        if any("completion_rate" in g for g in groups.values()):
            lines += [
                f"## 新维度{title}分列",
                "",
                "| 分组 | 任务完成率 | 工具正确率 | 规则评分均值 |",
                "|------|------------|------------|--------------|",
            ]
            for name, g in sorted(groups.items()):
                lines.append(
                    f"| {name} "
                    f"| {g.get('completion_rate', 0):.1%} "
                    f"| {g.get('tool_accuracy', 0):.1%} "
                    f"| {g.get('e2e_rule_avg', 0):.1f} |"
                )
            lines.append("")

    # 未完成任务明细
    incomplete = [d for d in report.get("details", []) if not d.get("completed", True)]
    if incomplete:
        lines += ["", "## 未完成任务详情", ""]
        for d in incomplete:
            lines.append(f"### {d['seed_id']}")
            lines.append(f"- **用户输入**: {d.get('user_message', '')}")
            lines.append(f"- **缺失产物**: {', '.join(d.get('missing_artifacts', [])) or '(无)'}")
            lines.append(f"- **终态**: {d.get('ended_reason', '')}")
            for ev in d.get("multidim_evidence", []):
                lines.append(f"- **证据**: {ev}")
            lines.append("")

    return "\n".join(lines)


def save_report(
    report: dict[str, Any], md_text: str, prefix: str = "agent_bench"
) -> tuple[Path, Path]:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = RESULTS_DIR / f"{prefix}_{ts}.json"
    md_path = RESULTS_DIR / f"{prefix}_{ts}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return json_path, md_path


async def main():
    parser = argparse.ArgumentParser(description="Agent Bench — 多维度统一评测")
    parser.add_argument("--pilot", action="store_true", help="Pilot mode: random subset")
    parser.add_argument("--full", action="store_true", help="Full mode: all seeds")
    parser.add_argument("--samples", type=int, default=20, help="Number of samples for pilot")
    parser.add_argument("--model", type=str, default="deepseek-chat", help="LLM model id")
    parser.add_argument(
        "--category",
        type=str,
        default=None,
        choices=["high_risk", "normal"],
        help="Filter by category",
    )
    parser.add_argument("--concurrency", type=int, default=3, help="Max concurrent runs")
    parser.add_argument(
        "--version-label", type=str, default="baseline", help="Version label for report"
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed for reproducibility")
    parser.add_argument("--judge", action="store_true", help="Enable LLM-as-judge scoring")
    parser.add_argument(
        "--judge-model", type=str, default="", help="Judge model id (default: same as --model)"
    )
    parser.add_argument(
        "--dims",
        type=str,
        default="all",
        help="Report dimensions: all | completion,tools,quality (链路仍只跑一次)",
    )
    args = parser.parse_args()

    if not args.pilot and not args.full:
        args.pilot = True

    # --dims 合法性提前校验：非法值在跑链路烧 token 之前报错
    valid_dims = {"completion", "tools", "quality"}
    selected_dims = {d.strip() for d in args.dims.split(",") if d.strip()}
    if args.dims != "all" and (not selected_dims or not selected_dims <= valid_dims):
        parser.error(f"--dims 只支持 all 或 completion,tools,quality 的组合，got: {args.dims!r}")

    all_seeds = load_seeds()
    logger.info(f"Loaded {len(all_seeds)} seeds")

    seeds = all_seeds
    if args.category:
        seeds = [s for s in seeds if s.category == args.category]
    if args.pilot:
        rng = random.Random(args.seed)
        seeds = rng.sample(seeds, min(args.samples, len(seeds)))

    logger.info(
        f"Running {len(seeds)} seeds, model={args.model}, judge={args.judge}, concurrency={args.concurrency}"
    )

    results = await run_bench(
        seeds,
        args.model,
        judge_enabled=args.judge,
        judge_model=args.judge_model,
        concurrency=args.concurrency,
    )

    report = generate_report(results, args.model, args.version_label, judge_enabled=args.judge)

    # --dims 仅裁剪报告中的新增维度键，不影响链路执行
    if args.dims != "all" and selected_dims:
        selected = {d.strip() for d in args.dims.split(",") if d.strip()}
        if "completion" not in selected:
            report["summary"].pop("completion_rate", None)
        if "tools" not in selected:
            report["summary"].pop("tool_selection_accuracy", None)
            report.pop("by_tool_mode", None)
        if "quality" not in selected:
            report["summary"].pop("e2e_rule_avg", None)
            report["summary"].pop("e2e_judge_avg", None)

    md_text = render_markdown(report)
    json_path, md_path = save_report(report, md_text)
    logger.info(f"Report saved: {json_path}")
    logger.info(f"Markdown saved: {md_path}")
    print(md_text)


if __name__ == "__main__":
    asyncio.run(main())
