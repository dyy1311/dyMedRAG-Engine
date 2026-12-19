"""Convert selected local OpenStax collection chapters to a text-only Markdown book."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from lxml import etree

COL = "{http://cnx.rice.edu/collxml}"
MD = "{http://cnx.rice.edu/mdml}"
CN = "{http://cnx.rice.edu/cnxml}"
EXCLUDED_SECTIONS = {"summary", "multiple-choice", "free-response", "interactive-exercise", "references"}


def _xml(path, root_tag):
    raw = path.read_bytes()
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True,
                             remove_pis=True, load_dtd=False)
    root = etree.fromstring(raw, parser)
    if root.getroottree().docinfo.doctype or root.tag != root_tag:
        raise ValueError(f"{path.name} 根元素或文档类型不符")
    return root, hashlib.sha256(raw).hexdigest()


def _required(node, tag):
    values = node.findall(tag)
    if len(values) != 1:
        raise ValueError(f"第 {node.sourceline} 行需要唯一的 {tag}")
    return values[0]


def _text(node):
    return " ".join("".join(node.itertext()).split())


def _title(node, ns=CN):
    result = _inline(_required(node, ns + "title"), {})
    if not result:
        raise ValueError("缺少标题")
    return result


def _chapters(collection):
    # 书级独立模块（前言等）不归入章节。分部内的章按目录顺序展开。
    for part in _required(collection, COL + "content").findall(COL + "subcollection"):
        content = _required(part, COL + "content")
        if content.find(COL + "subcollection") is not None:
            if content.find(COL + "module") is not None:
                raise ValueError("同级混合分部和模块，需人工核对目录")
            yield from _chapters(part)
        else:
            ids = [m.get("document", "") for m in content.findall(COL + "module")]
            if not ids or len(ids) != len(content):
                raise ValueError("空章节或未知书目节点")
            yield _title(part, MD), ids


def _module(folder, mid):
    if not re.fullmatch(r"m[0-9]+", mid):
        raise ValueError(f"非法模块号 {mid!r}")
    path = folder / mid / "index.cnxml"
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"{mid} 模块缺失或路径含链接")
    doc, digest = _xml(path, CN + "document")
    if _text(_required(_required(doc, CN + "metadata"), MD + "content-id")) != mid:
        raise ValueError(f"{mid} 文件与模块编号不符")
    return doc, digest


def _inline(node, refs):
    return " ".join(_inline_raw(node, refs).split())


def _inline_raw(node, refs):
    # 仅在整个段落拼完后折叠空白，避免吞掉行内元素边界上的分隔符。
    pieces = [node.text or ""]
    for child in node:
        if child.tag == CN + "link":
            text = _inline_raw(child, refs)
            target = child.get("target-id")
            if not text.strip():
                if child.get("document") or target not in refs:
                    raise ValueError(f"未解析引用 {target!r}")
                text = refs[target]
        elif child.tag in (CN + "term", CN + "emphasis", CN + "span"):
            text = _inline_raw(child, refs)
        elif child.tag in (CN + "sub", CN + "sup"):
            text = ("_" if child.tag == CN + "sub" else "^") + "{" + _inline(child, refs) + "}"
        else:
            raise ValueError(f"第 {child.sourceline} 行暂不支持行内元素 {child.tag}")
        pieces.extend((text, child.tail or ""))
    return "".join(pieces)


def _check_container(node):
    if (node.text or "").strip() or any((child.tail or "").strip() for child in node):
        raise ValueError(f"第 {node.sourceline} 行存在未分段正文")


def _table(node, refs):
    """仅投影矩形表。遇到跨行列等结构时拒绝，避免值与表头错配。"""
    _check_container(node)
    group = _required(node, CN + "tgroup")
    _check_container(group)
    cols = int(group.get("cols", "0"))
    if cols < 1 or any(c.tag not in (CN + "title", CN + "tgroup") for c in node):
        raise ValueError("表格列数或结构异常")
    title = _title(node) if node.find(CN + "title") is not None else ""
    label = refs[node.get("id")]
    lines = ["<table>", f"<caption>{escape((label + ' ' + title).strip())}</caption>"]
    _required(group, CN + "tbody")
    for block in group:
        _check_container(block)
        if block.tag not in (CN + "thead", CN + "tbody") or not len(block):
            raise ValueError("不支持该表格分区")
        tag = "th" if block.tag == CN + "thead" else "td"
        for row in block:
            _check_container(row)
            if row.tag != CN + "row" or len(row) != cols:
                raise ValueError("表格各行列数不一致")
            cells = []
            for entry in row:
                if entry.tag != CN + "entry" or any(k in entry.attrib for k in (
                        "namest", "nameend", "morerows", "spanname", "colname")):
                    raise ValueError("暂不支持跨行列或重排单元格")
                cells.append(f"<{tag}>{escape(_inline(entry, refs))}</{tag}>")
            lines.append("<tr>" + "".join(cells) + "</tr>")
    return "\n".join([*lines, "</table>"])


def _blocks(node, depth, refs, excluded):
    _check_container(node)
    for child in node:
        kind = child.tag
        classes = child.get("class", "").split()
        if kind == CN + "figure":
            excluded["figure"] += 1
        elif kind == CN + "exercise":
            excluded["exercise"] += 1
        elif kind == CN + "section" and EXCLUDED_SECTIONS.intersection(classes):
            excluded["exercise"] += len(child.findall(".//" + CN + "exercise"))
            excluded["section"] += 1
            if "references" in classes:
                excluded["references"] += 1
        elif kind == CN + "note" and {"interactive", "chapter-objectives"}.intersection(classes):
            excluded["note"] += 1
        elif kind == CN + "section":
            if depth > 6:
                raise ValueError("章节层级超过 Markdown 标题上限")
            yield "#" * depth + " " + _title(child)
            yield from _blocks(child, depth + 1, refs, excluded)
        elif kind == CN + "title" and node.tag in (CN + "section", CN + "note"):
            continue
        elif kind == CN + "note":
            body = list(_blocks(child, depth, refs, excluded))
            if child.find(CN + "title") is not None and body:
                body[0] = _title(child) + ". " + body[0]
            yield from body
        elif kind == CN + "para":
            text = _inline(child, refs)
            if text:
                yield text
        elif kind == CN + "list":
            _check_container(child)
            list_type = child.get("list-type", "bulleted")
            start = int(child.get("start-value", "1"))
            if (list_type not in ("bulleted", "enumerated") or start < 1
                    or child.get("number-style", "arabic") != "arabic"):
                raise ValueError("列表编号样式不支持")
            items = []
            for i, item in enumerate(child, start):
                if item.tag != CN + "item":
                    raise ValueError("列表结构不支持")
                prefix = f"{i}. " if list_type == "enumerated" else "- "
                items.append(prefix + _inline(item, refs))
            if items:
                yield "\n".join(items)
        elif kind == CN + "table":
            yield _table(child, refs)
        else:
            raise ValueError(f"第 {child.sourceline} 行暂不支持正文元素 {kind}")


def convert(collection: Path, modules: Path, chapters: list[int]):
    root, digest = _xml(collection, COL + "collection")
    catalog = list(_chapters(root))
    if len(chapters) != len(set(chapters)) or any(n < 1 or n > len(catalog) for n in chapters):
        raise ValueError(f"请选择不重复的章节序号 1..{len(catalog)}")
    seen = set()
    excluded = Counter()
    records, parts = [], []
    figures, tables = {}, {}
    for number in sorted(chapters):
        title, ids = catalog[number - 1]
        parts.append(f"# Chapter {number} {title}")
        counts = Counter()
        for mid in ids:
            if mid in seen:
                raise ValueError(f"重复模块 {mid}")
            seen.add(mid)
            doc, sha = _module(modules.resolve(), mid)
            content = _required(doc, CN + "content")
            heading = _title(doc)
            # 先登记图表，段落可能在图表之前。局部编号按本章源顺序生成。
            refs = {}
            for kind, mapping in (("Figure", figures), ("Table", tables)):
                for obj in content.iter(CN + kind.lower()):
                    key = obj.get("id")
                    if not key or key in figures or key in tables:
                        raise ValueError(f"{mid} 图表标识缺失或重复")
                    counts[kind] += 1
                    refs[key] = mapping[key] = f"{kind} {number}.{counts[kind]}"
            excluded["glossary"] += len(doc.findall(CN + "glossary"))
            blocks = list(_blocks(content, 3, refs, excluded))
            if not any(not s.startswith("#") for s in blocks):
                raise ValueError(f"{mid} 无可用教学正文")
            parts.extend(["## " + heading, *blocks])
            records.append(dict(chapter=number, id=mid, title=heading, sha256=sha))
    data = ("\n\n".join(parts) + "\n").encode("utf-8")
    return data, dict(collection_sha256=digest, modules=records, excluded=excluded,
                      figures=figures, tables=tables, sha256=hashlib.sha256(data).hexdigest())


def _publish(out: Path, data: bytes, apply: bool):
    if not out.parent.is_dir() or out.suffix != ".md" or out.is_symlink():
        raise ValueError("目标必须是普通的 .md 文件")
    if out.exists():
        if not out.is_file() or out.read_bytes() != data:
            raise ValueError("目标已存在且不同，请另选暂存文件")
        return "unchanged"
    if not apply:
        return "planned"
    with tempfile.TemporaryDirectory(dir=out.parent) as stage:
        temp = Path(stage) / "book.md"
        temp.write_bytes(data)
        os.link(temp, out)  # 一次发布，预检后若有人抢先写入也不覆盖。
    return "written"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection", type=Path, required=True, help="本地 collection.xml")
    parser.add_argument("--modules", type=Path, required=True, help="本地 modules 目录")
    parser.add_argument("--chapter", type=int, nargs="+", required=True, help="书目中的章节序号，从 1 开始")
    parser.add_argument("--out", type=Path, required=True, help="输出 Markdown，父目录须已存在")
    parser.add_argument("--apply", action="store_true", help="写入文件，默认只预演")
    args = parser.parse_args(argv)
    try:
        data, report = convert(args.collection, args.modules, args.chapter)
        report["status"] = _publish(args.out, data, args.apply)
    except (ValueError, OSError, etree.XMLSyntaxError) as exc:
        print(f"[cnxml] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
