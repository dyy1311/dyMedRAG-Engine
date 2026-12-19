#!/usr/bin/env python3
"""merge_chapter_files.py — 把逐章抓取的语料归并为书级终版（G6）

背景
----
LibreTexts 的整本 PDF 端点只返回目录页，只能逐章抓取；落盘单位因此是「章」，
一个章文件一行层 manifest、一个 corpus_id。而 `0002` 定义 `corpus_id` = 源作品，
其余 L1 语料（OpenStax / Pressbooks / VT）都是整本一个文件。两种粒度并存导致：

  - 同名章节文件跨学科互相覆盖（`L1-TEX-02_infopage` 同时属 biochemistry /
    cell_biology，lifecycle 合并后只留一行）；
  - `document` 在两类语料上指代不同层级，`unit_levels` 少一层。

本工具做**反向归并**：把 `ingest/{group}/*.txt` 按章号拼成一本书，章边界保留为
各章首行的 `# 章标题`（unit tree 由 0005 的 unitizer 识别），原文不改写。

行为
----
  M-1 排序按文件名的**数字前缀**（`100_` 必须排在 `10_` 之后；字典序会错）
  M-2 每章内容原样保留，章间只插一个空行；章标题行顺序即章序
  M-3 行数守恒：输出行数 == 各章行数之和 + 章间空行数（可复算）
  M-4 幂等：同一输入重复运行产物 sha256 一致；无 txt 时安全空跑
  M-5 --dry-run 零副作用（不写文件、不移动原件）
  M-6 原件移入 `raw/{group}/chapters/`（保真 + 可溯源，不删除）

书名从章节头 `# Book: {书名} | License: ...` 解析，避免硬编码。

用法
----
  python tools/corpus/clean/merge_chapter_files.py --dry-run
  python tools/corpus/clean/merge_chapter_files.py --apply
  python tools/corpus/clean/merge_chapter_files.py --verify
  python tools/corpus/clean/merge_chapter_files.py --group l1_biochemistry --apply
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.clean.clean_corpus import strip_inline_citations as _strip_citations  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


# 默认归并组：仅 LibreTexts 逐章抓取的两本书
DEFAULT_GROUPS = ("l1_biochemistry", "l1_cell_biology")
CHAPTER_NUM = re.compile(r"^(\d+(?:\.\d+)*)_")
BOOK_LINE = re.compile(r"^#\s*Book:\s*(.+?)\s*\|\s*License:", re.MULTILINE)


def chapter_sort_key(p: Path) -> tuple[tuple[int, ...], str]:
    """M-1：按数字前缀排序，缺编号的排最后。

    同时支持整数章号（`01_`、`100_`）与点分章号（`1.01_`、`10.05_`）：
    后者按 1.01 < 2.01 < 10.02 排序，纯字典序会把 10 排到 2 前面。
    """
    m = CHAPTER_NUM.match(p.name)
    nums = tuple(int(x) for x in m.group(1).split(".")) if m else (10**9,)
    return (nums, p.name.lower())


def book_title(files: list[Path]) -> str:
    """从任一章节头解析书名（`# Book: X | License: Y`）。"""
    for f in files[:3]:
        m = BOOK_LINE.search(f.read_text(encoding="utf-8", errors="ignore")[:2000])
        if m:
            return m.group(1).strip()
    return ""


def book_stem(title: str, group: str) -> str:
    """书名 → 文件 stem：去括号作者、空白转下划线，保留大小写（与既有书级文件名同风格）。"""
    base = re.sub(r"\s*\([^)]*\)", "", title or "").strip()
    base = re.sub(r"\s*-\s*", "_", base)
    base = re.sub(r"[^0-9A-Za-z]+", "_", base).strip("_")
    if base:
        return base
    fallback = re.sub(r"^l\d+_", "", group or "").strip("_")
    return fallback.replace("_", " ").title() if fallback else "book"


def merge_text(files: list[Path]) -> tuple[str, list[int]]:
    """M-2/M-3：逐章 rstrip 后以一个空行分隔拼接；返回 (正文, 各章行数)。"""
    chunks: list[str] = []
    counts: list[int] = []
    for f in files:
        body = f.read_text(encoding="utf-8", errors="ignore").rstrip("\n")
        chunks.append(body)
        counts.append(len(body.splitlines()))
    return "\n\n".join(chunks) + "\n", counts


def _src_dir(corpus: Path, group: str, src_group: str | None, src_subdir: str) -> Path:
    base = corpus / "ingest" / (src_group or group)
    return base / src_subdir if src_subdir else base


def plan_group(corpus: Path, group: str, *, src_group: str | None = None,
               src_subdir: str = "", dst_group: str | None = None,
               strip_citations: bool = False) -> dict:
    """出归并计划。

    默认（L1）源与目标同组：`ingest/{group}/*.txt` → `ingest/{group}/{stem}.md`。
    跨组（L4 cardiology）：`ingest/{src_group}/{src_subdir}/*.txt` → `ingest/{dst_group}/{stem}.md`。
    `strip_citations=True` 时，apply/verify 对正文去掉行内引用标记（`[ 1 ]` / `[2]`）。
    """
    src_group = src_group or group
    dst_group = dst_group or group
    src = _src_dir(corpus, group, src_group, src_subdir)
    files = [p for p in sorted(src.glob("*.txt"), key=chapter_sort_key) if not p.name.startswith("_")]
    stem = book_stem(book_title(files), dst_group) if files else ""
    return {"group": group, "src_group": src_group, "src_subdir": src_subdir,
            "dst_group": dst_group, "files": files, "stem": stem,
            "strip_citations": strip_citations,
            "out": (corpus / "ingest" / dst_group / f"{stem}.md") if stem else None}


def apply_group(corpus: Path, plan: dict) -> dict:
    group = plan["group"]
    files, out = plan["files"], plan["out"]
    dst_group = plan.get("dst_group") or group
    if not files:
        return {"group": group, "skipped": True, "reason": "无待归并的章节 txt"}
    body, counts = merge_text(files)
    if plan.get("strip_citations"):
        body = _strip_citations(body)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".md.tmp")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, out)

    dest = corpus / "raw" / dst_group / "chapters"
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        target = dest / f.name
        if target.exists():
            target.unlink()
        shutil.move(str(f), str(target))

    return {"group": group, "skipped": False, "out": out.relative_to(corpus).as_posix(),
            "chapters": len(files), "chapter_lines": sum(counts),
            "lines": len(body.splitlines()), "sha256": hashlib.sha256(body.encode()).hexdigest()[:16]}


def verify_group(corpus: Path, group: str, *, src_group: str | None = None,
                 src_subdir: str = "", dst_group: str | None = None,
                 strip_citations: bool = False) -> dict:
    """M-3 复核：合并文件逐字节 == 各章重算拼接（按本书 stem 定位，目标组可有其它书）。"""
    dst_group = dst_group or group
    dest = corpus / "raw" / dst_group / "chapters"
    chapters = [p for p in sorted(dest.glob("*.txt"), key=chapter_sort_key)] if dest.exists() else []
    if not chapters:
        return {"group": group, "ok": False,
                "detail": f"合并文件 0 个 / 原件 0 个（应各 1 / >0）"}
    stem = book_stem(book_title(chapters), dst_group)
    md_dir = corpus / "ingest" / dst_group
    md = [p for p in md_dir.glob("*.md") if p.stem == stem and not p.name.startswith("_")]
    if len(md) != 1:
        return {"group": group, "ok": False,
                "detail": f"目标 {dst_group} 中 {stem}.md 命中 {len(md)} 个 / 原件 {len(chapters)} 个（应各 1 / >0）"}
    body = md[0].read_text(encoding="utf-8")
    expect, counts = merge_text(chapters)
    if strip_citations:
        expect = _strip_citations(expect)
    ok = body == expect
    return {"group": group, "ok": ok,
            "detail": f"{md[0].name}: {len(body.splitlines())} 行 / 期望 "
                      f"{len(expect.splitlines())} 行（{len(chapters)} 章 {sum(counts)} 行"
                      f"{'，已去行内引用' if strip_citations else ''}）"}


def main() -> None:
    ap = argparse.ArgumentParser(description="章节文件反向归并为作品级终版（G6 / L4）")
    ap.add_argument("--group", nargs="*", default=list(DEFAULT_GROUPS))
    ap.add_argument("--src-group", help="跨组归并的源组（默认同 --group）")
    ap.add_argument("--src-subdir", default="", help="源组下的子目录（如 cardiology）")
    ap.add_argument("--dst-group", help="目标组（默认同 --group）")
    ap.add_argument("--strip-citations", action="store_true",
                    help="归并时去掉行内引用标记（LibreTexts `[ 1 ]` / `[2]`），verify 同口径")
    ap.add_argument("--corpus", default=str(_cfg.corpus_root()))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="只出计划（默认行为，显式别名）")
    g.add_argument("--apply", action="store_true", help="执行归并")
    g.add_argument("--verify", action="store_true", help="只校验行数守恒，不改文件")
    a = ap.parse_args()
    corpus = Path(a.corpus)

    if a.src_group:
        tasks = [(a.src_group, {"src_group": a.src_group, "src_subdir": a.src_subdir,
                                "dst_group": a.dst_group or a.src_group,
                                "strip_citations": a.strip_citations})]
    else:
        tasks = [(grp, {"strip_citations": a.strip_citations}) for grp in a.group]

    if a.verify:
        bad = 0
        for grp, kw in tasks:
            r = verify_group(corpus, grp, **kw)
            log.info(f"[verify] {grp}{('/' + a.src_subdir) if a.src_subdir else ''}: "
                     f"{'OK' if r['ok'] else 'FAIL'} — {r['detail']}")
            bad += 0 if r["ok"] else 1
        sys.exit(1 if bad else 0)

    for grp, kw in tasks:
        plan = plan_group(corpus, grp, **kw)
        if not a.apply:
            files = plan["files"]
            log.info(f"[dry-run] {grp}: {len(files)} 章 → {plan['out'].relative_to(corpus).as_posix() if plan['out'] else '(无)'}")
            for f in files[:3]:
                log.info(f"           {f.name}")
            if len(files) > 3:
                log.info(f"           ... 共 {len(files)} 个")
            continue
        r = apply_group(corpus, plan)
        if r.get("skipped"):
            log.warning(f"[skip] {grp}: {r['reason']}")
        else:
            log.info(f"[apply] {grp}: {r['chapters']} 章 {r['chapter_lines']} 行 → "
                  f"{r['out']}（{r['lines']} 行，sha256 {r['sha256']}）")
    if not a.apply:
        log.info("[dry-run] 零副作用；加 --apply 执行")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
