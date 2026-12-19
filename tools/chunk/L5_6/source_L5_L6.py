#!/usr/bin/env python3
"""source_L5_L6.py — L5/L6 文献层输入枚举与指纹校验（只读指针，不搬运正文）。

职责边界（spec 0010 §6.0 C-1/C-2、§6.1）：
  - **只读** `corpus/ingest` 与两本层台账（A2）+ 总 MANIFEST（A1），不写任何 corpus 账本；
  - 不复制、不落盘正文副本：`LitSource` 只带 `corpus_id / input_path / input_sha256 / …` 指针；
  - 不读 `chunk_config.source.excluded_layers`、不经 `scope.resolve`（与 L1/L4 链路单向隔离）；
  - 复用 `segment/source.py` 的 `SourceDoc / SourceError / SUFFIXES / _manifest_entries`；
  - `reference_role` 原样继承，不在本链路重复校验——L6 恒 `supplementary` 是 corpus 侧
    既定事实（`rag_config.payload.reference_role_locked_layers=[L3,L6]` + `ingest_inbox` 拒收
    + `audit_fields` I-22；2026-10-29 实测 L6 174/174、L5 175/175 合规）。

台账模型（A2 两本，文件名是固定契约，不是可配置项）：
  L5 → `ingest/l5_literature/literature_manifest.jsonl`
  L6 → `ingest/l6_literature/literature_l6_manifest.jsonl`
  一行一文献：`corpus_id / pmcid / path / layer / source_type / license / license_status /
  reference_role / year / year_status / …`。

哈希验证（H-1/H-2，见 字段契约）：
  1. **台账快照指纹**：对 A2 文件字节算 `sha256`（`Ledger.sha256`），随每条 `LitSource` 携带，
     用于证明「本次运行基于哪一版台账」；台账无自更新机制，故不做时间戳判定；
  2. **三源一致性（H-1）**：`A2.corpus_id` 唯一、`A2.path` 在 A1 有条目、`A2.layer/source_type`
     与 A1 一致（结构身份）；`reference_role` 只继承不校验；
  3. **内容指纹（H-2）**：`A1.sha256 == 实际文件字节 sha256`，并交叉校验 `A1.size_bytes`；
     单次读盘同时得到「指纹 + 文本 + 行数」，保证三者同源（不做二次读盘）；
  4. 失败按 `input_error / fingerprint_mismatch / ledger_invalid` 三码隔离，单篇失败不影响全批。

用法：
    from tools.chunk.L5_6.source_L5_L6 import iter_literature, load_ledgers, read_source
    docs, issues = iter_literature_tolerant()
    lines = read_source(docs[0])
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any
from pathlib import Path

from tools.chunk.segment import source as base
from tools.corpus import config as corpus_cfg
from tools.corpus.field_contract import license_status_default

# 两本层台账（A2）的固定相对路径：文件名由 corpus 侧决定，本链路只读适配（方案 B 已废除）
LEDGERS: dict[str, str] = {
    "L5": "ingest/l5_literature/literature_manifest.jsonl",
    "L6": "ingest/l6_literature/literature_l6_manifest.jsonl",
}
GROUPS: dict[str, str] = {"L5": "l5_literature", "L6": "l6_literature"}

# 失败三码（对齐 A13 `blocked_reason` 的既有枚举）
ERR_INPUT = "input_error"
ERR_FINGERPRINT = "fingerprint_mismatch"
ERR_LEDGER = "ledger_invalid"


class SourceErrorL56(base.SourceError):
    """文献层输入不合规（沿用 L1/L4 的 SourceError 语义，便于上层统一捕获）。"""


@dataclass(frozen=True)
class Issue:
    """单篇被拒记录（可序列化进计划/报告，不中断全批）。"""

    rel_path: str
    code: str
    detail: str
    corpus_id: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"corpus_id": self.corpus_id, "input_path": self.rel_path,
                "code": self.code, "detail": self.detail}

    def __str__(self) -> str:  # 便于直接打印计划
        return f"[{self.code}] {self.rel_path}: {self.detail}"


@dataclass(frozen=True)
class Ledger:
    """层台账快照：路径 + 字节指纹 + 行数（运行可复现的锚点）。"""

    layer: str
    rel_path: str
    path: Path
    sha256: str
    bytes: int
    rows: int


@dataclass
class LitSource(base.SourceDoc):
    """文献源记录：在 L1/L4 的 SourceDoc 之上补 pmcid / 台账指纹（字段只增不改）。"""

    pmcid: str = ""
    ledger: str = ""
    ledger_sha256: str = ""
    size_bytes: int = 0
    primary_disease: str = ""
    diseases: tuple[str, ...] = ()

    def to_ledger_hint(self) -> dict[str, Any]:
        """供 ② 记账/计划使用的溯源片段（不含正文）。"""
        return {
            "corpus_id": self.corpus_id,
            "input_path": self.rel_path,
            "input_sha256": self.sha256,
            "line_count": self.line_count,
            "ledger": self.ledger,
            "ledger_sha256": self.ledger_sha256,
        }


# ---------------------------------------------------------------- 台账读取


def ingest_root(root: Path | None = None) -> Path:
    return root or (corpus_cfg.corpus_root() / "ingest")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_ledger(layer: str, *, root: Path | None = None) -> Ledger:
    """读一本层台账 → Ledger（路径 + 字节指纹 + 行数）；文件缺失/为空即报错。"""
    if layer not in LEDGERS:
        raise SourceErrorL56(f"未知文献层：{layer}（仅 {sorted(LEDGERS)}）")
    ing = ingest_root(root)
    rel = LEDGERS[layer]
    path = ing.parent / rel
    if not path.exists():
        raise SourceErrorL56(f"层台账不存在：{rel}（L{layer[1:]} 未入库或路径变更）")
    data = path.read_bytes()
    if not data.strip():
        raise SourceErrorL56(f"层台账为空：{rel}")
    rows = sum(1 for line in data.decode("utf-8").splitlines() if line.strip())
    return Ledger(layer=layer, rel_path=rel, path=path,
                  sha256=_sha256_bytes(data), bytes=len(data), rows=rows)


def load_ledgers(layers: tuple[str, ...] | list[str] = ("L5", "L6"), *,
                 root: Path | None = None) -> dict[str, Ledger]:
    """批量读台账（缺任一即抛错：文献层不允许「静默少一半」）。"""
    return {layer: read_ledger(layer, root=root) for layer in layers}


def _ledger_rows(ledger: Ledger) -> tuple[list[dict[str, Any]], list[Issue]]:
    """逐行解析台账；JSON 坏行按 ledger_invalid 记录并跳过。"""
    rows: list[dict[str, Any]] = []
    issues: list[Issue] = []
    for no, line in enumerate(ledger.path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            issues.append(Issue(ledger.rel_path, ERR_LEDGER, f"第 {no} 行不是合法 JSON：{exc}"))
            continue
        if not isinstance(row, dict):
            issues.append(Issue(ledger.rel_path, ERR_LEDGER, f"第 {no} 行不是对象"))
            continue
        rows.append(row)
    return rows, issues


# ---------------------------------------------------------------- 单篇校验


def _decode(data: bytes) -> str:
    """BOM/CRLF 归一。

    与 `segment/source._read_text` **同口径**（`utf-8-sig` + CRLF→LF）；此处必须从已读字节
    解码，才能保证「指纹、文本、行数」来自同一次读盘（避免 TOCTOU）。
    """
    text = data.decode("utf-8-sig")
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def _norm_rel(raw: object) -> str:
    """台账 path → 规范相对路径（防 `..` 逃逸、防非 ingest 前缀）。"""
    rel = str(raw or "").strip().replace("\\", "/").lstrip("./")
    while rel.startswith("/"):
        rel = rel[1:]
    if not rel:
        raise SourceErrorL56("台账行缺 path")
    parts = Path(rel).parts
    if parts and parts[0] != "ingest":
        raise SourceErrorL56(f"path 不在 ingest 下：{rel}")
    if ".." in parts:
        raise SourceErrorL56(f"path 含上跳路径：{rel}")
    return rel


def _check_one(row: dict[str, Any], ledger: Ledger, entries: dict[str, Any], ing: Path
               ) -> tuple[LitSource | None, Issue | None]:
    """单篇 H-1/H-2 校验：通过返回 LitSource，否则返回 Issue。"""
    cid = str(row.get("corpus_id") or "").strip()
    layer = str(row.get("layer") or "").strip().upper()
    if not cid:
        return None, Issue(ledger.rel_path, ERR_LEDGER, "缺 corpus_id")
    if layer != ledger.layer:
        return None, Issue(ledger.rel_path, ERR_LEDGER,
                           f"corpus_id={cid} 的 layer={layer!r} 与台账 L{ledger.layer[1:]} 不一致",
                           cid)
    try:
        rel = _norm_rel((row.get("files") or {}).get("ingest") or row.get("path"))
    except SourceErrorL56 as exc:
        return None, Issue(str(row.get("path") or cid), ERR_LEDGER, str(exc), cid)

    suffix = Path(rel).suffix.lower()
    if suffix not in base.SUFFIXES:
        return None, Issue(rel, ERR_INPUT, f"扩展名不受支持：{suffix}（允许 {sorted(base.SUFFIXES)}）", cid)
    path = ing.parent / rel
    if not path.exists():
        return None, Issue(rel, ERR_INPUT, "输入文件不存在", cid)

    entry = entries.get(rel)
    if not entry:
        return None, Issue(rel, ERR_INPUT, "MANIFEST 缺条目（H-1/H-2 无锚点，拒绝运行）", cid)
    expected = str(entry.get("sha256") or "")
    if not expected:
        return None, Issue(rel, ERR_INPUT, "MANIFEST 条目缺 sha256（H-2 无锚点，拒绝运行）", cid)

    data = path.read_bytes()
    if not data:
        return None, Issue(rel, ERR_INPUT, "空文件（0 字节，拒绝产出）", cid)
    actual = _sha256_bytes(data)
    if actual != expected:
        return None, Issue(rel, ERR_FINGERPRINT,
                           f"H-2 失配：MANIFEST {expected[:12]}… ≠ 实际 {actual[:12]}…", cid)
    size = entry.get("size_bytes")
    if isinstance(size, int) and size != len(data):
        return None, Issue(rel, ERR_FINGERPRINT,
                           f"H-2 长度失配：MANIFEST {size}B ≠ 实际 {len(data)}B（同 sha 不可能，疑似条目错配）",
                           cid)

    text = _decode(data)
    if suffix in {".html", ".htm"}:
        base._check_html(text, rel)  # pyright: ignore[reportPrivateUsage]
    lines = text.splitlines()
    if not lines:
        return None, Issue(rel, ERR_INPUT, "空文件（0 行，拒绝产出）", cid)

    # 元数据一致性：A2 为准，A1 做结构身份交叉断言（layer/source_type）
    st = str(row.get("source_type") or "").strip()
    if st not in {"review", "frontier"}:
        return None, Issue(rel, ERR_LEDGER, f"source_type 非法：{st!r}（仅 review/frontier）", cid)
    for key, want in (("layer", layer), ("source_type", st)):
        got = entry.get(key)
        if got not in (None, "") and str(got).strip().upper() != str(want).upper():
            return None, Issue(rel, ERR_LEDGER,
                               f"A1 与 A2 不一致：{key} A1={got!r} ≠ A2={want!r}", cid)
    # reference_role 原样继承：L6 恒 supplementary 已由 corpus 侧锁定（不过度执法）
    role = str(row.get("reference_role") or "").strip()

    lic = str(row.get("license") or "unknown")
    doc = LitSource(
        corpus_id=cid, group=GROUPS[ledger.layer], layer=layer, source_type=st,
        license=lic,
        license_status=str(row.get("license_status") or license_status_default(lic)),
        reference_role=role,
        subject=str(row.get("subject") or row.get("primary_disease") or ""),
        year=row.get("year"), year_status=str(row.get("year_status") or "unknown"),
        rel_path=rel, path=path, sha256=actual, line_count=len(lines),
        pmcid=str(row.get("pmcid") or ""), ledger=ledger.rel_path,
        ledger_sha256=ledger.sha256, size_bytes=len(data),
        primary_disease=str(row.get("primary_disease") or ""),
        diseases=tuple(str(x) for x in (row.get("diseases") or [])),
    )
    return doc, None


# ---------------------------------------------------------------- 枚举入口


def _scan(layers: tuple[str, ...] | list[str], root: Path | None,
          manifest_path: Path | None) -> tuple[list[LitSource], list[Issue], dict[str, Ledger]]:
    ing = ingest_root(root)
    man = manifest_path or corpus_cfg.manifest_path()
    if not man.exists():
        raise SourceErrorL56(f"总 MANIFEST 不存在：{man}")
    entries = base._manifest_entries(man)  # pyright: ignore[reportPrivateUsage]
    ledgers = load_ledgers(layers, root=root)
    docs: list[LitSource] = []
    issues: list[Issue] = []
    seen: dict[str, str] = {}
    for layer in layers:
        ledger = ledgers[layer]
        rows, row_issues = _ledger_rows(ledger)
        issues.extend(row_issues)
        for row in rows:
            doc, issue = _check_one(row, ledger, entries, ing)
            if issue is not None:
                issues.append(issue)
                continue
            assert doc is not None
            if doc.corpus_id in seen:
                issues.append(Issue(doc.rel_path, ERR_LEDGER,
                                    f"corpus_id 重复：{doc.corpus_id}（已在 {seen[doc.corpus_id]}）",
                                    doc.corpus_id))
                continue
            seen[doc.corpus_id] = doc.rel_path
            docs.append(doc)
    return docs, issues, ledgers


def iter_literature_tolerant(layers: tuple[str, ...] | list[str] = ("L5", "L6"), *,
                             root: Path | None = None, manifest_path: Path | None = None
                             ) -> tuple[list[LitSource], list[Issue]]:
    """容错模式：返回 (可用文献, 拒绝清单)；单篇失败不中断，供范围计划做隔离。"""
    docs, issues, _ = _scan(layers, root, manifest_path)
    return docs, issues


def iter_literature(layers: tuple[str, ...] | list[str] = ("L5", "L6"), *,
                    root: Path | None = None, manifest_path: Path | None = None
                    ) -> list[LitSource]:
    """严格模式：任一输入不合规即整批拒绝（与 `source.iter_sources` 同语义）。"""
    docs, issues, _ = _scan(layers, root, manifest_path)
    if issues:
        raise SourceErrorL56(str(issues[0]))
    if not docs:
        raise SourceErrorL56("没有可处理的文献（L5/L6 台账皆空）")
    return docs


def scan(layers: tuple[str, ...] | list[str] = ("L5", "L6"), *,
         root: Path | None = None, manifest_path: Path | None = None
         ) -> tuple[list[LitSource], list[Issue], dict[str, Ledger]]:
    """完整结果：源记录 + 拒绝清单 + 台账快照（供选篇打印计划与留痕）。"""
    return _scan(layers, root, manifest_path)


def disease_index(layers: tuple[str, ...] | list[str] = ("L5", "L6"), *,
                  root: Path | None = None) -> dict[str, dict[str, Any]]:
    """`corpus_id → 疾病` 倒推（只读 A2，不落盘、不改账本）。

    疾病不进 A11/A13（会破坏 L1–L6 共用契约，且 `diseases[]` 是多标签）；
    下游按需 `corpus_id` 查询即可。返回 `{corpus_id: {layer, primary_disease, diseases,
    input_path, pmcid}}`，按 corpus_id 排序。
    """
    out: dict[str, dict[str, Any]] = {}
    for layer in layers:
        ledger = read_ledger(layer, root=root)
        rows, _ = _ledger_rows(ledger)
        for row in rows:
            cid = str(row.get("corpus_id") or "").strip()
            if not cid:
                continue
            out[cid] = {
                "layer": layer,
                "primary_disease": str(row.get("primary_disease") or ""),
                "diseases": [str(x) for x in (row.get("diseases") or [])],
                "input_path": str(row.get("path") or ""),
                "pmcid": str(row.get("pmcid") or ""),
            }
    return dict(sorted(out.items()))


def disease_issues(layers: tuple[str, ...] | list[str] = ("L5", "L6"), *,
                   root: Path | None = None, manifest_path: Path | None = None) -> list[str]:
    """疾病三源一致性（A2 `primary_disease` ⇔ 路径疾病目录 ⇔ A1 `subject`）。

    2026-10-29 实测 349/349 一致；此后只作为**数据守卫**（漂移即报），不在处理链路里判定。
    """
    ing = ingest_root(root)
    man = manifest_path or corpus_cfg.manifest_path()
    entries = base._manifest_entries(man) if man.exists() else {}  # pyright: ignore[reportPrivateUsage]
    issues: list[str] = []
    for layer in layers:
        ledger = read_ledger(layer, root=root)
        rows, row_issues = _ledger_rows(ledger)
        issues.extend(f"{ledger.rel_path}: {i}" for i in row_issues)
        for row in rows:
            cid = str(row.get("corpus_id") or "?")
            pd = str(row.get("primary_disease") or "").strip()
            rel = str(row.get("path") or "")
            if not pd:
                issues.append(f"{cid}: 缺 primary_disease")
                continue
            folder = Path(rel).parent.name if rel else ""
            if folder and folder != pd:
                issues.append(f"{cid}: primary_disease={pd!r} ≠ 路径疾病目录={folder!r}")
            subject = str((entries.get(rel) or {}).get("subject") or "").strip()
            if subject and subject != pd:
                issues.append(f"{cid}: primary_disease={pd!r} ≠ A1.subject={subject!r}")
            if not [str(d).strip() for d in row.get("diseases") or [] if str(d).strip()]:
                issues.append(f"{cid}: diseases 为空（至少含 primary_disease）")
    return issues


def read_source(doc: base.SourceDoc) -> list[str]:
    """读取文献行（BOM/CRLF 归一，.html 需为文本投影）。"""
    return base.read_source(doc)
