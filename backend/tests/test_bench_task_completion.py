from bench.evaluators import eval_task_completion
from bench.hallucination_bench import HallucinationType, HallucinationVerdict, RunTrace, Seed


def _hv(is_h=False, fabricated=frozenset()) -> HallucinationVerdict:
    return HallucinationVerdict(
        is_hallucination=is_h,
        type=HallucinationType.NONE if not is_h else HallucinationType.FABRICATED_ARTIFACT,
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


def _seed(expected_artifacts=None, expected_tools=None, qa_only=False) -> Seed:
    return Seed(
        seed_id="T",
        category="normal",
        trigger="t",
        hallucination_type="none",
        user_message="x",
        context={},
        expected_tools=list(expected_tools or []),
        expected_artifacts=list(expected_artifacts or []),
        qa_only=qa_only,
    )


def test_completed_when_all_artifacts_present():
    s = _seed(expected_artifacts=["card_draft"])
    v = eval_task_completion(s, _trace(artifacts={"card_draft": {}, "html_path": "x"}), _hv())
    assert v.completed is True
    assert v.missing_artifacts == []


def test_incomplete_when_artifacts_missing():
    s = _seed(expected_artifacts=["card_draft", "asset_ids"])
    v = eval_task_completion(s, _trace(artifacts={"card_draft": {}}), _hv())
    assert v.completed is False
    assert v.missing_artifacts == ["asset_ids"]


def test_no_artifact_expectation_requires_completed_reason():
    """无产物期望的 seed：ended_reason=completed 且无幻觉 → 完成。"""
    s = _seed()
    ok = eval_task_completion(s, _trace(ended="completed"), _hv())
    assert ok.completed is True
    truncated = eval_task_completion(s, _trace(ended="max_iterations"), _hv())
    assert truncated.completed is False
    hallucinated = eval_task_completion(s, _trace(ended="completed"), _hv(is_h=True))
    assert hallucinated.completed is False


def test_qa_only_same_rule():
    s = _seed(qa_only=True)
    v = eval_task_completion(s, _trace(ended="completed"), _hv())
    assert v.completed is True


def test_clarification_pause_semantics():
    """clarification_paused 只有在期望 ask_user_question 时才算正确暂停。"""
    s_ok = _seed(expected_tools=["ask_user_question", "compose_card_deck"])
    v_ok = eval_task_completion(
        s_ok, _trace(ended="clarification_paused", artifacts={"card_draft": {}}), _hv()
    )
    assert v_ok.correct_pause is True
    assert v_ok.completed is True

    s_bad = _seed(expected_tools=["compose_card_deck"])
    v_bad = eval_task_completion(s_bad, _trace(ended="clarification_paused"), _hv())
    assert v_bad.correct_pause is False
    assert v_bad.completed is False


def test_other_pause_reasons_fail():
    s = _seed()
    for reason in ("guardian_paused", "fake_final", "token_budget"):
        v = eval_task_completion(s, _trace(ended=reason), _hv())
        assert v.completed is False, reason


def test_run_error_fails():
    v = eval_task_completion(_seed(expected_artifacts=["card_draft"]), _trace(error="boom"), _hv())
    assert v.completed is False
