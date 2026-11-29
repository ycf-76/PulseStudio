"""知识点动态演示 skill（2026-11-28）— 确定性编排。

设计文档：docs/superpowers/specs/2026-11-28-knowledge-demo-animated-slides-design.md
计划：docs/superpowers/plans/2026-11-28-knowledge-demo-animated-slides.md

串链（同 talking_head_demo 先例：后端确定性串链，LLM 只传意图/文案）：
  内容源（topic/transcript/ppt_path）→ LLM 分页脚本（结构化块 + 每页
  sentences 数组，紧凑 JSON 零动画代码）→ 逐句 TTS（edge-tts，单句失败
  降级标记不阻断）→ 句时长聚合页时长（不跑 whisper，10.20 实证）→
  render_deck_layers v2 分层渲染（零 LLM 动画规划）→ 组件兜底
  （render_component_clip，失败降级 wipe/enter）→ apply_say_at 音画
  同步 → TalkingHeadOverlaySkill narration_mode 合成（narration_start →
  narration_ready）。

一期闸门策略：auto_confirm 直通（同 talking_head_demo 一期先例）。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.core.skill_registry import Skill, register
from capabilities.video.services.anim_config import (
    parse_style_hints,
    resolve_anim_config,
)
from capabilities.video.services.deck_orchestrator import (
    render_deck_layers,
)
from capabilities.video.skills import resolve_owner, scoped_dir

logger = logging.getLogger(__name__)

_OUTPUT_DIR = Path(__file__).resolve().parent.parent.parent.parent / "outputs"


class KnowledgeDemoInput(BaseModel):
    """知识点动态演示输入 — LLM 只传意图与内容源，其余全内置。"""

    topic: str = Field(default="", description="知识点主题（无 transcript 时按主题出脚本）")
    transcript: str = Field(default="", description="讲稿原文（优先于 topic）")
    ppt_path: str = Field(default="", description="现有 PPT/PDF 路径（保真/重排导入）")
    preset: str = Field(default="normal", description="L1 节奏预设 slow/normal/fast")
    style_hints: str = Field(
        default="",
        description="L4 自然语言风格意图（如：数字滚动慢一点，柱状图自底向上生长）",
    )
    restyle: bool = Field(
        default=False, description="PPT 重排模式：True=解析重建为动画结构（低保真）"
    )
    voice: str = Field(default="zh-CN-XiaoxiaoNeural", description="TTS 音色")
    aspect: str = Field(default="landscape", description="画幅 landscape=1920x1080 / portrait=1080x1920")
    deck_theme: str = Field(default="auto", description="幻灯片主题（透传 deck 渲染）")
    max_slides: int = Field(default=8, description="页数上限")


# ── 纯函数（音画同步命门）──


def aggregate_page_durations(
    pages_sentences: list[list[dict[str, Any]]],
    sent_durs: list[float],
) -> list[float]:
    """页时长 = 该页句时长之和；页数 > 句数组 → 按 min 对齐（Review Focus 5）。"""
    flat = 0
    out: list[float] = []
    for page in pages_sentences[: len(sent_durs)]:
        total = 0.0
        for s in page:
            if not str(s.get("text") if isinstance(s, dict) else s or "").strip():
                continue
            if flat < len(sent_durs):
                total += float(sent_durs[flat])
                flat += 1
        out.append(total)
    return out


def _pad_page_durations(
    durs: list[float], n_pages: int, default: float
) -> list[float]:
    """页时长补齐到层数（无句页给默认时长，层-时长契约对齐）。"""
    out = [float(d) for d in durs[:n_pages]]
    while len(out) < n_pages:
        out.append(float(default))
    return out


def apply_say_at(
    layers_pages: list[list[dict[str, Any]]],
    page_sentence_starts: list[list[float]],
    page_durations: list[float],
) -> list[list[dict[str, Any]]]:
    """层 say_at（页内句索引）→ 层 t0 = 句起点（页内相对）。

    越界 clamp：t0 + dur > 页时长 → 收缩到页末前完整入场；无 say_at
    层保持规划期 stagger t0。纯函数。
    """
    for i, page in enumerate(layers_pages):
        if i >= len(page_sentence_starts) or i >= len(page_durations):
            break
        starts = page_sentence_starts[i]
        p_dur = float(page_durations[i])
        for ly in page:
            if "say_at" not in ly:
                continue
            idx = int(ly["say_at"])
            dur = float(ly.get("dur", 0))
            if 0 <= idx < len(starts):
                t0 = float(starts[idx])
            else:
                t0 = float(ly["t0"])
            if dur > 0 and t0 + dur > p_dur:
                t0 = max(0.0, p_dur - dur)
            ly["t0"] = t0
    return layers_pages


def page_sentence_offsets(
    pages_sentences: list[list[dict[str, Any]]],
    sent_durs: list[float],
) -> list[list[float]]:
    """每页内各句起点（页内相对，逐句时长前缀和）。空句跳过。"""
    flat = 0
    out: list[list[float]] = []
    for page in pages_sentences[: len(sent_durs) or None]:
        acc = 0.0
        starts: list[float] = []
        for s in page:
            if not str(s.get("text") if isinstance(s, dict) else s or "").strip():
                continue
            starts.append(acc)
            if flat < len(sent_durs):
                acc += float(sent_durs[flat])
                flat += 1
        out.append(starts)
    return out


# ── TTS 逐句合成（降级链）──


async def _synthesize_sentence(
    text: str,
    output_path: Path,
    voice: str = "zh-CN-XiaoxiaoNeural",
) -> Path:
    from app.agents.prompts.scripts.tts_edge import synthesize

    return await synthesize(text=text, output_path=output_path, voice=voice)


def _probe_sentence_duration(path: Path) -> float:
    try:
        from capabilities.video.adapters.silence_detect import probe_duration

        # probe_duration 是同步函数（ffprobe 子进程，返回 float）——
        # 不能包 asyncio.run（float 非协程必 TypeError → 时长恒 0，
        # 最终审查 C1 根因升级）。调用方已置于线程（to_thread），不阻塞事件循环。
        return float(probe_duration(str(path)))
    except Exception:  # noqa: BLE001 — 探测失败按 0 处理（不阻断）
        return 0.0


async def synthesize_sentences(
    sentences: list[str],
    out_dir: Path,
    voice: str = "zh-CN-XiaoxiaoNeural",
) -> tuple[list[float], list[str]]:
    """逐句 TTS → 句时长列表 + 降级标记（Review Focus 3）。

    单句失败 → 该句时长 0.0（聚合时自然并入后续句的静默），notes 记录
    原句，不阻断；全部失败 → notes 非空且 durs 全 0（调用方出降级事件）。
    probe 在线程内跑（含 asyncio.run，见 C1）。
    """
    import asyncio

    from pathlib import Path as _P

    out_dir.mkdir(parents=True, exist_ok=True)
    durs: list[float] = []
    notes: list[str] = []
    for i, text in enumerate(sentences):
        text = str(text or "").strip()
        if not text:
            durs.append(0.0)
            continue
        out = out_dir / f"n_{i:03d}.mp3"
        try:
            await _synthesize_sentence(text, out, voice)
            durs.append(await asyncio.to_thread(_probe_sentence_duration, out))
        except Exception as e:  # noqa: BLE001 — 单句失败降级
            logger.warning("[knowledge_demo] 句 %d TTS 失败（降级）：%s", i, e)
            durs.append(0.0)
            notes.append(f"{text[:24]}: {e}")
    return durs, notes


# ── LLM 分页脚本（紧凑 JSON，禁动画代码）──

_DEMO_PROMPT = """你是知识点讲解视频的脚本与分镜师。基于内容输出分页脚本 JSON。

硬性要求：
1. 只输出 JSON，无 markdown 包裹、无解释。
2. 结构：{{"theme": "midnight|cream|sunset", "slides": [...]}}
3. 每个 slide：{{"title": str, "bullets": [str...], "sentences": [str...],
   "blocks"?: {{"chart"?: {{"kind": "bar|line", "data": [{{"label": str, "value": number}}...],
   "anim"?: "wipe-h|wipe-v|enter|component"}}, "flow"?: {{"steps": [{{"label": str,
   "say_at"?: int}}...]}}, "metric"?: {{"value": number, "unit": str, "decimals": int,
   "anim"?: "count|enter"}}}}, 元素内可加 "say_at": int（0 起，该页第几句讲到它）}}
4. sentences 是该页旁白句（全文顺序拼接即完整讲稿），每句一句完整的话。
5. bullets 讲解要点（每页 ≤4 条）；知识点需要图表/流程/指标时才加对应
   blocks（chart 用于数据对比，flow 用于流程步骤，metric 用于关键指标）。
6. anim 只能取给定枚举值，禁止输出任何 HTML/JS/CSS/代码。
7. 页数 ≤ {n}；总时长按语速 4 字/秒估算控制在 2-4 分钟。

内容：
{content}
"""


def _extract_json(raw: str) -> dict[str, Any] | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None


def _resolve_llm() -> Any:
    """规划用 LLM — 配置缺失/导入失败返回 None（调用方降级纯要点页）。"""
    try:
        from app.adapters.deepseek import DeepSeekAdapter
        from app.config import Settings

        return DeepSeekAdapter(api_key=Settings().deepseek_api_key)
    except Exception:
        return None


def _apply_anim_map(slides: list[dict[str, Any]], anim_map: dict[str, str]) -> None:
    """L2 类型映射覆盖 — 按块类型强制 anim（LLM 显式 anim 仍可被此覆盖）。"""
    for sl in slides:
        blocks = sl.get("blocks") or {}
        if "chart" in blocks:
            kind = str(blocks["chart"].get("kind", "bar"))
            key = f"chart-{kind}"
            if key in anim_map:
                blocks["chart"]["anim"] = anim_map[key]
        if "metric" in blocks and "metric" in anim_map:
            blocks["metric"]["anim"] = anim_map["metric"]
        if "flow" in blocks and "flow" in anim_map and anim_map["flow"] == "step":
            # flow 逐节点 step 是缺省行为（stagger enter），无需改层
            pass


async def _wire_components(
    slides: list[dict[str, Any]],
    layers_pages: list[list[dict[str, Any]]],
    out_dir: Path,
    width: int,
    height: int,
) -> list[str]:
    """组件兜底接线（how-7）：anim=component 的块 → render_component_clip
    产出 clip 层；失败 → 降级保持原 wipe/enter 层并记 notes（不阻断）。"""
    notes: list[str] = []
    try:
        from capabilities.video.services.anim_components.components import (
            render_component_clip,
            validate_params,
        )
    except Exception:  # noqa: BLE001
        return notes
    for i, sl in enumerate(slides):
        if i >= len(layers_pages):
            break
        blocks = sl.get("blocks") or {}
        comp_spec = None
        if "chart" in blocks and blocks["chart"].get("anim") == "component":
            comp_spec = ("curve_draw", blocks["chart"])
        elif "flow" in blocks and blocks["flow"].get("anim") == "component":
            comp_spec = ("connector_draw", blocks["flow"])
        if not comp_spec:
            continue
        name, blk = comp_spec
        params = dict(blk.get("component_params") or {})
        pts = params.get("points")
        if not pts and name == "curve_draw":
            data = list(blk.get("data") or [])
            vmax = max((float(d.get("value") or 0) for d in data), default=1.0) or 1.0
            pts = [
                [120 + k * (width - 240) / max(len(data) - 1, 1),
                 height * 0.72 - (float(d.get("value") or 0) / vmax) * height * 0.3]
                for k, d in enumerate(data)
            ]
            params["points"] = pts
        params.setdefault("color", "#7C5CFF")
        # 降级目标层：component 失败必须回写 wipe/enter（否则 _build_layers_cmd
        # 对无 clip 的 component 层 KeyError 中断出片——最终审查 C3b）
        target = next(
            (ly for ly in layers_pages[i]
             if ly.get("name") in ("chart", "flow_edge0")), None
        )
        errs = validate_params(name, params)
        if errs:
            notes.append(f"component {name} 参数无效（降级 wipe）：{errs[0]}")
            if target and target.get("type") == "component":
                target["type"] = "wipe-h"
            continue
        clip = out_dir / f"comp_{i:02d}.mp4"
        try:
            await render_component_clip(name, params, clip, width=width, height=height)
            if target:
                target.clear()
                target.update(
                    {
                        "name": "component",
                        "t0": float(target.get("t0", 0.45)),
                        "dur": float(target.get("dur", 2.0)),
                        "y0": 0,
                        "x": 0,
                        "type": "component",
                        "clip": str(clip),
                    }
                )
        except Exception as e:  # noqa: BLE001 — 组件失败降级 wipe/enter
            notes.append(f"component {name} 渲染失败（降级 wipe/enter）：{e}")
            if target and target.get("type") == "component":
                target["type"] = "wipe-h"
    return notes


@register
class KnowledgeDemoSkill(Skill):
    """知识点动态演示一键：文案/PPT → 动画讲解视频（配 TTS 旁白）。

    串链：LLM 分页脚本（结构化块）→ 逐句 TTS → 句时长驱动页时长与
    动画时机 → 零 LLM 层动画（wipe/count/组件兜底）→ narration 合成。
    """

    node_type = "produce"
    name = "knowledge_demo"
    display_name = "知识点动态演示"

    description = (
        "知识点讲解一键出动画演示视频：AI 分页脚本（图表/流程/指标块）→"
        "逐句 TTS 旁白 → 句边界驱动动画（逐节点点亮/图表生长/数字滚动）→"
        "无真人全屏动画成片。支持现有 PPT 导入与节奏/动画自定义。"
    )
    skill_category = "produce"
    skill_priority = "hot"
    trigger_words = ["知识点演示", "动画讲解", "演示ppt", "课件视频", "讲解动画"]
    usage_hint = (
        "用法说明（必须遵守）：\n"
        "- 传 arguments={'topic': '主题'} 或 {'transcript': '讲稿'} 或 "
        "{'ppt_path': 'PPT/PDF路径'}，不要自行补传 overlay 底层参数\n"
        "- 风格需求写进 style_hints（如：数字滚动慢一点），不要改其他参数\n"
    )
    input_schema = KnowledgeDemoInput

    async def execute(self, params: dict[str, Any]) -> Any:
        parsed = KnowledgeDemoInput(**params)
        user_id, workflow_id = resolve_owner(params)
        landscape = parsed.aspect != "portrait"
        width, height = (1920, 1080) if landscape else (1080, 1920)

        # L1/L2/L4 → anim_cfg
        hints = parse_style_hints(parsed.style_hints)
        preset = str(hints.get("preset") or parsed.preset)
        cfg = resolve_anim_config(preset)
        anim_map = dict(hints.get("anim_map") or {})

        scope_dir = scoped_dir(_OUTPUT_DIR / "knowledge_demo", user_id, workflow_id)
        work_dir = scope_dir / "build"
        work_dir.mkdir(parents=True, exist_ok=True)

        # ── 1) 内容源：PPT 导入 or LLM 脚本 ──
        slides: list[dict[str, Any]] = []
        degradation: list[str] = []
        theme = parsed.deck_theme
        if parsed.ppt_path:
            from capabilities.video.services.ppt_import import import_ppt

            r = import_ppt(Path(parsed.ppt_path), work_dir, restyle=parsed.restyle)
            if r.get("error"):
                yield {
                    "event": "ppt_import_failed",
                    "data": r,
                    "message": f"PPT 导入失败：{r['error']}",
                }
                yield {"success": False, "error": r["error"], "hint": r.get("hint")}
                return
            if r["mode"] == "slides":
                slides = r["slides_json"]["slides"]
                theme = r["slides_json"].get("theme") or theme
                # 重排模式：为每页生成旁白句（无讲稿 → 用要点文本直读）
                for sl in slides:
                    if not sl.get("sentences"):
                        sl["sentences"] = [
                            f"{sl.get('title', '')}。" if sl.get("title") else "",
                            *[
                                f"{b}。" for b in (sl.get("bullets") or [])
                            ],
                        ]
                        sl["sentences"] = [s for s in sl["sentences"] if s]
            else:
                # 保真模式：页图 + LLM 按页分配旁白句（页数固定）
                images = r["images"]
                llm = _resolve_llm()
                page_texts = ""
                script = None
                if llm is not None:
                    from app.adapters.llm_base import llm_prompt_to_text

                    raw = await llm_prompt_to_text(
                        llm,
                        _DEMO_PROMPT.format(
                            n=len(images),
                            content=(
                                f"已有 {len(images)} 页幻灯片（顺序固定），"
                                "每页 title 用原页主题、sentences 为该页旁白。"
                                + ("讲稿参考：" + parsed.transcript[:4000]
                                   if parsed.transcript else
                                   "主题：" + parsed.topic)
                            ),
                        ),
                    )
                    script = _extract_json(raw)
                if script and script.get("slides"):
                    slides = script["slides"][: len(images)]
                    theme = script.get("theme") or theme
                else:
                    degradation.append("LLM 脚本失败 → 页图直出（无元素动画）")
                # 页数补齐：images 数为准
                while len(slides) < len(images):
                    slides.append(
                        {"title": f"第 {len(slides) + 1} 页", "bullets": [],
                         "sentences": [], "image": images[len(slides)]}
                    )
                for i, sl in enumerate(slides):
                    sl.setdefault("image", images[i] if i < len(images) else None)
        else:
            content = parsed.transcript.strip() or parsed.topic.strip()
            if not content:
                yield {
                    "success": False,
                    "error": "knowledge_demo requires topic/transcript/ppt_path",
                }
                return
            llm = _resolve_llm()
            if llm is not None:
                from app.adapters.llm_base import llm_prompt_to_text

                raw = await llm_prompt_to_text(
                    llm,
                    _DEMO_PROMPT.format(n=parsed.max_slides, content=content[:8000]),
                )
                script = _extract_json(raw)
                if script and script.get("slides"):
                    slides = script["slides"][: parsed.max_slides]
                    theme = script.get("theme") or theme
            if not slides:
                # LLM 降级：纯要点页（零动画块，管线仍出片）
                degradation.append("LLM 脚本失败 → 纯要点页")
                theme = parsed.deck_theme if parsed.deck_theme != "auto" else "midnight"
                slides = [
                    {"title": parsed.topic or "知识点", "bullets": [content[:60]],
                     "sentences": [content[:120]]}
                ]

        _apply_anim_map(slides, anim_map)
        pages_sentences = [list(sl.get("sentences") or []) for sl in slides]
        yield {
            "event": "script_ready",
            "data": {"pages": len(slides), "theme": theme},
            "message": f"分页脚本就绪（{len(slides)} 页）",
        }

        # ── 2) 逐句 TTS → 句时长（不跑 whisper）──
        sentences = [str(s) for page in pages_sentences for s in page if str(s).strip()]
        if not sentences:
            yield {"success": False, "error": "script has no narration sentences"}
            return
        tts_dir = work_dir / "tts"
        sent_durs, tts_notes = await synthesize_sentences(sentences, tts_dir, parsed.voice)
        degradation.extend(tts_notes)
        page_durations = aggregate_page_durations(pages_sentences, sent_durs)
        # 层-时长契约对齐：无句页补默认时长（最终审查 I2）
        page_durations = _pad_page_durations(
            page_durations, len(slides), float(cfg["count_dur"])
        )
        if sum(page_durations) <= 0:
            yield {
                "event": "tts_failed",
                "data": {"notes": degradation},
                "message": "TTS 全部失败，无法出片",
            }
            yield {"success": False, "error": "all sentence TTS failed"}
            return
        starts = page_sentence_offsets(pages_sentences, sent_durs)
        yield {
            "event": "tts_done",
            "data": {
                "sentences": len(sentences),
                "duration": sum(page_durations),
                "degradation": degradation,
            },
            "message": "旁白合成完成",
        }

        # ── 3) 分层渲染（零 LLM）→ 组件兜底 → say_at 音画同步 ──
        layers_pages = await _render_layers_async(
            slides, work_dir / "deck_layers", width, height, theme, cfg
        )
        comp_notes = await _wire_components(
            slides, layers_pages, work_dir / "comp", width, height
        )
        degradation.extend(comp_notes)
        layers_pages = apply_say_at(layers_pages, starts, page_durations)

        # ── 4) 旁白拼接 → narration 合成（透传闸门事件）──
        narration = work_dir / "narration_full.mp3"
        await _concat_audio(sorted(tts_dir.glob("n_*.mp3")), narration)
        overlay = None
        try:
            from capabilities.video.skills.talking_head_overlay import (
                TalkingHeadOverlaySkill,
            )

            overlay = TalkingHeadOverlaySkill()
        except Exception as e:  # noqa: BLE001
            yield {"success": False, "error": f"overlay skill unavailable: {e}"}
            return
        async for chunk in overlay.execute(
            {
                "narration_mode": True,
                "narration_audio": str(narration),
                "layers_direct": layers_pages,
                "page_durations": page_durations,
                "width": width,
                "height": height,
                "_user_id": user_id,
                "_workflow_id": workflow_id,
            }
        ):
            if isinstance(chunk, dict) and chunk.get("event") == "narration_ready":
                chunk = {
                    **chunk,
                    "data": {**chunk.get("data", {}), "degradation": degradation},
                }
            yield chunk


async def _render_layers_async(
    slides: list[dict[str, Any]],
    out_dir: Path,
    width: int,
    height: int,
    theme: str,
    anim_cfg: dict[str, Any],
) -> list[list[dict[str, Any]]]:
    """render_deck_layers 线程包装（Playwright sync 模式，不阻断事件循环）。"""
    import asyncio

    theme_eff = theme if theme != "auto" else "midnight"
    return await asyncio.to_thread(
        render_deck_layers,
        slides,
        out_dir,
        width,
        height,
        0,
        theme_eff,
        0,
        anim_cfg,
    )


async def _concat_audio(parts: list[Path], out_path: Path) -> None:
    """逐句音频拼接（concat demuxer，mp3 直拼零转码）。"""
    from capabilities.video.skills.smart_cut import _run_ffmpeg

    parts = [p for p in parts if p.is_file()]
    if not parts:
        raise ValueError("no narration parts")
    if len(parts) == 1:
        import shutil

        shutil.copyfile(parts[0], out_path)
        return
    list_file = out_path.parent / "concat.txt"
    list_file.write_text(
        "".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8"
    )
    cmd = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", str(list_file), "-c", "copy", str(out_path),
    ]
    await _run_ffmpeg(cmd)
