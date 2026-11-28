"""PPT 兼容导入（知识点动态演示，设计文档 how-12 两级路线）。

- 保真模式（默认）：.pptx → LibreOffice headless 转 PDF → PyMuPDF 逐页
  渲染 PNG → deck_images 直喂现有管线。动画止步页级（wipe/xfade/句边界）。
- 重排模式（restyle=True）：python-pptx 解析文本框/图片 → slides.json
  结构 → 完整动画管线（元素级动画全开），产出前经 deck 预览闸门。
- 降级链：soffice 未装/转换失败 → 结构化错误 + hint（提示提供 PDF 或
  逐页图片）；python-pptx 解析失败 → 提示回退保真模式。
- 外部依赖：soffice（可选，探测不到不阻断其他模式）；pip 包 pymupdf、
  python-pptx（轻量）。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

_SOFFICE_TIMEOUT = 120  # 转换超时秒
_RENDER_SCALE = 2.0     # PDF → PNG 渲染倍率（2x 1920x1080 对齐）

_SOFFICE_CANDIDATES = [
    "soffice",
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/usr/bin/soffice",
    "/usr/local/bin/soffice",
    "/opt/libreoffice/program/soffice",
]


def find_soffice() -> str | None:
    """soffice 路径探测：PATH + Windows/Linux 常见安装位置。"""
    for cand in _SOFFICE_CANDIDATES:
        found = shutil.which(cand) or (cand if Path(cand).is_file() else None)
        if found:
            return found
    return None


def pptx_to_pdf(src: Path, out_dir: Path) -> Path:
    """保真路线第一步：soffice headless pptx→pdf。失败向上抛。"""
    soffice = find_soffice()
    if not soffice:
        raise RuntimeError("soffice not found")
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [soffice, "--headless", "--convert-to", "pdf",
         "--outdir", str(out_dir), str(src)],
        check=True,
        timeout=_SOFFICE_TIMEOUT,
        capture_output=True,
    )
    pdf = out_dir / (src.stem + ".pdf")
    if not pdf.is_file():
        raise RuntimeError(f"soffice produced no pdf for {src.name}")
    return pdf


def pdf_to_images(pdf: Path, out_dir: Path, scale: float = _RENDER_SCALE) -> list[Path]:
    """保真路线第二步：PyMuPDF 逐页渲染 PNG（fitz API 已弃用，用 pymupdf）。"""
    import pymupdf

    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(str(pdf))
    try:
        mat = pymupdf.Matrix(scale, scale)
        imgs: list[Path] = []
        for i, ppage in enumerate(doc, 1):
            pix = ppage.get_pixmap(matrix=mat)
            shot = out_dir / f"ppt_page_{i:02d}.png"
            pix.save(str(shot))
            imgs.append(shot)
        return imgs
    finally:
        doc.close()


def pptx_to_slides(src: Path) -> dict[str, Any]:
    """重排路线：python-pptx → slides.json 结构（title/bullets）。

    文本框文本按形状顺序聚合；图片占位符记入 blocks 暂不支持（仅文本
    重排，保真交给保真模式）。解析失败向上抛（调用方降级）。
    """
    from pptx import Presentation

    prs = Presentation(str(src))
    slides: list[dict[str, Any]] = []
    for slide in prs.slides:
        title_shape = slide.shapes.title
        title = ""
        bullets: list[str] = []
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            text = "\n".join(
                para.text.strip()
                for para in shape.text_frame.paragraphs
                if para.text.strip()
            )
            if not text:
                continue
            if shape is title_shape:
                title = text
            else:
                for line in text.splitlines():
                    if line.strip():
                        bullets.append(line.strip())
        if not title and bullets:
            title = bullets.pop(0)
        slides.append(
            {
                "title": title or "（无标题）",
                "bullets": bullets,
                "slide_type": "points",
            }
        )
    return {"slides": slides, "theme": "midnight"}


def import_ppt(
    src: Path,
    out_dir: Path,
    restyle: bool = False,
) -> dict[str, Any]:
    """统一入口 — 结构化返回，失败不抛异常（降级链，how-12）。

    Returns:
        {"mode": "images", "images": [Path...]}  保真模式
        {"mode": "slides", "slides_json": {...}}  重排模式
        {"error": str, "hint": str}  失败（调用方转事件，不阻断）
    """
    src = Path(src)
    out_dir = Path(out_dir)
    if src.suffix.lower() not in (".pptx", ".ppt", ".pdf"):
        return {
            "error": f"unsupported ppt source: {src.suffix}",
            "hint": "支持 .pptx/.ppt/.pdf，或逐页图片直接走 deck_images",
        }
    try:
        if restyle and src.suffix.lower() != ".pdf":
            try:
                return {"mode": "slides", "slides_json": pptx_to_slides(src)}
            except Exception as e:
                return {
                    "error": f"pptx restyle parse failed: {e}",
                    "hint": "回退保真模式（restyle=False）或提供 PDF/逐页图片",
                }
        if src.suffix.lower() == ".pdf":
            pdf = src
        else:
            try:
                pdf = pptx_to_pdf(src, out_dir)
            except (RuntimeError, subprocess.SubprocessError, OSError) as e:
                return {
                    "error": f"pptx→pdf conversion failed: {e}",
                    "hint": "安装 LibreOffice，或直接提供 PDF / 逐页图片"
                    "（deck_images 入口）",
                }
        imgs_dir = out_dir / "ppt_pages"
        imgs = pdf_to_images(pdf, imgs_dir)
        if not imgs:
            return {"error": "pdf has no pages", "hint": "检查 PDF 内容"}
        return {"mode": "images", "images": imgs}
    except Exception as e:  # 兜底：任何失败不抛出，结构化降级
        return {
            "error": f"ppt import failed: {e}",
            "hint": "提供 PDF 或逐页图片直接走 deck_images 入口",
        }
