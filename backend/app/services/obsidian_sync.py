# -*- coding: utf-8 -*-
"""Obsidian 出站同步服务。

职责：把「已发布作品」与「收藏选题」渲染成 Markdown 笔记写入用户 vault，
并复制本地媒体附件。幂等语义：按 (perf_id, note_type) 复用 pulse_id，
重同步为同路径整文件 PUT 更新；附件按 SHA256 去重，内容未变不重传。

失败隔离：同步失败不向上抛出——写入 status="failed" 的同步记录后返回
pulse_id，发布/回采主流程永不被 Obsidian 拖垮。
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime

from sqlalchemy import select

from app.crypto.token_crypto import TokenCrypto
from app.db.models import (
    ObsidianSyncRecord,
    ObsidianUserConfig,
    PublishedContentPerformance,
    TopicPoolItem,
)
from app.db.session import AsyncSessionLocal
from app.services.obsidian_client import ObsidianClient
from app.services.obsidian_config import decrypt_api_key, get_user_obsidian_config

_DEFAULT_WORKS_DIR = "PulseStudio/作品"
_DEFAULT_TOPICS_DIR = "PulseStudio/选题"
_DEFAULT_ATTACHMENTS_DIR = "PulseStudio/附件"


async def _build_client(cfg: ObsidianUserConfig) -> ObsidianClient:
    """按用户配置构建客户端（测试可 monkeypatch 此函数注入替身）。"""
    api_key = decrypt_api_key(cfg.user_id, cfg.encrypted_api_key)
    return ObsidianClient(base_url=cfg.base_url, api_key=api_key, insecure=cfg.insecure)


def _slug(title: str | None) -> str:
    """文件名 slug：替换非法字符，截前 24 字。"""
    text = re.sub(r'[\\/:*?"<>| \r\n\t]', "-", title or "untitled")
    return text[:24] or "untitled"


def _yaml_value(value) -> str:
    """frontmatter 值序列化：None→空，字符串含特殊字符时用双引号包裹。"""
    if value is None:
        return ""
    if (
        isinstance(value, (int, float))
        or isinstance(value, str)
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}([T ][0-9:]+)?", value)
    ):
        return str(value)
    text = str(value)
    if re.fullmatch(r"[A-Za-z0-9_.\- ]+", text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _build_frontmatter(fields: list[tuple[str, object]]) -> str:
    lines = ["---"]
    for key, value in fields:
        if isinstance(value, list):
            items = ", ".join(_yaml_value(v) for v in value)
            lines.append(f"{key}: [{items}]")
        else:
            lines.append(f"{key}: {_yaml_value(value)}")
    lines.append("---")
    return "\n".join(lines)


def render_work_note(
    perf: PublishedContentPerformance,
    pulse_id: str,
    attachments: list[str] | None = None,
    works_dir: str = _DEFAULT_WORKS_DIR,
) -> tuple[str, str]:
    """纯函数：渲染作品笔记，返回 (vault 内路径, markdown 全文)。"""
    attachments = attachments or []
    date_part = (
        perf.published_at.strftime("%Y-%m-%d")
        if perf.published_at
        else datetime.now(UTC).strftime("%Y-%m-%d")
    )
    filename = f"{date_part}-{_slug(perf.title)}-{pulse_id[:8]}.md"
    note_path = f"{works_dir.rstrip('/')}/{filename}"

    tags = perf.tags.get("items") if isinstance(perf.tags, dict) else perf.tags
    front = _build_frontmatter(
        [
            ("pulse_id", pulse_id),
            ("type", "work"),
            ("origin", "published"),
            ("platform", perf.platform),
            ("title", perf.title),
            ("published_at", date_part),
            ("tags", tags or []),
            ("performance_score", perf.performance_score),
            ("attachments", attachments),
        ]
    )
    body_parts = [f"# {perf.title or '未命名作品'}", ""]
    if attachments:
        body_parts.append("## 附件")
        body_parts.append("")
        for rel in attachments:
            if rel.lower().endswith((".mp4", ".mov", ".webm")):
                body_parts.append(f"[[{rel}]]")
            else:
                body_parts.append(f"![[{rel}]]")
        body_parts.append("")
    if perf.content_text:
        body_parts.append(perf.content_text)
    if perf.images:
        body_parts.append("")
        body_parts.append("## 图片来源")
        body_parts.append("")
        for url in perf.images:
            body_parts.append(f"- {url}")
    return note_path, front + "\n\n" + "\n".join(body_parts) + "\n"


def render_topic_note(
    topic: TopicPoolItem,
    pulse_id: str,
    topics_dir: str = _DEFAULT_TOPICS_DIR,
) -> tuple[str, str]:
    """纯函数：渲染选题笔记，返回 (vault 内路径, markdown 全文)。"""
    date_part = (
        topic.published_at.strftime("%Y-%m-%d")
        if topic.published_at
        else datetime.now(UTC).strftime("%Y-%m-%d")
    )
    filename = f"{date_part}-{_slug(topic.title)}-{pulse_id[:8]}.md"
    note_path = f"{topics_dir.rstrip('/')}/{filename}"

    front = _build_frontmatter(
        [
            ("pulse_id", pulse_id),
            ("type", "topic"),
            ("origin", "topic_pool"),
            ("platform", topic.platform),
            ("title", topic.title),
            ("heat_score", topic.heat_score),
            ("source_keyword", topic.source_keyword),
            ("url", topic.url),
            ("collected_at", date_part),
            ("tags", topic.tags or []),
        ]
    )
    body = [f"# {topic.title}", ""]
    if topic.summary:
        body += [topic.summary, ""]
    if topic.url:
        body += [f"来源：{topic.url}", ""]
    return note_path, front + "\n\n" + "\n".join(body) + "\n"


async def _upsert_record(
    db,
    *,
    user_id: str,
    perf_id: str,
    note_type: str,
    pulse_id: str | None,
    note_path: str,
    attachments: dict | None,
    status: str,
    last_error: str | None,
    perf_snapshot: dict | None,
) -> ObsidianSyncRecord:
    result = await db.execute(
        select(ObsidianSyncRecord).where(
            ObsidianSyncRecord.perf_id == perf_id,
            ObsidianSyncRecord.note_type == note_type,
        )
    )
    record = result.scalar_one_or_none()
    if record is None:
        record = ObsidianSyncRecord(user_id=user_id, perf_id=perf_id, note_type=note_type)
        if pulse_id:
            record.pulse_id = pulse_id
        db.add(record)
    record.note_path = note_path
    record.attachments = attachments
    record.status = status
    record.last_error = last_error
    record.perf_snapshot = perf_snapshot
    record.last_synced_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(record)
    return record


def _sha256_file(path: str) -> str:
    """流式计算文件 SHA256（分块读取，避免大文件整体载入内存）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _content_type_for(filename: str) -> str:
    ext = filename.rsplit(".", 1)[-1].lower()
    return {
        "mp4": "video/mp4",
        "mov": "video/quicktime",
        "webm": "video/webm",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
        "gif": "image/gif",
    }.get(ext, "application/octet-stream")


async def sync_published_work(user_id: str, perf_id: str) -> str | None:
    """同步单条已发布作品到 vault。返回 pulse_id；未配置/未启用返回 None；失败不抛。"""
    cfg = await get_user_obsidian_config(user_id)
    if cfg is None or not cfg.enabled:
        return None

    async with AsyncSessionLocal() as db:
        perf = (
            await db.execute(
                select(PublishedContentPerformance).where(PublishedContentPerformance.id == perf_id)
            )
        ).scalar_one_or_none()
        if perf is None:
            return None

        prev = (
            await db.execute(
                select(ObsidianSyncRecord).where(
                    ObsidianSyncRecord.perf_id == perf_id,
                    ObsidianSyncRecord.note_type == "work",
                )
            )
        ).scalar_one_or_none()
        pulse_id = prev.pulse_id if prev else None

        # 附件：流式 hash 与上次快照比对去重（不整读进内存，成片可达数百 MB）
        prev_hashes = (prev.perf_snapshot or {}).get("attachment_hashes", {}) if prev else {}
        attachment_rels: list[str] = []
        attachment_hashes: dict[str, str] = {}  # 仅记录「确认已在 vault 中」的 hash
        uploads: list[tuple[str, object, str, str]] = []  # (rel, file对象, ctype, digest)
        local_video_path = (perf.local_video_path or "").strip()
        if local_video_path:
            import os

            if os.path.isfile(local_video_path):
                filename = os.path.basename(local_video_path)
                date_part = (
                    perf.published_at.strftime("%Y-%m-%d")
                    if perf.published_at
                    else datetime.now(UTC).strftime("%Y-%m-%d")
                )
                rel = f"{cfg.attachments_dir.rstrip('/')}/{perf.platform}/{date_part}/{filename}"
                digest = _sha256_file(local_video_path)
                if prev_hashes.get(rel) == digest:
                    # 内容未变且上次已确认存在于 vault → 跳过上传
                    attachment_hashes[rel] = digest
                else:
                    fh = open(local_video_path, "rb")
                    uploads.append((rel, fh, _content_type_for(filename), digest))
                attachment_rels.append(rel)

        pulse_id = pulse_id or _new_pulse_id()
        note_path, markdown = render_work_note(
            perf, pulse_id, attachments=attachment_rels, works_dir=cfg.works_dir
        )

        client = None
        try:
            client = await _build_client(cfg)
            for rel, fh, ctype, digest in uploads:
                await client.put_binary(rel, fh, ctype)
                fh.close()
                # 上传成功才算「已在 vault」，失败路径不写入快照，保证下次重传
                attachment_hashes[rel] = digest
            await client.put_text(note_path, markdown)
            status_snapshot = attachment_hashes
            status = "synced"
            last_error = None
        except Exception as exc:  # noqa: BLE001 同步失败隔离，主流程不受影响
            status_snapshot = dict(prev_hashes) | attachment_hashes  # 保留旧确认 + 本次新确认
            status = "failed"
            last_error = f"{type(exc).__name__}: {exc}"[:500]
        finally:
            if client is not None:
                await client.aclose()

        await _upsert_record(
            db,
            user_id=user_id,
            perf_id=perf_id,
            note_type="work",
            pulse_id=pulse_id,
            note_path=note_path,
            attachments={"items": attachment_rels},
            status=status,
            last_error=last_error,
            perf_snapshot={"attachment_hashes": status_snapshot},
        )
        return pulse_id


def _new_pulse_id() -> str:
    from app.db.models import generate_ulid

    return generate_ulid()


_REVIEW_FIELDS = (
    "collected_likes",
    "collected_collects",
    "collected_comments",
    "collected_shares",
    "performance_score",
)


async def update_review_note(user_id: str, perf_id: str, metrics: dict) -> bool:
    """T+7 回采后把实际表现指标回写进已有笔记的 frontmatter。

    笔记读不到（被用户改名/删除/记录缺失）时降级为全量重同步（幂等自愈）。
    返回是否成功；任何失败不抛出，仅返回 False。
    """
    cfg = await get_user_obsidian_config(user_id)
    if cfg is None or not cfg.enabled:
        return False

    async with AsyncSessionLocal() as db:
        record = (
            await db.execute(
                select(ObsidianSyncRecord).where(
                    ObsidianSyncRecord.perf_id == perf_id,
                    ObsidianSyncRecord.note_type == "work",
                )
            )
        ).scalar_one_or_none()

    if record is None:
        await sync_published_work(user_id, perf_id)
        return True

    client = None
    try:
        client = await _build_client(cfg)
        text = await client.get_text(record.note_path)
        if text is None:
            await sync_published_work(user_id, perf_id)
            return True
        for field in _REVIEW_FIELDS:
            if field not in metrics:
                continue
            value = metrics[field]
            rendered = _yaml_value(value)
            pattern = rf"^{field}:.*$"
            if re.search(pattern, text, flags=re.MULTILINE):
                text = re.sub(pattern, f"{field}: {rendered}", text, count=1, flags=re.MULTILINE)
            else:
                text = text.replace("---\n\n", f"{field}: {rendered}\n---\n\n", 1)
        await client.put_text(record.note_path, text)
        return True
    except Exception:  # noqa: BLE001 回写失败不影响回采主流程
        return False
    finally:
        if client is not None:
            await client.aclose()


async def sync_topic(user_id: str, topic_id: str) -> str | None:
    """同步单条收藏选题到 vault。幂等语义同 sync_published_work。"""
    cfg = await get_user_obsidian_config(user_id)
    if cfg is None or not cfg.enabled:
        return None

    async with AsyncSessionLocal() as db:
        topic = (
            await db.execute(select(TopicPoolItem).where(TopicPoolItem.id == topic_id))
        ).scalar_one_or_none()
        if topic is None:
            return None

        prev = (
            await db.execute(
                select(ObsidianSyncRecord).where(
                    ObsidianSyncRecord.perf_id == topic_id,
                    ObsidianSyncRecord.note_type == "topic",
                )
            )
        ).scalar_one_or_none()
        pulse_id = prev.pulse_id if prev else None
        pulse_id = pulse_id or _new_pulse_id()
        note_path, markdown = render_topic_note(topic, pulse_id, topics_dir=cfg.topics_dir)

        client = None
        try:
            client = await _build_client(cfg)
            await client.put_text(note_path, markdown)
            status = "synced"
            last_error = None
        except Exception as exc:  # noqa: BLE001
            status = "failed"
            last_error = f"{type(exc).__name__}: {exc}"[:500]
        finally:
            if client is not None:
                await client.aclose()

        await _upsert_record(
            db,
            user_id=user_id,
            perf_id=topic_id,
            note_type="topic",
            pulse_id=pulse_id,
            note_path=note_path,
            attachments={"items": []},
            status=status,
            last_error=last_error,
            perf_snapshot={},
        )
        return pulse_id


async def sync_all_for_user(user_id: str) -> dict:
    """全量同步某用户的已发布作品与收藏选题，返回计数。"""
    cfg = await get_user_obsidian_config(user_id)
    if cfg is None or not cfg.enabled:
        return {"total": 0, "synced": 0, "failed": 0}

    async with AsyncSessionLocal() as db:
        perf_ids = (
            (
                await db.execute(
                    select(PublishedContentPerformance.id).where(
                        PublishedContentPerformance.user_id == user_id,
                        PublishedContentPerformance.content_status != "draft",
                    )
                )
            )
            .scalars()
            .all()
        )
        topic_ids = (
            (
                await db.execute(
                    select(TopicPoolItem.id).where(TopicPoolItem.is_favorited == True)  # noqa: E712
                )
            )
            .scalars()
            .all()
        )

    total = len(perf_ids) + len(topic_ids)
    synced = failed = 0
    for pid in perf_ids:
        pulse_id = await sync_published_work(user_id, pid)
        if pulse_id is None:
            continue
        # 状态由 sync_published_work 写入记录，这里按记录统计
        async with AsyncSessionLocal() as db:
            record = (
                await db.execute(
                    select(ObsidianSyncRecord).where(
                        ObsidianSyncRecord.perf_id == pid,
                        ObsidianSyncRecord.note_type == "work",
                    )
                )
            ).scalar_one_or_none()
            if record is not None:
                synced += record.status == "synced"
                failed += record.status == "failed"
    for tid in topic_ids:
        await sync_topic(user_id, tid)
        async with AsyncSessionLocal() as db:
            record = (
                await db.execute(
                    select(ObsidianSyncRecord).where(
                        ObsidianSyncRecord.perf_id == tid,
                        ObsidianSyncRecord.note_type == "topic",
                    )
                )
            ).scalar_one_or_none()
            if record is not None:
                synced += record.status == "synced"
                failed += record.status == "failed"
    return {"total": total, "synced": synced, "failed": failed}


async def obsidian_sync_all() -> dict:
    """定时任务入口：遍历所有启用了 Obsidian 的用户做全量同步。

    调用方（APScheduler）已由 SchedulerLock 保证单实例运行。
    """
    from sqlalchemy import select as _select

    total_all = {"total": 0, "synced": 0, "failed": 0}
    async with AsyncSessionLocal() as db:
        enabled_users = (
            (
                await db.execute(
                    _select(ObsidianUserConfig.user_id).where(
                        ObsidianUserConfig.enabled == True
                    )  # noqa: E712
                )
            )
            .scalars()
            .all()
        )
    for uid in enabled_users:
        try:
            counts = await sync_all_for_user(uid)
            for key in total_all:
                total_all[key] += counts[key]
        except Exception as exc:  # noqa: BLE001 单用户失败不拖垮整体
            total_all["failed"] += 1
    return total_all
