#!/usr/bin/env python3
"""qa_corpus.py — 入库前语料质量门禁 + 抽检（可复用于 L1-L6 各层）

固化的质量检查流程（方法论见 字段契约 + 维护文档 4.1/4.2 表）：

确定性硬门槛（Q1-Q9，全量自动，失败即不入库）：
  Q1 噪声率：复用 clean_corpus.noise_ratio，超阈值标记
  Q2 残留噪声（全层通用底线）：UI 样板行 / HTML 注释残片 / 空列表项
  Q3 图例状态：是否含 ## Figure（按 profile.expect_figures 核验）
  Q4 参考文献状态：是否含 ## References（按 profile.expect_references 核验）
  Q5 引用标记状态：是否含 [n]（按 profile.expect_citations 核验）
  Q6 结构完整：头部 # 元数据 + 正文非空 + 合规行（按 profile）+ # Hit/# Type 头（literature）
  Q7 元数据完整：license（宽严按 profile）+ source_type 合法枚举 + year（manifest 条目级三查）
  Q8 图片引用实存（textbook 档）：[IMG]/![]() 引用的图片文件必须存在
  Q9 批级内容查重（全 profile）：同批 sha256 相同文件报 duplicate 清单（只报告不处置）

抽样软门槛（人工核对，结论记录）：
  S1 异常驱动：字符数过短 / 检查失败的篇目
  S2 分层：按 status × audience 分层各抽 m 篇
  S3 随机：整体随机 k 篇

用法：
  python tools/corpus/qa/qa_corpus.py --dir ingest/l5_literature/diabetes --profile literature \
      --manifest docs/MANIFEST.json --out <目录>/_qa_report.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.clean.clean_corpus import noise_ratio  # noqa: E402
from tools.corpus.clean.clean_statpearls import EMPTY_BULLET, HTML_FRAGMENT, SITE_NOISE  # noqa: E402
from tools.corpus.field_contract import (  # noqa: E402
    enum_values,
    reference_role_issues,
)
from tools.corpus.source_types import VALID_SOURCE_TYPES, normalize_source_type  # noqa: E402
from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


CITATION_RE = re.compile(r"\[\d+\]")
LICENSE_RE = re.compile(r"# License:\s*(.+)")
IMG_REF_RE = re.compile(r"\[IMG:\s*([^\]]+)\]|!\[[^\]]*\]\(([^)]+)\)")

# source_type 合法枚举（字段契约 metadata 完整性硬约束；英文唯一源 tools/corpus/source_types.py）
SOURCE_TYPES = VALID_SOURCE_TYPES
# reference_role 合法枚举：契约枚举派生（排除 L3 专属 not_applicable），
# rag_config 枚举变更自动跟随，不再独立硬编码第二套。
REFERENCE_ROLES = tuple(
    r for r in enum_values("reference_role") if r != "not_applicable"
)

# 内置 profile（入库版 / 兜底版 / F4 泛化三档）
PROFILES = {
    "ingest": dict(expect_figures=False, expect_references=False, expect_citations=False),
    "fallback": dict(expect_figures=False, expect_references=True, expect_citations=True),
    "literature": dict(file_glob="PMC*.txt", expect_figures=False,
                       expect_references=False, expect_citations=False,
                       check_citations=False,   # 文献正文保留 [n] 属正常形态，不断言
                       expect_hit_type_header=True, expect_compliance_lines=False,
                       strict_license=False, header_meta_lines=2),
    "textbook": dict(file_glob="*.md", expect_figures=False,
                     expect_references=False, expect_citations=False,
                     expect_images=True, expect_compliance_lines=False,
                     strict_license=False, header_meta_lines=0),
    "spl": dict(file_glob="*", expect_figures=False, expect_references=False,
                expect_citations=False, expect_compliance_lines=False,
                strict_license=False, max_noise_ratio=1.0, header_meta_lines=0),
}


@dataclass(frozen=True)
class QAProfile:
    """质量门禁配置：声明该版语料应具备/不应具备的结构特征。

    新字段默认值 = statpearls 既有行为（file_glob NBK*.txt、合规行检查、严格
    # License 行），保证 ingest/fallback 两档调用路径零变化。
    """

    name: str
    expect_figures: bool = False
    expect_references: bool = False
    expect_citations: bool = False
    max_noise_ratio: float = 0.0005
    file_glob: str = "NBK*.txt"
    expect_hit_type_header: bool = False
    expect_images: bool = False
    expect_compliance_lines: bool = True
    strict_license: bool = True
    check_citations: bool = True      # False = 跳过 Q5 断言（文献正文 [n] 属正常形态）
    header_meta_lines: int = 4        # 0 = 跳过头部行检查（教材 md 无元数据头）


def build_profile(name: str) -> QAProfile:
    """按 profile 名构建 QAProfile（CLI > yaml > 内置默认）。

    profile 显式声明 `max_noise_ratio` 时优先（如 spl=1.0）；
    未声明时回落 corpus_config `qa.noise_ratio_max`（原硬编码 0.0005）。
    """
    profile = QAProfile(name=name, **PROFILES[name])
    if "max_noise_ratio" not in PROFILES[name]:
        noise = float(_cfg.load().get("qa", {}).get("noise_ratio_max", 0.0005))
        profile = replace(profile, max_noise_ratio=noise)
    return profile


def _check_structure(text: str, profile: QAProfile) -> list[dict]:
    issues: list[dict] = []
    lines = text.splitlines()
    n_head = max(profile.header_meta_lines, 0)
    if n_head and (len(lines) < n_head or not all(l.startswith("# ") for l in lines[:n_head])):
        issues.append({"check": "Q6", "detail": f"头部 {n_head} 行 # 元数据不完整"})
    body = [l for l in lines[n_head:] if l.strip()]
    if not body:
        issues.append({"check": "Q6", "detail": "正文为空"})
    if profile.expect_compliance_lines:
        if "Copyright" not in text:
            issues.append({"check": "Q6", "detail": "缺 Copyright 合规行"})
        if "Disclosure" not in text:
            issues.append({"check": "Q6", "detail": "缺 Disclosure 合规行"})
    return issues


def _check_license(text: str, profile: QAProfile) -> list[dict]:
    """Q7-license：严格档要求独立 `# License:` 行；宽松档文本含 License 字样即可。"""
    if profile.strict_license:
        if not LICENSE_RE.search(text):
            return [{"check": "Q7", "detail": "缺 # License 声明"}]
    elif "License" not in text:
        return [{"check": "Q7", "detail": "缺 License 声明（头部/正文均无）"}]
    return []


def _check_hit_type_header(text: str) -> list[dict]:
    """literature 档：头部 # Hit 与 # Type 行存在（spec 0004 落盘契约）。"""
    issues = []
    if not re.search(r"^# Hit:\s*\d+", text, re.M):
        issues.append({"check": "Q6", "detail": "缺 # Hit 头部行"})
    if not re.search(r"^# Type:\s*\w+", text, re.M):
        issues.append({"check": "Q6", "detail": "缺 # Type 头部行"})
    return issues


def _check_images(text: str, base_dir: Path | None) -> list[dict]:
    """Q8：含图文档逐引用验文件实存；悬空计数报问题（无图文档不报）。"""
    if base_dir is None:
        return []
    refs = []
    for m in IMG_REF_RE.finditer(text):
        refs.append(m.group(1) or m.group(2))
    if not refs:
        return []
    dangling = [r for r in refs if not (base_dir / r).exists()]
    if dangling:
        return [{"check": "Q8",
                "detail": f"悬空图片引用 {len(dangling)} 处: {dangling[:3]}"}]
    return []


def check_text(text: str, profile: QAProfile, base_dir: Path | None = None) -> list[dict]:
    """对单篇文本做确定性检查，返回问题列表（空列表 = 通过）。"""
    issues: list[dict] = []

    ratio = noise_ratio(text)
    if ratio > profile.max_noise_ratio:
        issues.append({"check": "Q1", "detail": f"噪声率 {ratio:.6f} > {profile.max_noise_ratio}"})

    for line in text.splitlines():
        s = line.strip()
        if HTML_FRAGMENT.match(s) or EMPTY_BULLET.match(s) or any(p.match(s) for p in SITE_NOISE):
            issues.append({"check": "Q2", "detail": f"残留噪声行: {s[:48]!r}"})
            break

    has_figures = "## Figure" in text
    if has_figures != profile.expect_figures:
        issues.append(
            {"check": "Q3", "detail": f"图例状态不符（期望 {'有' if profile.expect_figures else '无'}）"}
        )

    has_references = "## References" in text
    if has_references != profile.expect_references:
        issues.append(
            {"check": "Q4", "detail": f"参考文献状态不符（期望 {'有' if profile.expect_references else '无'}）"}
        )

    has_citations = bool(CITATION_RE.search(text))
    if profile.check_citations and has_citations != profile.expect_citations:
        issues.append(
            {"check": "Q5", "detail": f"引用标记状态不符（期望 {'有' if profile.expect_citations else '无'}）"}
        )

    issues.extend(_check_structure(text, profile))
    issues.extend(_check_license(text, profile))
    if profile.expect_hit_type_header:
        issues.extend(_check_hit_type_header(text))
    if profile.expect_images:
        issues.extend(_check_images(text, base_dir))
    return issues


def check_manifest_entries(entries: list[dict]) -> list[dict]:
    """Q7 三查（manifest 条目级）：license 非空 + source_type 合法枚举 + year 非空。

    entries：MANIFEST 子集（含 path/license/source_type/year 字段）。
    返回问题列表（每条 {path, check: Q7, detail}）。
    """
    issues = []
    for e in entries:
        p = e.get("path", "?")
        if not str(e.get("license", "")).strip():
            issues.append({"path": p, "check": "Q7", "detail": "license 为空"})
        raw_st = str(e.get("source_type", "")).strip()
        st = normalize_source_type(raw_st)   # 迁移期兼容旧中文账本
        if not st:
            issues.append({"path": p, "check": "Q7", "detail": "source_type 为空"})
        elif st not in SOURCE_TYPES:
            issues.append({"path": p, "check": "Q7", "detail": f"source_type 非法枚举: {raw_st}"})
        if not str(e.get("year", "")).strip():
            issues.append({"path": p, "check": "Q7", "detail": "year 为空"})
        layer_tag = str(e.get("layer", "")).strip().upper()
        if layer_tag.startswith("L1"):
            role = str(e.get("reference_role", "")).strip()
            if role not in REFERENCE_ROLES:
                issues.append({
                    "path": p, "check": "Q7",
                    "detail": f"reference_role 缺失或非法: {role or '(空)'}",
                })
        # 0002 v1.5：L5/L6 文献按层角色（L6 恒 supplementary），非枚举问题也用同一 Q7
        for msg in reference_role_issues({"layer": layer_tag,
                                          "reference_role": e.get("reference_role")}):
            issues.append({"path": p, "check": "Q7", "detail": msg})
        # license_status 枚举校验（2026-10-23 双字段模型；行有该字段才查，
        # 组合合法性归 audit validate_common 的不变量 I-b）
        ls = str(e.get("license_status", "")).strip()
        if ls and ls not in ("known", "demo"):
            issues.append({"path": p, "check": "Q7",
                           "detail": f"license_status 非法枚举: {ls}"})
    return issues


def _check_one(args: tuple[str, dict, str | None]) -> dict:
    """进程池任务：读文件 + 检查，返回 per-file 结果（含 sha256 供 Q9 查重）。"""
    path, profile_kwargs, base_dir = args
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8", errors="replace")
    profile = QAProfile(name="adhoc", **profile_kwargs)
    issues = check_text(text, profile, Path(base_dir) if base_dir else None)
    return {"file": Path(path).name, "chars": len(text), "issues": issues,
            "sha256": hashlib.sha256(raw).hexdigest()}


def qa_directory(indir: Path, profile: QAProfile, jobs: int = 8) -> dict:
    """目录级质量门禁：全量检查 + 汇总 + Q9 批级查重。"""
    files = sorted(indir.glob(profile.file_glob))
    tasks = [(str(f), {
        "expect_figures": profile.expect_figures,
        "expect_references": profile.expect_references,
        "expect_citations": profile.expect_citations,
        "max_noise_ratio": profile.max_noise_ratio,
        "expect_hit_type_header": profile.expect_hit_type_header,
        "expect_images": profile.expect_images,
        "expect_compliance_lines": profile.expect_compliance_lines,
        "strict_license": profile.strict_license,
        "check_citations": profile.check_citations,
        "header_meta_lines": profile.header_meta_lines,
    }, str(indir)) for f in files]

    results: list[dict] = []
    if tasks:
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            results = list(ex.map(_check_one, tasks, chunksize=32))

    failed = [r for r in results if r["issues"]]
    check_counter: dict[str, int] = {}
    for r in results:
        for i in r["issues"]:
            check_counter[i["check"]] = check_counter.get(i["check"], 0) + 1

    # Q9 批级查重：同批 sha256 相同文件报 duplicate 清单（只报告不处置）
    by_hash: dict[str, list[str]] = {}
    for r in results:
        by_hash.setdefault(r["sha256"], []).append(r["file"])
    duplicates = [
        {"sha256": h, "files": sorted(fs)}
        for h, fs in sorted(by_hash.items()) if len(fs) > 1
    ]

    return {
        "profile": profile.name,
        "files": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "pass_rate": round((len(results) - len(failed)) / len(results), 4) if results else 0.0,
        "check_failures": check_counter,
        "duplicates": duplicates,
        "failed_files": [
            {"file": r["file"], "issues": r["issues"]} for r in failed
        ],
        "per_file": results,
    }


def sample_anomalies(results: list[dict], min_chars: int = 500, n: int = 10) -> list[str]:
    """S1 异常驱动：字符数过短（疑似清洗过度/抓取失败）。"""
    short = [r["file"] for r in results if r["chars"] < min_chars]
    return sorted(short)[:n]


def sample_stratified(meta_path: Path, k: int = 5, seed: int = 42) -> list[str]:
    """S2 分层：按 status × audience 分层各抽 k 篇 bookid。"""
    rows = [json.loads(l) for l in meta_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    buckets: dict[str, list[str]] = {}
    for r in rows:
        key = f"{r.get('status', '?')}×{r.get('audience', '?')}"
        buckets.setdefault(key, []).append(r["bookid"])
    rng = random.Random(seed)
    picks: list[str] = []
    for key in sorted(buckets):
        pool = sorted(buckets[key])
        picks.extend(rng.sample(pool, min(k, len(pool))))
    return picks


def sample_random(files: list[str], k: int = 100, seed: int = 42) -> list[str]:
    """S3 随机：整体随机 k 篇。"""
    rng = random.Random(seed)
    return rng.sample(files, min(k, len(files)))


def exit_code(report: dict, threshold: float) -> int:
    """门禁退出码（与 patrol/audit 的 0/1 语义对齐，可接 cron 门禁）。

    0 = 放行：通过率 ≥ threshold 且 Q7 manifest 条目零问题；
    1 = 发现项：低于阈值 / Q7 条目问题 / 空目录（pass_rate=0）。
    抽检（S1-S3）是人工核对软门槛，不计入退出码。
    """
    if report.get("manifest_entry_issues"):
        return 1
    rate = report.get("pass_rate", 0.0)
    return 0 if rate >= threshold else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="入库前语料质量门禁 + 抽检")
    ap.add_argument("--dir", required=True, help="待检查目录")
    ap.add_argument("--profile", choices=list(PROFILES), required=True, help="检查档案")
    ap.add_argument("--meta", help="metadata.jsonl 路径（用于分层抽样）")
    ap.add_argument("--manifest", help="docs/MANIFEST.json 路径（Q7 三查：license/source_type 枚举/year）")
    ap.add_argument("--out", help="质量报告输出路径")
    ap.add_argument("--min-chars", type=int, default=500, help="异常驱动抽样的最小字符数")
    ap.add_argument("--random-k", type=int, default=None,
                    help="随机抽样篇数（缺省回落 corpus_config qa.sample.random）")
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()

    profile = build_profile(a.profile)
    # --dir 归一化：兼容项目根相对路径（corpus/xxx）与 corpus 相对路径（ingest/xxx）
    d = Path(a.dir)
    if not d.is_absolute():
        d = (ROOT / d) if (ROOT / d).exists() else (_cfg.corpus_root() / d)
    report = qa_directory(d, profile, jobs=a.jobs)

    # Q7 三查（manifest 条目级）：--manifest 提供时按 --dir 前缀过滤条目
    if a.manifest and Path(a.manifest).exists():
        m = json.loads(Path(a.manifest).read_text(encoding="utf-8"))
        try:
            prefix = d.resolve().relative_to(_cfg.corpus_root().resolve()).as_posix() + "/"
        except ValueError:
            prefix = ""
        entries = [e for e in m["entries"]
                   if prefix and e.get("path", "").startswith(prefix)]
        report["manifest_entry_issues"] = check_manifest_entries(entries)
    else:
        report["manifest_entry_issues"] = []

    files = sorted(d.glob(profile.file_glob))
    # 抽检参数消费 corpus_config qa.sample（CLI 显式传参优先）
    sample_cfg = _cfg.load().get("qa", {}).get("sample", {})
    report["sample_anomalies"] = sample_anomalies(
        report["per_file"], min_chars=a.min_chars,
        n=int(sample_cfg.get("anomaly", 5)))
    report["sample_stratified"] = (
        sample_stratified(Path(a.meta), k=int(sample_cfg.get("strata", 3)))
        if a.meta and Path(a.meta).exists() else []
    )
    random_k = (a.random_k if a.random_k is not None
                else int(sample_cfg.get("random", 5)))
    report["sample_random"] = sample_random([f.name for f in files], k=random_k)
    report["generated_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat()

    log.info(f"[qa] {profile.name}: {report['passed']}/{report['files']} 通过 "
          f"({report['pass_rate']:.2%})")
    for k, v in report["check_failures"].items():
        log.info(f"  {k}: {v} 处")
    if report["duplicates"]:
        log.info(f"  Q9 重复内容 {len(report['duplicates'])} 组（只报告不处置）")
    if report["manifest_entry_issues"]:
        log.info(f"  Q7 manifest 条目问题 {len(report['manifest_entry_issues'])} 处")
    log.info(f"  异常抽样 {len(report['sample_anomalies'])} / 分层抽样 "
          f"{len(report['sample_stratified'])} / 随机抽样 {len(report['sample_random'])}")

    if a.out:
        Path(a.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        log.info(f"[qa] 报告写入 {a.out}")

    # 退出码消费 qa.pass_threshold（与 audit_fields blocker 同源）
    threshold = float(_cfg.load().get("qa", {}).get("pass_threshold", 0.995))
    return exit_code(report, threshold)


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
