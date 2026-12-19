"""从最终态 JSONL 构建可移除的定位表。查询只读，失败回原始文件。"""
from __future__ import annotations

import argparse
import errno
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NamedTuple

from tools.vector.scope import read_jsonl

INDEX = Path("vector/index/v1/lookup.sqlite")
MANIFEST = Path("vector/manifest.jsonl")


def _stamp(stat: os.stat_result) -> str:
    return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"


def _source_stat(path: Path) -> os.stat_result:
    # Windows 上路径 stat 与句柄 fstat 的 ctime 可能不同。与 _read 统一使用句柄。
    if os.name == "nt":
        with path.open("rb") as stream:
            return os.fstat(stream.fileno())
    return path.stat()


def _lines(path: Path):
    with path.open("rb") as stream:
        pos = 0
        for raw in stream:
            if raw.strip():
                yield json.loads(raw), pos, len(raw)
            pos += len(raw)


class _Source(NamedTuple):
    path: Path
    stamp: str
    count: int | None = None


def _sources(repo: Path) -> dict[tuple[str, str], _Source]:
    from tools.retrieval.l2 import A4_REL

    sources = {}

    def register(kind, cid, path, count=None):
        stat = _source_stat(path)
        if not stat.st_size or (kind, cid) in sources:
            raise ValueError(f"空文件或重复源 {kind} {cid}")
        sources[kind, cid] = _Source(path, _stamp(stat), count)

    manifest = repo / MANIFEST
    register("manifest", "", manifest)
    docs = read_jsonl(manifest)
    if not docs:
        raise ValueError("定位清单为空")
    for doc in docs:
        for kind, count in (("text", "n_chunks"), ("unit", "n_units")):
            register(kind, doc["corpus_id"], repo / "vector" / doc[kind + "_path"], doc.get(count))
    drugs = repo / A4_REL
    if drugs.is_file():
        register("drug", "", drugs)
    return sources


def _current(repo: Path, sources: dict) -> bool:
    if not (repo / INDEX).is_file():
        return False
    try:
        with closing(_connect(repo)) as db:
            saved = {(k, c): v for k, c, v in db.execute("SELECT kind,cid,stamp FROM source")}
            if saved != {key: src.stamp for key, src in sources.items()}:
                return False
            if ("drug", "") in sources:
                db.execute("SELECT kind,key,pos,n FROM drug LIMIT 1")
                db.execute("SELECT kind,key,expected FROM cardinality LIMIT 1")
            return db.execute("SELECT id,cid,pos,n FROM loc LIMIT 1").fetchone() is not None
    except sqlite3.DatabaseError:
        return False


def _populate(db: sqlite3.Connection, sources: dict) -> None:
    db.executescript("""
        CREATE TABLE source(kind TEXT, cid TEXT, stamp TEXT, PRIMARY KEY(kind,cid)) WITHOUT ROWID;
        CREATE TABLE loc(kind TEXT, id TEXT, cid TEXT, pos INTEGER, n INTEGER,
                         PRIMARY KEY(kind,id)) WITHOUT ROWID;
    """)
    for (kind, cid), src in sources.items():
        db.execute("INSERT INTO source VALUES(?,?,?)", (kind, cid, src.stamp))
        if kind not in ("text", "unit"):
            continue
        count = 0
        for row, pos, n in _lines(src.path):
            key = row.get(kind + "_id")
            if not key or row.get("corpus_id") != cid:
                raise ValueError(f"{src.path} 偏移 {pos} 缺 ID 或篇号不符")
            try:
                db.execute("INSERT INTO loc VALUES(?,?,?,?,?)", (kind, key, cid, pos, n))
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"重复 {kind}_id={key}") from exc
            count += 1
        if not count or (src.count is not None and count != src.count):
            raise ValueError(f"{kind} {cid} 行数不符")
    if ("drug", "") in sources:
        drugs = sources["drug", ""].path
        db.execute("""CREATE TABLE drug(kind TEXT, key TEXT, pos INTEGER, n INTEGER,
                    PRIMARY KEY(kind,key,pos)) WITHOUT ROWID""")
        for row, pos, n in _lines(drugs):
            keys = {str(k).strip().casefold() for k in (row.get("entity_keys") or [])}
            db.executemany("INSERT INTO drug VALUES('alias',?,?,?)", ((k, pos, n) for k in keys))
            db.execute("INSERT INTO drug VALUES('id',?,?,?)", (row["set_id"], pos, n))
        # 独立计数使单行缺失不能把同名多版本静默降为唯一命中。
        db.execute("""CREATE TABLE cardinality(kind TEXT, key TEXT, expected INTEGER,
                    PRIMARY KEY(kind,key)) WITHOUT ROWID""")
        db.execute("INSERT INTO cardinality SELECT kind,key,count(*) FROM drug GROUP BY kind,key")


def _publish(repo: Path, sources: dict, stop: threading.Event | None = None) -> Path:
    target = repo / INDEX
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".lookup-", delete=False) as f:
        temp = Path(f.name)
    try:
        with closing(sqlite3.connect(temp)) as db, db:
            if stop is not None:
                db.set_progress_handler(stop.is_set, 1000)
            _populate(db, sources)
        if _sources(repo) != sources:
            raise ValueError("构建期间源文件变更")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def _lock_file(repo: Path):
    directory = (repo / INDEX).parent
    directory.mkdir(parents=True, exist_ok=True)
    # 锁放在稳定的独立文件上。锁住会被原子替换的 SQLite 本身无法排他。
    return (directory / ".lookup-lock").open("a+b")


def _acquire(lock, *, wait: bool) -> bool:
    """锁随文件句柄关闭释放。手动重建等待，后台遇忙让出。"""
    if os.name == "nt":
        import msvcrt

        # 固定首字节，允许锁范围超过文件末尾。LK_LOCK 自带有限重试，不等同于阻塞锁。
        lock.seek(0)
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError as exc:
                if exc.errno != errno.EACCES:
                    raise
                if not wait:
                    return False
                time.sleep(0.1)

    import fcntl

    try:
        fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        if wait:
            raise
        return False


def build(repo: Path) -> Path:
    """手动强制构建。与后台维护串行，失败保留上一版。"""
    with _lock_file(repo) as lock:
        _acquire(lock, wait=True)
        return _publish(repo, _sources(repo))


def refresh(repo: Path, *, stop: threading.Event | None = None, quiet: float = 0) -> bool:
    """仅当版本失配且赢得构建锁时发布。其他进程正在维护时直接返回。"""
    sources = _sources(repo)
    if _current(repo, sources):
        return False
    if stop is not None and stop.wait(quiet):
        return False
    with _lock_file(repo) as lock:
        if not _acquire(lock, wait=False):
            return False
        if sources != _sources(repo) or _current(repo, sources):
            return False
        _publish(repo, sources, stop)
        return True


@contextmanager
def maintenance(repo: Path, interval: float):
    """宿主生命周期内巡检。启动即查，热更新等一个间隔复核，查询路径不启动线程。"""
    if not interval:
        yield
        return
    stop = threading.Event()
    logger = logging.getLogger(__name__)

    def watch():
        quiet = 0
        last_error = None
        while not stop.is_set():
            try:
                if refresh(repo, stop=stop, quiet=quiet):
                    logger.info("定位库已更新 %s", INDEX)
                last_error = None
            except Exception as exc:
                # 后台维护不能打断服务。只记类别，不输出 JSONL 内容，持续失败时去重。
                error = type(exc).__name__
                if not stop.is_set() and error != last_error:
                    logger.warning("定位库自动维护失败（%s），保留旧库，稍后重试", error)
                last_error = error
            quiet = interval
            stop.wait(interval)

    worker = threading.Thread(target=watch, name="lookup-maintenance", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()


def _connect(repo: Path) -> sqlite3.Connection:
    return sqlite3.connect((repo / INDEX).resolve().as_uri() + "?mode=ro", uri=True)


def _version(db, kind: str, cid: str = "") -> str:
    row = db.execute("SELECT stamp FROM source WHERE kind=? AND cid=?", (kind, cid)).fetchone()
    if not row:
        raise ValueError("定位表缺来源")
    return row[0]


def _read(path: Path, stamp: str, pos: int, n: int) -> dict:
    with path.open("rb") as f:
        if _stamp(os.fstat(f.fileno())) != stamp or pos < 0 or n <= 0:
            raise ValueError("定位表已过期")
        f.seek(pos)
        row = json.loads(f.read(n))
        if not isinstance(row, dict) or _stamp(os.fstat(f.fileno())) != stamp:
            raise ValueError("源记录变化")
        return row


def selected(repo: Path, docs: dict, text_ids: list[str], *, ancestors: bool = False):
    """整批校验通过才交付。路径来自原始 manifest，SQLite 只提供定位信息。"""
    if not (repo / INDEX).is_file():
        return None
    texts, units = {}, {}
    try:
        with closing(_connect(repo)) as db:
            if _version(db, "manifest") != _stamp(_source_stat(repo / MANIFEST)):
                return None

            def get(kind, key):
                loc = db.execute("SELECT cid,pos,n FROM loc WHERE kind=? AND id=?",
                                 (kind, key)).fetchone()
                if not loc:
                    raise ValueError("缺定位")
                cid, pos, n = loc
                path = repo / "vector" / docs[cid][kind + "_path"]
                row = _read(path, _version(db, kind, cid), pos, n)
                if row.get(kind + "_id") != key or row.get("corpus_id") != cid:
                    raise ValueError("定位与原始行不符")
                return row

            for tid in dict.fromkeys(text_ids):
                row = texts[tid] = get("text", tid)
                if ancestors:
                    for uid in [*(row.get("ancestor_unit_ids") or []), row["unit_id"]]:
                        if uid not in units:
                            units[uid] = get("unit", uid)
                        if units[uid]["corpus_id"] != row["corpus_id"]:
                            return None
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError, OverflowError):
        return None
    return texts, units


def drug_lookup(repo: Path, source: Path, kind: str, key: str | None = None):
    """空结果是有效的未命中，None 表示索引不可用。按原文件顺序保留多版本。"""
    if not (repo / INDEX).is_file():
        return None
    try:
        with closing(_connect(repo)) as db:
            stamp = _version(db, "drug")
            if _stamp(_source_stat(source)) != stamp:
                return None
            if key is None:
                return {r[0] for r in db.execute("SELECT key FROM cardinality WHERE kind='alias'")}
            count = db.execute("SELECT expected FROM cardinality WHERE kind=? AND key=?",
                               (kind, key)).fetchone()
            rows = []
            for pos, n in db.execute("SELECT pos,n FROM drug WHERE kind=? AND key=? ORDER BY pos",
                                     (kind, key)):
                row = _read(source, stamp, pos, n)
                if kind == "id":
                    if row.get("set_id") != key:
                        return None
                elif key not in {str(k).strip().casefold() for k in row["entity_keys"]}:
                    return None
                rows.append(row)
            return rows if len(rows) == (count[0] if count else 0) else None
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError, OverflowError):
        return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    print(build(Path(__file__).resolve().parents[2]))
