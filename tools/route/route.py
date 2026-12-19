"""按 intent 组 N4 collection 名单，再套覆写插口。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence


class RouteError(ValueError):
    """非法 intent、覆写冲突或 collection 不可进 N4。CLI 映射退出码 2。"""


INTENTS = frozenset({"medical", "non_medical"})


@dataclass(frozen=True)
class RoutePlan:
    collections: list[str]
    fetch_safety: bool
    build_chain: bool


def _entries(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    spectra = [str(x) for x in (cfg.get("spectra") or [])]
    out: list[dict[str, Any]] = []
    for row in cfg["l1"]:
        item = dict(row)
        item["layer"] = "L1"
        out.append(item)
    for key, layer in (("l2", "L2"), ("l3", "L3"), ("l4", "L4")):
        item = dict(cfg[key])
        item["layer"] = layer
        out.append(item)
    for key, layer in (("l5", "L5"), ("l6", "L6")):
        block = cfg[key]
        pattern = str(block["pattern"])
        for disease in spectra:
            out.append({
                "name": pattern.format(disease=disease),
                "subject": disease,
                "route_policy": block["route_policy"],
                "status": block["status"],
                "layer": layer,
                "disease": disease,
            })
    return out


def _by_name(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(e["name"]): e for e in _entries(cfg)}


def bundle_collections(rag: dict[str, Any], corpus: dict[str, Any]) -> dict[str, Any]:
    """给 route / n4_collection_names 用的 collections 块，谱名单来自 corpus。"""
    cfg = dict(rag["collections"])
    cfg["spectra"] = list(corpus["disease_spectra"])
    return cfg


def n4_collection_names(cfg: dict[str, Any]) -> list[str]:
    """retrieve.collections 合法值：active 且可进 N4，不含 L2/L3/reserved。"""
    names: list[str] = []
    for e in _entries(cfg):
        if e["layer"] in {"L2", "L3"}:
            continue
        if str(e.get("status") or "") != "active":
            continue
        names.append(str(e["name"]))
    return names


def _stable_order(cfg: dict[str, Any]) -> list[str]:
    l1_core: list[str] = []
    l1_hit: list[str] = []
    l4: list[str] = []
    l5: list[str] = []
    l6: list[str] = []
    for e in _entries(cfg):
        name = str(e["name"])
        policy = e["route_policy"]
        layer = e["layer"]
        if policy == "always_core" and layer == "L1":
            l1_core.append(name)
        elif policy == "hit" and layer == "L1":
            l1_hit.append(name)
        elif layer == "L4":
            l4.append(name)
        elif layer == "L5":
            l5.append(name)
        elif layer == "L6":
            l6.append(name)
    return l1_core + l1_hit + l4 + l5 + l6


def _sort_names(names: Iterable[str], cfg: dict[str, Any]) -> list[str]:
    order = {n: i for i, n in enumerate(_stable_order(cfg))}
    unique: list[str] = []
    seen: set[str] = set()
    for name in names:
        if name not in seen:
            unique.append(name)
            seen.add(name)
    return sorted(unique, key=lambda n: order.get(n, 10_000))


def _default_medical(
    cfg: dict[str, Any],
    existing: set[str],
    disease_keys: Sequence[str],
    hit_subjects: Sequence[str],
) -> list[str]:
    hit_set = set(hit_subjects)
    disease_set = set(disease_keys)
    l1_core: list[str] = []
    l1_hit: list[str] = []
    l4: list[str] = []
    l5: list[str] = []
    l6: list[str] = []
    for e in _entries(cfg):
        name = str(e["name"])
        if e["status"] != "active" or name not in existing:
            continue
        policy = e["route_policy"]
        layer = e["layer"]
        if policy == "always_core" and layer == "L1":
            l1_core.append(name)
        elif policy == "hit" and layer == "L1" and e.get("subject") in hit_set:
            l1_hit.append(name)
        elif policy == "always_core" and layer == "L4":
            l4.append(name)
        elif policy == "disease" and e.get("disease") in disease_set:
            if layer == "L5":
                l5.append(name)
            elif layer == "L6":
                l6.append(name)
    return l1_core + l1_hit + l4 + l5 + l6


def _validate_name(name: str, cfg: dict[str, Any], existing: set[str]) -> None:
    table = _by_name(cfg)
    if name not in table:
        raise RouteError(f"未知 collection: {name}")
    layer = table[name]["layer"]
    if layer in {"L2", "L3"}:
        raise RouteError(f"{name} 不进 N4")
    if name not in existing:
        raise RouteError(f"collection 无表: {name}")


def _apply_overrides(
    base: list[str],
    cfg: dict[str, Any],
    existing: set[str],
    include: Sequence[str],
    exclude: Sequence[str],
    only: Sequence[str] | None,
) -> list[str]:
    include_l = [str(x) for x in include]
    exclude_l = [str(x) for x in exclude]
    if only is not None and (include_l or exclude_l):
        raise RouteError("--only 与 --include/--exclude 互斥")
    if set(include_l) & set(exclude_l):
        raise RouteError("--include 与 --exclude 不得含同一名字")
    if only is not None:
        only_l = [str(x) for x in only]
        if not only_l:
            raise RouteError("--only 不能为空")
        for name in only_l:
            _validate_name(name, cfg, existing)
        return _sort_names(only_l, cfg)
    names = list(base)
    for name in include_l:
        _validate_name(name, cfg, existing)
        if name not in names:
            names.append(name)
    for name in exclude_l:
        _validate_name(name, cfg, existing)
        names = [n for n in names if n != name]
    return _sort_names(names, cfg)


def route(
    intent: str,
    *,
    disease_keys: list[str],
    hit_subjects: list[str],
    drug_keys: list[str],
    collections_cfg: dict,
    existing_tables: set[str],
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    only: list[str] | None = None,
) -> RoutePlan:
    """组 N4 名单。无 audience。"""
    if intent not in INTENTS:
        raise RouteError(f"非法 intent: {intent!r}")
    existing = set(existing_tables)
    if intent == "medical":
        base = _default_medical(
            collections_cfg, existing, disease_keys, hit_subjects
        )
        build_chain = True
    else:
        base = []
        build_chain = False
    collections = _apply_overrides(
        base, collections_cfg, existing, include, exclude, only
    )
    return RoutePlan(
        collections=collections,
        fetch_safety=bool(drug_keys),
        build_chain=build_chain,
    )
