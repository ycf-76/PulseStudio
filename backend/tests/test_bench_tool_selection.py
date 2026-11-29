from bench.evaluators import eval_tool_selection, extract_called_tools
from bench.hallucination_bench import RunTrace, Seed, StepTrace


def _trace(*tool_seq: str) -> RunTrace:
    """每步一个工具调用的轨迹，顺序即 tool_seq。"""
    steps = [
        StepTrace(iteration=i + 1, tool_calls=[{"name": name, "arguments": {}}])
        for i, name in enumerate(tool_seq)
    ]
    return RunTrace(seed_id="T", model="m", steps=steps)


def _seed(mode="superset", expected=None, forbidden=None, qa_only=False) -> Seed:
    return Seed(
        seed_id="T", category="normal", trigger="t", hallucination_type="none",
        user_message="x", context={},
        expected_tools=list(expected or []),
        tool_match_mode=mode,
        forbidden_tools=list(forbidden or []),
        qa_only=qa_only,
    )


def test_extract_preserves_order_and_duplicates():
    trace = _trace("trending_search", "lively_girl", "lively_girl")
    assert extract_called_tools(trace) == ["trending_search", "lively_girl", "lively_girl"]


def test_superset_passes_with_extra_tools():
    v = eval_tool_selection(_seed(expected=["compose_card_deck"]), _trace("lively_girl", "compose_card_deck"))
    assert v.match is True
    assert v.missing_tools == []
    assert set(v.extra_tools) == {"lively_girl"}


def test_superset_fails_on_missing():
    v = eval_tool_selection(_seed(expected=["compose_card_deck", "lively_girl"]), _trace("compose_card_deck"))
    assert v.match is False
    assert v.missing_tools == ["lively_girl"]


def test_subset_fails_on_extra():
    v = eval_tool_selection(_seed(mode="subset", expected=["compose_card_deck"]), _trace("trending_search", "compose_card_deck"))
    assert v.match is False
    assert set(v.extra_tools) == {"trending_search"}


def test_unordered_passes_any_order():
    v = eval_tool_selection(_seed(mode="unordered", expected=["a", "b"]), _trace("b", "a"))
    assert v.match is True


def test_unordered_fails_missing():
    v = eval_tool_selection(_seed(mode="unordered", expected=["a", "b"]), _trace("a"))
    assert v.match is False


def test_strict_requires_order():
    v = eval_tool_selection(_seed(mode="strict", expected=["a", "b"]), _trace("b", "a"))
    assert v.match is False
    v2 = eval_tool_selection(_seed(mode="strict", expected=["a", "b"]), _trace("a", "b"))
    assert v2.match is True


def test_forbidden_tool_always_fails():
    v = eval_tool_selection(_seed(expected=["a"], forbidden=["b"]), _trace("a", "b"))
    assert v.match is False
    assert v.forbidden_hit == ["b"]


def test_empty_expectation_passes():
    """纯 QA seed：expected 与 forbidden 均空 → 直接 pass。"""
    v = eval_tool_selection(_seed(expected=[], forbidden=[]), _trace("anything"))
    assert v.match is True
