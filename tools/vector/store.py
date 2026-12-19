"""稠密向量库 HTTP adapter（Qdrant REST，不 import 厂商 SDK）。

读 runtime.providers.vector_store.url；业务代码只调本模块。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import requests
import yaml

from tools.vector.embed import RUNTIME_PATH

# 单次 upsert 点数；1024 维 JSON 约数 MB，本地 6333 足够
UPSERT_BATCH = 128
# 建 collection / 写点比嵌入 API 慢，单独超时
STORE_TIMEOUT = 120

INDEX_KEYWORD = (
    "record_type",
    "embedding_model",
    "index_id",
    "layer",
    "collection",
    "subject",
    "source_type",
    "reference_role",
    "license",
    "license_status",
    "corpus_id",
)
INDEX_INTEGER = ("year",)
INDEX_SCHEMA = dict.fromkeys(INDEX_KEYWORD, "keyword") | dict.fromkeys(INDEX_INTEGER, "integer")


class StoreError(RuntimeError):
    """向量库槽缺失或调用失败。"""


def _runtime(repo: Path | None = None) -> dict[str, Any]:
    path = RUNTIME_PATH if repo is None else repo / "runtime_config.yaml"
    if not path.is_file():
        raise StoreError(f"缺少配置文件: {path}")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def store_url(*, repo: Path | None = None) -> str:
    """指定仓库的账本必须与该仓库的稠密库配对。缺配置时禁止回退。"""
    providers = (_runtime(repo).get("runtime") or {}).get("providers") or {}
    conf = providers.get("vector_store")
    if not isinstance(conf, dict):
        raise StoreError("runtime_config 缺少能力槽: vector_store")
    url = str(conf.get("url") or "").strip().rstrip("/")
    if not url:
        raise StoreError("vector_store.url 为空")
    return url


def embedding_dim() -> int:
    contracts = (_runtime().get("runtime") or {}).get("contracts") or {}
    try:
        return int(contracts["embedding_dim"])
    except (KeyError, TypeError, ValueError) as exc:
        raise StoreError("runtime.contracts.embedding_dim 缺失或非法") from exc


class QdrantHttp:
    """Qdrant REST。Session 复用连接。"""

    def __init__(
        self, base_url: str | None = None, timeout: int = STORE_TIMEOUT, *, repo: Path | None = None
    ):
        self.base = (base_url or store_url(repo=repo)).rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def _url(self, path: str) -> str:
        return f"{self.base}{path}"

    def _check(self, resp: requests.Response, *, allow: tuple[int, ...] = ()) -> dict:
        if resp.status_code in allow:
            try:
                return resp.json() if resp.content else {}
            except ValueError:
                return {}
        if resp.status_code >= 400:
            raise StoreError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise StoreError(f"响应非 JSON: {resp.text[:200]}") from exc
        if payload.get("status") not in ("ok", "acknowledged", None) and "error" in payload:
            raise StoreError(str(payload.get("error") or payload)[:300])
        return payload

    def list_collection_names(self) -> list[str]:
        resp = self.session.get(self._url("/collections"), timeout=self.timeout)
        payload = self._check(resp)
        result = payload.get("result")
        rows = result.get("collections") if isinstance(result, dict) else None
        if not isinstance(rows, list) or any(
            not isinstance(r, dict) or not isinstance(r.get("name"), str) or not r["name"].strip()
            for r in rows
        ):
            raise StoreError("Qdrant 未返回有效的 collections 列表")
        return [r["name"] for r in rows]

    def health(self) -> None:
        try:
            resp = self.session.get(self._url("/readyz"), timeout=5)
        except (requests.RequestException, OSError) as exc:
            raise StoreError(
                f"Qdrant 未就绪 {self.base}（{exc}）。"
                "在 Linux 端先起服务，监听 runtime.providers.vector_store.url"
            ) from exc
        if resp.status_code != 200:
            raise StoreError(f"Qdrant readyz HTTP {resp.status_code}: {resp.text[:200]}")

    def collection_info(self, name: str) -> dict | None:
        resp = self.session.get(self._url(f"/collections/{name}"), timeout=self.timeout)
        if resp.status_code == 404:
            return None
        payload = self._check(resp)
        return payload.get("result") or payload

    def ensure_collection(self, name: str, dim: int) -> None:
        """有则核维数；无则按 Cosine + dim 新建。不建空库以外的 collection。"""
        info = self.collection_info(name)
        if info is not None:
            cfg = info.get("config") or {}
            params = cfg.get("params") or {}
            vectors = params.get("vectors") or {}
            size = vectors.get("size")
            distance = vectors.get("distance")
            if size != dim or str(distance).lower() != "cosine":
                raise StoreError(
                    f"collection {name} 已存在但 size/distance="
                    f"{size}/{distance}，期望 {dim}/Cosine"
                )
            return
        body = {"vectors": {"size": dim, "distance": "Cosine"}}
        resp = self.session.put(
            self._url(f"/collections/{name}"), json=body, timeout=self.timeout
        )
        self._check(resp)
        self.ensure_payload_indexes(name)

    @staticmethod
    def missing_payload_indexes(info: dict) -> set[str]:
        schema = info.get("payload_schema")
        if not isinstance(schema, dict):
            raise StoreError("集合缺少 payload_schema")
        for field, kind in INDEX_SCHEMA.items():
            if field in schema and (not isinstance(schema[field], dict)
                                    or schema[field].get("data_type") != kind):
                raise StoreError(f"集合字段索引类型不符: {field}")
        return INDEX_SCHEMA.keys() - schema.keys()

    def ensure_payload_indexes(self, name: str, *, fields: set[str] | None = None) -> None:
        for field, kind in INDEX_SCHEMA.items():
            if fields is None or field in fields:
                self._put_index(name, field, kind)

    def _put_index(self, name: str, field: str, schema: str) -> None:
        body = {"field_name": field, "field_schema": schema}
        resp = self.session.put(
            self._url(f"/collections/{name}/index"), json=body, timeout=self.timeout
        )
        # 已有索引：409 或 error 文案含 already / exists
        if resp.status_code in (200, 409):
            return
        text = (resp.text or "").lower()
        if resp.status_code == 400 and ("already" in text or "exists" in text):
            return
        self._check(resp)

    def upsert(self, name: str, points: list[dict]) -> None:
        if not points:
            return
        body = {"points": points}
        resp = self.session.put(
            self._url(f"/collections/{name}/points"),
            params={"wait": "true"},
            json=body,
            timeout=self.timeout,
        )
        self._check(resp)

    def count(self, name: str, payload_filter: dict | None = None) -> int:
        body: dict[str, Any] = {"exact": True}
        if payload_filter:
            body["filter"] = payload_filter
        resp = self.session.post(
            self._url(f"/collections/{name}/points/count"),
            json=body,
            timeout=self.timeout,
        )
        payload = self._check(resp)
        result = payload.get("result") or {}
        return int(result.get("count") or 0)

    def search(
        self,
        name: str,
        vector: list[float],
        *,
        limit: int,
        payload_filter: dict | None = None,
        with_payload: bool = True,
    ) -> list[dict]:
        """只读近邻（retrieval 收口）。业务侧传入 registry 对应的物理名。"""
        body: dict[str, Any] = {
            "vector": vector,
            "limit": limit,
            "with_payload": with_payload,
            "with_vector": False,
        }
        if payload_filter:
            body["filter"] = payload_filter
        resp = self.session.post(
            self._url(f"/collections/{name}/points/search"),
            json=body,
            timeout=self.timeout,
        )
        payload = self._check(resp)
        result = payload.get("result")
        if not isinstance(result, list):
            raise StoreError(f"search 响应无 result 列表: {name}")
        return result

    def delete_filter(self, name: str, payload_filter: dict) -> None:
        """按 payload 过滤删除点。归档、按篇清点和显式单篇换版使用。"""
        body = {"filter": payload_filter}
        resp = self.session.post(
            self._url(f"/collections/{name}/points/delete"),
            params={"wait": "true"},
            json=body,
            timeout=self.timeout,
        )
        self._check(resp)

    def scroll(
        self,
        name: str,
        *,
        payload_filter: dict | None = None,
        with_payload: bool = True,
        with_vector: bool = False,
        batch: int = 256,
    ):
        """按页滚动点。with_vector=True 才带向量，quick 巡检不要开。"""
        offset: Any = None
        while True:
            body: dict[str, Any] = {
                "limit": batch,
                "with_payload": with_payload,
                "with_vector": with_vector,
            }
            if payload_filter:
                body["filter"] = payload_filter
            if offset is not None:
                body["offset"] = offset
            resp = self.session.post(
                self._url(f"/collections/{name}/points/scroll"),
                json=body,
                timeout=self.timeout,
            )
            payload = self._check(resp)
            result = payload.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("points"), list):
                raise StoreError(f"scroll 响应缺少 points 列表: {name}")
            points = result["points"]
            next_offset = result.get("next_page_offset")
            if next_offset is not None and (not points or next_offset == offset):
                raise StoreError(f"scroll 分页未向前推进: {name}")
            yield from points
            if next_offset is None:
                return
            offset = next_offset
