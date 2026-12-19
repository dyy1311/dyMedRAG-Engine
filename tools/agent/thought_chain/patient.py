"""校验 demo 个体槽并折成 descriptors。值不进出网 JSON 键。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml

from tools.agent.thought_chain.config import ThoughtChainError, lang_text, load_patient_schema
from tools.agent.thought_chain.i18n import t
from tools.retrieval.config import load_rag, terms_paths
from tools.retrieval.terms import load_glossaries
from tools.route.detect import detect_disease_keys_aligned

ROOT = Path(__file__).resolve().parents[3]

# file=本阶段 demos YAML。session/registered 后置 agent，本阶段调用即报错。
PatientSource = Literal["file", "session", "registered"]
PATIENT_SOURCES = ("file", "session", "registered")


def load_demo(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ThoughtChainError(f"demo 不是映射: {path}")
    return data


def _known_keys(schema: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for group, fields in (schema.get("patient") or {}).items():
        keys.add(group)
        keys.update(str(x) for x in fields)
    keys.update((schema.get("trackers") or {}))
    return keys


def _tracker_bits(patient: dict[str, Any], group: str, keys: list[str]) -> list[str]:
    payload = patient.get(group) or {}
    if not isinstance(payload, dict):
        return []
    bits: list[str] = []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            bits.append(value.strip())
    return bits


def tracker_spectrum_text(patient: dict[str, Any], schema: dict[str, Any]) -> str:
    """专科追踪的谱文本。只读档案里配置的位置，不看本轮问句。"""
    if "tracker_spectrum_from" not in schema:
        raise ThoughtChainError("patient_config.yaml 缺 tracker_spectrum_from")
    sources = schema["tracker_spectrum_from"]
    if not isinstance(sources, list) or not sources:
        raise ThoughtChainError("tracker_spectrum_from 不能空")
    groups = schema["patient"]
    parts: list[str] = []
    for raw in sources:
        name = str(raw).strip()
        if "." in name:
            group, _, key = name.partition(".")
            if group not in groups or not isinstance(groups[group], list):
                raise ThoughtChainError(f"tracker_spectrum_from 不是档案字段 {name}")
            fields = groups[group]
            if key not in {str(item) for item in fields}:
                raise ThoughtChainError(f"tracker_spectrum_from 不是档案字段 {name}")
            parts.extend(_tracker_bits(patient, group, [key]))
            continue
        if name not in groups or not isinstance(groups[name], list):
            raise ThoughtChainError(f"tracker_spectrum_from 不是档案组 {name}")
        fields = groups[name]
        parts.extend(_tracker_bits(patient, name, [str(item) for item in fields]))
    return " ".join(parts)


def open_trackers(
    patient: dict[str, Any],
    *,
    schema: dict[str, Any],
    disease_keys: list[str],
) -> dict[str, Any]:
    """常开的追踪始终留下，值可以是空列表。专科追踪只在谱相交时留下。"""
    opened: dict[str, Any] = {}
    have = set(disease_keys)
    incoming = patient.get("trackers") or {}
    if not isinstance(incoming, dict):
        raise ThoughtChainError("trackers 必须是映射")
    specs = schema["trackers"]
    if not isinstance(specs, dict):
        raise ThoughtChainError("patient_config.trackers 必须是映射")
    for name, spec in specs.items():
        if not isinstance(spec, dict) or "open" not in spec:
            raise ThoughtChainError(f"trackers.{name} 缺 open")
        mode = spec["open"]
        if mode == "always":
            if "spectra" in spec:
                raise ThoughtChainError(f"trackers.{name} 常开，不写 spectra")
        elif mode == "spectrum":
            spectra = spec["spectra"] if "spectra" in spec else None
            if not isinstance(spectra, list) or not spectra:
                raise ThoughtChainError(f"trackers.{name} 缺 spectra")
            if not (have & {str(item) for item in spectra}):
                continue
        else:
            raise ThoughtChainError(f"trackers.{name}.open 必须是 always|spectrum")
        opened[str(name)] = incoming[name] if name in incoming else []
    return opened


def _opened_trackers(
    patient: dict[str, Any],
    schema: dict[str, Any],
    disease_aliases: dict[str, Any],
    gloss: Any,
) -> dict[str, Any]:
    keys = detect_disease_keys_aligned(
        tracker_spectrum_text(patient, schema), disease_aliases, gloss
    )
    return open_trackers(patient, schema=schema, disease_keys=keys)


def opened_tracker_names(patient: dict[str, Any], *, repo: Path | None = None) -> list[str]:
    """当前档案会留下哪些追踪槽。顺序跟 patient_config.trackers。"""
    repo = repo or ROOT
    schema = load_patient_schema(repo=repo)
    text = tracker_spectrum_text(patient, schema)
    keys: list[str] = []
    if text:
        rag = load_rag(repo)
        gloss = load_glossaries(terms_paths(repo, rag))
        keys = detect_disease_keys_aligned(text, rag["route_disease_aliases"], gloss)
    return list(open_trackers(patient, schema=schema, disease_keys=keys))


def validate_patient(patient: dict[str, Any], *, schema: dict[str, Any]) -> None:
    allowed = _known_keys(schema)
    for group, payload in patient.items():
        if group == "trackers":
            for name in (payload or {}):
                if name not in (schema.get("trackers") or {}):
                    raise ThoughtChainError(f"未知追踪槽 {name}")
            continue
        if group not in (schema.get("patient") or {}):
            raise ThoughtChainError(f"未知个体组 {group}")
        fields = set(schema["patient"][group])
        for key in (payload or {}):
            if key not in fields:
                raise ThoughtChainError(f"未知个体槽 {group}.{key}")
            if key not in allowed:
                raise ThoughtChainError(f"未知个体槽 {key}")


def empty_patient(*, schema: dict[str, Any]) -> dict[str, Any]:
    """无状态内存个体槽：全空，供问诊或 query 事实写入。"""
    out: dict[str, Any] = {}
    for group, keys in (schema.get("patient") or {}).items():
        out[str(group)] = {str(k): None for k in keys}
    out["trackers"] = {}
    return out


def load_patient_source(
    source: str,
    path: Path | None,
    *,
    query: str,
    repo: Path | None = None,
    lang: str = "zh",
) -> tuple[dict[str, Any], str, list[str]]:
    """个体槽入口。本阶段只实现 file；session/registered 后置 agent。"""
    kind = str(source or "file").strip()
    if kind not in PATIENT_SOURCES:
        raise ThoughtChainError(f"个体槽来源须是 {'|'.join(PATIENT_SOURCES)}")
    if kind in {"session", "registered"}:
        raise ThoughtChainError("session/registered 后置 agent 阶段")
    return prepare_patient(path, query=query, repo=repo, lang=lang)


def _fmt_log(items: Any, lang: str) -> str:
    if not items:
        return ""
    if isinstance(items, str):
        return items
    parts = []
    for row in items:
        if not isinstance(row, dict):
            continue
        at = str(row.get("at") or "").strip()
        value = str(row.get("value") or "").strip()
        note = str(row.get("note") or "").strip()
        bit = " ".join(x for x in (at, value) if x)
        if note:
            wrapped = t(lang, "note_wrap", note=note)
            bit = f"{bit}{wrapped}" if bit else note
        if bit:
            parts.append(bit)
    return t(lang, "list_join").join(parts)


def _field_label(labels: dict[str, Any], key: str, lang: str) -> str:
    raw = labels.get(key)
    if raw is None:
        return key
    return lang_text(raw, lang, name=f"patient_config.field_labels.{key}")


def fold_descriptors(
    patient: dict[str, Any],
    *,
    schema: dict[str, Any],
    lang: str = "zh",
) -> str:
    """自然语言短句。不用英文字段名当 JSON 键。标签按回答语言。"""
    labels = schema.get("field_labels") or {}
    bits: list[str] = []
    pe = patient.get("pe") or {}
    height = pe.get("height_cm")
    weight = pe.get("weight_kg")
    if height and weight:
        try:
            h = float(height) / 100.0
            w = float(weight)
            if h > 0:
                bmi = w / (h * h)
                bits.append(t(lang, "bmi", height=height, weight=weight, bmi=bmi))
        except (TypeError, ValueError):
            pass
    sep = t(lang, "kv_sep")
    for group in ("identity", "pe", "history", "current"):
        payload = patient.get(group) or {}
        for key, raw in payload.items():
            if group == "pe" and key in {"height_cm", "weight_kg"}:
                continue
            if raw in (None, "", []):
                continue
            prefix = _field_label(labels, key, lang) + sep
            value = str(raw)
            bits.append(value if value.startswith(prefix) else prefix + value)
    inv = patient.get("investigations") or {}
    for key, raw in inv.items():
        text = _fmt_log(raw, lang)
        if not text:
            continue
        bits.append(f"{_field_label(labels, key, lang)}{sep}{text}")
    for key, raw in (patient.get("trackers") or {}).items():
        text = _fmt_log(raw, lang)
        if not text:
            continue
        bits.append(f"{_field_label(labels, key, lang)}{sep}{text}")
    # 只在两个字段之间复用已有句号，保留末尾和正文中的标点。
    joiner = t(lang, "desc_join")
    for index in range(len(bits) - 1):
        bits[index] = bits[index].removesuffix(joiner.rstrip())
    return joiner.join(bits)


def slots_to_patient(
    patient: dict[str, Any],
    *,
    query: str,
    repo: Path | None = None,
    lang: str = "zh",
) -> tuple[dict[str, Any], str, list[str]]:
    """内存里的个体槽。检索用的疾病谱仍从问句和已给诊断抽；追踪槽另按档案打开。"""
    repo = repo or ROOT
    schema = load_patient_schema(repo=repo)
    if not isinstance(patient, dict):
        raise ThoughtChainError("patient 必须是映射")
    return _project_patient(patient, schema, query=query, repo=repo, lang=lang)


def prepare_patient(
    path: Path | None,
    *,
    query: str,
    repo: Path | None = None,
    lang: str = "zh",
) -> tuple[dict[str, Any], str, list[str]]:
    repo = repo or ROOT
    schema = load_patient_schema(repo=repo)
    if path is None:
        return {}, "", []
    demo = load_demo(path)
    patient = demo.get("patient") or demo.get("slots") or {}
    if not isinstance(patient, dict):
        raise ThoughtChainError("demo 缺 patient")
    return _project_patient(patient, schema, query=query, repo=repo, lang=lang)


def _project_patient(
    patient: dict[str, Any],
    schema: dict[str, Any],
    *,
    query: str,
    repo: Path,
    lang: str,
) -> tuple[dict[str, Any], str, list[str]]:
    """文件和内存入口共用同一份校验、疾病谱、追踪与描述规则。"""
    validate_patient(patient, schema=schema)
    anchor = str((patient.get("current") or {}).get("diagnosis_anchor") or "")
    rag = load_rag(repo)
    disease_aliases = rag["route_disease_aliases"]
    gloss = load_glossaries(terms_paths(repo, rag))
    disease_keys = detect_disease_keys_aligned(
        f"{query} {anchor}".strip(), disease_aliases, gloss
    )
    patient = dict(patient)
    patient["trackers"] = _opened_trackers(patient, schema, disease_aliases, gloss)
    descriptors = fold_descriptors(patient, schema=schema, lang=lang)
    return patient, descriptors, disease_keys
