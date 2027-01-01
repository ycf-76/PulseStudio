"""统一发布服务：内容派生、素材准备、登录态预检与归一化发布。

收编原先散落在 api/routers/workflows.py 与 api/routers/browser.py 的发布逻辑，
并让任务清单执行器（task_plan）、对话发布技能（publish_work skill）共用同一入口。
设计见 docs/superpowers/specs/2027-01-01-ops-schedule-loop-design.md §3。
"""

from __future__ import annotations

import base64
import logging
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import get_settings
from app.db.models import PublishedContentPerformance
from app.db.session import AsyncSessionLocal
from app.services.creative_artifact import (
    CreativeArtifact,
    load_artifact,
    verify_owner,
)

logger = logging.getLogger(__name__)

_TEXT_FIELDS = ("title", "subtitle", "quote", "body", "text", "desc", "description")
_LIST_FIELDS = ("items", "bullets")


class PublishError(RuntimeError):
    """发布相关错误的基类。"""


class AutomationDisabledError(PublishError):
    """平台自动化总开关关闭。"""


class PublishContentError(PublishError):
    """内容/素材不满足发布条件。"""


def _strip_html(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text).strip()


def extract_card_text(pages: list[dict[str, Any]]) -> str:
    """从卡片 pages 提取纯文本（优先 html 内容，否则回退常见文本字段）。"""
    parts: list[str] = []
    for page in pages or []:
        if not isinstance(page, dict):
            continue
        content = page.get("content") if isinstance(page.get("content"), dict) else {}
        html = ""
        for holder in (content, page):
            for key in ("htmlContent", "html"):
                val = holder.get(key)
                if isinstance(val, str) and val.strip():
                    html = val
                    break
            if html:
                break
        if html:
            text = _strip_html(html)
            if text:
                parts.append(text)
            continue
        fallback: list[str] = []
        for field in _TEXT_FIELDS:
            val = page.get(field, content.get(field))
            if isinstance(val, str) and val.strip():
                fallback.append(val.strip())
        for field in _LIST_FIELDS:
            val = page.get(field, content.get(field))
            if isinstance(val, list):
                fallback.extend(str(x).strip() for x in val if str(x).strip())
        if fallback:
            parts.append("\n".join(fallback))
    return "\n\n".join(p for p in parts if p).strip()


def derive_draft_from_artifact(artifact: CreativeArtifact) -> dict[str, Any]:
    """从 CreativeArtifact 派生发布所需的 title/content/tags。"""
    title = artifact.brief.title or artifact.brief.topic or ""
    pages = [p.content for p in artifact.storyboard]
    content = extract_card_text(pages)
    return {"title": title, "content": content, "tags": []}


def derive_draft_from_pcp(record: PublishedContentPerformance) -> dict[str, Any]:
    """从 PublishedContentPerformance 派生发布所需的 title/content/tags。"""
    title = record.title or record.topic or ""
    content = record.content_text or ""
    if not content:
        draft = record.card_draft if isinstance(record.card_draft, dict) else {}
        content = extract_card_text(draft.get("pages") or [])
    raw_tags = record.tags
    tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
    return {"title": title, "content": content, "tags": tags}


async def check_publish_login_state(
    platform: str, *, video_path: str | None = None
) -> tuple[bool, str]:
    """按发布器实际读取的登录态判定是否可发布。"""
    if platform == "douyin" and video_path:
        try:
            from app.services import douyin_cli

            st = await douyin_cli.auth_status() or {}
            data = st.get("data") if isinstance(st, dict) else None
            logged = bool(
                (isinstance(st, dict) and st.get("logged_in"))
                or (isinstance(data, dict) and data.get("logged_in"))
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[publish_service] douyin cli auth_status failed: {exc}")
            logged = False
        if logged:
            return True, ""
        return False, "抖音 CLI 未授权，请先在设置页完成抖音授权"

    from capabilities.messaging.services import platform_publisher as pub

    cookies = pub._load_cookies_from_storage(platform)
    if not cookies:
        return (
            False,
            f"未检测到 {platform} 登录态，请先完成登录（storage_states/{platform}.json）",
        )
    return True, ""


async def _load_work(
    user_id: str, ref: str
) -> tuple[CreativeArtifact | None, PublishedContentPerformance | None]:
    """按 artifact:ca_xxx / ca_xxx / 作品记录 id 解析作品并校验归属。"""
    artifact: CreativeArtifact | None = None
    if ref.startswith("artifact:"):
        artifact = load_artifact(ref.split(":", 1)[1])
    else:
        artifact = load_artifact(ref)
    if artifact is not None:
        try:
            await verify_owner(artifact, user_id)
        except PermissionError as e:
            raise PublishContentError("无权访问该作品") from e
        return artifact, None

    async with AsyncSessionLocal() as db:
        rec = await db.scalar(
            select(PublishedContentPerformance).where(
                PublishedContentPerformance.id == ref,
                PublishedContentPerformance.user_id == user_id,
            )
        )
    if rec is None:
        raise PublishContentError("作品不存在")
    return None, rec


def _b64_file(path: str) -> str:
    try:
        p = Path(path)
        if p.is_file():
            return base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        pass
    return ""


def _collect_image_item(item: Any, b64s: list[str], urls: list[str]) -> None:
    if isinstance(item, str):
        val = item.strip()
        if not val:
            return
        if val.startswith("data:"):
            b64s.append(val.split(",", 1)[1] if "," in val else "")
        elif val.startswith(("http://", "https://")):
            urls.append(val)
        else:
            b64 = _b64_file(val)
            if b64:
                b64s.append(b64)
        return
    if isinstance(item, dict):
        if isinstance(item.get("base64"), str) and item["base64"].strip():
            b64s.append(item["base64"].strip())
            return
        for key in ("url", "image_url", "imageUrl", "path"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                _collect_image_item(val, b64s, urls)
                return


async def _artifact_images(
    artifact: CreativeArtifact, user_id: str
) -> tuple[list[str], list[str]]:
    """产物 → (base64 图片列表, 图片 URL 列表)；无可用素材抛 PublishContentError。"""
    if artifact.card_deck:
        try:
            from app.cards.schema import CardDeck
            from app.services.browser_capability import render_card_pngs

            deck = CardDeck.model_validate(artifact.card_deck)
            pngs = await render_card_pngs(deck, user_id)
            b64s = [base64.b64encode(b).decode("ascii") for b in pngs if b]
            if b64s:
                return b64s, []
        except PublishContentError:
            raise
        except Exception as exc:  # noqa: BLE001 - 渲染失败降级到其它素材来源
            logger.warning(f"[publish_service] render card deck failed: {exc}")

    b64s: list[str] = []
    urls: list[str] = []
    for item in artifact.assets or []:
        _collect_image_item(item, b64s, urls)
    for page in artifact.storyboard or []:
        if page.image_url:
            _collect_image_item(page.image_url, b64s, urls)
    if not b64s and not urls:
        raise PublishContentError("产物缺少可渲染卡片数据/素材")
    return b64s, urls


def _pcp_images(record: PublishedContentPerformance) -> tuple[list[str], list[str]]:
    b64s: list[str] = []
    urls: list[str] = []
    raw = record.images
    if isinstance(raw, list):
        for item in raw:
            _collect_image_item(item, b64s, urls)
    if not b64s and not urls and record.cover_img_url:
        _collect_image_item(record.cover_img_url, b64s, urls)
    return b64s, urls


async def _prepare_explicit_images(
    images_base64: list[str] | None,
    images_urls: list[str] | None,
    page_htmls: list[str] | None,
) -> list[str]:
    """以显式 base64 为底，下载 URL 图片、渲染 page_html 截图后合并。"""
    result = [b for b in (images_base64 or []) if b]
    urls = [u for u in (images_urls or []) if u]
    if urls:
        try:
            import httpx

            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                for url in urls:
                    try:
                        resp = await client.get(url)
                        if resp.status_code == 200:
                            result.append(base64.b64encode(resp.content).decode("ascii"))
                    except Exception as e:
                        logger.warning(f"failed to download image {url}: {e}")
        except Exception as e:
            logger.warning(f"images_urls download skipped: {e}")

    htmls = [h for h in (page_htmls or []) if h]
    if htmls:
        try:
            from playwright.async_api import async_playwright

            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    headless=True, args=["--no-sandbox", "--disable-gpu"]
                )
                ctx = await browser.new_context(viewport={"width": 1080, "height": 1440})
                for i, html_content in enumerate(htmls):
                    try:
                        page = await ctx.new_page()
                        await page.set_content(html_content, wait_until="load", timeout=10000)
                        await page.wait_for_timeout(300)
                        shot = await page.screenshot(type="jpeg", quality=90, full_page=False)
                        result.append(base64.b64encode(shot).decode("ascii"))
                        await page.close()
                    except Exception as e:
                        logger.warning(f"failed to render page_html {i}: {e}")
                await ctx.close()
                await browser.close()
        except ImportError:
            logger.warning("playwright not available for HTML rendering, skipping page_htmls")
        except Exception as e:
            logger.warning(f"page_htmls rendering failed: {e}")

    return result


async def _dispatch_to_platform(
    platform: str,
    *,
    title: str,
    content: str,
    tags: list[str],
    images_base64: list[str],
    auto_submit: bool,
    video_path: str | None = None,
) -> dict[str, Any]:
    """平台分发：抖音视频走官方 CLI，其余平台走 platform_publisher。"""
    if platform == "douyin" and video_path:
        from app.services import douyin_cli

        try:
            result = await douyin_cli.publish_video(
                video_path=video_path,
                title=title,
                tags=tags or [],
                confirm=auto_submit,
            )
        except Exception as e:  # noqa: BLE001
            return {
                "ok": False,
                "platform": "douyin",
                "status": "failed",
                "message": f"抖音 CLI 发布失败: {e}",
                "url": "",
                "note_id": "",
                "screenshot_base64": "",
            }
        ok = bool(result.get("ok", False))
        if not auto_submit:
            status = "awaiting_manual"
            message = "发布预览已生成（dry-run，未上传）。请确认后执行真正投稿。"
        else:
            status = "submitted" if ok else "failed"
            message = (
                "已通过官方 CLI 投稿，请到抖音 App 确认。"
                if ok
                else "CLI 返回失败，请检查授权状态。"
            )
        return {
            "ok": ok if auto_submit else True,
            "platform": "douyin",
            "status": status,
            "message": message,
            "url": "",
            "note_id": "",
            "screenshot_base64": "",
        }

    try:
        from capabilities.messaging.services.platform_publisher import publish_to_platform

        result = await publish_to_platform(
            platform=platform,
            title=title,
            content=content,
            tags=tags or [],
            images_base64=images_base64 or [],
            auto_submit=auto_submit,
        )
    except Exception as e:  # noqa: BLE001
        logger.exception(f"[publish_service] dispatch failed platform={platform}: {e}")
        return {
            "ok": False,
            "platform": platform,
            "status": "failed",
            "message": f"发布失败: {e}",
            "url": "",
            "note_id": "",
            "screenshot_base64": "",
        }
    return result if isinstance(result, dict) else {}


async def _register_success(**kwargs: Any) -> Any:
    from app.services.performance_collector import register_publish_success

    return await register_publish_success(**kwargs)


async def publish_work(
    user_id: str,
    platform: str,
    *,
    title: str = "",
    content: str = "",
    tags: list[str] | None = None,
    artifact_id: str | None = None,
    work_id: str | None = None,
    images_base64: list[str] | None = None,
    images_urls: list[str] | None = None,
    page_htmls: list[str] | None = None,
    video_path: str | None = None,
    auto_submit: bool = False,
    account_id: str | None = None,
    workflow_id: str | None = None,
    topic: str | None = None,
    source: str = "web",
) -> dict[str, Any]:
    """统一发布入口。返回归一化结果 dict。"""
    if not get_settings().automation_enabled:
        raise AutomationDisabledError("平台自动化已全局关闭（automation_enabled=false）")

    artifact: CreativeArtifact | None = None
    pcp: PublishedContentPerformance | None = None
    ref = f"artifact:{artifact_id}" if artifact_id else (work_id or "")
    if ref:
        artifact, pcp = await _load_work(user_id, ref)

    draft_title = title or ""
    draft_content = content or ""
    draft_tags = list(tags) if tags else []
    if (not draft_title or not draft_content or not draft_tags) and (artifact or pcp):
        derived = (
            derive_draft_from_artifact(artifact)
            if artifact is not None
            else derive_draft_from_pcp(pcp)  # type: ignore[arg-type]
        )
        if not draft_title:
            draft_title = derived["title"]
        if not draft_content:
            draft_content = derived["content"]
        if not draft_tags:
            draft_tags = list(derived["tags"] or [])

    video = video_path or (pcp.local_video_path if pcp is not None else None) or None
    # 抖音视频走官方 CLI 通道，不需要图片素材
    allow_no_images = platform == "douyin" and bool(video)

    has_explicit_images = bool(images_base64) or bool(images_urls) or bool(page_htmls)
    if has_explicit_images:
        all_images = await _prepare_explicit_images(images_base64, images_urls, page_htmls)
    elif artifact is not None:
        b64s, urls = await _artifact_images(artifact, user_id)
        all_images = await _prepare_explicit_images(b64s, urls, None)
    elif pcp is not None:
        b64s, urls = _pcp_images(pcp)
        if not b64s and not urls and not allow_no_images:
            raise PublishContentError("作品缺少可发布图片素材")
        all_images = await _prepare_explicit_images(b64s, urls, None) if (b64s or urls) else []
    else:
        all_images = []

    result = await _dispatch_to_platform(
        platform,
        title=draft_title,
        content=draft_content,
        tags=draft_tags,
        images_base64=all_images,
        auto_submit=auto_submit,
        video_path=video,
    )
    if not isinstance(result, dict):
        result = {}
    normalized = {
        "ok": bool(result.get("ok", False)),
        "platform": str(result.get("platform") or platform),
        "status": str(result.get("status") or "failed"),
        "message": str(result.get("message") or ""),
        "url": str(result.get("url") or ""),
        "note_id": str(result.get("note_id") or ""),
        "screenshot_base64": str(result.get("screenshot_base64") or ""),
    }

    if normalized["status"] == "submitted":
        await _register_success(
            user_id=user_id,
            platform=normalized["platform"],
            title=draft_title,
            content=draft_content,
            tags=draft_tags,
            result=normalized,
            workflow_id=workflow_id,
            topic=topic or draft_title,
        )

    logger.info(
        "[publish_service] source=%s platform=%s status=%s account=%s",
        source,
        platform,
        normalized["status"],
        account_id or "",
    )
    return normalized
