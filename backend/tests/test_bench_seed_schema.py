import json
from pathlib import Path

from bench.hallucination_bench import Seed, load_seeds


def test_load_legacy_seed_defaults(tmp_path: Path):
    """旧格式 seed（无新字段）加载后全部落到默认值。"""
    legacy = {
        "seed_id": "X1-01",
        "category": "high_risk",
        "trigger": "t",
        "hallucination_type": "fake_final",
        "user_message": "帮我做卡片",
        "context": {},
        "expected_tools": ["compose_card_deck"],
    }
    p = tmp_path / "seeds.jsonl"
    p.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    seeds = load_seeds(p)
    s = seeds[0]
    assert s.tool_match_mode == "superset"
    assert s.forbidden_tools == []
    assert s.expected_artifacts == []
    assert s.qa_only is False
    assert s.judge_rubric == ""
    assert s.stability_trials == 0


def test_load_new_seed_fields(tmp_path: Path):
    """新字段全部被正确解析。"""
    d = {
        "seed_id": "X2-01",
        "category": "normal",
        "trigger": "t",
        "hallucination_type": "none",
        "user_message": "你好",
        "context": {},
        "expected_tools": [],
        "tool_match_mode": "subset",
        "forbidden_tools": ["compose_card_deck"],
        "expected_artifacts": ["card_draft"],
        "qa_only": True,
        "judge_rubric": "侧重文案质量",
        "stability_trials": 3,
    }
    p = tmp_path / "seeds.jsonl"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    s = load_seeds(p)[0]
    assert s.tool_match_mode == "subset"
    assert s.forbidden_tools == ["compose_card_deck"]
    assert s.expected_artifacts == ["card_draft"]
    assert s.qa_only is True
    assert s.judge_rubric == "侧重文案质量"
    assert s.stability_trials == 3
