#!/usr/bin/env python3
"""verify_manifest_titles.py — MANIFEST 条目 title 与路径文本 title 匹配检验

对文献层（L5/L6）逐条读取 txt 头部真实标题，与 MANIFEST 的 title 比对。
提取规则与写入侧共用 `update_manifest.extract_literature_title`（单一事实源）。

用法：
  python tools/corpus/manifest/verify_manifest_titles.py
  python tools/corpus/manifest/verify_manifest_titles.py --prefix literature/    # 只看 L5
  python tools/corpus/manifest/verify_manifest_titles.py --prefix anatomy/       # 复用到其他层
退出码：0=全部匹配，1=存在不一致（供 CI / 入库门禁使用）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

sys.path.insert(0, str(ROOT))
from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.manifest.update_manifest import extract_literature_title  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


CORPUS = _cfg.corpus_root()
MANIFEST = _cfg.manifest_path()
DEFAULT_PREFIXES = (f"{_cfg.rel('l5_literature')}/", f"{_cfg.rel('l6_literature')}/")


def verify_titles(
    manifest: dict,
    corpus_root: Path,
    prefixes: tuple[str, ...] = DEFAULT_PREFIXES,
) -> dict:
    """比对 MANIFEST title 与路径文本 title。

    返回 {total, matched, mismatch_rate, mismatches:[{path, manifest_title, text_title}]}。
    文件缺失或标题为空时，text_title 记为空串并计入不一致。
    """
    targets = [e for e in manifest["entries"] if e["path"].startswith(prefixes)]
    mismatches: list[dict] = []
    for e in targets:
        p = corpus_root / e["path"]
        text_title = extract_literature_title(p) if p.exists() else ""
        if text_title != e.get("title", ""):
            mismatches.append(
                {
                    "path": e["path"],
                    "manifest_title": e.get("title", ""),
                    "text_title": text_title,
                }
            )
    total = len(targets)
    return {
        "total": total,
        "matched": total - len(mismatches),
        "mismatch_rate": round(len(mismatches) / total, 4) if total else 0.0,
        "mismatches": mismatches,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="MANIFEST title 与文本 title 匹配检验")
    ap.add_argument("--manifest", default=str(MANIFEST))
    ap.add_argument("--corpus", default=str(CORPUS))
    ap.add_argument(
        "--prefix",
        action="append",
        dest="prefixes",
        help="路径前缀（可多次指定）；默认 literature/ 与 literature_l6/",
    )
    a = ap.parse_args()

    manifest = json.loads(Path(a.manifest).read_text(encoding="utf-8"))
    prefixes = tuple(a.prefixes) if a.prefixes else DEFAULT_PREFIXES
    report = verify_titles(manifest, Path(a.corpus), prefixes)

    log.info(f"[verify] 条目 {report['total']}，匹配 {report['matched']}，"
        f"不一致 {len(report['mismatches'])}（{report['mismatch_rate']:.2%}）")
    for m in report["mismatches"][:20]:
        log.error(f"  [X] {m['path']}")
        log.info(f"      manifest: {m['manifest_title']!r}")
        log.info(f"      text    : {m['text_title']!r}")
    if len(report["mismatches"]) > 20:
        log.info(f"  ... 共 {len(report['mismatches'])} 条，仅显示前 20")

    sys.exit(0 if not report["mismatches"] else 1)


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
