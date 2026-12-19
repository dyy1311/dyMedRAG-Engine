"""本机用户目录。登录壳建账户、改密码、封包和导入。不调用模型。"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from tools.agent.health.archive import (
    ArchiveError,
    drop_key,
    hold_archive,
    open_archive,
    read_log,
    replace_plain,
)
from tools.agent.health.archive import _open_blob, _seal
from tools.agent.health.archive_commit import ArchiveCommittedError

_AUDIENCES = ("public", "professional")
_NAME_LIMIT = 32
_SUFFIX = re.compile(r"^(.+) #([1-9][0-9]*)$")
_UNSAFE = set("\\/:*?\"<>|")


class LocalUserError(Exception):
    """账户或封包没有写成。"""


def list_users(data_root: Path) -> list[dict[str, Any]]:
    """只列出带 profile.json 的本地用户。演示目录没有这份文件。"""
    root = data_root / "users"
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for folder in root.iterdir():
        profile = _read_profile(folder)
        if profile is None:
            continue
        rows.append({
            "user_id": folder.name,
            "display_name": profile["display_name"],
            "audience": profile["audience"],
            "has_password": (folder / "login_password.json").is_file(),
        })
    rows.sort(key=lambda item: str(item["display_name"]))
    return rows


def register_user(
    data_root: Path,
    *,
    display_name: str,
    audience: str,
    password: str | None,
    iterations: int,
    bundle: Path | None = None,
    bundle_passphrase: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """建账户。重名或封包未确认时不写目录。"""
    typed = _typed_name(display_name, data_root)
    final = _final_name(typed, _taken_names(data_root))
    if final != typed:
        return {"created": False, "display_name": final}
    if audience not in _AUDIENCES:
        raise LocalUserError("受众不合法")
    if not isinstance(iterations, int) or iterations < 1:
        raise LocalUserError("password_iterations 必须是正整数")
    opened: tuple[dict[str, Any], list[dict[str, Any]]] | None = None
    if bundle is not None:
        if not isinstance(bundle_passphrase, str) or not bundle_passphrase:
            raise LocalUserError("导出文件打不开")
        opened = open_bundle(bundle, bundle_passphrase)
        if not confirm:
            return {"created": False, "opened": True, "display_name": final}
    user_id = secrets.token_hex(16)
    folder = data_root / "users" / user_id
    passphrase = _new_passphrase()
    try:
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "profile.json").write_text(
            json.dumps({"display_name": final, "audience": audience}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (folder / "passphrase.txt").write_text(passphrase + "\n", encoding="utf-8")
        if password:
            _write_password(folder, password, iterations)
        open_archive(user_id, data_root=data_root)
        if opened is not None and bundle is not None:
            plain, rows = opened
            replace_plain(user_id, data_root=data_root, plain=plain, rows=rows)
            bundle.unlink()
    except Exception:
        if folder.exists():
            shutil.rmtree(folder)
        drop_key(user_id, data_root=data_root)
        raise
    return {
        "created": True,
        "user_id": user_id,
        "display_name": final,
        "audience": audience,
        "passphrase": passphrase,
    }


def enter_user(
    data_root: Path,
    user_id: str,
    *,
    password: str | None = None,
    passphrase: str | None = None,
) -> dict[str, Any]:
    """有密码才验证。口令不能代替登录。"""
    folder = _require_folder(data_root, user_id)
    if passphrase and not password:
        raise LocalUserError("口令不能进入")
    secret = folder / "login_password.json"
    if secret.is_file():
        if not isinstance(password, str) or not _password_matches(folder, password):
            raise LocalUserError("密码不对")
    profile = _read_profile(folder)
    if profile is None:
        raise LocalUserError("还没有这个用户")
    return {
        "user_id": user_id,
        "display_name": profile["display_name"],
        "audience": profile["audience"],
    }


def set_password(
    data_root: Path,
    user_id: str,
    *,
    current: str | None,
    passphrase: str | None,
    new_password: str | None,
    iterations: int,
) -> None:
    """有密码时，当前密码或口令才能改。空的新密码就是去掉密码。"""
    if not isinstance(iterations, int) or iterations < 1:
        raise LocalUserError("password_iterations 必须是正整数")
    folder = _require_folder(data_root, user_id)
    _authorize(folder, current=current, passphrase=passphrase)
    path = folder / "login_password.json"
    if new_password:
        _write_password(folder, new_password, iterations)
        return
    if path.is_file():
        path.unlink()


def delete_user(
    data_root: Path,
    user_id: str,
    *,
    confirm: bool,
    current: str | None = None,
    passphrase: str | None = None,
) -> None:
    """确认后删除目录和密钥行。有密码时要当前密码或口令。"""
    if not confirm:
        raise LocalUserError("先确认删除")
    folder = _require_folder(data_root, user_id)
    if (folder / "login_password.json").is_file():
        _authorize(folder, current=current, passphrase=passphrase)
    shutil.rmtree(folder)
    drop_key(user_id, data_root=data_root)


def export_bundle(data_root: Path, user_id: str, passphrase: str) -> Path:
    """口令对上才把档案封进 exports/。"""
    folder = _require_folder(data_root, user_id)
    line = _passphrase_line(folder)
    if passphrase != line:
        raise LocalUserError("口令不对")
    with hold_archive(user_id, data_root=data_root):
        plain = open_archive(user_id, data_root=data_root)
        rows = read_log(user_id, data_root=data_root)
    profile = _read_profile(folder)
    if profile is None:
        raise LocalUserError("还没有这个用户")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = _safe_piece(str(profile["display_name"]))
    name = f"{stem}-{stamp}-{secrets.token_hex(16)}.json"
    target = data_root / "exports" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(passphrase.encode("utf-8")).digest()
    payload = {
        "sealed_archive": _pack(key, plain),
        "sealed_log": _pack(key, rows),
    }
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return target


def open_bundle(path: Path, passphrase: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """用口令打开这一份文件。失败不说明是口令错还是文件坏了。"""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ArchiveError("导出文件打不开")
        key = hashlib.sha256(passphrase.encode("utf-8")).digest()
        plain = json.loads(_unpack(key, str(loaded.get("sealed_archive") or "")))
        rows = json.loads(_unpack(key, str(loaded.get("sealed_log") or "")))
    except LocalUserError:
        raise
    except Exception as exc:
        raise LocalUserError("导出文件打不开") from exc
    if not isinstance(plain, dict) or not isinstance(rows, list):
        raise LocalUserError("导出文件打不开")
    if any(not isinstance(row, dict) for row in rows):
        raise LocalUserError("导出文件打不开")
    return plain, rows


def import_bundle(
    data_root: Path,
    user_id: str,
    bundle: Path,
    passphrase: str,
    *,
    confirm: bool,
) -> dict[str, Any]:
    """打开成功后才确认。确认后用这个用户的密钥覆盖档案，并删掉封包。"""
    plain, rows = open_bundle(bundle, passphrase)
    if not confirm:
        return {"opened": True, "written": False}
    with hold_archive(user_id, data_root=data_root):
        replace_plain(user_id, data_root=data_root, plain=plain, rows=rows)
        try:
            bundle.unlink()
        except OSError as exc:
            raise ArchiveCommittedError("档案已写入，导出包清理失败，请重新载入核对") from exc
    return {"opened": True, "written": True}


def _typed_name(display_name: str, data_root: Path) -> str:
    typed = str(display_name or "").strip()
    if not typed:
        raise LocalUserError("显示名不能为空")
    if len(typed) <= _NAME_LIMIT:
        return typed
    matched = _SUFFIX.fullmatch(typed)
    taken = _taken_names(data_root)
    if matched is None:
        raise LocalUserError("显示名超过 32 个字符")
    base = matched.group(1)
    if len(base) > _NAME_LIMIT or base not in taken or typed != _final_name(base, taken):
        raise LocalUserError("显示名超过 32 个字符")
    return typed


def _final_name(typed: str, taken: set[str]) -> str:
    if typed not in taken:
        return typed
    number = 2
    while True:
        candidate = f"{typed} #{number}"
        if candidate not in taken:
            return candidate
        number += 1


def _taken_names(data_root: Path) -> set[str]:
    return {str(item["display_name"]) for item in list_users(data_root)}


def _read_profile(folder: Path) -> dict[str, str] | None:
    path = folder / "profile.json"
    if not path.is_file():
        return None
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return None
    name = loaded.get("display_name")
    audience = loaded.get("audience")
    if not isinstance(name, str) or audience not in _AUDIENCES:
        return None
    if not re.fullmatch(r"[0-9a-f]{32}", folder.name):
        return None
    return {"display_name": name, "audience": str(audience)}


def _require_folder(data_root: Path, user_id: str) -> Path:
    folder = data_root / "users" / user_id
    if _read_profile(folder) is None:
        raise LocalUserError("还没有这个用户")
    return folder


def _new_passphrase() -> str:
    raw = secrets.token_hex(16)
    return "-".join(raw[index:index + 4] for index in range(0, 32, 4))


def _passphrase_line(folder: Path) -> str:
    text = (folder / "passphrase.txt").read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) != 1:
        raise LocalUserError("口令文件不合法")
    return lines[0]


def _write_password(folder: Path, password: str, iterations: int) -> None:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    payload = {
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(digest).decode("ascii"),
        "iterations": iterations,
    }
    (folder / "login_password.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _password_matches(folder: Path, password: str) -> bool:
    path = folder / "login_password.json"
    if not path.is_file():
        return False
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return False
    try:
        salt = base64.b64decode(str(loaded.get("salt") or ""))
        expect = base64.b64decode(str(loaded.get("hash") or ""))
        iterations = loaded.get("iterations")
    except Exception:
        return False
    if not isinstance(iterations, int) or iterations < 1:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return secrets.compare_digest(digest, expect)


def _authorize(folder: Path, *, current: str | None, passphrase: str | None) -> None:
    """没设密码时不用凭证。设了就要当前密码或口令。"""
    if not (folder / "login_password.json").is_file():
        return
    if isinstance(current, str) and current and _password_matches(folder, current):
        return
    if isinstance(passphrase, str) and passphrase == _passphrase_line(folder):
        return
    raise LocalUserError("密码或口令不对")


def _safe_piece(display_name: str) -> str:
    chars: list[str] = []
    for ch in display_name:
        if ch.isascii() and (ch.isalnum() or ch == "-"):
            chars.append(ch)
        elif ch.isalpha() or ch.isdigit():
            chars.append(ch)
        elif ch in _UNSAFE or ch.isspace() or ch == "#":
            chars.append("-")
        else:
            chars.append("-")
    text = "".join(chars)
    while "--" in text:
        text = text.replace("--", "-")
    text = text.strip("-")
    return text or "user"


def _pack(key: bytes, payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return base64.b64encode(_seal(key, raw)).decode("ascii")


def _unpack(key: bytes, text: str) -> bytes:
    return _open_blob(base64.b64decode(text), key)
