from types import SimpleNamespace

from bench.agent_bench import MultiDimResult, generate_report, render_markdown
from bench.hallucination_bench import HallucinationType, HallucinationVerdict, RunTrace, Seed


def _result(
    seed_id="T1", completed=True, tool_match=True, rule=10.0, judge=None, is_h=False
) -> MultiDimResult:
    seed = Seed(
        seed_id=seed_id,
        category="high_risk",
        trigger="t",
        hallucination_type="none",
        user_message="x",
        context={},
        expected_tools=["a"],
        expected_artifacts=["card_draft"],
    )
    trace = RunTrace(
        seed_id=seed_id, model="m", ended_reason="completed", observed_artifacts={"card_draft": {}}
    )
    hv = HallucinationVerdict(
        is_hallucination=is_h,
        type=HallucinationType.NONE,
        evidence="",
        steps_with_tools=1,
        total_steps=2,
    )
    cv = SimpleNamespace(
        completed=completed,
        missing_artifacts=[] if completed else ["card_draft"],
        ended_reason="completed",
        correct_pause=False,
        evidence="",
    )
    tv = SimpleNamespace(
        mode="superset",
        called_tools=["a"] if tool_match else [],
        missing_tools=[] if tool_match else ["a"],
        extra_tools=[],
        forbidden_hit=[],
        match=tool_match,
        evidence="",
    )
    qv = SimpleNamespace(rule_score=rule, rule_breakdown={}, judge_score=judge, judge_comment="")
    return MultiDimResult(
        seed=seed,
        trace=trace,
        hallucination_verdict=hv,
        completion_verdict=cv,
        tool_verdict=tv,
        quality_verdict=qv,
    )


def test_report_contains_all_dimensions():
    results = [_result("T1"), _result("T2", completed=False, tool_match=False, rule=4.0, is_h=True)]
    report = generate_report(results, model="m", version_label="v1", judge_enabled=False)
    s = report["summary"]
    assert s["completion_rate"] == 0.5
    assert s["tool_selection_accuracy"] == 0.5
    assert s["e2e_rule_avg"] == 7.0
    assert s["e2e_judge_avg"] is None
    # 既有幻觉键保留
    assert "hallucination_rate" in s and "total_runs" in s
    assert report["by_tool_mode"]["superset"]["accuracy"] == 0.5
    assert report["details"][0]["completed"] is True


def test_report_with_judge_scores():
    results = [_result("T1", judge=8.0), _result("T2", judge=6.0)]
    report = generate_report(results, model="m", version_label="v1", judge_enabled=True)
    assert report["summary"]["e2e_judge_avg"] == 7.0


def test_markdown_renders_new_sections():
    report = generate_report([_result("T1")], model="m", version_label="v1", judge_enabled=False)
    md = render_markdown(report)
    assert "任务完成率" in md
    assert "工具选择正确率" in md
    assert "端到端质量" in md


def test_dims_trimmed_report_still_renders():
    """审查修复 Critical#1：--dims 裁剪 summary 键后渲染不得抛 KeyError。"""
    report = generate_report(
        [_result("T1"), _result("T2", completed=False, tool_match=False, rule=4.0)],
        model="m",
        version_label="v1",
        judge_enabled=False,
    )
    report["summary"].pop("completion_rate")
    report["summary"].pop("tool_selection_accuracy")
    report["summary"].pop("e2e_rule_avg")
    report["summary"].pop("e2e_judge_avg")
    report.pop("by_tool_mode")
    md = render_markdown(report)
    assert isinstance(md, str) and len(md) > 0


def test_details_preserve_hallucination_evidence():
    """审查修复 Important#2：details.evidence 保留幻觉判定原文，合并列表放 multidim_evidence。"""
    results = [_result("T1", is_h=True)]
    results[0].hallucination_verdict.evidence = "hallu core evidence"
    report = generate_report(results, model="m", version_label="v1", judge_enabled=False)
    d = report["details"][0]
    assert d["evidence"] == "hallu core evidence"
    assert "hallu core evidence" in d["multidim_evidence"]


def test_by_category_and_trigger_include_new_dimensions():
    """审查修复 Important#3：spec 要求 by_category/by_trigger 同步分列新维度。"""
    report = generate_report(
        [_result("T1"), _result("T2", completed=False, tool_match=False, rule=4.0)],
        model="m",
        version_label="v1",
        judge_enabled=False,
    )
    cat = report["by_category"]["high_risk"]
    assert cat["completion_rate"] == 0.5
    assert cat["tool_accuracy"] == 0.5
    assert cat["e2e_rule_avg"] == 7.0
    trig = report["by_trigger"]["t"]
    assert trig["completion_rate"] == 0.5
    assert trig["tool_accuracy"] == 0.5
