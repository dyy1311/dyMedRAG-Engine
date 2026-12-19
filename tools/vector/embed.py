"""B1 稠密嵌入：DashScope 多模态 HTTP（不 import 厂商 SDK）。

对齐用户给出的调用：
  base = https://maas.qianwenaiapi.com/compatible-mode/v1
  model = qwen3-vl-embedding
  input = [{"text": ...}]   # SDK 形态；HTTP 落在 input.contents
密钥只读 DASHSCOPE_API_KEY_FOR_MEDIRAG（进程环境或仓库根 .env）。
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
import yaml

_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_PATH = _ROOT / "runtime_config.yaml"
# DashScope 多模态嵌入路径（接在 base_url 后）
ENDPOINT_PATH = "/services/embeddings/multimodal-embedding/multimodal-embedding"
# qwen3-vl-embedding 单请求 contents 上限
CONTENTS_MAX = 20


class EmbedError(RuntimeError):
    """嵌入槽缺失或调用失败。"""


# vector_id 命名空间：uuid5(NAMESPACE_URL, "medirag:vector_id")
VECTOR_NS = uuid.uuid5(uuid.NAMESPACE_URL, "medirag:vector_id")


def make_vector_id(text_id: str, embedding_model: str) -> str:
    """UUIDv5(ns, text_id + embedding_model)。换模型即新 ID。"""
    if not text_id or not embedding_model:
        raise EmbedError("text_id / embedding_model 为空")
    return str(uuid.uuid5(VECTOR_NS, f"{text_id}{embedding_model}"))


def _runtime(repo: Path | None = None) -> dict[str, Any]:
    path = RUNTIME_PATH if repo is None else repo / "runtime_config.yaml"
    if not path.is_file():
        raise EmbedError(f"缺少配置文件: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("runtime"), dict):
        raise EmbedError("runtime_config.yaml 缺 runtime")
    return data["runtime"]


def _contracts(repo: Path | None = None) -> dict[str, Any]:
    spec = _runtime(repo).get("contracts") or {}
    if not isinstance(spec, dict):
        raise EmbedError("runtime.contracts 必须是映射")
    return spec


def _env(name: str, *, repo: Path | None = None) -> str:
    """读 .env（不落盘密钥）；进程环境优先。与 tools.chunk.qa.llm._env 同口径。"""
    if os.environ.get(name):
        return str(os.environ[name])
    env_path = (repo or _ROOT) / ".env"
    if not env_path.exists():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip().strip('"').strip("'")
    return ""


def _slot(
    slot: str = "embedding", *, repo: Path | None = None, require_endpoint: bool = True,
) -> dict[str, Any]:
    """仅离线解析索引配方时可省略服务地址，生成向量仍须完整配置。"""
    runtime = _runtime(repo)
    providers = runtime.get("providers") or {}
    conf = providers.get(slot)
    if not isinstance(conf, dict):
        raise EmbedError(f"runtime_config 缺少能力槽: {slot}")
    model = str(conf.get("model") or "")
    base_url = str(conf.get("base_url") or "")
    if not model.strip():
        raise EmbedError(f"能力槽 {slot} 缺 model")
    if require_endpoint and not base_url.strip():
        raise EmbedError(f"能力槽 {slot} 缺 base_url")
    dim = int(conf["dim"])
    want = int(runtime["contracts"]["embedding_dim"])
    if dim != want:
        raise EmbedError(f"槽 dim={dim} 与 contracts.embedding_dim={want} 不一致")
    return {
        "model": model,
        "dim": dim,
        "base_url": base_url.rstrip("/"),
        "api_key_env": str(conf.get("api_key_env") or ""),
    }


def _maybe_l2(vec: list[float], mode: str) -> list[float]:
    if mode != "l2":
        return vec
    n2 = math.sqrt(sum(x * x for x in vec))
    if n2 == 0:
        raise EmbedError("零向量无法 L2 归一")
    return [x / n2 for x in vec]


def _parse_embeddings(payload: dict, n_in: int, dim: int) -> list[list[float]]:
    if payload.get("code"):
        raise EmbedError(f"{payload.get('code')}: {payload.get('message')}")
    output = payload.get("output") or {}
    rows = output.get("embeddings")
    if not isinstance(rows, list) or len(rows) != n_in:
        raise EmbedError(f"返回条数 {0 if not isinstance(rows, list) else len(rows)} ≠ 输入 {n_in}")
    by_index: dict[int, list[float]] = {}
    for row in rows:
        idx = int(row["index"])
        vec = list(row["embedding"])
        if len(vec) != dim:
            raise EmbedError(f"返回维数 {len(vec)} ≠ 配置 {dim}")
        by_index[idx] = [float(x) for x in vec]
    missing = [i for i in range(n_in) if i not in by_index]
    if missing:
        raise EmbedError(f"缺少 index={missing}")
    return [by_index[i] for i in range(n_in)]


def _post_batch(
    texts: list[str],
    *,
    slot_conf: dict[str, Any],
    api_key: str,
    timeout: int,
    retries: int,
    dim: int,
) -> list[list[float]]:
    url = f"{slot_conf['base_url']}{ENDPOINT_PATH}"
    body = {
        "model": slot_conf["model"],
        "input": {"contents": [{"text": t} for t in texts]},
        "parameters": {"dimension": dim},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last: Exception | None = None
    for _ in range(retries + 1):
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=timeout)
            if resp.status_code != 200:
                last = EmbedError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                continue
            return _parse_embeddings(resp.json(), len(texts), dim)
        except (requests.RequestException, OSError, KeyError, ValueError, TypeError) as exc:
            last = exc
    raise EmbedError(f"嵌入调用失败：{last}")


def embed_texts(
    texts: list[str], *, slot: str = "embedding", workers: int = 1, repo: Path | None = None
) -> list[list[float]]:
    """文本批 → 向量批。顺序一致；维数固定。

    workers > 1 时按 HTTP 批（≤ CONTENTS_MAX）线程池并发。并发只改变耗时：
    结果按输入批顺序归并，与串行完全一致。HTTP 调用无共享可变状态。
    """
    if not texts:
        raise EmbedError("texts 为空")
    if any(not isinstance(t, str) or t == "" for t in texts):
        raise EmbedError("texts 含空串或非字符串")
    conf = _slot(slot, repo=repo)
    api_key = _env(conf["api_key_env"], repo=repo)
    if not api_key:
        raise EmbedError(f"缺少 {conf['api_key_env']}（环境或 .env）")
    contracts = _contracts(repo=repo)
    dim = int(conf["dim"])
    timeout = int(contracts.get("timeout_sec") or 30)
    retries = int(contracts.get("max_retries") or 0)
    batch_cap = min(CONTENTS_MAX, int(contracts.get("max_batch_size") or CONTENTS_MAX))
    if batch_cap < 1:
        raise EmbedError("max_batch_size 非法")
    norm = str(contracts.get("embedding_normalize") or "l2")
    batches = [texts[i : i + batch_cap] for i in range(0, len(texts), batch_cap)]

    def work(chunk: list[str]) -> list[list[float]]:
        vecs = _post_batch(
            chunk,
            slot_conf=conf,
            api_key=api_key,
            timeout=timeout,
            retries=retries,
            dim=dim,
        )
        return [_maybe_l2(v, norm) for v in vecs]

    n_workers = max(1, workers)
    if n_workers > 1 and len(batches) > 1:
        with ThreadPoolExecutor(max_workers=min(n_workers, len(batches))) as pool:
            parts = list(pool.map(work, batches))
    else:
        parts = [work(chunk) for chunk in batches]
    out: list[list[float]] = []
    for part in parts:
        out.extend(part)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="B1 嵌入冒烟（不写盘）")
    parser.add_argument("--text", action="append", required=True, help="待嵌入文本，可重复")
    parser.add_argument("--slot", default="embedding")
    args = parser.parse_args(argv)
    try:
        vecs = embed_texts(args.text, slot=args.slot)
    except EmbedError as exc:
        print(f"embed 失败: {exc}", file=sys.stderr)
        return 1
    for i, vec in enumerate(vecs):
        n2 = math.sqrt(sum(x * x for x in vec))
        preview = ", ".join(f"{x:.6f}" for x in vec[:8])
        print(f"[{i}] dim={len(vec)} l2={n2:.6f} head=[{preview}, ...]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
