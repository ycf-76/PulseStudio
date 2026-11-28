"""PPT 兼容导入（Task 6）——保真/重排两级路线 + 降级结构化错误。

保真模式：pptx → soffice → pdf → pymupdf 逐页 PNG（deck_images 直喂）。
重排模式：python-pptx 解析 → slides.json 结构（完整动画管线）。
soffice 未安装 → 结构化错误 + hint，不抛异常（Review Focus 4）。
"""

import shutil
import subprocess
from pathlib import Path

from capabilities.video.services.ppt_import import (
    find_soffice,
    import_ppt,
    pdf_to_images,
    pptx_to_slides,
)


def _make_pptx(tmp_path: Path) -> Path:
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "标题"
    slide.placeholders[1].text_frame.text = "要点一"
    p = tmp_path / "t.pptx"
    prs.save(p)
    return p


def test_soffice_missing_returns_structured_error(tmp_path, monkeypatch):
    """Review Focus 4：soffice 不可用 → 结构化错误 + hint，不抛异常。"""
    monkeypatch.setattr(
        "capabilities.video.services.ppt_import.find_soffice", lambda: None
    )
    fake = tmp_path / "a.pptx"
    fake.write_bytes(b"x")
    r = import_ppt(fake, tmp_path)
    assert "error" in r
    assert "PDF" in r["hint"]


def test_pptx_to_slides_extracts_title_bullets(tmp_path):
    p = _make_pptx(tmp_path)
    data = pptx_to_slides(p)
    assert data["slides"][0]["title"] == "标题"
    assert any("要点一" in b for b in data["slides"][0]["bullets"])
    assert data.get("theme")


def test_pdf_to_images(tmp_path):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page(width=1920, height=1080)
    p = tmp_path / "t.pdf"
    doc.save(str(p))
    doc.close()
    imgs = pdf_to_images(p, tmp_path)
    assert len(imgs) == 1 and imgs[0].is_file()


def test_import_ppt_restyle_mode(tmp_path):
    p = _make_pptx(tmp_path)
    r = import_ppt(p, tmp_path, restyle=True)
    assert r.get("mode") == "slides"
    assert r["slides_json"]["slides"][0]["title"] == "标题"


def test_import_ppt_unsupported_ext(tmp_path):
    f = tmp_path / "x.docx"
    f.write_bytes(b"x")
    r = import_ppt(f, tmp_path)
    assert "error" in r
