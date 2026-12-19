#!/usr/bin/env python3
"""parse_epub.py — F3 通用 EPUB 解析（维护文档第 3 章格式分派表）

EPUB → 章节文本 + 图文清单：
  解析链：META-INF/container.xml 定位 OPF → OPF spine itemref 顺序 →
          逐章 XHTML 抽文本（lxml；h1-h6 转标题层级，p 段落，
          <img> 转行内 [IMG: {相对路径}] 占位）
  输出：{outdir}/{stem}/{章节}.txt 每章一文件
        + {outdir}/{stem}/_figures.jsonl（{chapter, image_file, img_ref_pos}，
          与图文索引 figures.jsonl schema 对齐）
  报告：章节数 / 字符数 / 图片数

用法：python tools/corpus/parse/parse_epub.py <epub> <outdir>
坏 epub（缺 container/OPF/spine）抛 ValueError，退出码 1，不产生输出。
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
_OPF_NS = "http://www.idpf.org/2007/opf"


def _local(tag) -> str:
    """去掉命名空间的标签名。"""
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _find_opf(z: zipfile.ZipFile) -> str:
    try:
        root = etree.fromstring(z.read("META-INF/container.xml"))
    except KeyError:
        raise ValueError("EPUB 缺 META-INF/container.xml（非法 EPUB）") from None
    for rf in root.iter(f"{{{_CONTAINER_NS}}}rootfile"):
        path = rf.get("full-path")
        if path:
            return path
    raise ValueError("container.xml 未声明 rootfile full-path")


def _spine_order(z: zipfile.ZipFile, opf_path: str) -> list[str]:
    try:
        root = etree.fromstring(z.read(opf_path))
    except KeyError:
        raise ValueError(f"EPUB 缺 OPF 文件: {opf_path}") from None
    items: dict[str, str] = {}
    for it in root.iter(f"{{{_OPF_NS}}}item"):
        items[it.get("id", "")] = it.get("href", "")
    order: list[str] = []
    for ref in root.iter(f"{{{_OPF_NS}}}itemref"):
        href = items.get(ref.get("idref", ""), "")
        if href:
            order.append(href)
    if not order:
        raise ValueError("OPF spine 为空（无可解析章节）")
    base = str(Path(opf_path).parent)
    return [f"{base}/{h}" if base and not h.startswith("/") else h for h in order]


def _chapter_text(z: zipfile.ZipFile, href: str,
                   figures: list[dict], chapter: str) -> str:
    """抽单章文本：标题层级 + 段落 + [IMG] 占位；图片引用记入 figures。"""
    raw = z.read(href)
    try:
        root = etree.fromstring(raw)
    except etree.XMLSyntaxError:
        root = etree.fromstring(raw, etree.HTMLParser())
    body = next((e for e in root.iter() if _local(e.tag) == "body"), root)
    lines: list[str] = []
    for el in body.iter():
        name = _local(el.tag)
        if name in _HEADINGS:
            lines.append("#" * _HEADINGS[name] + " " + " ".join(el.itertext()).strip())
        elif name == "p":
            text = " ".join(t for t in el.itertext() if isinstance(t, str)).strip()
            if text:
                lines.append(text)
        elif name == "img":
            src = el.get("src", "")
            if src:
                lines.append(f"[IMG: {src}]")
    text = "\n".join(lines) + "\n"
    for src in _images_of(body):
        figures.append({
            "chapter": chapter,
            "image_file": src,
            "img_ref_pos": text.find(f"[IMG: {src}]"),
        })
    return text


def _images_of(body) -> list[str]:
    out = []
    for el in body.iter():
        if _local(el.tag) == "img" and el.get("src"):
            out.append(el.get("src"))
    return out


def parse_epub(epub_path: Path, outdir: Path) -> dict:
    """解析 EPUB 到 outdir/{stem}/。返回统计 {chapters, chars, images}。"""
    stem = epub_path.stem
    with zipfile.ZipFile(epub_path) as z:
        order = _spine_order(z, _find_opf(z))
        figures: list[dict] = []
        total_chars = 0
        dest = outdir / stem
        written: list[Path] = []
        for href in order:
            chapter = Path(href).stem
            text = _chapter_text(z, href, figures, chapter)
            total_chars += len(text)
            written.append(dest / f"{chapter}.txt")
            dest.mkdir(parents=True, exist_ok=True)
            (dest / f"{chapter}.txt").write_text(text, encoding="utf-8")
        (dest / "_figures.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in figures) + "\n",
            encoding="utf-8",
        )
    stats = {"chapters": len(order), "chars": total_chars, "images": len(figures)}
    log.info(f"[parse_epub] {epub_path.name}: {stats['chapters']} 章 / "
          f"{stats['chars']} 字符 / {stats['images']} 图 → {dest}")
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="F3 通用 EPUB 解析")
    ap.add_argument("epub", type=Path)
    ap.add_argument("outdir", type=Path)
    a = ap.parse_args()
    try:
        parse_epub(a.epub, a.outdir)
    except ValueError as e:
        log.error(f"[error] {e}")
        sys.exit(1)


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
