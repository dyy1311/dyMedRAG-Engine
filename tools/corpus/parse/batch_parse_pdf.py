#!/usr/bin/env python3
"""batch_parse_pdf.py — 大 PDF 分批解析（>200 页自动拆分）+ 合并 + 清洗

MinerU 精准解析单次 ≤200 页。本脚本按 200 页拆成多个页码范围分次解析，
合并 markdown + 图片，再清洗，输出干净可入库文本。

用法：
  python tools/corpus/parse/batch_parse_pdf.py <pdf路径> <输出目录> [--model vlm] [--chunk 200]

输出：
  <输出目录>/{name}.clean.md  + images/ + manifest.json
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)

sys.path.insert(0, str(ROOT))


def load_env() -> dict:
    vals = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--model", default="vlm")
    ap.add_argument("--chunk", type=int, default=200)
    args = ap.parse_args()

    pdf = args.pdf.resolve()
    if not pdf.exists():
        log.error(f"文件不存在: {pdf}")
        sys.exit(2)
    token = load_env().get("MINERU_API_KEY", "")
    if not token:
        log.error("缺少 MINERU_API_KEY（.env）")
        sys.exit(2)

    from pypdf import PdfReader
    from mineru import MinerU
    from tools.corpus.clean.clean_corpus import clean_text, noise_ratio

    reader = PdfReader(str(pdf))
    total = len(reader.pages)
    args.outdir.mkdir(parents=True, exist_ok=True)
    log.info(f"[batch] {pdf.name}: {total} 页，按 {args.chunk} 页拆分")

    md_parts = []
    img_dir = args.outdir / "images"
    img_dir.mkdir(exist_ok=True)
    saved_imgs = set()
    img_meta = []

    with MinerU(token) as client:
        for start in range(1, total + 1, args.chunk):
            end = min(start + args.chunk - 1, total)
            pages = f"{start}-{end}"
            log.info(f"[batch] 解析 pages {pages} ...")
            result = client.extract(str(pdf), model=args.model, pages=pages, timeout=1800)
            if result.state != "done" or not result.markdown:
                raise RuntimeError(f"pages {pages} 失败: state={result.state} {result.error}")
            md_parts.append(result.markdown)
            for img in result.images:
                data = getattr(img, "data", None)
                if data and img.name not in saved_imgs:
                    (img_dir / img.name).write_bytes(data)
                    saved_imgs.add(img.name)
                img_meta.append({"img": f"images/{img.name}", "pages": pages})
            log.info(f"  pages {pages} done：{len(result.markdown)} 字符，累计 {len(saved_imgs)} 张图片")

    # 合并 + 清洗
    combined = "\n\n".join(md_parts)
    cleaned = clean_text(combined)
    md_path = args.outdir / f"{pdf.stem}.clean.md"
    md_path.write_text(cleaned, encoding="utf-8")
    (args.outdir / f"{pdf.stem}.md").write_text(combined, encoding="utf-8")

    manifest = {
        "source_pdf": str(pdf),
        "markdown": md_path.name,
        "total_pages": total,
        "images": img_meta,
    }
    (args.outdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    log.info(f"[done] {pdf.name}: {total} 页 → {len(cleaned)} 字符（清洗后），"
          f"{len(saved_imgs)} 张图片，噪声率 {noise_ratio(cleaned):.4f} → {args.outdir}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
