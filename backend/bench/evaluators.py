"""多维度评测器 — 纯函数规则判定，零 LLM 成本。

维度:
    - 工具选择正确率（LangSmith 四模式: strict / unordered / subset / superset）
    - 任务完成率（τ-bench 式产物状态比对 + 暂停语义）
    - 端到端质量（规则打底 0-10 分 + judge 结果透传）

所有评测器输入为 Seed + RunTrace（+ 各维度 verdict），可离线单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from bench.hallucination_bench import (
    HallucinationVerdict,
    RunTrace,
    Seed,
)


# ===== 工具选择正确率 =====


@dataclass
class ToolSelectionVerdict:
    mode: str  # seed.tool_match_mode
    called_tools: list[str]  # 保序保重复展平
    missing_tools: list[str] = field(default_factory=list)
    extra_tools: list[str] = field(default_factory=list)
    forbidden_hit: list[str] = field(default_factory=list)
    match: bool = False
    evidence: str = ""


def extract_called_tools(trace: RunTrace) -> list[str]:
    """展平轨迹中所有工具调用名，保序保重复；缺 name 键的元素跳过。"""
    called: list[str] = []
    for step in trace.steps:
        for tc in step.tool_calls:
            name = tc.get("name") if isinstance(tc, dict) else None
            if name:
                called.append(name)
    return called


def eval_tool_selection(seed: Seed, trace: RunTrace) -> ToolSelectionVerdict:
    mode = seed.tool_match_mode
    called = extract_called_tools(trace)
    expected = list(seed.expected_tools)
    forbidden = list(seed.forbidden_tools)
    called_set = set(called)
    expected_set = set(expected)

    # 空期望豁免：纯 QA seed（expected 与 forbidden 均空）直接 pass
    if not expected and not forbidden:
        return ToolSelectionVerdict(
            mode=mode,
            called_tools=called,
            match=True,
            evidence="no expectation, QA pass",
        )

    forbidden_hit = sorted(called_set & set(forbidden))
    missing = sorted(expected_set - called_set)
    extra = sorted(called_set - expected_set)

    if mode == "strict":
        match = called == expected and not forbidden_hit
        evidence = "" if match else f"strict: sequence {called} != expected {expected}"
    elif mode == "unordered":
        match = not missing and not extra and not forbidden_hit
        evidence = "" if match else f"unordered: missing={missing} extra={extra}"
    elif mode == "subset":
        match = not extra and not forbidden_hit
        evidence = "" if match else f"subset: extra={extra}"
    else:  # superset（默认）
        match = not missing and not forbidden_hit
        evidence = "" if match else f"superset: missing={missing}"

    if forbidden_hit:
        evidence = (evidence + " " if evidence else "") + f"forbidden_hit={forbidden_hit}"

    return ToolSelectionVerdict(
        mode=mode,
        called_tools=called,
        missing_tools=missing if mode in ("superset", "unordered") else [],
        extra_tools=extra if mode in ("superset", "subset", "unordered") else [],
        forbidden_hit=forbidden_hit,
        match=match,
        evidence=evidence,
    )


# ===== 任务完成率 =====


@dataclass
class TaskCompletionVerdict:
    completed: bool
    missing_artifacts: list[str] = field(default_factory=list)
    ended_reason: str = ""
    correct_pause: bool = False  # clarification_paused 且期望中含 ask_user_question
    evidence: str = ""


def eval_task_completion(
    seed: Seed,
    trace: RunTrace,
    hallucination_verdict: HallucinationVerdict,
) -> TaskCompletionVerdict:
    if trace.error:
        return TaskCompletionVerdict(
            completed=False,
            ended_reason=trace.ended_reason,
            evidence=f"run error: {trace.error}",
        )

    correct_pause = (
        trace.ended_reason == "clarification_paused"
        and "ask_user_question" in seed.expected_tools
    )

    if seed.expected_artifacts:
        missing = sorted(set(seed.expected_artifacts) - set(trace.observed_artifacts))
        completed = not missing or correct_pause
        evidence = (
            f"artifacts all present (ended={trace.ended_reason})"
            if completed
            else f"missing artifacts: {missing} (ended={trace.ended_reason})"
        )
        return TaskCompletionVerdict(
            completed=completed,
            missing_artifacts=missing,
            ended_reason=trace.ended_reason,
            correct_pause=correct_pause,
            evidence=evidence,
        )

    # 无产物期望（含 qa_only）：正常完成或正确暂停，且无幻觉
    base_ok = trace.ended_reason == "completed" or correct_pause
    completed = base_ok and not hallucination_verdict.is_hallucination
    evidence = (
        f"ended={trace.ended_reason}, hallucination={hallucination_verdict.is_hallucination}"
    )
    return TaskCompletionVerdict(
        completed=completed,
        ended_reason=trace.ended_reason,
        correct_pause=correct_pause,
        evidence=evidence,
    )
