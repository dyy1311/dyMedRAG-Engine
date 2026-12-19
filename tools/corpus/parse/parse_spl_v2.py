#!/usr/bin/env python3
"""parse_spl_v2.py — SPL v2 单文档解析（药品级 + section 级）。

设计要点：
  - 递归遍历全部 `<section>`，输出 section 结构 + 自身正文（不只抽 3 个 LOINC 段）；
  - 补 `entity_ids/entity_keys`、`effectiveTime`、`section_types`。

输出（由 batch_parse_spl.py 落盘）：
  - spl_drugs.jsonl：一药一行（document 级）
  - spl_sections.jsonl：一 section 一行（section 级）

字段 owner（字段契约）：
  - section_type/section_code/section_raw_title 来自 SPL XML 结构，属 corpus；
  - text 是 section 自身原料文本块，不含嵌套 section；
  - entity_* 是宿主确定性归一，不调用模型。
"""
from __future__ import annotations

import hashlib
import re

from tools.corpus.parse.spl_section_map import (
    SAFETY_TYPES,
    UNII_OID,
    localname,
    map_section,
    own_text,
    parse_xml,
    section_code,
    section_title,
)

SCHEMA_VERSION = 2
NON_CONTENT_TYPES = {"container", "administrative", "package_label"}

# 盐型后缀：保留原值 + 去尾变体；首词为成盐离子时不剥离（sodium chloride 等）
SALT_SUFFIXES = {
    "hydrochloride", "hydrobromide", "sodium", "potassium", "calcium", "magnesium",
    "mesylate", "maleate", "tartrate", "citrate", "succinate", "fumarate",
    "besylate", "tosylate", "acetate", "phosphate", "sulfate", "nitrate",
    "bromide", "chloride", "dihydrate", "monohydrate", "anhydrous",
    "oxide", "stearate", "palmitate",
}
SALT_WORDS = {"sodium", "potassium", "calcium", "magnesium", "lithium"}
_WS = re.compile(r"\s+")


def _set_id(root) -> str:
    for el in root.iter():
        if localname(el) == "id" and el.get("root"):
            return el.get("root") or ""
    return ""


def _drug_name(root) -> str:
    mp = root.find(".//{*}manufacturedProduct//{*}name")
    if mp is not None and mp.text and mp.text.strip():
        return _WS.sub(" ", mp.text).strip()
    title = root.findtext(".//{*}title")
    return _WS.sub(" ", title).strip() if title else ""


def _version_date(root) -> str:
    """effectiveTime/@value → YYYY-MM-DD；不完整/非法一律 unknown，不编造。"""
    el = root.find(".//{*}effectiveTime")
    raw = (el.get("value") or "") if el is not None else ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) >= 8:
        y, m, d = int(digits[:4]), int(digits[4:6]), int(digits[6:8])
        if 1 <= m <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{m:02d}-{d:02d}"
    return "unknown"


def _active_containers(root) -> list:
    """活性成分容器：PLR `activeIngredient` + 旧版 `ingredient[classCode^=ACTI]`。

    SPL 旧结构用 `<ingredient classCode="ACTIM">` 表示活性成分，
    `<ingredient classCode="IACT">` 是辅料，不能混入。
    """
    out = list(root.findall(".//{*}activeIngredient"))
    for ing in root.findall(".//{*}ingredient"):
        if str(ing.get("classCode", "")).startswith("ACTI"):
            out.append(ing)
    return out


def _substance(el):
    for tag in ("activeIngredientSubstance", "ingredientSubstance"):
        sub = el.find(f"./{{*}}{tag}")
        if sub is not None:
            return sub
    return None


def _first_code(el, oid: str) -> str:
    if el is None:
        return ""
    for code in el.findall(".//{*}code"):
        if code.get("codeSystem") == oid and code.get("code"):
            return code.get("code") or ""
    return ""


def _active_ingredients(root) -> list[dict]:
    """活性成分（盐型/物质名 + UNII）；PLR 与旧版 ingredient 结构都支持。"""
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for el in _active_containers(root):
        sub = _substance(el)
        name = sub.findtext("./{*}name") if sub is not None else ""
        name = _WS.sub(" ", name).strip() if name else ""
        unii = _first_code(sub, UNII_OID)
        if not name:
            name = el.findtext(".//{*}activeMoiety//{*}name") or el.findtext(".//{*}name")
            name = _WS.sub(" ", name).strip() if name else ""
        if not name:
            continue
        key = (name, unii)
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "unii": unii})
    return out


def _active_moieties(root) -> list[dict]:
    """活性部分（去盐/代谢母体）名称 + UNII；用于 entity_keys/entity_ids。"""
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for el in _active_containers(root):
        for am in el.findall(".//{*}activeMoiety"):
            name = am.findtext("./{*}name")
            name = _WS.sub(" ", name).strip() if name else ""
            if not name:
                continue
            unii = _first_code(am, UNII_OID)
            key = (name, unii)
            if key in seen:
                continue
            seen.add(key)
            out.append({"name": name, "unii": unii})
    return out


def _norm_key(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return _WS.sub(" ", s).strip()


def _salt_base(key: str) -> str:
    """去尾盐型；首词为成盐离子时不动（避免 sodium chloride → sodium）。"""
    parts = key.split()
    if len(parts) < 2 or parts[-1] not in SALT_SUFFIXES or parts[0] in SALT_WORDS:
        return ""
    return " ".join(parts[:-1])


def _entity_keys(drug_name: str, ingredients: list[dict],
                 moieties: list[dict] | None = None) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    names = [drug_name] + [i["name"] for i in ingredients] + [
        m["name"] for m in (moieties or [])
    ]
    for name in names:
        key = _norm_key(name)
        if not key:
            continue
        for candidate in (key, _salt_base(key)):
            if candidate and candidate not in seen:
                seen.add(candidate)
                keys.append(candidate)
    return keys


def _section_rows(root, set_id: str) -> list[dict]:
    """文档序递归遍历全部 section，生成稳定 section_path/ordinal/parent 关系。

    注意：lxml 的 `root.iter()` 会为同一节点产生不同 Python proxy，不能用 id()
    做父子索引；这里用递归 + 每个父级共享的 sibling counter，兼容 <component>
    包裹层。
    """
    rows: list[dict] = []
    ordinal = 0

    def walk(container, parent_path: tuple[int, ...], parent_id: str | None,
             parent_type: str | None, counter: dict) -> None:
        nonlocal ordinal
        for child in container:
            if localname(child) != "section":
                walk(child, parent_path, parent_id, parent_type, counter)
                continue

            counter["n"] += 1
            ordinal += 1
            path = parent_path + (counter["n"],)
            path_text = ".".join(str(x) for x in path)
            section_id = f"L2-SPL-{set_id}:{path_text}"

            code = section_code(child)
            title = section_title(child)
            has_child = any(localname(x) == "section" for x in child.iterdescendants())
            text = own_text(child)
            mapped = map_section(code, title, parent_type)

            if mapped in ("administrative", "package_label"):
                section_type = mapped
                content_type = mapped
            elif mapped == "container":
                section_type, content_type = "container", "container"
            elif mapped:
                section_type = mapped
                content_type = "container" if (not text and has_child) else "body"
            elif not text and has_child:
                section_type, content_type = "container", "container"
            else:
                section_type, content_type = "other", "body"

            is_content = content_type == "body" and bool(text)
            is_safety = section_type in SAFETY_TYPES and is_content
            inherit = section_type if section_type != "container" else parent_type

            rows.append({
                "section_id": section_id,
                "section_path": path_text,
                "corpus_id": f"L2-SPL-{set_id}",
                "set_id": set_id,
                "section_type": section_type,
                "section_raw_title": title,
                "section_code": code,
                "parent_section_id": parent_id,
                "ordinal": ordinal,
                "text": text,
                "text_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "char_count": len(text),
                "is_safety": is_safety,
                "content_type": content_type,
                "is_content": is_content,
                "schema_version": SCHEMA_VERSION,
            })
            walk(child, path, section_id, inherit, {"n": 0})

    walk(root, (), None, None, {"n": 0})
    return rows


def parse_spl_meta(xml_bytes: bytes) -> dict:
    """第一遍选版用的轻量解析：只取 set_id；非法 XML/无 setId 返回空。"""
    try:
        root = parse_xml(xml_bytes)
    except Exception:
        return {}
    set_id = _set_id(root)
    return {"set_id": set_id} if set_id else {}


def parse_spl_v2(xml_bytes: bytes) -> tuple[dict, list[dict]]:
    """解析单份 SPL，返回 (药品级 dict, section 列表)；非法 XML 返回 ({}, [])。"""
    try:
        root = parse_xml(xml_bytes)
    except Exception:
        return {}, []
    set_id = _set_id(root)
    if not set_id:
        return {}, []

    version_date = _version_date(root)
    year = int(version_date[:4]) if version_date != "unknown" else None
    ingredients = _active_ingredients(root)
    moieties = _active_moieties(root)
    unii = list(dict.fromkeys(
        [i["unii"] for i in ingredients if i["unii"]]
        + [m["unii"] for m in moieties if m["unii"]]
    ))
    drug_name = _drug_name(root)

    sections = _section_rows(root, set_id)
    section_types = sorted({
        s["section_type"] for s in sections
        if s["is_content"] and s["section_type"] not in NON_CONTENT_TYPES
    })
    safety_types = sorted({s["section_type"] for s in sections if s["is_safety"]})

    drug = {
        "corpus_id": f"L2-SPL-{set_id}",
        "set_id": set_id,
        "drug_name": drug_name,
        "entity_ids": {"unii": unii, "rxcui": [], "mesh": []},
        "entity_keys": _entity_keys(drug_name, ingredients, moieties),
        "active_ingredients": ingredients,
        "brand_names": [],
        "section_types": section_types,
        "safety_section_types": safety_types,
        "version_date": version_date,
        "year": year,
        "year_status": "known" if year is not None else "unknown",
        "source_zip": "",
        "schema_version": SCHEMA_VERSION,
    }
    return drug, sections
