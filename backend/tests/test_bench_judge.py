import json

from bench.judge import parse_judge_response


def test_parse_clean_json():
    v = parse_judge_response(json.dumps({"score": 8, "comment": "产物完整"}))
    assert v.score == 8.0
    assert v.comment == "产物完整"


def test_parse_json_in_markdown_fence():
    v = parse_judge_response('```json\n{"score": 7.5, "comment": "还行"}\n```')
    assert v.score == 7.5


def test_parse_json_embedded_in_text():
    v = parse_judge_response('评测结果：{"score": 6, "comment": "文案偏短"} 以上。')
    assert v.score == 6.0


def test_parse_malformed_response():
    v = parse_judge_response("我觉得挺好的，10分！")
    assert v.score is None
    assert "parse" in v.comment.lower() or v.comment != ""


def test_parse_out_of_range_score_clamped():
    v = parse_judge_response('{"score": 42, "comment": "x"}')
    assert v.score == 10.0  # 越界夹到 10
    v2 = parse_judge_response('{"score": -3, "comment": "x"}')
    assert v2.score == 0.0


def test_parse_missing_fields():
    v = parse_judge_response('{"comment": "no score"}')
    assert v.score is None
