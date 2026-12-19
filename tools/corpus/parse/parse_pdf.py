#!/usr/bin/env python3
"""parse_pdf.py — PDF 解析（MinerU 官方 SDK 主引擎 + pypdf 兜底）

MinerU 引擎（默认）：用官方 mineru-open-sdk，封装上传/任务/轮询/下载，
输出结构化 Markdown（含公式/表格/图片引用）+ 图片单独存 + 溯源 manifest。

pypdf 兜底（--engine pypdf）：纯文本层 PDF 直接抽文本（无图片/公式结构）。

用法：
  python tools/corpus/parse/parse_pdf.py <pdf路径> <输出目录> [--engine auto|mineru|pypdf] [--model vlm]

输出：
  <输出目录>/
  ├── {name}.md            # 正文（含 [IMG] 图片引用）
  ├── images/              # 图片单独存（hash 命名）
  └── manifest.json        # 溯源清单（source_pdf + markdown + 图片列表）

凭据：MINERU_API_KEY 从项目根 .env 读取。
依赖：mineru-open-sdk（pip install mineru-open-sdk）。
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)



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


def parse_mineru(pdf: Path, outdir: Path, token: str, model: str | None, pages: str | None = None) -> None:
    from mineru import MinerU

    outdir.mkdir(parents=True, exist_ok=True)
    suffix = f"（pages={pages}）" if pages else ""
    log.info(f"[mineru] 解析 {pdf.name}{suffix} ...")
    with MinerU(token) as client:
        result = client.extract(str(pdf), model=model, pages=pages, timeout=1800)
    if result.state != "done" or not result.markdown:
        raise RuntimeError(f"解析失败: state={result.state} error={result.error}")

    md_path = outdir / f"{pdf.stem}.md"
    md_path.write_text(result.markdown, encoding="utf-8")

    img_dir = outdir / "images"
    img_dir.mkdir(exist_ok=True)
    for img in result.images:
        data = getattr(img, "data", None)
        if data:
            (img_dir / img.name).write_bytes(data)

    manifest = {
        "source_pdf": str(pdf),
        "markdown": md_path.name,
        "images": [{"img": f"images/{img.name}", "referenced_in": md_path.name} for img in result.images],
    }
    (outdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    log.info(f"[done] markdown {len(result.markdown)} 字符，{len(result.images)} 张图片 → {outdir}")


def parse_pypdf(pdf: Path, outdir: Path) -> None:
    from pypdf import PdfReader

    outdir.mkdir(parents=True, exist_ok=True)
    reader = PdfReader(str(pdf))
    out = outdir / f"{pdf.stem}.txt"
    with out.open("w", encoding="utf-8") as f:
        for i, page in enumerate(reader.pages):
            f.write(f"\n\n[PAGE {i + 1}]\n")
            f.write(page.extract_text() or "")
    (outdir / "manifest.json").write_text(
        json.dumps({"source_pdf": str(pdf), "engine": "pypdf", "pages": len(reader.pages)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    log.info(f"[done] pypdf 提取 {len(reader.pages)} 页 → {out}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--engine", default="auto", choices=["auto", "mineru", "pypdf"])
    ap.add_argument("--model", default="vlm")
    ap.add_argument("--pages", default=None, help="页码范围，如 '1-200'（MinerU 实测单次 ≤200 页）")
    args = ap.parse_args()

    pdf = args.pdf.resolve()
    if not pdf.exists():
        log.error(f"文件不存在: {pdf}")
        sys.exit(2)

    token = load_env().get("MINERU_API_KEY", "")
    engine = args.engine
    if engine == "auto":
        engine = "mineru" if token else "pypdf"

    if engine == "pypdf":
        parse_pypdf(pdf, args.outdir)
    else:
        if not token:
            log.error("缺少 MINERU_API_KEY（.env）")
            sys.exit(2)
        parse_mineru(pdf, args.outdir, token, args.model, args.pages)


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
