#!/usr/bin/env python3
"""clean_statpearls.py — StatPearls 语料专项清洗

背景
----
tools/corpus/fetch/fetch_statpearls.mjs 抓的是 NCBI Bookshelf 的 printable 页面，其
extractText() 用正则剥 HTML，会把站点 UI 文本、HTML 注释残片和大片空行
一起留在正文里。实测 9651 篇语料（2026-10-18 画像结果）：

    --> 孤行                      9646/9651
    - 空列表项                     9650/9651
    Comment on this article.       9650/9651
    Access free multiple choice    9650/9651
    Making content easier to read  9650/9651
    External link. Please review   9650/9651
    Bookshelf ID: NBKxxxPMID: xxx  9651/9651

HTML 实体（&nbsp;/&amp;/<div> 等）实测 0 命中，extractText 已处理干净，
本脚本不再做实体解码。

清洗项
------
  S-1 删除 HTML 注释残片孤行（-->、>）
  S-2 删除空列表项（- 单独成行）
  S-3 删除 NCBI 站点样板行（SITE_NOISE，11 条，全部实测 ≥55% 命中）
  S-4 删除清洗后变空的节标题（如 ## Review Questions、## Figures）
  S-5 规范化 "Bookshelf ID: NBKxxxPMID: xxx" → 补空格
  S-6 空白规范化：行内多空格→单空格、多空行→单空行、去行首尾空格
  S-7 参考文献编号补空格（"1.Laksmi" → "1. Laksmi"）
  质量指标复用 tools/corpus/clean/clean_corpus.py 的 noise_ratio()，口径与仓库一致

保留项（CC BY-NC-ND 4.0 合规要求，不能洗掉）
------------------------------------------
  4 行 # 元数据头、## Authors、## Affiliations、Last Update
  "StatPearls [Internet]..." 出处行
  "Copyright © ..." 许可声明、"Disclosure: ..." 利益声明

用法
----
  # 试跑 300 篇，只报告不落盘
  python tools/corpus/clean/clean_statpearls.py --sample 300 --dry-run

  # 全量清洗到新目录
  python tools/corpus/clean/clean_statpearls.py --out corpus/statpearls_clean

  # 激进档：丢图注与参考文献（默认保留，二者均为可选）
  python tools/corpus/clean/clean_statpearls.py --out corpus/statpearls_clean \
      --drop-figures --drop-references
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.clean.clean_corpus import noise_ratio  # noqa: E402  复用仓库既有质量指标
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


DEFAULT_IN = _cfg.path("l4_statpearls_raw")
DEFAULT_OUT = _cfg.path("l4_statpearls_clean")

# ---------- S-1：HTML 注释残片孤行 ----------
HTML_FRAGMENT = re.compile(r"^(-->|>+)$")

# ---------- S-2：空列表项 ----------
EMPTY_BULLET = re.compile(r"^[-*]\s*$")

# ---------- S-3：NCBI 站点样板行（整行匹配，strip 后比较）----------
SITE_NOISE = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^NCBI Bookshelf\. A service of the National Library of Medicine",
        r"^External link\. Please review our privacy policy\.$",
        r"^Making content easier to read in Bookshelf Close$",
        r"^We are experimenting with display styles that make it easier to read",
        r"^The content is best viewed in the iBooks reader",
        r"^Cancel Download$",
        r"^Comment on this article\.$",
        r"^Access free multiple choice questions on this topic\.$",
        r"^Click here for a simplified version\.$",
        r"^View in own window$",
        r"^Skip to main content$",
    )
]

# ---------- S-5：Bookshelf ID 与 PMID 粘连 ----------
ID_GLUE = re.compile(r"^(Bookshelf ID:\s*NBK\d+)(\s*)(PMID:)")

# ---------- S-7：参考文献编号后缺空格 ----------
REF_NUM = re.compile(r"^(\d{1,3})\.(?=\S)")

# ---------- 行内清洗（--clean-inline-citations）----------
INLINE_CITATION = re.compile(r"(\[\d+\])+")                # 正文引用标记 [1][2][3]
IMAGE_REF = re.compile(r"\(see Image\.[^)]*\)", re.IGNORECASE)  # 图片交叉引用

# ---------- 内容终止标记（--drop-references 的边界）----------
TAIL_MARK = re.compile(r"^(Disclosure:|Copyright|Bookshelf ID:)")


def strip_heading_block(lines: list[str]) -> tuple[list[str], list[str]]:
    """拆出 4 行 # 元数据头，原样保留。"""
    head, rest = [], list(lines)
    if rest and rest[0].startswith("# ") and rest[3].startswith("# "):
        head = [l.rstrip() for l in rest[:4]]
        rest = rest[4:]
    return head, rest


def filter_lines(
    lines: list[str], drop_figures: bool, drop_references: bool
) -> list[str]:
    """行级过滤：S-1 / S-2 / S-3，可选丢图注与参考文献。"""
    out: list[str] = []
    in_figures = False
    in_references = False

    for raw in lines:
        line = raw.strip()

        # 可选：丢图注块（## Figures 起，至 ## Tables/其他 ## 标题 或 合规行为止）
        if drop_figures:
            if line.startswith("## Figures"):
                in_figures = True
                continue
            if in_figures:
                if TAIL_MARK.match(line):
                    in_figures = False  # 合规行，保留
                elif line.startswith("## Figure") or line.startswith("## Video"):
                    continue  # 图注/视频标题，丢弃
                elif line.startswith("## "):
                    in_figures = False  # 其他标题（## Tables 等），图注块结束
                else:
                    continue  # 图注文字/视频链接/空行，丢弃

        # 可选：丢参考文献（到 Disclosure/Copyright/Bookshelf ID 为止）
        if drop_references:
            if line.startswith("## References"):
                in_references = True
                continue
            if in_references:
                if TAIL_MARK.match(line):
                    in_references = False  # 尾部合规信息仍要保留
                else:
                    continue

        if HTML_FRAGMENT.match(line):  # S-1
            continue
        if EMPTY_BULLET.match(line):  # S-2
            continue
        if any(p.match(line) for p in SITE_NOISE):  # S-3
            continue

        line = ID_GLUE.sub(r"\1  \3", line)  # S-5
        line = REF_NUM.sub(r"\1. ", line)  # S-7
        out.append(line)

    return out


def drop_empty_headings(lines: list[str]) -> list[str]:
    """S-4：删除清洗后变空的节标题（其后直到下一个 ## 之间无内容）。"""
    out: list[str] = []
    for i, line in enumerate(lines):
        if line.startswith("## "):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            # 空节才丢标题；## Figures/## Tables 后面跟 ## Figure N/## Table N 视为有内容
            empty = j >= len(lines) or (
                lines[j].startswith("## ")
                and not lines[j].startswith("## Figure")
                and not lines[j].startswith("## Table")
            )
            if empty:
                continue
        out.append(line)
    return out


def collapse_blank(lines: list[str]) -> list[str]:
    """S-6：多空行→单空行，去首尾空行。"""
    out, blank = [], 0
    for l in lines:
        if l.strip():
            out.append(l)
            blank = 0
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    while out and not out[0]:
        out.pop(0)
    while out and not out[-1]:
        out.pop()
    return out


def clean_inline_lines(lines: list[str]) -> list[str]:
    """行内清洗：移除正文引用标记 [1][2][3] 与图片交叉引用 (see Image. ...)。"""
    out: list[str] = []
    for line in lines:
        line = INLINE_CITATION.sub("", line)
        line = IMAGE_REF.sub("", line)
        out.append(line)
    return out


def clean_text(
    raw: str,
    drop_figures: bool = False,
    drop_references: bool = False,
    clean_inline_citations: bool = False,
) -> str:
    lines = raw.replace("\r\n", "\n").split("\n")
    head, rest = strip_heading_block(lines)
    body = filter_lines(rest, drop_figures, drop_references)
    if clean_inline_citations:
        body = clean_inline_lines(body)
    body = drop_empty_headings(body)
    body = collapse_blank(body)
    return "\n".join(head + [""] + body) + "\n"


def process(args: tuple[str, bool, bool, bool, str, str]) -> dict:
    src_s, drop_figures, drop_references, clean_inline_citations, out_dir, _ = args
    src = Path(src_s)
    raw = src.read_text(encoding="utf-8", errors="replace")
    cleaned = clean_text(
        raw,
        drop_figures=drop_figures,
        drop_references=drop_references,
        clean_inline_citations=clean_inline_citations,
    )
    dst = Path(out_dir) / src.name
    if out_dir:
        dst.write_text(cleaned, encoding="utf-8")
    return {
        "file": src.name,
        "before": len(raw),
        "after": len(cleaned),
        "noise_before": round(noise_ratio(raw), 6),
        "noise_after": round(noise_ratio(cleaned), 6),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="StatPearls 语料专项清洗")
    ap.add_argument("--in", dest="indir", default=str(DEFAULT_IN))
    ap.add_argument("--out", dest="outdir", default=str(DEFAULT_OUT))
    ap.add_argument("--sample", type=int, default=0, help="只处理前 N 篇")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不落盘")
    ap.add_argument("--drop-figures", action="store_true", help="丢弃图注块（默认保留）")
    ap.add_argument("--drop-references", action="store_true", help="丢弃参考文献（默认保留）")
    ap.add_argument("--clean-inline-citations", action="store_true", help="清理正文引用标记与图片交叉引用（默认关闭）")
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()

    indir = Path(a.indir)
    files = sorted(indir.glob("NBK*.txt"))
    if a.sample:
        files = files[: a.sample]
    if not files:
        log.warning("[warn] 没有匹配到 NBK*.txt")
        return

    outdir = "" if a.dry_run else a.outdir
    if outdir:
        Path(outdir).mkdir(parents=True, exist_ok=True)

    tasks = [(str(f), a.drop_figures, a.drop_references, a.clean_inline_citations, outdir, "") for f in files]
    stats: list[dict] = []
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        for r in ex.map(process, tasks, chunksize=32):
            stats.append(r)

    n = len(stats)
    before = sum(s["before"] for s in stats)
    after = sum(s["after"] for s in stats)
    nb = sum(s["noise_before"] for s in stats) / n
    na = sum(s["noise_after"] for s in stats) / n
    worst = sorted(stats, key=lambda s: s["after"] / max(s["before"], 1))[:5]

    log.info(f"=== 清洗结果 ===")
    log.info(f"篇数            {n}")
    log.info(f"字符数          {before:,} → {after:,}  (-{before - after:,}，{(before - after) / before * 100:.1f}%)")
    log.info(f"平均每篇        {before // n:,} → {after // n:,} 字符")
    log.info(f"平均噪声率      {nb:.6f} → {na:.6f}")
    log.info(f"缩减最多的 5 篇（需抽检是否被误删）：")
    for s in worst:
        log.info(f"  {s['file']}: {s['before']:,} → {s['after']:,} ({s['after'] / s['before'] * 100:.1f}%)")
    log.info(f"输出目录        {outdir or '（dry-run，未落盘）'}")

    if outdir:
        report = {
            "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
            "source_dir": str(indir),
            "output_dir": outdir,
            "files": n,
            "chars_before": before,
            "chars_after": after,
            "noise_ratio_before": round(nb, 6),
            "noise_ratio_after": round(na, 6),
            "drop_figures": a.drop_figures,
            "drop_references": a.drop_references,
            "clean_inline_citations": a.clean_inline_citations,
            "per_file": stats,
        }
        rp = Path(outdir) / "_clean_report.json"
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info(f"明细报告        {rp}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
