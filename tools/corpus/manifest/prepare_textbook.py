"""准备单文件教材的四态文件，或在独占副本中修订已登记的同名正文。"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

from tools.corpus import config
from tools.corpus.clean.clean_corpus import clean_text
from tools.corpus.field_contract import norm_id
from tools.corpus.manifest.build_layer_manifests import GROUP_BUILDERS
from tools.corpus.manifest.build_lifecycle_index import lifecycle_by_id, publish_text
from tools.corpus.manifest.ingest_inbox import check_meta
from tools.corpus.qa.qa_corpus import IMG_REF_RE, build_profile, check_manifest_entries, check_text


def _path(root: Path, rel: str) -> Path:
    path = root / rel
    if ".." in Path(rel).parts or not path.is_relative_to(root) or path.resolve() != path.absolute():
        raise ValueError(f"路径越界或含符号链接: {rel}")
    return path


def _paths(raw: str) -> tuple[str, dict[str, str]]:
    p = Path(raw)
    if (p.is_absolute() or len(p.parts) != 3 or p.parts[0] != "raw"
            or not p.parent.name.startswith("l1_") or p.parent.name not in GROUP_BUILDERS
            or p.suffix != ".md" or not norm_id(p.stem) or p.name.endswith(".clean.md")):
        raise ValueError("需要已分发的 raw/l1_学科/书名.md")
    group = p.parent.name
    return "L1-TEX-" + norm_id(p.name), {
        "raw": p.as_posix(), "parsed": f"parsed/{group}/{p.name}",
        "cleaned": f"cleaned/{group}/{p.stem}.clean.md", "ingest": f"ingest/{group}/{p.name}",
    }


def _metadata(root: Path, raw: str) -> tuple[dict, bytes]:
    data = _path(root, str(Path(raw).with_suffix(".meta.json"))).read_bytes()
    meta = json.loads(data)
    if not isinstance(meta, dict):
        raise ValueError("伴生文件须为 JSON 对象")
    ok, issues = check_meta(meta)
    if not ok:
        raise ValueError(str(issues))
    if (meta.get("group") != Path(raw).parent.name or meta.get("layer") != "L1"
            or meta.get("source_type") != "textbook"
            or meta.get("reference_role") not in ("primary", "supplementary")
            or not isinstance(meta.get("title"), str) or not meta["title"].strip()
            or not re.fullmatch(r"(?:[0-9]{4}|unknown)", str(meta.get("year")))
            or check_manifest_entries([meta])):
        raise ValueError("核对教材学科、标题、类型、主辅、许可和四位年份或 unknown")
    return meta, data


def _check_source(root: Path, raw: str, meta: dict, digest: str) -> None:
    matches = [row for row in lifecycle_by_id(root).values()
               if ((row.get("states") or {}).get("raw") or {}).get("path") == raw]
    if len(matches) != 1:
        raise ValueError("找不到唯一的收件记录")
    row = matches[0]
    state = row["states"]["raw"]
    if (state.get("tool") != "ingest_inbox" or state.get("sha256") != digest
            or row.get("manifest_pointers", {}).get("raw_source") != meta["source_url"]
            or str(row.get("year") or "unknown") != str(meta["year"])
            or any(row.get(k) != meta.get(k) for k in
                   ("title", "source_type", "reference_role", "license", "license_status"))):
        raise ValueError("原件或元数据与收件时不符，请在干净副本重新分发")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _outputs(root: Path, raw: str, original: bytes, meta: dict, sidecar: bytes) -> dict[str, bytes]:
    cid, paths = _paths(raw)
    source = _path(root, raw)
    text = clean_text(original.decode("utf-8"))
    if IMG_REF_RE.search(text):
        raise ValueError("本入口只处理无外置图片的单文件教材，请走完整图文质检")
    labels = re.findall(r"^(?:<!--[ \t]*|#[ \t]*)License:[ \t]*(.*?)(?:[ \t]*-->)?$", text, re.M | re.I)
    if any(value.strip() != meta["license"] for value in labels):
        raise ValueError("正文许可声明和伴生文件不符")
    if not any(line and not line.startswith(("#", "<!--")) for line in text.splitlines()):
        raise ValueError("没有可用正文")
    if not labels or "License" not in text:
        text = f"<!-- License: {meta['license']} -->\n" + text
    issues = check_text(text, build_profile("textbook"), source.parent)
    if issues:
        raise ValueError(f"单篇质检失败: {[item['check'] for item in issues]}")
    cleaned = text.encode("utf-8")
    receipt = {
        "raw": raw, "meta_sha256": _digest(sidecar),
        "sha256": {state: _digest(original if state in ("raw", "parsed") else cleaned)
                   for state in paths},
    }
    return {
        paths["parsed"]: original, paths["cleaned"]: cleaned,
        f"quality/{source.parent.name}/{source.name}": cleaned,
        paths["ingest"]: cleaned,
        f"registrations/{cid}.json": (json.dumps(receipt, indent=2) + "\n").encode(),
    }


def prepare(root: Path, raw: str, *, apply: bool) -> str:
    cid, paths = _paths(raw)
    raw = paths["raw"]
    source = _path(root, raw)
    original = source.read_bytes()
    meta, sidecar = _metadata(root, raw)
    _check_source(root, raw, meta, _digest(original))
    outputs = _outputs(root, raw, original, meta, sidecar)
    # 所有已存在的目标先比字节。相同输入中断可续，不覆盖不同版本。
    pending = {}
    for rel, data in outputs.items():
        path = _path(root, rel)
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError(f"已有不同版本，未覆盖: {rel}")
        else:
            pending[path] = data
    if apply:
        for path, data in pending.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            publish_text(path, data.decode("utf-8"))
    n_lines = len(outputs[paths["ingest"]].decode().splitlines())
    return (f"{cid} {meta['reference_role']} license_status={meta['license_status']} "
            f"cleaned_lines={n_lines} {'written' if apply else 'planned'}={len(pending)}")


_BOOK_META = ("title", "subject", "license", "license_status", "reference_role", "layer", "source_type")


def _one(rows: list[dict], key: str, value: str) -> dict:
    matches = [r for r in rows if r[key] == value]
    if len(matches) != 1:
        raise ValueError(f"需要唯一登记: {value}")
    return matches[0]


def _candidate(root: Path, raw: str, meta: dict) -> bytes:
    inbox = Path(config.load()["structure"]["inbox_dir"]) / "l1" / "_revision" / Path(raw).name
    data = json.loads(_path(root, inbox.with_suffix(".meta.json").as_posix()).read_bytes())
    if not isinstance(data, dict):
        raise ValueError("候选伴生文件须为 JSON 对象")
    ok, issues = check_meta(data)
    if not ok:
        raise ValueError(str(issues))
    # 首次收件时自动补齐的字段可以省略。受限许可仍须由本次伴生文件显式声明。
    for key in ("layer", "subject", "year_status", "license_status"):
        data.setdefault(key, meta[key])
    if data != meta:
        raise ValueError("仅支持同来源、同元数据的正文修订，核对伴生文件")
    return _path(root, inbox.as_posix()).read_bytes()


def _verify_previous(root, cid, paths, meta, sidecar, current, receipt, manifest, life):
    _check_source(root, paths["raw"], meta, _digest(current[paths["raw"]]))
    reg = json.loads(current[receipt])
    if (reg["raw"] != paths["raw"] or reg["meta_sha256"] != _digest(sidecar)
            or manifest["textbook_registrations"][cid] != _digest(current[receipt])
            or life["status"] != "active" or any(life[k] != meta[k] for k in _BOOK_META)):
        raise ValueError(f"{cid} 旧登记或来源不一致")
    for state, rel in paths.items():
        entry = _one(manifest["entries"], "path", rel)
        saved = life["states"][state]
        if (saved["path"] != rel or entry["size_bytes"] != len(current[rel])
                or not (_digest(current[rel]) == saved["sha256"] == entry["sha256"] == reg["sha256"][state])
                or str(entry["year"]) != str(meta["year"])
                or any(entry[k] != meta[k] for k in _BOOK_META)):
            raise ValueError(f"{cid} 旧文件或登记不一致: {rel}")
    if current[paths["ingest"]] != current[paths["ingest"].replace("ingest/", "quality/", 1)]:
        raise ValueError(f"{cid} 旧质检稿与入库稿不一致")


def revise(root: Path, raw: str, *, apply: bool) -> str:
    """修订同篇正文。只写固定路径，断点中不接受文件名或正文作为写入指令。"""
    from tools.corpus.manifest.update_manifest import human

    if root != config.corpus_root():
        raise ValueError("换版语料目录与当前工程配置不一致")
    cid, paths = _paths(raw)
    raw = paths["raw"]
    meta, sidecar = _metadata(root, raw)
    original = _candidate(root, raw, meta)
    outputs = _outputs(root, raw, original, meta, sidecar)
    receipt = f"registrations/{cid}.json"
    layer = _path(root, str(Path(paths["ingest"]).with_name("_manifest.jsonl")))
    rows = [json.loads(line) for line in layer.read_bytes().splitlines() if line.strip()]
    record = _one(rows, "corpus_id", cid)
    if record["files"] != paths or any(record[k] != meta[k] for k in _BOOK_META):
        raise ValueError(f"{cid} 层清单不符或关联了其他原件")

    files = {rel: _path(root, rel) for rel in [raw, *outputs, "lifecycle_index.jsonl"]}
    files["manifest"] = _path(config.ROOT, config.manifest_path().relative_to(config.ROOT).as_posix())
    current = {rel: path.read_bytes() for rel, path in files.items()}
    manifest = json.loads(current["manifest"])
    lives = [json.loads(line) for line in current["lifecycle_index.jsonl"].splitlines() if line.strip()]
    life = _one(lives, "corpus_id", cid)
    marker = _path(root, config.TEXTBOOK_REVISION)
    progress = None
    if marker.exists():
        progress = json.loads(marker.read_bytes())
        if not isinstance(progress, dict) or progress.get("id") != cid:
            raise ValueError("已有其他教材换版未完成或断点无效，请核对副本")
    if progress is None:
        _verify_previous(root, cid, paths, meta, sidecar, current, receipt, manifest, life)
        if original == current[raw]:
            return f"{cid} unchanged"
        stamp = datetime.now(timezone(timedelta(hours=8))).isoformat()
    else:
        stamp = progress["time"]

    proposed = {raw: original, **outputs}
    for state, rel in paths.items():
        entry = _one(manifest["entries"], "path", rel)
        data = proposed[rel]
        digest = _digest(data)
        if entry["sha256"] != digest:
            entry.update(sha256=digest, size_bytes=len(data), size_human=human(len(data)),
                         last_maintained_at=stamp)
        saved = life["states"][state]
        if saved["sha256"] != digest:
            saved.update(sha256=digest, ts=stamp)
    manifest["textbook_registrations"][cid] = _digest(outputs[receipt])
    manifest.update(total_bytes=sum(e["size_bytes"] for e in manifest["entries"]),
                    generated_at=stamp, corpus_root=str(root))
    proposed["lifecycle_index.jsonl"] = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lives).encode()
    proposed["manifest"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()

    count = _publish_revision(cid, files, current, proposed, marker, progress, stamp, apply)
    return (f"{cid} license_status={meta['license_status']} raw_sha256={_digest(original)} "
            f"ingest_sha256={_digest(outputs[paths['ingest']])} {'written' if apply else 'planned'}={count}")


def _publish_revision(cid, files, current, proposed, marker, progress, stamp, apply) -> int:
    """时间固定后，部分落盘的状态仍可重算相同目标。先核验所有文件再继续。"""
    before = {k: _digest(v) for k, v in current.items()}
    after = {k: _digest(v) for k, v in proposed.items()}
    if progress is not None:
        if (progress["after"] != after
                or any(before[k] not in (progress["before"][k], after[k]) for k in files)):
            raise ValueError("换版中断后输入或文件变动，请核对原候选和副本")
    changed = [rel for rel in files if before[rel] != after[rel]]
    if apply:
        if progress is None:
            plan = dict(id=cid, time=stamp, before=before, after=after)
            publish_text(marker, json.dumps(plan))
        for rel in changed:
            publish_text(files[rel], proposed[rel].decode("utf-8"))
        if any(_digest(p.read_bytes()) != after[k] for k, p in files.items()):
            raise ValueError("换版后文件核对失败，保留断点")
        marker.unlink()
    return len(changed)


def registrations(root: Path):
    """只接纳登记文件指向的四态。重算全部字节，不隐式收录目录中其它资料。"""
    if _path(root, config.TEXTBOOK_REVISION).exists():
        raise ValueError("教材换版未完成，先按原命令续跑 --revision")
    folder = _path(root, "registrations")
    for path in sorted(folder.glob("*.json")):
        raw_record = _path(root, path.relative_to(root).as_posix()).read_bytes()
        record = json.loads(raw_record)
        cid, paths = _paths(record["raw"])
        meta, sidecar = _metadata(root, paths["raw"])
        if path.stem != cid or record["meta_sha256"] != _digest(sidecar):
            raise ValueError(f"{cid} 登记篇号或伴生文件已变")
        for state, rel in paths.items():
            with _path(root, rel).open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != record["sha256"][state]:
                    raise ValueError(f"{cid} {state} 文件已变，停止更新")
            yield (rel, "L1", "textbook", meta["group"], meta["title"], meta["license"],
                   "", "", str(meta["year"])), meta["reference_role"], cid, _digest(raw_record)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--raw", required=True, help="相对 corpus/ 的 raw/l1_学科/书名.md")
    parser.add_argument("--revision", action="store_true", help="从教材收件箱 _revision 子目录读取同名候选稿")
    parser.add_argument("--apply", action="store_true", help="写入各阶段及登记文件")
    args = parser.parse_args()
    try:
        command = revise if args.revision else prepare
        print(command(config.corpus_root(), args.raw, apply=args.apply))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"准备教材失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
