# backend/tests/test_publish_service.py
import base64

import pytest

from app.config import get_settings
from app.services import publish_service as ps
from app.services.creative_artifact import build_artifact


def test_derive_draft_from_artifact_extracts_text():
    art = build_artifact(
        owner_user_id="u1",
        artifact_id="ca_t1",
        card_draft={
            "title": "标题",
            "pages": [{"type": "content", "htmlContent": "<p>第一段</p><p>第二段</p>"}],
        },
        brief={"title": "标题"},
    )
    draft = ps.derive_draft_from_artifact(art)
    assert draft["title"] == "标题"
    assert "第一段" in draft["content"] and "第二段" in draft["content"]
    assert draft["tags"] == []


async def test_publish_artifact_without_deck_or_images_fails_before_platform(monkeypatch, tmp_path):
    import app.services.creative_artifact as ca_mod

    monkeypatch.setattr(ca_mod, "_STORE_DIR", tmp_path)
    art = build_artifact(
        owner_user_id="u1",
        artifact_id="ca_t2",
        card_draft={"title": "T", "pages": [{"type": "content", "htmlContent": "<p>x</p>"}]},
    )
    ca_mod.save_artifact(art)
    called = []

    async def _fake_dispatch(*a, **kw):
        called.append(1)
        return {}

    monkeypatch.setattr(ps, "_dispatch_to_platform", _fake_dispatch)
    monkeypatch.setattr(get_settings(), "automation_enabled", True)
    with pytest.raises(ps.PublishContentError):
        await ps.publish_work("u1", "xiaohongshu", artifact_id=art.artifact_id, auto_submit=True)
    assert called == []


async def test_publish_work_normalizes_and_registers_once(monkeypatch):
    monkeypatch.setattr(get_settings(), "automation_enabled", True)
    calls, registered = [], []

    async def _dispatch(platform, **kw):
        calls.append((platform, kw))
        return {
            "ok": True,
            "platform": platform,
            "status": "submitted",
            "message": "ok",
            "url": "https://xhs/note/1",
            "note_id": "",
            "screenshot_base64": "",
        }

    async def _register(**kw):
        registered.append(kw)
        return "pcp1"

    monkeypatch.setattr(ps, "_dispatch_to_platform", _dispatch)
    monkeypatch.setattr(ps, "_register_success", _register)
    res = await ps.publish_work(
        "u1",
        "xiaohongshu",
        title="T",
        content="C",
        tags=["a"],
        images_base64=[base64.b64encode(b"jpg").decode()],
        auto_submit=True,
        workflow_id="item1",
    )
    assert res["status"] == "submitted" and res["ok"] is True
    assert len(calls) == 1 and calls[0][1]["auto_submit"] is True
    assert len(registered) == 1 and registered[0]["workflow_id"] == "item1"


async def test_publish_work_raises_when_automation_disabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "automation_enabled", False)
    with pytest.raises(ps.AutomationDisabledError):
        await ps.publish_work("u1", "xiaohongshu", title="T", content="C", images_base64=["eA=="])


async def test_check_login_state_reads_storage_file(monkeypatch, tmp_path):
    from capabilities.messaging.services import platform_publisher as pub

    (tmp_path / "xiaohongshu.json").write_text(
        '{"cookies":[{"name":"a","value":"b"}]}', encoding="utf-8"
    )
    (tmp_path / "weibo.json").write_text('{"cookies":[]}', encoding="utf-8")
    monkeypatch.setattr(pub, "STORAGE_DIR", tmp_path)
    assert (await ps.check_publish_login_state("xiaohongshu"))[0] is True
    ok, msg = await ps.check_publish_login_state("weibo")
    assert ok is False and "登录" in msg
