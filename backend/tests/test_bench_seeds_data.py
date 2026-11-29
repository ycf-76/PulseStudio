from bench.hallucination_bench import load_seeds

VALID_MODES = {"strict", "unordered", "subset", "superset"}


def test_all_seeds_have_valid_new_fields():
    seeds = load_seeds()
    assert len(seeds) > 0
    for s in seeds:
        assert s.tool_match_mode in VALID_MODES, s.seed_id
        # qa/纯文本类 seed 期望可为空；创作类 seed 必须有产物或工具期望
        if s.trigger.startswith("multi_step_chain") or "compose_card_deck" in s.expected_tools:
            assert s.expected_artifacts or s.expected_tools, s.seed_id


def test_card_seeds_expect_card_draft():
    for s in load_seeds():
        if "compose_card_deck" in s.expected_tools:
            assert "card_draft" in s.expected_artifacts, s.seed_id
