"""索引版本：稠密库 + 稀疏库绑定成一份可复算 recipe。

配置分层（C-7）：
- rag_config.index：版本名、两库引擎、嵌入槽名、分词器、用户词典补丁、融合
- runtime.providers / contracts：model、dim、distance、normalize
改任一项须换 index.id；已封印的 recipe.json 指纹对不上则拒绝写入。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path
from typing import Any

import yaml

from tools.vector.embed import EmbedError, _slot

_ROOT = Path(__file__).resolve().parents[2]
INDEX_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# l2 归一 ↔ 余弦；其它组合直接失败，不换算
_DISTANCE_OK = {("l2", "cosine")}


class IndexRecipeError(RuntimeError):
    """索引版本缺失、越界或与已封印 recipe 冲突。"""


def require_fts5() -> None:
    """在运行命令的解释器上验证实际建表能力，不打开目标库。"""
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE VIRTUAL TABLE probe USING fts5(content)")
    except sqlite3.Error as exc:
        raise IndexRecipeError(
            f"{sys.executable} 无法创建 SQLite FTS5 表，请检查此 Python 的 SQLite 支持和权限: {exc}"
        ) from exc


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fingerprint(body: dict) -> str:
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def physical_collection(index_id: str, registry_name: str) -> str:
    """Qdrant 物理名 = 版本前缀 + registry 名，两版本可并存。"""
    if not INDEX_ID_RE.fullmatch(index_id):
        raise IndexRecipeError(f"index.id 非法: {index_id!r}")
    if not registry_name:
        raise IndexRecipeError("collection 名为空")
    return f"{index_id}__{registry_name}"


def recipe_dir(index_id: str, *, repo: Path | None = None) -> Path:
    return (repo or _ROOT) / "vector" / "index" / index_id


def recipe_path(index_id: str, *, repo: Path | None = None) -> Path:
    return recipe_dir(index_id, repo=repo) / "recipe.json"


def qdrant_manifest_path(index_id: str, *, repo: Path | None = None) -> Path:
    return recipe_dir(index_id, repo=repo) / "qdrant_manifest.jsonl"


def sparse_db_rel(index_id: str) -> str:
    return f"vector/index/{index_id}/sparse.sqlite"


# FTS5 表名 = registry 名（小写字母开头 + 字母/数字/下划线）。防 SQL 注入。
SPARSE_TABLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def sparse_table(registry: str) -> str:
    """registry 名 → FTS5 表名（原样返回，只做合法性校验）。"""
    if not SPARSE_TABLE_RE.fullmatch(registry):
        raise IndexRecipeError(f"非法 registry 表名: {registry!r}")
    return registry


def sparse_manifest_path(index_id: str, *, repo: Path | None = None) -> Path:
    """vector/index/{index_id}/sparse_manifest.jsonl。"""
    return recipe_dir(index_id, repo=repo) / "sparse_manifest.jsonl"


@dataclass(frozen=True)
class IndexRecipe:
    index_id: str
    fingerprint: str
    dense: dict[str, Any]
    sparse: dict[str, Any]
    fusion: dict[str, Any]

    def to_json(self) -> dict[str, Any]:
        return {
            "index_id": self.index_id,
            "fingerprint": self.fingerprint,
            "dense": dict(self.dense),
            "sparse": dict(self.sparse),
            "fusion": dict(self.fusion),
        }

    def summary(self) -> str:
        d, s, f = self.dense, self.sparse, self.fusion
        return (
            f"[index] id={self.index_id} fingerprint={self.fingerprint[:12]}\n"
            f"  dense  {d['store']}  slot={d['embedding_slot']} "
            f"model={d['model']} dim={d['dim']} distance={d['distance']}\n"
            f"  sparse {s['store']}  tokenizer={s['tokenizer']}@{s['tokenizer_version']} "
            f"userdict={s['userdict']} sha256={s['userdict_sha256'][:12]}\n"
            f"  fusion {f['method']} k={f['k']}"
        )


def resolve(*, repo: Path | None = None, slot: str | None = None) -> IndexRecipe:
    """现配置 + 现用户词典 → 完整 recipe。不写盘。"""
    repo = repo or _ROOT
    rag = yaml.safe_load((repo / "rag_config.yaml").read_text(encoding="utf-8"))
    runtime = yaml.safe_load((repo / "runtime_config.yaml").read_text(encoding="utf-8"))
    spec = rag.get("index")
    if not isinstance(spec, dict):
        raise IndexRecipeError("rag_config.index 缺失")
    index_id = str(spec.get("id") or "")
    if not INDEX_ID_RE.fullmatch(index_id):
        raise IndexRecipeError(f"rag_config.index.id 非法: {index_id!r}")

    dense_cfg = spec.get("dense") or {}
    sparse_cfg = spec.get("sparse") or {}
    fusion_cfg = spec.get("fusion") or {}
    embedding_slot = str(dense_cfg.get("embedding_slot") or "")
    if slot and slot != embedding_slot:
        raise IndexRecipeError(f"--slot {slot!r} ≠ index.dense.embedding_slot={embedding_slot!r}")
    if not embedding_slot:
        raise IndexRecipeError("index.dense.embedding_slot 为空")

    try:
        emb = _slot(embedding_slot, repo=repo, require_endpoint=False)
    except (EmbedError, KeyError, TypeError, ValueError) as exc:
        raise IndexRecipeError(f"嵌入槽 {embedding_slot} 配置错误: {exc}") from exc
    contracts = (runtime.get("runtime") or {}).get("contracts") or {}
    dim = int(contracts["embedding_dim"])
    if int(emb["dim"]) != dim:
        raise IndexRecipeError(f"槽 dim={emb['dim']} ≠ contracts.embedding_dim={dim}")
    normalize = str(contracts.get("embedding_normalize") or "")
    distance = str(contracts.get("embedding_distance") or "")
    if (normalize, distance) not in _DISTANCE_OK:
        raise IndexRecipeError(
            f"normalize={normalize!r} 与 distance={distance!r} 不配对（允许 {_DISTANCE_OK}）"
        )

    tokenizer = str(sparse_cfg.get("tokenizer") or "")
    if tokenizer != "jieba":
        raise IndexRecipeError(f"v1 分词器只登记 jieba，收到 {tokenizer!r}")
    try:
        tok_ver = pkg_version("jieba")
    except PackageNotFoundError as exc:
        raise IndexRecipeError("agent 环境未装 jieba") from exc

    if "dictionary" in sparse_cfg:
        raise IndexRecipeError(
            "index.sparse.dictionary 已废止，改用 userdict（jieba 用户词典补丁，不是词表本体）"
        )
    userdict_rel = str(sparse_cfg.get("userdict") or "")
    userdict_path = repo / userdict_rel
    if not userdict_rel or not userdict_path.is_file():
        raise IndexRecipeError(f"jieba 用户词典不存在: {userdict_rel}")

    fusion_method = str(fusion_cfg.get("method") or "")
    if fusion_method != "rrf":
        raise IndexRecipeError(f"v1 融合只登记 rrf，收到 {fusion_method!r}")
    try:
        fusion_k = int(fusion_cfg["k"])
    except (KeyError, TypeError, ValueError) as exc:
        raise IndexRecipeError("index.fusion.k 必须是整数") from exc

    dense = {
        "store": str(dense_cfg.get("store") or ""),
        "embedding_slot": embedding_slot,
        "model": emb["model"],
        "dim": dim,
        "normalize": normalize,
        "distance": distance,
    }
    sparse = {
        "store": str(sparse_cfg.get("store") or ""),
        "tokenizer": tokenizer,
        "tokenizer_version": tok_ver,
        "userdict": userdict_rel,
        "userdict_sha256": _sha256_file(userdict_path),
        "db": sparse_db_rel(index_id),
    }
    fusion = {"method": fusion_method, "k": fusion_k}
    if dense["store"] != "qdrant":
        raise IndexRecipeError(f"v1 稠密库只登记 qdrant，收到 {dense['store']!r}")
    if sparse["store"] != "sqlite_fts5":
        raise IndexRecipeError(f"v1 稀疏库只登记 sqlite_fts5，收到 {sparse['store']!r}")

    body = {"index_id": index_id, "dense": dense, "sparse": sparse, "fusion": fusion}
    return IndexRecipe(
        index_id=index_id,
        fingerprint=_fingerprint(body),
        dense=dense,
        sparse=sparse,
        fusion=fusion,
    )


def verify_or_seal(recipe: IndexRecipe, *, repo: Path | None, apply: bool) -> None:
    """已有 recipe.json 则核指纹；apply 且尚无文件则封印。"""
    path = recipe_path(recipe.index_id, repo=repo)
    if path.is_file():
        sealed = json.loads(path.read_text(encoding="utf-8"))
        old = sealed.get("fingerprint")
        if old != recipe.fingerprint:
            raise IndexRecipeError(
                f"index.id={recipe.index_id} 已封印 fingerprint={old}，"
                f"现配置为 {recipe.fingerprint}。"
                "改嵌入/距离/维数/分词器/用户词典必须换 rag_config.index.id，禁止混写"
            )
        return
    if not apply:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(recipe.to_json(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="打印现行索引 recipe（不写盘）")
    p.parse_args(argv)
    try:
        recipe = resolve()
    except IndexRecipeError as exc:
        print(f"[index] {exc}", file=__import__("sys").stderr)
        return 1
    print(recipe.summary())
    sealed = recipe_path(recipe.index_id)
    print(f"  recipe {sealed}  {'已封印' if sealed.is_file() else '尚未封印'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
