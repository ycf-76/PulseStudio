# -*- coding: utf-8 -*-
"""Obsidian 用户级配置服务测试。

覆盖计划 Task 2 三项：
  1. 保存后能取回，API Key 以 AES-GCM（AAD=user_id:obsidian）加密入库，可解回
  2. upsert：再次保存不带 api_key 时保留旧密文、其余字段更新
  3. 模型任何字段都不含明文 Key
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.crypto.token_crypto import TokenCrypto, build_credential_aad
from app.db.models import ObsidianUserConfig
from app.db.session import Base
from app.services.obsidian_config import get_user_obsidian_config, save_user_obsidian_config

USER_ID = "user-obs-001"


@pytest.fixture(autouse=True)
def secure_settings(monkeypatch):
    """注入测试用加密密钥，避免依赖真实 .env（对齐 test_credential_security.py）。"""
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "aes_secret_key", TokenCrypto.generate_key())
    return settings


@pytest.fixture
async def session_factory():
    """内存 SQLite，只建 Obsidian 配置表，隔离真实数据库。"""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn, tables=[ObsidianUserConfig.__table__]
            )
        )
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def patch_session_local(monkeypatch, session_factory):
    """让服务层走测试用的内存库。"""
    import app.services.obsidian_config as mod

    monkeypatch.setattr(mod, "AsyncSessionLocal", session_factory)


async def test_save_and_get_roundtrip(session_factory):
    payload = {
        "enabled": True,
        "base_url": "https://127.0.0.1:27124",
        "api_key": "sk-test",
        "insecure": False,
        "works_dir": "PulseStudio/作品",
        "topics_dir": "PulseStudio/选题",
        "review_dir": "PulseStudio/复盘",
        "attachments_dir": "PulseStudio/附件",
    }
    await save_user_obsidian_config(USER_ID, payload)

    record = await get_user_obsidian_config(USER_ID)
    assert record is not None
    assert record.base_url == "https://127.0.0.1:27124"
    assert record.enabled is True
    assert record.encrypted_api_key != "sk-test"

    # 用相同 AAD 能解回明文
    crypto = TokenCrypto()
    plaintext = crypto.decrypt_with_fallback(
        record.encrypted_api_key, aad=build_credential_aad(USER_ID, "obsidian")
    )
    assert plaintext == "sk-test"


async def test_upsert_preserves_key(session_factory):
    await save_user_obsidian_config(
        USER_ID, {"base_url": "https://127.0.0.1:27124", "api_key": "sk-test"}
    )
    first = await get_user_obsidian_config(USER_ID)
    old_cipher = first.encrypted_api_key

    await save_user_obsidian_config(
        USER_ID,
        {"base_url": "http://127.0.0.1:27123", "api_key": None, "insecure": True},
    )
    second = await get_user_obsidian_config(USER_ID)
    assert second.encrypted_api_key == old_cipher
    assert second.base_url == "http://127.0.0.1:27123"
    assert second.insecure is True


async def test_no_plaintext_key_in_model(session_factory):
    await save_user_obsidian_config(
        USER_ID, {"base_url": "https://127.0.0.1:27124", "api_key": "sk-test"}
    )
    record = await get_user_obsidian_config(USER_ID)
    for column in record.__table__.columns:
        value = getattr(record, column.name)
        if isinstance(value, str):
            assert "sk-test" not in value, f"列 {column.name} 泄漏了明文 Key"


async def test_invalid_base_url_rejected(session_factory):
    """base_url 必须以 http(s):// 开头，拒绝任意协议（防 SSRF 面）。"""
    with pytest.raises(ValueError):
        await save_user_obsidian_config(USER_ID, {"base_url": "ftp://127.0.0.1:21"})
    with pytest.raises(ValueError):
        await save_user_obsidian_config(USER_ID, {"base_url": "not-a-url"})


async def test_empty_dirs_fall_back_to_existing(session_factory):
    """目录字段传空字符串时不落库（保留默认/已有值），避免拼出非法 vault 路径。"""
    await save_user_obsidian_config(
        USER_ID, {"base_url": "https://127.0.0.1:27124", "works_dir": "Custom/Works"}
    )
    await save_user_obsidian_config(USER_ID, {"works_dir": ""})
    record = await get_user_obsidian_config(USER_ID)
    assert record.works_dir == "Custom/Works"  # 空值不清空已有配置
