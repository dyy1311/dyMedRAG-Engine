"""build_sparse — 把 text_chunk 经 jieba 分词灌入 SQLite FTS5 稀疏索引。

数据源 = `vector/text/{group}/{corpus_id}.jsonl`（text_chunk，`retrieval_text`）；
落库 = 单文件 `vector/index/{index_id}/sparse.sqlite`，内含 30 张 FTS5 表（表名 = registry 名）。
对称稠密 `build_index.py`。不实现查询/检索，不碰 stopword。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import yaml

from tools.vector import patrol
from tools.vector.build_chunks import upsert_manifest
from tools.vector.build_embed import load_chunks
from tools.vector.build_index import coerce_year
from tools.vector.embed import make_vector_id
from tools.vector.index_recipe import (
    IndexRecipe,
    IndexRecipeError,
    require_fts5,
    resolve as resolve_recipe,
    sparse_manifest_path,
    sparse_table,
    verify_or_seal,
)
from tools.vector.scope import (
    ScopeError,
    file_sha256,
    format_plan,
    read_jsonl,
    registered_index_ids,
    resolve_embed,
)
from tools.vector.sparse_tokenize import tokenize
from tools.vector.store import QdrantHttp, StoreError
from tools.vector.structure import retrieval_text

ROOT = Path(__file__).resolve().parents[2]

# 过滤列（对齐稠密 store.INDEX_KEYWORD 语义；content 是唯一被 FTS 索引的列）
_REQUIRED = (
    "text_id",
    "layer",
    "collection",
    "subject",
    "source_type",
    "reference_role",
    "license",
    "license_status",
)

_FTS5_COLUMNS = (
    "text_id UNINDEXED",
    "vector_id UNINDEXED",
    "layer UNINDEXED",
    "collection UNINDEXED",
    "subject UNINDEXED",
    "source_type UNINDEXED",
    "reference_role UNINDEXED",
    "license UNINDEXED",
    "license_status UNINDEXED",
    "corpus_id UNINDEXED",
    "year UNINDEXED",
    "content",
)

# INSERT 列顺序（与 _FTS5_COLUMNS 一一对应，去掉 UNINDEXED 后缀）
_ROW_COLUMNS = (
    "text_id",
    "vector_id",
    "layer",
    "collection",
    "subject",
    "source_type",
    "reference_role",
    "license",
    "license_status",
    "corpus_id",
    "year",
    "content",
)


def create_table_sql(registry: str) -> str:
    """FTS5 表 DDL。表名 = registry 名（经 sparse_table 校验，防 SQL 注入）。"""
    table = sparse_table(registry)
    return (
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} "
        f"USING fts5({', '.join(_FTS5_COLUMNS)})"
    )


def sparse_row(chunk: dict, content: str, *, corpus_id: str, vector_id: str) -> dict:
    """text_chunk + 分词 content → FTS5 行（过滤列 + content）。year 整数或 None。"""
    missing = [k for k in _REQUIRED if not chunk.get(k)]
    if missing:
        raise ValueError(f"text_chunk 缺字段 {missing}")
    existing = chunk.get("corpus_id")
    if existing not in (None, "", corpus_id):
        raise ValueError(f"chunk 内 corpus_id={existing!r} 与篇 {corpus_id!r} 不一致")
    return {
        "text_id": str(chunk["text_id"]),
        "vector_id": vector_id,
        "layer": str(chunk["layer"]),
        "collection": str(chunk["collection"]),
        "subject": str(chunk["subject"]),
        "source_type": str(chunk["source_type"]),
        "reference_role": str(chunk["reference_role"]),
        "license": str(chunk["license"]),
        "license_status": str(chunk["license_status"]),
        "corpus_id": corpus_id,
        "year": coerce_year(chunk.get("year")),
        "content": content,
    }


def upsert_doc(conn: sqlite3.Connection, registry: str, rows: list[dict]) -> None:
    """按 corpus 删旧插新（单事务，失败回滚）；表不存在则建（IF NOT EXISTS）。"""
    table = sparse_table(registry)
    conn.execute(create_table_sql(registry))
    with conn:  # 事务：删旧 + 插新
        for cid in sorted({r["corpus_id"] for r in rows}):
            conn.execute(f"DELETE FROM {table} WHERE corpus_id = ?", (cid,))
        _insert_rows(conn, table, rows)


def _values(rows):
    return (tuple(row[col] for col in _ROW_COLUMNS) for row in rows)


def _insert_rows(conn, table, rows):
    placeholders = ", ".join("?" * len(_ROW_COLUMNS))
    conn.executemany(
        f"INSERT INTO {sparse_table(table)} ({', '.join(_ROW_COLUMNS)}) VALUES ({placeholders})",
        _values(rows),
    )


def build_rows(
    chunks: list[dict],
    *,
    corpus_id: str,
    model: str,
    userdict=None,
) -> list[dict]:
    """text_chunk list → FTS5 行 list（分词 + vector_id 关联）。空检索文本或缺 text_id、corpus_id/collection 不一致均报错。"""
    rows: list[dict] = []
    collection: str | None = None
    for i, chunk in enumerate(chunks):
        text = retrieval_text(chunk)
        if not text:
            raise ValueError(f"{corpus_id}: 第 {i} 块检索文本为空")
        tid = str(chunk.get("text_id") or "")
        if not tid:
            raise ValueError(f"{corpus_id}: 第 {i} 块缺 text_id")
        content = tokenize(text, userdict=userdict)
        vector_id = make_vector_id(tid, model)
        row = sparse_row(chunk, content, corpus_id=corpus_id, vector_id=vector_id)
        coll = row["collection"]
        if collection is None:
            collection = coll
        elif coll != collection:
            raise ValueError(f"第 {i} 块 collection={coll} ≠ {collection}")
        rows.append(row)
    return rows


def _record(recipe, cid, layer, group, rows, text_sha):
    return {
        "corpus_id": cid, "layer": layer, "group": group,
        "index_id": recipe.index_id, "collection": rows[0]["collection"],
        "n_rows": len(rows), "text_sha256": text_sha,
        "tokenizer_version": recipe.sparse["tokenizer_version"],
        "userdict_sha256": recipe.sparse["userdict_sha256"],
    }


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _schema(conn):
    return set(conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"))


def _check_database(conn):
    """仅在临时副本上触发 SQLite 恢复及 FTS5 内部校验。"""
    if conn.execute("PRAGMA journal_mode").fetchone() != ("delete",):
        raise ValueError("只接受默认回滚日志模式")
    tables = patrol._sparse_tables(conn)
    with closing(sqlite3.connect(":memory:")) as template:
        for table in sorted(tables):
            template.execute(create_table_sql(table))
        if _schema(conn) != _schema(template):
            raise ValueError("稀疏表结构不符或含陌生对象")
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite 完整性检查失败")
    for table in sorted(tables):
        conn.execute(f"INSERT INTO {table}({table}) VALUES('integrity-check')")
    return tables


def _existing(conn, table, cid):
    return Counter(conn.execute(
        f"SELECT {', '.join(_ROW_COLUMNS)} FROM {sparse_table(table)} WHERE corpus_id = ?", (cid,)
    ))


def _resume_plan(conn, repo, recipe, docs, book, stage):
    registered = {}
    for item in read_jsonl(book):
        cid = item.get("corpus_id") if isinstance(item, dict) else None
        if cid not in docs or cid in registered:
            raise ValueError("稀疏账本篇号有误或重复")
        registered[cid] = item
    if book.exists() and not registered:
        raise ValueError("稀疏账本为空，先核实中断现场")

    tables = _check_database(conn)
    expected = {}
    plan = []
    for i, (cid, doc) in enumerate(docs.items()):
        chunks = load_chunks(repo / "vector" / doc["text_path"])
        rows = build_rows(chunks, corpus_id=cid, model=recipe.dense["model"],
                          userdict=repo / recipe.sparse["userdict"])
        record = _record(recipe, cid, doc["layer"], doc["group"], rows, doc["text_sha256"])
        expected[cid] = record
        table = sparse_table(record["collection"])
        saved = _existing(conn, table, cid) if table in tables else Counter()
        if saved and saved != Counter(_values(rows)):
            raise ValueError(f"{cid} 稀疏行不完整或内容不符，停止续跑")
        pending = None
        if cid in registered:
            if not saved or any(registered[cid].get(k) != v for k, v in record.items()):
                raise ValueError(f"{cid} 已登记稀疏版本或实物不符")
            action = "verified"
        elif saved:
            action = "ledger-only"
        else:
            action = "fill"
            pending = stage / f"{i}.json"
            pending.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        plan.append((action, record, pending))
    if tables - {r["collection"] for r in expected.values()}:
        raise ValueError("稀疏库有未知集合")
    issues = patrol.sparse_orphan_issues(conn, manifest_by_cid=expected, tables=tables)
    if issues:
        raise ValueError(f"{issues[0].corpus_id} {issues[0].detail}")
    return plan


def _fill(conn, record, pending):
    cid = record["corpus_id"]
    table = record["collection"]
    rows = json.loads(pending.read_text(encoding="utf-8"))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(create_table_sql(table))
        if _existing(conn, table, cid):
            raise ValueError(f"{cid} 写入前发现已有行")
        _insert_rows(conn, table, rows)
        if _existing(conn, table, cid) != Counter(_values(rows)):
            raise ValueError(f"{cid} 写入回读不符")


def _resume_sparse(repo: Path, recipe: IndexRecipe, *, apply: bool):
    def check_local():
        issues, docs = patrol.restore_local_issues(repo, recipe, after_sparse=False, sparse_in_progress=True)
        if issues:
            raise ValueError(f"{issues[0].corpus_id} {issues[0].detail}")
        return docs

    docs = check_local()
    db = repo / recipe.sparse["db"]
    journal = db.with_name(db.name + "-journal")
    book = sparse_manifest_path(recipe.index_id, repo=repo)

    def fingerprint():
        return {p: file_sha256(p) for p in (db, journal, book) if p.exists()}

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        before = fingerprint()
        if journal in before:
            # DELETE 模式首扇区。未同步前前 12 字节为零，同步后包含 SQLite 日志魔数。
            # 排除明显无关的同名文件。页校验与实际回滚仍由 SQLite 执行。
            with journal.open("rb") as stream:
                header = stream.read(28)
            sector = int.from_bytes(header[20:24], "big")
            if (not (header.startswith(bytes.fromhex("d9d505f920a163d7")) or header[:12] == bytes(12))
                    or not 512 <= sector <= 65536 or sector & (sector - 1)
                    or journal.stat().st_size < sector):
                raise ValueError("回滚日志无法识别，请先核实中断现场")
        for path in before:
            if path != book:
                copy = stage / path.name
                shutil.copyfile(path, copy)
                if file_sha256(copy) != before[path]:
                    raise ValueError("复制期间稀疏库或日志发生变化")
        with closing(sqlite3.connect(stage / db.name)) as conn:
            plan = _resume_plan(conn, repo, recipe, docs, book, stage)
        if (stage / journal.name).exists() and not any(action == "fill" for action, _, _ in plan):
            raise ValueError("未恢复的回滚日志且无缺篇，请先核实中断现场")
        client = QdrantHttp(repo=repo)
        client.health()
        if client.list_collection_names():
            raise ValueError("目标 Qdrant 已有集合，停止稀疏续跑")
        for action, record, _ in plan:
            print(f"  {action:12} {record['corpus_id']} rows={record['n_rows']}")
        if not apply:
            return

        if resolve_recipe(repo=repo).to_json() != recipe.to_json():
            raise ValueError("预检后索引配方或用户词典发生变化")
        if check_local() != docs or fingerprint() != before:
            raise ValueError("预检后装载现场发生变化")
        # 此处才允许 SQLite 在原库执行恢复。只补账时不写索引行。
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True, timeout=0)) as conn:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            for action, record, pending in plan:
                if action == "verified":
                    continue
                if pending is not None:
                    _fill(conn, record, pending)
                upsert_manifest(book, dict(record, updated_at=_now()))
        if journal.exists():
            raise ValueError("仍有回滚日志，请保留现场核查")
        print("[resume-sparse] 已完成，请运行 --after-sparse")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "稀疏 FTS5 灌库。范围互斥："
            "--all / --group / --new-only(new_one) / --corpus（corpus_id）。"
            "默认 dry-run（只出计划+计块，不写库）；--apply 写库 + 账本。"
        )
    )
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="全部已切片篇")
    scope.add_argument(
        "--group", metavar="GROUP", help="按 ingest 组，如 l1_anatomy、l5_literature"
    )
    scope.add_argument(
        "--new-only",
        action="store_true",
        help="增量（new_one）：尚未在 sparse_manifest.jsonl 登记的篇",
    )
    scope.add_argument("--corpus", metavar="ID", help="单篇 corpus_id")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只出计划（默认，不写库）")
    mode.add_argument("--apply", action="store_true", help="写 sparse.sqlite 并写账本")
    p.add_argument("--resume-sparse", action="store_true",
                   help="仅 --all 独占首次装载中断后使用，复核整库并只补缺篇或登记")
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        recipe = resolve_recipe(repo=repo)
        require_fts5()
        if not args.resume_sparse:
            verify_or_seal(recipe, repo=repo, apply=False)
    except IndexRecipeError as exc:
        print(f"[index] {exc}", file=sys.stderr)
        return 2
    print(recipe.summary())

    if args.resume_sparse:
        if not args.all:
            print("[usage] --resume-sparse 只允许 --all", file=sys.stderr)
            return 2
        try:
            _resume_sparse(repo, recipe, apply=args.apply)
        except (OSError, ValueError, TypeError, KeyError, StoreError, IndexRecipeError,
                sqlite3.Error, yaml.YAMLError) as exc:
            print(f"[resume-sparse] {exc}", file=sys.stderr)
            return 1
        return 0

    index_id = recipe.index_id
    try:
        done = registered_index_ids(sparse_manifest_path(index_id, repo=repo))
        scope = resolve_embed(
            all_docs=args.all,
            group=args.group,
            new_only=args.new_only,
            corpus=args.corpus,
            embed_ids=done,
            repo=repo,
        )
    except ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2

    print(format_plan(scope))
    apply = bool(args.apply)
    model = recipe.dense["model"]
    userdict = repo / recipe.sparse["userdict"]
    vector_root = repo / "vector"
    db_path = repo / recipe.sparse["db"]
    manifest_path = sparse_manifest_path(index_id, repo=repo)

    conn: sqlite3.Connection | None = None
    try:
        if apply:
            verify_or_seal(recipe, repo=repo, apply=True)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_path))

        def work(doc):
            try:
                path = vector_root / doc.text_rel
                text_sha = file_sha256(path) if apply else None
                chunks = load_chunks(path)
                n = len(chunks)
                if not apply:
                    return ("dry", doc.corpus_id, None, n, None)
                rows = build_rows(
                    chunks, corpus_id=doc.corpus_id, model=model, userdict=userdict
                )
                registry = rows[0]["collection"]
                assert conn is not None
                if file_sha256(path) != text_sha:
                    raise ValueError("分词期间切片发生变化，请重新运行 build_sparse")
                upsert_doc(conn, registry, rows)
                row = _record(recipe, doc.corpus_id, doc.layer, doc.group, rows, text_sha)
                row["updated_at"] = _now()
                return ("ok", doc.corpus_id, row, len(rows), None)
            except Exception as exc:  # noqa: BLE001 — CLI 汇总报错
                return ("fail", doc.corpus_id, None, 0, str(exc))

        produced = [work(doc) for doc in scope.to_process]
        ok = 0
        fail = 0
        for status, cid, row, n, err in produced:
            if status == "fail":
                print(f"  fail     {cid}  {err}", file=sys.stderr)
                fail += 1
                continue
            if status == "ok":
                upsert_manifest(manifest_path, row)
                print(
                    f"  wrote    {cid}  collection={row['collection']} rows={row['n_rows']}"
                )
            else:
                print(f"  dry-run  {cid}  chunks={n}")
            ok += 1
        print(f"[{'apply' if apply else 'dry-run'}] ok={ok} fail={fail}")
        return 1 if fail else 0
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
