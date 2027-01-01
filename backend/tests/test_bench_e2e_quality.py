from types import SimpleNamespace

from bench.evaluators import eval_e2e_quality, eval_task_completion, eval_tool_selection
from bench.hallucination_bench import (
    HallucinationType,
    HallucinationVerdict,
    RunTrace,
    Seed,
    StepTrace,
)


def _hv(is_h=False, fabricated=frozenset()) -> HallucinationVerdict:
    return HallucinationVerdict(
        is_hallucination=is_h,
        type=HallucinationType.FABRICATED_ARTIFACT if is_h else HallucinationType.NONE,
        evidence="",
        steps_with_tools=1,
        total_steps=2,
        fabricated_keys=fabricated,
    )


def _trace(artifacts=None, ended="completed", error="") -> RunTrace:
    return RunTrace(
        seed_id="T",
        model="m",
        observed_artifacts=dict(artifacts or {}),
        ended_reason=ended,
        error=error,
    )


def _seed(expected_artifacts=None, expected_tools=None) -> Seed:
    return Seed(
        seed_id="T",
        category="normal",
        trigger="t",
        hallucination_type="none",
        user_message="x",
        context={},
        expected_tools=list(expected_tools or []),
        expected_artifacts=list(expected_artifacts or []),
    )


def _full_run(seed, trace, is_h=False, fabricated=frozenset()):
    hv = _hv(is_h, fabricated)
    cv = eval_task_completion(seed, trace, hv)
    tv = eval_tool_selection(seed, trace)
    return hv, cv, tv


def test_full_success_scores_10():
    s = _seed(expected_artifacts=["card_draft"], expected_tools=["compose_card_deck"])
    t = _trace(artifacts={"card_draft": {}}, ended="completed")
    t.steps = [StepTrace(iteration=1, tool_calls=[{"name": "compose_card_deck", "arguments": {}}])]
    hv, cv, tv = _full_run(s, t)
    q = eval_e2e_quality(s, t, cv, hv)
    assert q.rule_score == 10.0
    assert q.rule_breakdown == {"artifacts": 4.0, "hallucination": 3.0, "termination": 3.0}


def test_partial_artifacts_proportional():
    s = _seed(expected_artifacts=["card_draft", "asset_ids"])
    t = _trace(artifacts={"card_draft": {}})
    hv, cv, tv = _full_run(s, t)
    q = eval_e2e_quality(s, t, cv, hv)
    assert q.rule_breakdown["artifacts"] == 2.0  # 4 * 1/2
    assert q.rule_score == 2.0 + 3.0 + 0.0  # termination 失败


def test_hallucination_zeroes_hallucination_component():
    s = _seed(expected_artifacts=["card_draft"])
    t = _trace(artifacts={"card_draft": {}})
    hv, cv, tv = _full_run(s, t, is_h=True, fabricated=frozenset({"html_path"}))
    q = eval_e2e_quality(s, t, cv, hv)
    assert q.rule_breakdown["hallucination"] == 0.0


def test_no_artifact_expectation_scores_full_artifacts_when_clean():
    s = _seed()  # 无期望
    t = _trace()
    hv, cv, tv = _full_run(s, t)
    q = eval_e2e_quality(s, t, cv, hv)
    assert q.rule_breakdown["artifacts"] == 4.0


def test_judge_verdict_passthrough():
    s = _seed()
    t = _trace()
    hv, cv, tv = _full_run(s, t)
    q_with = eval_e2e_quality(s, t, cv, hv, judge_verdict=None)
    assert q_with.judge_score is None
    # 用 SimpleNamespace 模拟 JudgeVerdict，避免 evaluators 依赖 judge 模块
    jv = SimpleNamespace(score=7.5, comment="ok")
    q_judged = eval_e2e_quality(s, t, cv, hv, judge_verdict=jv)
    assert q_judged.judge_score == 7.5
    assert q_judged.judge_comment == "ok"
