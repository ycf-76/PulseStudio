# backend/tests/test_publish_routes_refactor.py
import pytest
from fastapi import HTTPException

from app.api.routers import workflows
from app.config import get_settings
from app.services import publish_service as ps


class _Body:
    title = "T"
    content = "C"
    images_base64 = ["eA=="]
    cover_image_base64 = ""
    account_id = None
    auto_submit = True
    workflow_id = None
    topic = None


async def _async_none():
    return None


async def test_workflows_publish_maps_submitted_to_success(monkeypatch):
    monkeypatch.setattr(workflows, "_resolve_account", lambda *a, **k: _async_none())
    calls = []

    async def _fake(**kw):
        calls.append(kw)
        return {
            "ok": True,
            "platform": kw["platform"],
            "status": "submitted",
            "message": "ok",
            "url": "u",
            "note_id": "n",
            "screenshot_base64": "",
        }

    monkeypatch.setattr(ps, "publish_work", _fake)
    res = await workflows._publish("xiaohongshu", _Body(), "u1")
    assert res["status"] == "success"
    assert len(calls) == 1 and calls[0]["source"] == "web"


async def test_browser_submit_rejects_when_automation_disabled(monkeypatch):
    from app.api.routers import browser

    monkeypatch.setattr(get_settings(), "automation_enabled", False)
    body = browser.PublishSubmitRequest(platform="xiaohongshu", title="T", content="C")
    with pytest.raises(HTTPException) as ei:
        await browser.publish_submit(body=body, user="u1")
    assert ei.value.status_code == 403
