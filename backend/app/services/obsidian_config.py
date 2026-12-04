# -*- coding: utf-8 -*-
"""Obsidian 用户级配置服务。

每用户一套 vault 连接配置：API Key 以 AES-GCM 加密入库，
AAD 绑定 user_id:obsidian，跨用户搬运密文会解密失败。
"""

from __future__ import annotations

from app.crypto.token_crypto import TokenCrypto, build_credential_aad
from app.db.models import ObsidianUserConfig
from app.db.session import AsyncSessionLocal
from sqlalchemy import select

_OBSIDIAN_PROVIDER = "obsidian"


async def get_user_obsidian_config(user_id: str) -> ObsidianUserConfig | None:
    """按用户取配置（密文原样返回，不在此处解密）。"""
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(ObsidianUserConfig).where(ObsidianUserConfig.user_id == user_id)
        )
        return result.scalar_one_or_none()


async def save_user_obsidian_config(user_id: str, payload: dict) -> ObsidianUserConfig:
    """创建或更新用户配置（upsert）。

    payload.api_key 为非空字符串时加密覆盖；None/缺省表示保留旧密文。
    """
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(ObsidianUserConfig).where(ObsidianUserConfig.user_id == user_id)
        )
        record = result.scalar_one_or_none()
        if record is None:
            record = ObsidianUserConfig(user_id=user_id)
            db.add(record)

        text_fields = (
            "base_url",
            "works_dir",
            "topics_dir",
            "review_dir",
            "attachments_dir",
            "ingest_dir",
        )
        for field in text_fields:
            if field in payload and payload[field] is not None:
                setattr(record, field, str(payload[field]).strip())
        for field in ("enabled", "insecure"):
            if field in payload and payload[field] is not None:
                setattr(record, field, bool(payload[field]))

        api_key = payload.get("api_key")
        if api_key:
            crypto = TokenCrypto()
            record.encrypted_api_key = crypto.encrypt(
                str(api_key), aad=build_credential_aad(user_id, _OBSIDIAN_PROVIDER)
            )

        await db.commit()
        await db.refresh(record)
        return record


def decrypt_api_key(user_id: str, encrypted_api_key: str) -> str:
    """解密用户的 Obsidian API Key（供客户端构建时使用，严禁回传前端）。"""
    if not encrypted_api_key:
        return ""
    crypto = TokenCrypto()
    return crypto.decrypt_with_fallback(
        encrypted_api_key, aad=build_credential_aad(user_id, _OBSIDIAN_PROVIDER)
    )
