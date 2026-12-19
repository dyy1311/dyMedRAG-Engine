#!/usr/bin/env python3
"""fetch_http.py — 通用 HTTP 下载内核（抓取器共用）

能力：
  - 流式下载 + 指数退避重试（429/5xx/连接中断）
  - Range 断点续传 + `.part` 原子改名
  - Content-Type + 魔数双重校验（拒收 HTML 挑战页/坏文件）
  - 可配置 UA/超时/重试/退避/限速
  - 已有的合法目标文件默认跳过（--force 可重下）

站点差异不放这里；Pressbooks/静态书/LibreTexts 适配器只负责派生 URL 与解析。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path
from typing import Iterable

import requests

DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 60
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF = 1.5
MAX_FILENAME = 180
_BAD_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class FetchError(RuntimeError):
    """抓取失败（携带可诊断证据）。"""

    def __init__(self, message: str, *, url: str = "", status: int | None = None,
                 content_type: str = "", reason: str = ""):
        super().__init__(message)
        self.url = url
        self.status = status
        self.content_type = content_type
        self.reason = reason

    def evidence(self) -> dict:
        return {
            "url": self.url,
            "status": self.status,
            "content_type": self.content_type,
            "reason": self.reason,
        }


def normalize_filename(name: str, max_len: int = MAX_FILENAME) -> str:
    """清洗文件名：非法字符 → `_`，去首尾空白/点，限长。"""
    name = _BAD_FILENAME.sub("_", str(name)).strip().strip(".")
    if not name:
        name = "download"
    if len(name) > max_len:
        stem, dot, suffix = name.rpartition(".")
        if dot and len(suffix) <= 10:
            name = stem[: max_len - len(suffix) - 1] + "." + suffix
        else:
            name = name[:max_len]
    return name


def is_pdf(data: bytes) -> bool:
    return data.lstrip().startswith(b"%PDF")


def is_zip(data: bytes) -> bool:
    return data.lstrip().startswith(b"PK\x03\x04")


def is_html(data: bytes) -> bool:
    head = data.lstrip()[:256].lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or b"<head" in head


def _content_type(resp) -> str:
    return str(resp.headers.get("Content-Type", "")).split(";")[0].strip().lower()


def _validate_markdown(path: Path, head: bytes, content_type: str, url: str) -> None:
    # 只按文件开头判别错误页，正文可以包含 HTML 教学示例。
    start = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    while start.startswith(b"<!--") and b"-->" in start:
        start = start.partition(b"-->")[2].lstrip()
    if re.match(rb"<(?:!doctype\s+html|html|head|body|title|script)\b", start, re.I):
        raise FetchError("响应是 HTML 页面", url=url, content_type=content_type, reason="html_challenge")
    if (content_type in ("application/json", "text/json") or content_type.endswith("+json")
            or re.match(rb'(?:\[\s*)?\{\s*"(?:[^"\\]|\\.)*"\s*:', start)
            or is_pdf(start) or is_zip(start)):
        raise FetchError("响应不是 Markdown", url=url, content_type=content_type, reason="bad_markdown")
    nonblank = False
    try:
        with path.open(encoding="utf-8-sig") as stream:
            for block in iter(lambda: stream.read(65536), ""):
                if "\x00" in block:
                    raise FetchError("Markdown 含空字节", url=url, reason="bad_markdown")
                if not block.isspace():
                    nonblank = True
    except UnicodeError as exc:
        raise FetchError("Markdown 不是有效 UTF-8", url=url, reason="bad_markdown") from exc
    if not nonblank:
        raise FetchError("Markdown 缺少内容", url=url, reason="bad_markdown")


def _validate_bytes(path: Path, expected: str, content_type: str, url: str) -> None:
    if expected in ("", "any"):
        return
    with path.open("rb") as stream:
        head = stream.read(4096)
    if content_type in ("text/html", "application/xhtml+xml") or (expected != "markdown" and is_html(head)):
        raise FetchError(
            "响应是 HTML 而非目标文件（可能是挑战页/错误页）",
            url=url, content_type=content_type, reason="html_challenge",
        )
    if expected == "markdown":
        _validate_markdown(path, head, content_type, url)
    if expected == "pdf" and not is_pdf(head):
        raise FetchError(
            f"响应不是 PDF（magic={head[:8]!r}）",
            url=url, content_type=content_type, reason="bad_magic",
        )
    if expected == "zip" and not is_zip(head):
        raise FetchError(
            f"响应不是 ZIP/EPUB（magic={head[:8]!r}）",
            url=url, content_type=content_type, reason="bad_magic",
        )


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_chunks(chunks: Iterable[bytes], part: Path, append: bool) -> int:
    mode = "ab" if append else "wb"
    size = 0
    with part.open(mode) as f:
        for chunk in chunks:
            if chunk:
                f.write(chunk)
                size += len(chunk)
    return size


def _expected_size(resp, offset: int, url: str) -> int | None:
    """仅对未编码的响应比较传输长度，续传只收从指定偏移到末尾的一段。"""
    status = resp.status_code
    encoded = resp.headers.get("Content-Encoding", "identity").lower() != "identity"
    length = resp.headers.get("Content-Length")
    if status == 206:
        match = re.fullmatch(r"bytes ([0-9]{1,20})-([0-9]{1,20})/([0-9]{1,20})",
                             resp.headers.get("Content-Range", ""), re.I)
        if match and offset and not encoded:
            start, end, total = map(int, match.groups())
            if start == offset and start <= end == total - 1 and (
                    length is None or length == str(total - start)):
                return total
        raise FetchError("续传范围不符", url=url, status=status, reason="invalid_range")
    if status != 200 or "Content-Range" in resp.headers:
        raise FetchError("未收到完整文件", url=url, status=status, reason="invalid_range")
    if length is None or encoded:
        return None
    if not re.fullmatch("[0-9]{1,20}", length):
        raise FetchError("响应长度无效", url=url, status=status, reason="size_mismatch")
    return int(length)


def download(
    url: str,
    out_path: Path | str,
    *,
    expected: str = "pdf",
    expected_sha256: str | None = None,
    session: requests.Session | None = None,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
    timeout: float = DEFAULT_TIMEOUT,
    user_agent: str = DEFAULT_UA,
    resume: bool = True,
    force: bool = False,
    min_bytes: int = 1,
    extra_headers: dict | None = None,
) -> dict:
    """下载 URL 到 out_path；返回 size/sha256/attempts/status/content_type/skipped。"""
    if expected_sha256 is not None:
        if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha256):
            raise FetchError("SHA-256 须为 64 位十六进制", url=url, reason="invalid_sha256")
        expected_sha256 = expected_sha256.lower()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    sess = session or requests.Session()
    headers = {"User-Agent": user_agent, "Accept": "*/*"}
    if extra_headers:
        headers.update(extra_headers)

    headers["Accept-Encoding"] = "identity"
    if out.exists() and not force:
        digest = _sha256(out)
        if expected_sha256 and digest != expected_sha256:
            raise FetchError("已有文件的 SHA-256 不符，请改用新路径或核实后加 --force",
                             url=url, reason="sha256_mismatch")
        try:
            if out.stat().st_size < min_bytes:
                raise FetchError("缓存文件过小", url=url, reason="too_small")
            _validate_bytes(out, expected, "", url)
            return {
                "path": str(out), "size": out.stat().st_size,
                "sha256": digest, "skipped": True,
                "attempts": 0, "status": None, "content_type": "",
            }
        except FetchError:
            if expected_sha256:
                raise
            # 校验失败的缓存仍保留到新文件通过全部检查。

    last_error: Exception | None = None
    # 无整件指纹无法确认旧片段是否属于本版。强制更新也从头开始。
    for attempt in range(1, retries + 1):
        offset = 0
        if part.is_symlink() or (part.exists() and (not part.is_file() or part.stat().st_nlink > 1)):
            raise FetchError("临时路径须为独立普通文件", url=url, reason="invalid_part")
        if resume and expected_sha256 and part.exists() and not force:
            offset = part.stat().st_size
        req_headers = dict(headers)
        if offset:
            req_headers["Range"] = f"bytes={offset}-"
        resp = None
        try:
            resp = sess.get(url, headers=req_headers, stream=True, timeout=timeout,
                            allow_redirects=True)
            status = int(resp.status_code)
            ctype = _content_type(resp)
            if status >= 400:
                reason = "http_error"
                if status in (429, 500, 502, 503, 504):
                    reason = "http_retryable"
                elif status == 416 and offset:
                    reason = "invalid_range"
                raise FetchError(f"HTTP {status}", url=url, status=status,
                                 content_type=ctype, reason=reason)

            total = _expected_size(resp, offset, url)
            _write_chunks(resp.iter_content(chunk_size=1024 * 1024), part, append=status == 206)
            size = part.stat().st_size
            if total is not None and size != total:
                raise FetchError("下载长度不符", url=url, status=status,
                                 content_type=ctype, reason="size_mismatch")
            if size < min_bytes:
                raise FetchError(f"文件过小：{size} < {min_bytes}", url=url, status=status,
                                 content_type=ctype, reason="too_small")
            _validate_bytes(part, expected, ctype, url)
            digest = _sha256(part)
            if expected_sha256 and digest != expected_sha256:
                raise FetchError("下载文件的 SHA-256 不符", url=url, status=status,
                                 content_type=ctype, reason="sha256_mismatch")
            os.replace(part, out)
            return {
                "path": str(out), "size": size,
                "sha256": digest, "skipped": False,
                "attempts": attempt, "status": status, "content_type": ctype,
            }
        except FetchError as e:
            if e.reason == "http_error":
                raise
            if e.reason != "http_retryable":
                part.unlink(missing_ok=True)
                if e.reason not in ("invalid_range", "size_mismatch", "too_small"):
                    raise
            last_error = e
        except (requests.RequestException, OSError) as e:
            last_error = e
        finally:
            if resp is not None:
                resp.close()
        if attempt < retries:
            time.sleep(backoff * (2 ** (attempt - 1)))

    if isinstance(last_error, FetchError):
        raise last_error
    raise FetchError(f"下载失败：{last_error}", url=url, reason="network")


def get_text(
    url: str,
    *,
    session: requests.Session | None = None,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
    timeout: float = DEFAULT_TIMEOUT,
    user_agent: str = DEFAULT_UA,
    encoding: str | None = None,
) -> str:
    """抓取 HTML/文本页面（带重试），供静态书/LibreTexts 适配器使用。"""
    sess = session or requests.Session()
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            r = sess.get(url, headers={"User-Agent": user_agent}, timeout=timeout,
                         allow_redirects=True)
            if r.status_code in (429, 500, 502, 503, 504):
                last = FetchError(f"HTTP {r.status_code}", url=url, status=r.status_code,
                                  content_type=_content_type(r), reason="http_retryable")
                time.sleep(backoff * (2 ** (attempt - 1)))
                continue
            if r.status_code >= 400:
                raise FetchError(f"HTTP {r.status_code}", url=url, status=r.status_code,
                                 content_type=_content_type(r), reason="http_error")
            if encoding:
                r.encoding = encoding
            elif not r.encoding or r.encoding.lower() == "iso-8859-1":
                r.encoding = r.apparent_encoding or "utf-8"
            return r.text
        except FetchError as e:
            last = e
            if e.reason == "http_error":
                raise
            time.sleep(backoff * (2 ** (attempt - 1)))
        except requests.RequestException as e:
            last = e
            time.sleep(backoff * (2 ** (attempt - 1)))
    if isinstance(last, FetchError):
        raise last
    raise FetchError(f"页面抓取失败：{last}", url=url, reason="network")


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser(description="通用 HTTP 下载（PDF/EPUB/ZIP/Markdown）")
    ap.add_argument("url")
    ap.add_argument("out", type=Path)
    ap.add_argument("--expected", default="pdf", choices=["pdf", "zip", "markdown", "any"])
    ap.add_argument("--sha256", help="核对独立取得的 SHA-256，缓存与新文件均检查")
    ap.add_argument("--retries", type=int, default=DEFAULT_RETRIES)
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    try:
        got = download(a.url, a.out, expected=a.expected, expected_sha256=a.sha256,
                       retries=a.retries,
                       timeout=a.timeout, force=a.force)
    except FetchError as e:
        print(json.dumps({"ok": False, **e.evidence()}, ensure_ascii=False))
        raise SystemExit(1)
    print(json.dumps({"ok": True, **got}, ensure_ascii=False))


if __name__ == "__main__":
    main()
