# backend/tests/test_publish_work_skill.py
from app.core import prompt_skills as psm
from app.core.skill_registry import (
    SkillRegistry,
    ensure_builtin_skills_registered,
    get_skill_class_by_name,
)
from app.services import publish_service as ps


async def test_publish_work_skill_registered_and_executes(monkeypatch):
    ensure_builtin_skills_registered()
    cls = get_skill_class_by_name("publish_work")
    assert cls is not None and cls.name == "publish_work" and cls.node_type == "publish"
    captured = {}

    async def _fake(**kw):
        captured.update(kw)
        return {
            "ok": True,
            "platform": kw["platform"],
            "status": "awaiting_manual",
            "message": "已填写",
            "url": "",
            "note_id": "",
            "screenshot_base64": "",
        }

    monkeypatch.setattr(ps, "publish_work", _fake)

    class _Ctx:
        user_id = "u1"

    res = await cls().execute(
        {"platform": "xiaohongshu", "artifact_id": "ca_1", "_context": _Ctx()}
    )
    assert res["status"] == "awaiting_manual"
    assert captured["user_id"] == "u1" and captured["artifact_id"] == "ca_1"
    assert captured["source"] == "chat" and captured["auto_submit"] is False


def test_prompt_skill_enabled_false_is_skipped(tmp_path):
    md = tmp_path / "x.md"
    md.write_text(
        "---\nname: disabled_x\nnode_type: plan\ndescription: d\nenabled: false\n---\nbody\n",
        encoding="utf-8",
    )
    created = psm._register_single_md(md, SkillRegistry.instance())
    assert created is None


def test_retired_prompt_skills_not_registered():
    ensure_builtin_skills_registered()
    names = {c.name for c in SkillRegistry.instance().all_skill_classes()}
    for n in (
        "skill-publish-scheduler",
        "skill-publish-log",
        "skill-xhs-publisher",
        "skill-content-calendar-log",
    ):
        assert n not in names
