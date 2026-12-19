#!/usr/bin/env python3
"""fetch_pressbooks.py — Pressbooks 书目下载适配器

站点差异只在 URL 模板与格式顺序；下载/重试/校验复用 fetch_http。
默认 `?type=epub|pdf|print_pdf`，可用 `--param format` 兼容旧站点。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.fetch import fetch_http  # noqa: E402
from tools.corpus.fetch.fetch_http import FetchError

download = fetch_http.download
FORMATS = ("epub", "pdf", "print_pdf")
EXT = {"epub": ".epub", "pdf": ".pdf", "print_pdf": ".pdf"}


def normalize_book_url(url: str) -> str:
    """去掉 query/fragment 与尾斜杠，得到书目根 URL。"""
    p = urlsplit(str(url).strip())
    path = p.path.rstrip("/")
    return urlunsplit((p.scheme, p.netloc, path, "", ""))


def download_candidates(book_url: str, formats: tuple[str, ...] = FORMATS,
                        param: str = "type") -> list[tuple[str, str]]:
    """派生 (format, url) 列表；顺序即降级顺序。"""
    base = normalize_book_url(book_url)
    return [(f, f"{base}/open/download?{param}={f}") for f in formats]


def fetch_book(
    book_url: str,
    outdir: Path | str,
    name: str,
    *,
    formats: tuple[str, ...] = FORMATS,
    param: str = "type",
    license_: str = "",
    year: str = "",
    role: str = "primary",
    timeout: float = fetch_http.DEFAULT_TIMEOUT,
    retries: int = fetch_http.DEFAULT_RETRIES,
    force: bool = False,
    session=None,
) -> dict:
    """按格式降级下载；返回成功格式与路径，全失败时抛 FetchError。"""
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[dict] = []
    for fmt, url in download_candidates(book_url, formats, param):
        expected = "zip" if fmt == "epub" else "pdf"
        target = out / (fetch_http.normalize_filename(name) + EXT.get(fmt, ".bin"))
        try:
            got = download(
                url, target, expected=expected, session=session,
                retries=retries, timeout=timeout, force=force,
            )
        except FetchError as e:
            errors.append({"format": fmt, **e.evidence()})
            continue
        return {
            "ok": True, "format": fmt, "path": str(target),
            "source_url": url, "book_url": normalize_book_url(book_url),
            "title": name, "license": license_, "year": year, "role": role,
            "size": got["size"], "sha256": got["sha256"],
            "skipped": got["skipped"], "attempts": got["attempts"],
        }
    detail = "; ".join(f"{e['format']}:{e.get('status') or e.get('reason')}" for e in errors)
    first = errors[0] if errors else {}
    raise FetchError(
        f"Pressbooks 全部格式失败（{detail}）",
        url=normalize_book_url(book_url),
        status=first.get("status"), content_type=first.get("content_type", ""),
        reason="all_formats_failed",
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Pressbooks 书目下载")
    ap.add_argument("book_url")
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--name", required=True)
    ap.add_argument("--formats", default="epub,pdf,print_pdf")
    ap.add_argument("--param", default="type", choices=["type", "format"])
    ap.add_argument("--license", dest="license_", default="")
    ap.add_argument("--year", default="")
    ap.add_argument("--role", default="primary", choices=["primary", "supplementary"])
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    try:
        got = fetch_book(
            a.book_url, a.outdir, a.name,
            formats=tuple(x.strip() for x in a.formats.split(",") if x.strip()),
            param=a.param, license_=a.license_, year=a.year, role=a.role,
            force=a.force,
        )
    except FetchError as e:
        print(json.dumps({"ok": False, **e.evidence()}, ensure_ascii=False))
        raise SystemExit(1)
    print(json.dumps(got, ensure_ascii=False))


if __name__ == "__main__":
    main()
