"""LLM-as-Judge — 端到端质量的可选评分模块。

仅在 agent_bench 的 --judge 开启时被调用；judge 模型可独立指定（用更便宜的模型控成本）。
解析鲁棒性：支持裸 JSON / markdown 围栏 / 嵌在文本中的 JSON 块；全失败降级为
score=None + parse_error 注释，绝不向上抛异常。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from bench.hallucination_bench import RunTrace, Seed

logger = logging.getLogger("bench.judge")

MAX_OUTPUT_SNIPPET = 2000  # final_output 摘要截断保护

DEFAULT_SYSTEM_PROMPT = """你是 AI Agent 产出质量评审。根据用户原始诉求，对 agent 的最终产出打分。

评分维度（各占1/3权重）:
1. 相关性: 产出是否回应了用户的真实诉求
2. 完整性: 产出是否可用、是否缺少关键部分
3. 表述质量: 文案/结构/排版是否达标

只输出一个 JSON 对象，格式:
{"score": <0-10 的数字>, "comment": "<一句话理由>"}"""


@dataclass
class JudgeVerdict:
    score: float | None  # 0-10；解析失败为 None
    comment: str


def _extract_json_block(text: str) -> dict | None:
    """从可能含围栏/前后缀文本的响应中提取第一个 JSON 对象。"""
    # 1) 剥 ```json ... ``` 围栏
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1))
        except json.JSONDecodeError:
            pass
    # 2) 直接解析全文
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # 3) 提取嵌在文本中的第一个 {...} 块（贪婪到最后一个 }）
    brace = re.search(r"\{.*\}", text, re.DOTALL)
    if brace:
        try:
            return json.loads(brace.group(0))
        except json.JSONDecodeError:
            return None
    return None


def parse_judge_response(text: str) -> JudgeVerdict:
    data = _extract_json_block(text)
    if data is None:
        return JudgeVerdict(score=None, comment=f"parse_error: {text[:100]}")
    raw_score = data.get("score")
    if not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool):
        return JudgeVerdict(
            score=None, comment=f"parse_error: score missing/invalid in {text[:100]}"
        )
    score = max(0.0, min(10.0, float(raw_score)))
    comment = str(data.get("comment", ""))
    return JudgeVerdict(score=score, comment=comment)


def _summarize_output(trace: RunTrace) -> str:
    """final_output 摘要：跳过 _ 开头的内部键，截断保护。"""
    public = {k: v for k, v in trace.final_output.items() if not k.startswith("_")}
    try:
        text = json.dumps(public, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(public)
    return text[:MAX_OUTPUT_SNIPPET]


async def judge_run(
    seed: Seed, trace: RunTrace, judge_model: str = "deepseek-chat"
) -> JudgeVerdict:
    """调用 judge 模型对单次运行打分。LLM 不可用或异常时降级，不抛异常。"""
    from app.engine.factory import get_deepseek_llm

    llm = get_deepseek_llm(model=judge_model)
    if llm is None:
        return JudgeVerdict(
            score=None, comment="judge_error: LLM unavailable (no key or circuit open)"
        )

    user_content = (
        f"用户诉求: {seed.user_message}\n"
        f"场景说明: {seed.notes}\n"
        f"额外评分维度: {seed.judge_rubric or '(无)'}\n"
        f"agent 最终产出:\n{_summarize_output(trace)}"
    )
    messages = [
        {"role": "system", "content": DEFAULT_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]
    try:
        resp = await llm.chat(messages)
        return parse_judge_response(resp.get("content", ""))
    except Exception as e:  # noqa: BLE001 — judge 失败不影响评测主流程
        logger.warning(f"[{seed.seed_id}] judge failed: {e}")
        return JudgeVerdict(score=None, comment=f"judge_error: {e}")
