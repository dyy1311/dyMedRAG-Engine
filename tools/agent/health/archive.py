"""用户固定档案。密文在 data_root，密钥不出本模块的返回值。"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

import yaml
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tools.agent.health.archive_commit import (
    ArchiveCommittedError, ArchiveError, feedback_path, recover, replace_bytes, transaction,
)
from tools.agent.thought_chain.config import ThoughtChainError, load_patient_schema

# 8 种档案 × 普通/专业。空白档沿用原来的两个 user_id。注册后置。
DEMO_PROFILES: tuple[tuple[str, str | None], ...] = (
    ("blank", None),
    ("cad_angina", "cad_angina.yaml"),
    ("copd_dyspnea", "copd_dyspnea.yaml"),
    ("diabetes_glucose", "diabetes_glucose.yaml"),
    ("ed_pe", "ed_pe.yaml"),
    ("hf_edema", "hf_edema.yaml"),
    ("professional_sample", "professional_sample.yaml"),
    ("stroke", "stroke.yaml"),
)
_AUDIENCES = ("public", "professional")
_NONCE = 12
_TAG = 16
_GROUPS = ("identity", "pe", "history", "current", "investigations", "trackers")


def demo_user_id(profile: str, audience: str) -> str:
    """一种档案、一种受众，对应一个固定 user_id。"""
    if audience not in _AUDIENCES:
        raise ArchiveError("受众不合法")
    if profile not in {key for key, _seed in DEMO_PROFILES}:
        raise ArchiveError("还没有这种档案")
    if profile == "blank":
        return "demo_user_normal" if audience == "public" else "demo_user_professor"
    suffix = "normal" if audience == "public" else "professor"
    return f"demo_{profile}_{suffix}"


DEMO_USERS = {
    demo_user_id(profile, audience): audience
    for profile, _seed in DEMO_PROFILES
    for audience in _AUDIENCES
}


def profile_of(user_id: str) -> str:
    for profile, _seed in DEMO_PROFILES:
        for audience in _AUDIENCES:
            if demo_user_id(profile, audience) == user_id:
                return profile
    raise ArchiveError(f"还没有这个用户 {user_id}")


def ensure_demo_user(user_id: str, *, data_root: Path, repo: Path) -> None:
    """没有 health.json 时按档案种类写入密文。已有文件不覆盖。"""
    if user_id not in DEMO_USERS:
        raise ArchiveError(f"还没有这个用户 {user_id}")
    with hold_archive(user_id, data_root=data_root):
        path = _health_path(user_id, data_root)
        key = _ensure_key(user_id, data_root)
        if path.is_file():
            return
        seed_name = dict(DEMO_PROFILES)[profile_of(user_id)]
        plain = _seed_patient(repo / "demos" / seed_name) if seed_name else _empty_archive()
        _initialize(path, key, plain)


def _seed_patient(path: Path) -> dict[str, Any]:
    """开发样例可选。公开版首次使用调试身份时建立空档案。"""
    try:
        text = path.read_text(encoding="utf-8")
        loaded = yaml.safe_load(text)
    except FileNotFoundError:
        return _empty_archive()
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ArchiveError(f"无法读取演示档案 {path.name}") from exc
    if not isinstance(loaded, dict):
        raise ArchiveError(f"{path.name} 不是映射")
    patient = loaded.get("patient")
    if not isinstance(patient, dict):
        raise ArchiveError(f"{path.name} 缺 patient")
    return patient


# 同一进程、同一用户的档案读写共用这把锁。后一次要等前一次写完再读。
_ARCHIVE_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_ARCHIVE_LOCKS_GUARD = threading.Lock()
STALE_ARCHIVE = "档案已在别处更新，请重新载入"


def _file_lock(user_id: str, data_root: Path) -> threading.RLock:
    key = (str(data_root.resolve()), user_id)
    with _ARCHIVE_LOCKS_GUARD:
        lock = _ARCHIVE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ARCHIVE_LOCKS[key] = lock
        return lock


@contextmanager
def hold_archive(user_id: str, *, data_root: Path) -> Iterator[None]:
    """盖住这一次对 health.json 和日志的读改写。"""
    with _file_lock(user_id, data_root):
        recover(_health_path(user_id, data_root).parent)
        yield


def archive_has_text(plain: dict[str, Any]) -> bool:
    """时区只负责时间格式。非空个人事实和有效检查、追踪记录都可独立使用。"""
    for group in _GROUPS:
        payload = plain.get(group)
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            if group == "identity" and key == "timezone":
                continue
            if group in {"investigations", "trackers"}:
                if _log_text(value):
                    return True
            elif isinstance(value, str) and value.strip():
                return True
    return False


def open_archive(user_id: str, *, data_root: Path) -> dict[str, Any]:
    """读出明文。没有档案时建一份空的密文，并记住这把密钥。"""
    with hold_archive(user_id, data_root=data_root):
        return _open_unlocked(user_id, data_root)


def archive_revision(user_id: str, *, data_root: Path) -> str:
    """当前 health.json 密文字节的摘要。没有档案时先建成空档。"""
    with hold_archive(user_id, data_root=data_root):
        _open_unlocked(user_id, data_root)
        return _digest_unlocked(user_id, data_root)


def update_archive(
    user_id: str,
    *,
    data_root: Path,
    label: str,
    value: str,
    lang: str = "zh",
    dialog_id: str = "",
    source: str = "form",
) -> dict[str, Any]:
    """按当前语言的字段标签改一条。未知标签或类型不对则整次拒绝。"""
    return write_archive_fields(
        user_id,
        data_root=data_root,
        rows=[(label, value)],
        lang=lang,
        dialog_id=dialog_id,
        source=source,
    )


def write_archive_fields(
    user_id: str,
    *,
    data_root: Path,
    rows: list[tuple[str, str]],
    lang: str = "zh",
    dialog_id: str = "",
    source: str = "form",
    feedback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """一次改多条。任一条对不上，或时区缺失、认不出，则档案和日志都不写。"""
    if source not in {"form", "dialog"}:
        raise ArchiveError(f"source 必须是 form 或 dialog，得到 {source}")
    if not rows:
        raise ArchiveError("没有要写入的字段")
    classified: list[tuple[str, str, str, str, str]] = []
    for label, value in rows:
        if not isinstance(value, str):
            raise ArchiveError("档案字段的值必须是字符串")
        group, key, kind = _classify_label(label, lang)
        classified.append((label, value, group, key, kind))
    with hold_archive(user_id, data_root=data_root):
        plain = _open_unlocked(user_id, data_root)
        opened = set(_open_keys(_spectrum_patient(plain)))
        for label, value, group, key, kind in classified:
            if group == "trackers" and key not in opened:
                raise ArchiveError(f"{label} 未打开")
            if kind == "log" and not value.strip():
                raise ArchiveError(f"{label} 记录不能空")
        staged: list[tuple[str, str, str]] = []
        for label, value, group, key, kind in classified:
            if kind != "text":
                continue
            section = plain.setdefault(group, {})
            before = str(section.get(key) or "")
            section[key] = value
            staged.append((label, before, value))
        for label, value, group, key, kind in classified:
            if kind != "log":
                continue
            section = plain.setdefault(group, {})
            before = _display(plain, group, key)
            existing = section.get(key)
            if existing is None:
                records: list[Any] = []
            elif isinstance(existing, list):
                records = existing
            else:
                raise ArchiveError(f"{label} 不是记录")
            records.append({"at": "", "value": _stamped_record(value, plain), "note": ""})
            section[key] = records
            staged.append((label, before, value.strip()))
        _commit_changes(user_id, data_root, plain, staged, source, dialog_id, _identity_zone(plain), feedback)
        return plain


def clear_archive(user_id: str, *, data_root: Path, revision: str) -> dict[str, Any]:
    """清回空档案。摘要对不上则不写。密钥和会话目录保留。"""
    with hold_archive(user_id, data_root=data_root):
        current = _open_unlocked(user_id, data_root)
        _require_current(user_id, data_root, revision)
        plain = _empty_archive()
        _commit_changes(user_id, data_root, plain, [("整份档案", "", "")], "clear", "", _identity_zone(current))
        return plain


def load_archive_form(user_id: str, *, data_root: Path) -> dict[str, Any]:
    """档案页用的字符串表单、追踪槽，以及当前密文摘要。"""
    with hold_archive(user_id, data_root=data_root):
        plain = _open_unlocked(user_id, data_root)
        return _page_payload(user_id, data_root, plain)


def save_archive_form(
    user_id: str,
    *,
    data_root: Path,
    patient: Any,
    revision: str,
) -> dict[str, Any]:
    """整份校验后写一次。摘要对不上、未知字段或时区不对时，磁盘档案不变。"""
    parsed = _parse_form(patient)
    opened = _open_keys(_spectrum_patient(parsed))
    with hold_archive(user_id, data_root=data_root):
        old = _open_unlocked(user_id, data_root)
        _require_current(user_id, data_root, revision)
        new, changes = _apply_form(old, parsed, opened)
        if not changes:
            return _page_payload(user_id, data_root, old, opened)
        _check_plain(new)
        _commit_changes(user_id, data_root, new, changes, "form", "", _identity_zone(new))
        return _page_payload(user_id, data_root, new, opened)


def export_archive(user_id: str, *, data_root: Path, passphrase: str) -> dict[str, str]:
    """密文导出。口令只用来做完整性校验，不写入任何文件。"""
    with hold_archive(user_id, data_root=data_root):
        _open_unlocked(user_id, data_root)
        health_b64 = base64.b64encode(_health_path(user_id, data_root).read_bytes()).decode("ascii")
        log_file = _log_path(user_id, data_root)
        log_b64 = base64.b64encode(log_file.read_bytes() if log_file.is_file() else b"").decode("ascii")
    digest = hmac.new(
        passphrase.encode("utf-8"),
        (health_b64 + log_b64).encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return {"health": health_b64, "log": log_b64, "hmac": digest}


def import_archive(user_id: str, *, data_root: Path, bundle: dict[str, str], passphrase: str) -> None:
    """校验通过才覆盖密文。口令不对时本机文件字节不变。"""
    health_b64 = str(bundle.get("health") or "")
    log_b64 = str(bundle.get("log") or "")
    expected = hmac.new(
        passphrase.encode("utf-8"),
        (health_b64 + log_b64).encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, str(bundle.get("hmac") or "")):
        raise ArchiveError("导出文件完整性校验失败")
    try:
        health = base64.b64decode(health_b64, validate=True)
        log = base64.b64decode(log_b64, validate=True)
        # 旧式封包可在没有原密钥的机器上导入。先检查密文格式，不换钥。
        if len(health) <= _NONCE + _TAG or any(
            len(base64.b64decode(line, validate=True)) <= _NONCE + _TAG
            for line in log.splitlines() if line.strip()
        ):
            raise ArchiveError("导出文件打不开")
    except ValueError as exc:
        raise ArchiveError("导出文件打不开") from exc
    with hold_archive(user_id, data_root=data_root):
        path = _health_path(user_id, data_root)
        with transaction(path.parent, replace_log=True):
            replace_bytes(path, health)
            replace_bytes(_log_path(user_id, data_root), log)


def read_log(user_id: str, *, data_root: Path) -> list[dict[str, Any]]:
    """解开日志。供测试和宿主查看，不把密钥交出去。"""
    with hold_archive(user_id, data_root=data_root):
        key = _ensure_key(user_id, data_root)
        path = _log_path(user_id, data_root)
        if not path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in path.read_bytes().splitlines():
            if not line.strip():
                continue
            item = json.loads(_open_blob(base64.b64decode(line), key))
            if isinstance(item, dict):
                rows.append(item)
        return rows


def audience_for(user_id: str, data_root: Path) -> str:
    """演示用户看表。本地用户看他自己的 profile.json。"""
    if user_id in DEMO_USERS:
        return DEMO_USERS[user_id]
    if len(user_id) == 32 and all(ch in "0123456789abcdef" for ch in user_id):
        path = data_root / "users" / user_id / "profile.json"
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("audience") in _AUDIENCES:
                return str(loaded["audience"])
    raise ArchiveError(f"还没有这个用户 {user_id}")


@contextmanager
def _key_table(data_root: Path) -> Iterator[tuple[Path, list[dict[str, Any]]]]:
    """注册、删除和调试首次建档跨进程共享一张表。锁文件不随表的原子替换而改变。"""
    import fcntl

    path = data_root / "users" / "keys.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(".keys.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ArchiveError("keys.json 必须是对象数组")
        yield path, rows


def _ensure_key(user_id: str, data_root: Path) -> bytes:
    audience = audience_for(user_id, data_root)
    with _key_table(data_root) as (path, rows):
        for item in rows:
            if item.get("user_id") == user_id:
                if item.get("audience") != audience:
                    raise ArchiveError(f"{user_id} 的受众不对")
                key = base64.b64decode(str(item.get("key") or ""))
                if len(key) != 32:
                    raise ArchiveError("用户密钥必须是 32 字节")
                return key
        key = os.urandom(32)
        rows.append({
            "user_id": user_id,
            "audience": audience,
            "key": base64.b64encode(key).decode("ascii"),
        })
        try:
            replace_bytes(path, json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8"))
        except OSError as exc:
            raise ArchiveError("无法确认密钥表同步，档案尚未写入") from exc
        return key


def _empty_archive() -> dict[str, Any]:
    schema = load_patient_schema()
    plain: dict[str, Any] = {}
    for group in (schema.get("patient") or {}):
        plain[str(group)] = {}
    plain["trackers"] = {}
    for name in _GROUPS:
        plain.setdefault(name, {})
    plain["identity"]["timezone"] = _system_zone()
    return plain


def _system_zone() -> str:
    """本机 /etc/localtime 指向的 IANA 时区。认不出就失败。"""
    path = Path("/etc/localtime").resolve()
    parts = path.parts
    try:
        index = parts.index("zoneinfo")
    except ValueError as exc:
        raise ArchiveError("无法识别系统时区") from exc
    name = "/".join(parts[index + 1 :])
    if name.startswith("posix/"):
        name = name[len("posix/") :]
    return _require_zone(name)


def _stamped_record(text: str, plain: dict[str, Any]) -> str:
    """记录槽正文第一行是这份档案时区的当前时间。"""
    from tools.agent.clock import prefix_stamp

    return prefix_stamp(text, _require_zone(_identity_zone(plain)))


def _require_zone(timezone: str) -> str:
    zone = timezone.strip()
    if not zone:
        raise ArchiveError("档案缺少时区")
    try:
        ZoneInfo(zone)
    except Exception as exc:
        raise ArchiveError(f"无法识别时区 {zone}") from exc
    return zone


def _identity_zone(plain: dict[str, Any]) -> str:
    identity = plain.get("identity") or {}
    if not isinstance(identity, dict):
        return ""
    value = identity.get("timezone")
    return value.strip() if isinstance(value, str) else ""


def _log_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, list):
        return ""
    parts: list[str] = []
    for row in value:
        raw = row.get("value") if isinstance(row, dict) else row
        if isinstance(raw, str) and raw.strip():
            parts.append(raw.strip())
    return "\n".join(parts)


def _display(plain: dict[str, Any], group: str, key: str) -> str:
    payload = plain.get(group) or {}
    if not isinstance(payload, dict):
        return ""
    value = payload.get(key)
    if group in {"investigations", "trackers"}:
        return _log_text(value)
    if isinstance(value, str):
        return value.strip()
    return ""


def _form_of(plain: dict[str, Any]) -> dict[str, Any]:
    schema = load_patient_schema()
    form: dict[str, Any] = {}
    for group, fields in (schema.get("patient") or {}).items():
        cleaned: dict[str, str] = {}
        for key in fields:
            text = _display(plain, str(group), str(key))
            if text:
                cleaned[str(key)] = text
        if cleaned:
            form[str(group)] = cleaned
    cleaned_trackers: dict[str, str] = {}
    trackers = plain.get("trackers") or {}
    if isinstance(trackers, dict):
        for key in trackers:
            text = _display(plain, "trackers", str(key))
            if text:
                cleaned_trackers[str(key)] = text
    if cleaned_trackers:
        form["trackers"] = cleaned_trackers
    return form


def _spectrum_patient(source: dict[str, Any]) -> dict[str, Any]:
    """专科追踪只看已给诊断和 history 里的字符串。"""
    patient: dict[str, Any] = {}
    history = source.get("history")
    if isinstance(history, dict):
        cleaned = {
            str(key): value.strip()
            for key, value in history.items()
            if isinstance(value, str) and value.strip()
        }
        if cleaned:
            patient["history"] = cleaned
    current = source.get("current")
    if isinstance(current, dict):
        anchor = current.get("diagnosis_anchor")
        if isinstance(anchor, str) and anchor.strip():
            patient["current"] = {"diagnosis_anchor": anchor.strip()}
    return patient


def _open_keys(patient: dict[str, Any]) -> list[str]:
    from tools.agent.thought_chain.patient import opened_tracker_names

    try:
        return opened_tracker_names(patient)
    except ThoughtChainError as exc:
        raise ArchiveError(str(exc)) from exc


def _parse_form(raw: Any) -> dict[str, dict[str, str]]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ArchiveError("档案表单不合法")
    schema = load_patient_schema()
    groups = schema.get("patient") or {}
    if not isinstance(groups, dict):
        raise ArchiveError("patient_config.patient 必须是映射")
    trackers = schema.get("trackers") or {}
    if not isinstance(trackers, dict):
        raise ArchiveError("patient_config.trackers 必须是映射")
    unknown = set(raw) - set(groups) - {"trackers"}
    if unknown:
        raise ArchiveError("档案表单有未知段")
    parsed: dict[str, dict[str, str]] = {}
    for group, payload in raw.items():
        if not isinstance(payload, dict):
            raise ArchiveError("档案表单不合法")
        allowed = set(trackers) if group == "trackers" else {str(item) for item in groups[group]}
        extra = set(payload) - allowed
        if extra:
            raise ArchiveError("档案表单有未知字段")
        cleaned: dict[str, str] = {}
        for key, value in payload.items():
            if not isinstance(value, str):
                raise ArchiveError("档案字段的值必须是字符串")
            text = value.strip()
            if text:
                cleaned[str(key)] = text
        parsed[str(group)] = cleaned
    return parsed


def _zh_label(key: str) -> str:
    names = (load_patient_schema().get("field_labels") or {}).get(key)
    if not isinstance(names, dict):
        raise ArchiveError(f"没有这个档案字段 {key}")
    label = str(names.get("zh") or "").strip()
    if not label:
        raise ArchiveError(f"没有这个档案字段 {key}")
    return label


def _apply_form(
    old: dict[str, Any],
    parsed: dict[str, dict[str, str]],
    opened: list[str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    """没打开的追踪保持原值。显示文本没变的字段保持原结构。"""
    new = copy.deepcopy(old)
    for name in _GROUPS:
        if not isinstance(new.get(name), dict):
            new[name] = {}
    schema = load_patient_schema()
    changes: list[tuple[str, str, str]] = []
    opened_set = set(opened)
    for group, fields in (schema.get("patient") or {}).items():
        section = new[str(group)]
        submitted = parsed.get(str(group)) or {}
        for key in fields:
            name = str(key)
            before = _display(old, str(group), name)
            after = submitted.get(name, "")
            if before == after:
                continue
            if str(group) == "investigations":
                if after:
                    after = _stamped_record(after, new)
                    section[name] = [{"at": "", "value": after, "note": ""}]
                else:
                    section.pop(name, None)
            elif after:
                section[name] = after
            else:
                section.pop(name, None)
            changes.append((_zh_label(name), before, after))
    section = new["trackers"]
    submitted = parsed.get("trackers") or {}
    for key in (schema.get("trackers") or {}):
        name = str(key)
        if name not in opened_set:
            continue
        before = _display(old, "trackers", name)
        after = submitted.get(name, "")
        if before == after:
            continue
        if after:
            after = _stamped_record(after, new)
            section[name] = [{"at": "", "value": after, "note": ""}]
        else:
            section.pop(name, None)
        changes.append((_zh_label(name), before, after))
    return new, changes


def _check_plain(plain: dict[str, Any]) -> None:
    from tools.agent.thought_chain.patient import validate_patient

    schema = load_patient_schema()
    try:
        validate_patient(plain, schema=schema)
    except ThoughtChainError as exc:
        raise ArchiveError(str(exc)) from exc


def _label_key(label: str, lang: str) -> str:
    schema = load_patient_schema()
    labels = schema.get("field_labels") or {}
    found = ""
    for key, names in labels.items():
        if isinstance(names, dict) and str(names.get(lang) or "") == label:
            found = str(key)
            break
    if not found:
        raise ArchiveError(f"没有这个档案字段 {label}")
    return found


def _classify_label(label: str, lang: str) -> tuple[str, str, str]:
    """返回 group、key、kind。kind 是 text 或 log。追踪开没打开由写入时再看。"""
    key = _label_key(label, lang)
    schema = load_patient_schema()
    for group, fields in (schema.get("patient") or {}).items():
        if key in {str(item) for item in fields}:
            kind = "log" if str(group) == "investigations" else "text"
            return str(group), key, kind
    if key in (schema.get("trackers") or {}):
        return "trackers", key, "log"
    raise ArchiveError(f"没有这个档案字段 {label}")


def _text_value(plain: dict[str, Any], group: str, key: str) -> str:
    payload = plain.get(group) or {}
    if not isinstance(payload, dict):
        return ""
    raw = payload.get(key)
    return raw.strip() if isinstance(raw, str) else ""


def change_slots(plain: dict[str, Any], lang: str) -> list[dict[str, str]]:
    """变更链可提议的槽。顺序是身份、体格、既往、近期、检查，然后已打开的追踪。"""
    schema = load_patient_schema()
    labels = schema.get("field_labels") or {}
    patient = schema.get("patient") or {}
    opened = set(_open_keys(_spectrum_patient(plain)))
    order: list[tuple[str, str, str]] = []
    for group in ("identity", "pe", "history", "current", "investigations"):
        kind = "log" if group == "investigations" else "text"
        for key in patient.get(group) or []:
            order.append((group, str(key), kind))
    for key in schema.get("trackers") or {}:
        name = str(key)
        if name in opened:
            order.append(("trackers", name, "log"))
    rows: list[dict[str, str]] = []
    for group, key, kind in order:
        names = labels.get(key)
        if not isinstance(names, dict):
            raise ArchiveError(f"没有这个档案字段 {key}")
        label = str(names.get(lang) or "").strip()
        if not label:
            raise ArchiveError(f"没有这个档案字段 {key}")
        value = _display(plain, group, key) if kind == "log" else _text_value(plain, group, key)
        rows.append({"label": label, "group": group, "key": key, "kind": kind, "value": value})
    if not rows:
        raise ArchiveError("没有可回填的健康档案槽位")
    return rows


def _open_unlocked(user_id: str, data_root: Path) -> dict[str, Any]:
    key = _ensure_key(user_id, data_root)
    path = _health_path(user_id, data_root)
    if not path.is_file():
        plain = _empty_archive()
        _initialize(path, key, plain)
        return plain
    return _read_health(path, key)


def _digest_unlocked(user_id: str, data_root: Path) -> str:
    return hashlib.sha256(_health_path(user_id, data_root).read_bytes()).hexdigest()


def _require_current(user_id: str, data_root: Path, revision: str) -> None:
    if not isinstance(revision, str) or not revision.strip():
        raise ArchiveError("缺少档案摘要")
    if _digest_unlocked(user_id, data_root) != revision:
        raise ArchiveError(STALE_ARCHIVE)


def _page_payload(
    user_id: str, data_root: Path, plain: dict[str, Any], opened: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "patient": _form_of(plain),
        "keys": _open_keys(_spectrum_patient(plain)) if opened is None else opened,
        "revision": _digest_unlocked(user_id, data_root),
    }


def _health_path(user_id: str, data_root: Path) -> Path:
    return data_root / "users" / user_id / "health.json"


def _log_path(user_id: str, data_root: Path) -> Path:
    return data_root / "users" / user_id / "health_log.jsonl"


def _initialize(path: Path, key: bytes, plain: dict[str, Any]) -> None:
    try:
        with transaction(path.parent):
            _write_health(path, key, plain)
            (path.parent / "health_log.jsonl").touch()
    except ArchiveCommittedError as exc:
        # 此处只建了初始档案，调用方的勾选尚未提交。
        raise ArchiveError("无法确认初始档案同步，本次修改尚未写入") from exc


def _write_health(path: Path, key: bytes, plain: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(plain, ensure_ascii=False).encode("utf-8")
    replace_bytes(path, _seal(key, body))


def _read_health(path: Path, key: bytes) -> dict[str, Any]:
    loaded = json.loads(_open_blob(path.read_bytes(), key))
    if not isinstance(loaded, dict):
        raise ArchiveError("档案明文必须是对象")
    return loaded


def _log_line(key: bytes, row: dict[str, Any]) -> bytes:
    blob = _seal(key, json.dumps(row, ensure_ascii=False).encode("utf-8"))
    return base64.b64encode(blob) + b"\n"


def _append_log(path: Path, line: bytes) -> None:
    with path.open("ab") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())


def _commit_changes(
    user_id: str,
    data_root: Path,
    plain: dict[str, Any],
    changes: list[tuple[str, str, str]],
    source: str,
    dialog_id: str,
    timezone: str,
    feedback: dict[str, Any] | None = None,
) -> None:
    """先准备整批日志。普通修改只追加密文行，不重写旧日志。"""
    stamp = datetime.now(ZoneInfo(_require_zone(timezone))).strftime("%Y-%m-%d %H:%M")
    key = _ensure_key(user_id, data_root)
    lines = [
        _log_line(key, {
            "at": stamp,
            "source": source,
            "dialog_id": dialog_id,
            "label": label,
            "before": before,
            "after": after,
        })
        for label, before, after in changes
    ]
    path = _health_path(user_id, data_root)
    sid = feedback["session_id"] if feedback is not None else ""
    with transaction(path.parent, feedback_session=sid):
        _write_health(path, key, plain)
        for line in lines:
            _append_log(_log_path(user_id, data_root), line)
        if feedback is not None:
            receipt = {**feedback, "user_id": user_id, "dialog_id": int(dialog_id)}
            replace_bytes(feedback_path(path.parent, sid), _seal(key, json.dumps(receipt).encode()))


@contextmanager
def pending_feedback(user_id: str, session_id: str, *, data_root: Path) -> Iterator[dict[str, Any] | None]:
    """调用方成功记账后才清理。进程中断或调用方失败时保留提交凭据。"""
    path = feedback_path(_health_path(user_id, data_root).parent, session_id)
    if not path.exists():
        yield None
        return
    with hold_archive(user_id, data_root=data_root):
        if not path.exists():  # 未提交的事务已回滚
            yield None
            return
        try:
            receipt = json.loads(_open_blob(path.read_bytes(), _ensure_key(user_id, data_root)))
            if receipt["user_id"] != user_id or receipt["session_id"] != session_id:
                raise ValueError("凭据与会话不符")
        except Exception as exc:
            raise ArchiveError("档案补记凭据无法核对，请检查本机文件") from exc
        yield receipt
        try:
            path.unlink()
        except OSError as exc:
            raise ArchiveError("档案已写入，补记凭据清理失败，请重试") from exc


def discard_feedback(user_id: str, session_id: str, *, data_root: Path) -> None:
    """会话删除或原轮被明确回滚时，不能再向复用轮号的对话补记。"""
    with hold_archive(user_id, data_root=data_root):
        feedback_path(_health_path(user_id, data_root).parent, session_id).unlink(missing_ok=True)


def _seal(key: bytes, plain: bytes) -> bytes:
    nonce = os.urandom(_NONCE)
    return nonce + AESGCM(key).encrypt(nonce, plain, None)


def _open_blob(blob: bytes, key: bytes) -> bytes:
    if len(blob) <= _NONCE:
        raise ArchiveError("密文太短")
    return AESGCM(key).decrypt(blob[:_NONCE], blob[_NONCE:], None)


def drop_key(user_id: str, *, data_root: Path) -> None:
    """从密钥表去掉这一行。没有这一行也算完成。"""
    with _key_table(data_root) as (path, rows):
        kept = [row for row in rows if row.get("user_id") != user_id]
        if len(kept) != len(rows):
            replace_bytes(path, json.dumps(kept, ensure_ascii=False, indent=2).encode("utf-8"))


def replace_plain(user_id: str, *, data_root: Path, plain: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """用这个用户自己的密钥覆盖档案和变更记录。"""
    if not isinstance(plain, dict) or not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ArchiveError("导出文件打不开")
    _check_plain(plain)
    with hold_archive(user_id, data_root=data_root):
        key = _ensure_key(user_id, data_root)
        log = b"".join(_log_line(key, row) for row in rows)
        path = _health_path(user_id, data_root)
        with transaction(path.parent, replace_log=True):
            _write_health(path, key, plain)
            replace_bytes(_log_path(user_id, data_root), log)


def archive_busy(user_id: str, *, data_root: Path) -> bool:
    """另一线程正握着这把锁时，档案写入还没结束。"""
    lock = _file_lock(user_id, data_root)
    if lock.acquire(blocking=False):
        lock.release()
        return False
    return True
