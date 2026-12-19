"""调试界面。提问走现有思考链，不写四目录，不写会话库。"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import sys
import threading
from contextlib import ExitStack
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.agent.session.errors import SessionError
from tools.agent.session.ledger import business_ledger
from tools.retrieval.query import RetrievalConfigError
from tools.runtime.cancel import CancelSlot, bind_job_cancel, clear_job_cancel, closing

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
CONFIG = HERE / "frontend_config.yaml"
DEMOS = ROOT / "demos"
REPLY_ASSETS = ROOT / "spec" / "implementing" / "0015-agent-fill-chain" / "assets"

FILES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.css": "app.css",
    "/app.js": "app.js",
}
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}

RUNTIME: dict[str, Any] = {}
LOCK = threading.Lock()
_USER_IDLE = threading.Condition(LOCK)
JOB: dict[str, Any] = {
    "state": "idle",
    "error": "",
    "board": None,
    "subscribers": [],
    "buffer": [],
    "seq": 0,
    "run": 0,
    "session": None,
    "cancel": None,
    "preview": "",
}
USER: dict[str, Any] = {
    "session": None,
    "user_id": "demo_user_normal",
    "prefs": {
        "answer_mode": "auto",
        "reasoning_effort": "low",
        "patient": "archive",
        "patient_custom": None,
        "answer_lang": "zh",
    },
    "running": False,
    "cancel": None,
    "subscribers": [],
    "bound": False,
}
_MODES = ("rapid", "fast", "auto", "deliberate")
_EFFORTS = ("low", "high", "max")
_LANGS = ("zh", "en")
from tools.agent.health.archive import DEMO_USERS as _DEMO_USERS


def begin_user_trace():
    """用户页这一问的 trace full 走操作台同一条事件流。调试任务正在跑时不把缓冲清掉。"""
    with LOCK:
        busy = JOB["state"] == "running"
        if not busy:
            JOB["buffer"] = []
    if not busy:
        publish({"kind": "reset"})
    return make_board_trace(publish, "full")


def publish(event: dict[str, Any]) -> None:
    """同一问发给每一个正在听的页面，并留在缓冲里给后打开的页面回放。"""
    with LOCK:
        JOB["seq"] = int(JOB["seq"]) + 1
        item = dict(event)
        item["seq"] = JOB["seq"]
        JOB["buffer"].append(item)
        subscribers = list(JOB["subscribers"])
    for queue in subscribers:
        queue.put(item)


def public_event(item: dict[str, Any]) -> dict[str, Any]:
    """序号只用于去重，不写进页面看到的事件。"""
    return {key: value for key, value in item.items() if key != "seq"}


class FrontendConfigError(RuntimeError):
    """调试界面配置或请求不合法。"""


class TurnUncertain(RuntimeError):
    """发送已受理或用户操作范围已过期，不能重做。"""


class LibraryUnavailable(RuntimeError):
    """本次医学检索的依赖不可用。内部错误只供调试。"""


@dataclass
class _TurnReceipts:
    """仅在 USER 的当前会话内有效，由运行锁保护。"""
    scope: str = field(default_factory=lambda: secrets.token_hex(16))
    seen: set[str] = field(default_factory=set)
    latest: tuple[str, bytes] | None = None
    answer_failed: bool | None = None
    library_unavailable: bool = False


def _activate_session(session: dict[str, Any]) -> None:
    USER["session"] = session
    USER["receipts"] = _TurnReceipts()


def _read_receipt(data: dict[str, Any]) -> tuple[str, str] | None:
    if "turn_scope" not in data and "send_id" not in data:
        return None
    scope, send_id = data.get("turn_scope"), data.get("send_id")
    for key in (scope, send_id):
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
            raise FrontendConfigError("发送编号不合法")
    return scope, send_id


def load_config() -> dict[str, Any]:
    """读 frontend_config.yaml。缺键即失败，不在代码里补端口或字数帽。"""
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise FrontendConfigError("frontend_config.yaml 必须是映射")
    bind = data["bind"]
    port = data["port"]
    query_max = data["query_max_chars"]
    idle = data["stream_idle_sec"]
    refresh = data["lookup_refresh_sec"]
    if type(refresh) is not int or not 0 <= refresh <= threading.TIMEOUT_MAX:
        raise FrontendConfigError("lookup_refresh_sec 必须是平台计时范围内的非负整数")
    if bind != "127.0.0.1":
        raise FrontendConfigError("bind 只能是 127.0.0.1，从 Windows 端看用 SSH 端口转发")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise FrontendConfigError("port 必须是 1 到 65535 的整数")
    if not isinstance(query_max, int) or query_max < 1:
        raise FrontendConfigError("query_max_chars 必须是正整数")
    if not isinstance(idle, int) or idle < 1:
        raise FrontendConfigError("stream_idle_sec 必须是 >= 1 的整数")
    shell_port = data["shell_port"]
    user_port = data["user_port"]
    iterations = data["password_iterations"]
    if not isinstance(shell_port, int) or not 1 <= shell_port <= 65535:
        raise FrontendConfigError("shell_port 必须是 1 到 65535 的整数")
    if not isinstance(user_port, int) or not 1 <= user_port <= 65535:
        raise FrontendConfigError("user_port 必须是 1 到 65535 的整数")
    if not isinstance(iterations, int) or iterations < 1:
        raise FrontendConfigError("password_iterations 必须是正整数")
    ports = {port, shell_port, user_port}
    if len(ports) != 3:
        raise FrontendConfigError("port、shell_port、user_port 必须互不相同")
    return {
        "bind": bind,
        "port": port,
        "query_max_chars": query_max,
        "stream_idle_sec": idle,
        "lookup_refresh_sec": refresh,
        "shell_port": shell_port,
        "user_port": user_port,
        "password_iterations": iterations,
    }


def make_board_trace(emit, mode="full"):
    """思考链过程推进队列。子类化 ChainTrace，只改写出目标。"""
    from tools.agent.thought_chain.trace import ChainTrace

    class BoardTrace(ChainTrace):
        def delta(self, kind: str, text: str) -> None:
            if not text or self.mode == "compact":
                return
            if kind == "thinking":
                self._thinking_open = True
                emit({"kind": "thinking", "text": text})
                return
            if kind == "content":
                self._thinking_open = False
                emit({"kind": "content", "text": text})

        def _write(self, text: str, *, newline: bool = True) -> None:
            payload = text + ("\n" if newline else "")
            if payload:
                emit({"kind": "line", "text": payload})

        def _close_thinking(self) -> None:
            self._thinking_open = False

    if mode not in {"full", "compact"}:
        raise FrontendConfigError("trace 必须是 full|compact")
    return BoardTrace(None, mode=mode, summarize=True)


def _step(name: str, fn) -> dict[str, str]:
    """骨架函数填了没有。NotImplementedError 表示还是空的。"""
    try:
        fn()
    except NotImplementedError:
        return {"name": name, "state": "empty"}
    except Exception as exc:
        text = str(exc)
        if "S" in text and "写" in text:
            return {"name": name, "state": "empty"}
        return {"name": name, "state": "filled", "note": text[:180]}
    return {"name": name, "state": "filled"}


def implementation_status() -> list[dict[str, str]]:
    """对照会话骨架。页面用来显示哪一步已经能跑。"""
    from tools.agent.session.followup import cache_query
    from tools.agent.session.project import project_answer
    from tools.agent.session.review import rethink_pre_review
    from tools.agent.thought_chain.recall import fold_opening

    # classify_turn、run_turn、两张 SQLite 和 subgraph_inputs 已整段注释，不再探测。
    return [
        _step("fold_opening", lambda: fold_opening({}, {}, [])),
        _step("rethink_pre_review", lambda: rethink_pre_review({}, {}, {})),
        _step(
            "cache_query",
            lambda: cache_query(query="活动后气促"),
        ),
        _step(
            "project_answer",
            lambda: project_answer(audience="public", final_summary="", portrait={}),
        ),
    ]


def text_of(node: Any) -> str:
    """画像槽是 {text, evidence_ids}，样例里是纯字符串。"""
    if isinstance(node, dict):
        return str(node.get("text") or "")
    if node is None:
        return ""
    return str(node)


def flatten_patient(patient: dict[str, Any]) -> dict[str, str]:
    """嵌套个体槽收成一行一个字段，空值不显示。"""
    out: dict[str, str] = {}

    def walk(prefix: str, node: Any) -> None:
        if isinstance(node, dict):
            if "text" in node and not any(isinstance(v, (dict, list)) for v in node.values()):
                text = str(node.get("text") or "").strip()
                if text:
                    out[prefix] = text
                return
            for key, value in node.items():
                nxt = f"{prefix}.{key}" if prefix else str(key)
                walk(nxt, value)
            return
        if isinstance(node, list):
            bits: list[str] = []
            for item in node:
                if isinstance(item, dict):
                    bits.append(
                        " ".join(
                            f"{k}={v}" for k, v in item.items() if v not in (None, "")
                        )
                    )
                elif item not in (None, ""):
                    bits.append(str(item))
            joined = "；".join(bit for bit in bits if bit)
            if joined:
                out[prefix] = joined
            return
        if node not in (None, ""):
            out[prefix] = str(node)

    walk("", patient)
    return out


def present_books(books: dict[str, Any] | None) -> dict[str, list[dict[str, str]]]:
    """召回块只留书名和正文，供页面阅读。"""
    shown: dict[str, list[dict[str, str]]] = {}
    for corpus, hits in (books or {}).items():
        if not isinstance(hits, list):
            continue
        rows: list[dict[str, str]] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            title = ""
            hang = hit.get("hang")
            chain = hang.get("chain") if isinstance(hang, dict) else None
            if isinstance(chain, list) and chain and isinstance(chain[-1], dict):
                title = str(chain[-1].get("unit_title") or "")
            if not title:
                title = str(hit.get("title") or hit.get("text_id") or "")
            rows.append({"title": title, "content": str(hit.get("content") or "")})
        if rows:
            shown[str(corpus)] = rows
    return shown


def _state_cell(node: Any) -> dict[str, Any]:
    """一态：正文加上写入时的 session_dialog_id。"""
    block = node if isinstance(node, dict) else {}
    stamp = block.get("session_dialog_id") if isinstance(block.get("session_dialog_id"), dict) else {}
    return {
        "text": str(block.get("text") or ""),
        "session_dialog_id": {
            "session_id": str(stamp.get("session_id") or ""),
            "dialog_id": int(stamp.get("dialog_id") or 0),
        },
    }


def _previous_cells(archive: Any) -> list[dict[str, Any]]:
    """previous 字典按 dialog_id 列出。"""
    if not isinstance(archive, dict):
        return []
    rows: list[dict[str, Any]] = []
    for key, cell in archive.items():
        shown = _state_cell(cell)
        shown["dialog_id"] = int(key)
        rows.append(shown)
    rows.sort(key=lambda item: item["dialog_id"])
    return rows


def tri_state_rows(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    """画像槽 previous / last / current 三列。每列带戳，空态也列出。"""
    rows: list[dict[str, Any]] = []
    for name in sorted(ledger):
        slot = ledger.get(name) or {}
        if not isinstance(slot, dict):
            continue
        rows.append(
            {
                "name": str(name),
                "previous": _previous_cells(slot.get("previous")),
                "last": _state_cell(slot.get("last")),
                "current": _state_cell(slot.get("current")),
            }
        )
    return rows


def portrait_rows(portrait: dict[str, Any], order: list[str] | None) -> list[dict[str, Any]]:
    """按给定顺序或画像自身顺序，列出有正文的槽。"""
    rows: list[dict[str, Any]] = []
    if order:
        for name in order:
            if "." not in name:
                node = (portrait or {}).get(name)
                if isinstance(node, dict):
                    text = "\n".join(
                        piece for piece in (text_of(value) for value in node.values()) if piece.strip()
                    )
                else:
                    text = text_of(node)
            else:
                group, key = name.split(".", 1)
                block = (portrait or {}).get(group)
                text = text_of(block.get(key) if isinstance(block, dict) else None)
            if text.strip():
                rows.append({"name": name, "text": text, "mark": name == "mechanism.basis"})
        return rows
    for group, block in (portrait or {}).items():
        if group == "gaps" or not isinstance(block, dict):
            continue
        for key, node in block.items():
            text = text_of(node)
            if not text.strip():
                continue
            name = f"{group}.{key}"
            rows.append({"name": name, "text": text, "mark": name == "mechanism.basis"})
    return rows


def shell(flag: str, patient: dict[str, str], meta: list[list[str]], portrait: dict, books_open, books_add, order=None) -> dict[str, Any]:
    rows = portrait_rows(portrait, order)
    answer = ""
    internal = ""
    for row in rows:
        if row["name"] in {"summary", "summary.final_summary"}:
            answer = row["text"]
        if row["name"] in {"diagnosis", "diagnosis.primary"}:
            internal = row["text"]
    return {
        "flag": flag,
        "patient": patient,
        "meta": meta,
        "steps": rows,
        "answer": answer,
        "internal": internal or "空",
        "opening_recall": present_books(books_open),
        "appended_recall": present_books(books_add),
        "portrait_intent": "",
        "followup": {},
        "previous_echo": [],
        "projected": answer,
    }


def empty_board() -> dict[str, Any]:
    """还没有跑过。查房台不放样例画像、档案和召回。"""
    board = shell("", {}, [], {}, None, None)
    board["steps_code"] = []
    return board


def board_from_user_session(session: dict[str, Any], prefs: dict[str, Any]) -> dict[str, Any]:
    """操作台看用户页这一场。画像三态、总表、召回和滑窗都来自同一份会话。"""
    from tools.agent.session.ledger import dialog_ids, visible_message
    from tools.agent.session.result import peek_model_context
    from tools.agent.session.theme import flat_portrait

    user_id = str(session.get("user_id") or "")
    audience = _audience_of_user(user_id) if user_id else "public"
    routes = list(session.get("routes") or [])
    tools = [name for row in routes for name in (row.get("tools") or [])]
    if "execute(chain)" in tools:
        flag = "用户页 · 跑链"
    elif "execute(direct)" in tools:
        flag = "用户页 · 关链直答"
    elif any(row.get("intent") == "non_medical" for row in routes):
        flag = "用户页 · 非医疗"
    elif routes:
        flag = "用户页 · 已记账"
    else:
        flag = "用户页"
    patient = session.get("patient_live") if isinstance(session.get("patient_live"), dict) else {}
    lang = "中文" if prefs.get("answer_lang") == "zh" else "英文"
    meta = [
        ["来源", "用户页"],
        ["用户", user_id or "（无）"],
        ["会话", str(session.get("session_id") or "")],
        ["回答模式", str(prefs.get("answer_mode") or "")],
        ["回答语言", lang],
        ["个体档案", str(prefs.get("patient") or "档案为空")],
    ]
    board = shell(
        flag,
        flatten_patient(patient),
        meta,
        flat_portrait(session, "current"),
        session.get("opening_recall"),
        session.get("appended_recall"),
    )
    ids = dialog_ids(session)
    projected = visible_message(session, ids[-1]) if ids else ""
    board["projected"] = projected
    board["answer"] = projected
    board["recall_bucket"] = list(session.get("recall") or [])
    last_dialog = int((session.get("queries") or [{}])[-1].get("dialog_id") or 0) if session.get("queries") else 0
    board["session_dialog_id"] = {
        "session_id": str(session.get("session_id") or ""),
        "dialog_id": last_dialog,
    }
    board["pending_replies"] = list(session.get("pending_replies") or [])
    board["tri_state"] = tri_state_rows(session.get("slots") or {})
    board["ledger"] = business_ledger(session)
    board["session_page"] = {
        "portrait": session.get("slots") or {},
        "recall": session.get("recall") or [],
        "hint_collections": list(session.get("hint_collections") or []),
    }
    board["model_context"] = peek_model_context(session, audience, repo=ROOT)
    board["routes"] = routes
    board["source"] = "user"
    return board


def current_board() -> dict[str, Any]:
    with LOCK:
        session = USER.get("session")
        prefs = dict(USER.get("prefs") or {})
        job_board = JOB.get("board")
    if isinstance(session, dict) and session.get("session_id"):
        board = board_from_user_session(session, prefs)
    elif isinstance(job_board, dict):
        board = dict(job_board)
        board["source"] = "debug"
    else:
        board = empty_board()
        board["source"] = "empty"
    board["steps_code"] = implementation_status()
    return board


def publish_user(event: dict[str, Any]) -> None:
    """用户页阶段事件。不留历史，后连上的页面只听接下来的。"""
    with LOCK:
        subscribers = list(USER["subscribers"])
    for queue in subscribers:
        queue.put(dict(event))


def _audience_of_user(user_id: str) -> str:
    audience = _DEMO_USERS.get(str(user_id or ""))
    if audience is not None:
        return audience
    from tools.agent.health.local_user import list_users
    from tools.agent.session.kit import store_data_dir

    for row in list_users(store_data_dir()):
        if row["user_id"] == user_id:
            return str(row["audience"])
    raise FrontendConfigError("user_id 不合法")


def _read_user_id(data: dict[str, Any]) -> str:
    """调试服务只接受演示用户。用户服务只接受启动时绑定的那一个本地用户。"""
    if USER.get("bound"):
        bound = str(USER["user_id"])
        sent = data.get("user_id")
        if isinstance(sent, str) and sent and sent != bound:
            raise FrontendConfigError("user_id 不合法")
        return bound
    user_id = data.get("user_id")
    if not isinstance(user_id, str) or user_id not in _DEMO_USERS:
        raise FrontendConfigError("user_id 不合法")
    return user_id


def _custom_patient(raw: Any) -> dict[str, Any] | None:
    """临时档案。全空归一成没有档案。未知字段直接失败。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise FrontendConfigError("patient_custom 不合法")
    from tools.agent.thought_chain.config import load_patient_schema
    from tools.agent.thought_chain.patient import validate_patient

    schema = load_patient_schema(repo=ROOT)
    groups = schema.get("patient") or {}
    unknown = set(raw) - set(groups) - {"trackers"}
    if unknown:
        raise FrontendConfigError("patient_custom 有未知段")
    patient: dict[str, Any] = {}
    any_value = False
    for group, keys in groups.items():
        payload = raw.get(group)
        if payload is None:
            continue
        if not isinstance(payload, dict):
            raise FrontendConfigError("patient_custom 不合法")
        extra = set(payload) - set(keys)
        if extra:
            raise FrontendConfigError("patient_custom 有未知字段")
        cleaned: dict[str, Any] = {}
        for key in keys:
            if key not in payload:
                continue
            value = payload[key]
            if not isinstance(value, str):
                raise FrontendConfigError("patient_custom 的字段必须是字符串")
            text = value.strip()
            if not text:
                continue
            cleaned[key] = text
            any_value = True
        if cleaned:
            patient[group] = cleaned
    if "trackers" in raw:
        payload = raw["trackers"]
        if not isinstance(payload, dict):
            raise FrontendConfigError("patient_custom 不合法")
        allowed = set(schema["trackers"])
        extra = set(payload) - allowed
        if extra:
            raise FrontendConfigError("patient_custom 有未知字段")
        cleaned_trackers: dict[str, str] = {}
        for key, value in payload.items():
            if not isinstance(value, str):
                raise FrontendConfigError("patient_custom 的字段必须是字符串")
            text = value.strip()
            if text:
                cleaned_trackers[str(key)] = text
                any_value = True
        if cleaned_trackers:
            patient["trackers"] = cleaned_trackers
    if not any_value:
        return None
    if "trackers" in patient:
        opened = set(_spectrum_names(patient))
        kept = {key: text for key, text in patient["trackers"].items() if key in opened}
        if kept:
            patient["trackers"] = kept
        else:
            del patient["trackers"]
    if not any(patient.get(group) for group in (*groups, "trackers")):
        return None
    try:
        validate_patient(_live_custom(patient), schema=schema)
    except Exception as exc:
        raise FrontendConfigError(str(exc)) from exc
    return patient


def preview_tracker_keys(raw: Any) -> list[str]:
    """表单预览：只看已给诊断和 history，返回会打开的追踪槽名。"""
    return _spectrum_names(_spectrum_patient(raw))


def _spectrum_patient(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FrontendConfigError("patient_custom 不合法")
    patient: dict[str, Any] = {}
    history = raw.get("history")
    if history is not None:
        if not isinstance(history, dict):
            raise FrontendConfigError("patient_custom 不合法")
        cleaned: dict[str, str] = {}
        for key, value in history.items():
            if not isinstance(value, str):
                raise FrontendConfigError("patient_custom 的字段必须是字符串")
            text = value.strip()
            if text:
                cleaned[str(key)] = text
        if cleaned:
            patient["history"] = cleaned
    current = raw.get("current")
    if current is not None:
        if not isinstance(current, dict):
            raise FrontendConfigError("patient_custom 不合法")
        if "diagnosis_anchor" in current:
            value = current["diagnosis_anchor"]
            if not isinstance(value, str):
                raise FrontendConfigError("patient_custom 的字段必须是字符串")
            text = value.strip()
            if text:
                patient["current"] = {"diagnosis_anchor": text}
    return patient


def _spectrum_names(patient: dict[str, Any]) -> list[str]:
    from tools.agent.thought_chain.patient import opened_tracker_names

    try:
        return opened_tracker_names(patient, repo=ROOT)
    except RetrievalConfigError:
        raise
    except Exception as exc:
        raise FrontendConfigError(str(exc)) from exc


def _stamp_live(text: str, zone: str) -> str:
    """临时档案的记录槽正文开头写上时间。填了时区就用那一个，否则用本机时区。"""
    from tools.agent.clock import ClockError, prefix_stamp

    try:
        return prefix_stamp(text, zone)
    except ClockError as exc:
        raise FrontendConfigError(str(exc)) from exc


def _live_custom(patient: dict[str, Any]) -> dict[str, Any]:
    """检查和追踪在固定槽里是 log_record。正文第一行是带时区的时间。"""
    live = copy.deepcopy(patient)
    identity = live.get("identity") if isinstance(live.get("identity"), dict) else {}
    zone = str((identity or {}).get("timezone") or "").strip()
    investigations = live.get("investigations")
    if isinstance(investigations, dict):
        converted: dict[str, Any] = {}
        for key, text in investigations.items():
            converted[key] = [{"at": "", "value": _stamp_live(str(text), zone), "note": ""}]
        live["investigations"] = converted
    trackers = live.get("trackers")
    if isinstance(trackers, dict):
        rows: dict[str, Any] = {}
        for key, text in trackers.items():
            if not isinstance(text, str) or not text.strip():
                continue
            rows[str(key)] = [{"at": "", "value": _stamp_live(text.strip(), zone), "note": ""}]
        live["trackers"] = rows
    return live


def _read_prefs(data: dict[str, Any]) -> dict[str, Any]:
    mode = str(data.get("answer_mode") or "")
    effort = str(data.get("reasoning_effort") or "")
    lang = str(data.get("answer_lang") or "")
    patient = data.get("patient")
    if "patient_custom" not in data:
        raise FrontendConfigError("缺少 patient_custom")
    if mode not in _MODES:
        raise FrontendConfigError("answer_mode 不合法")
    if effort not in _EFFORTS:
        raise FrontendConfigError("reasoning_effort 不合法")
    if lang not in _LANGS:
        raise FrontendConfigError("answer_lang 不合法")
    if "keep_patient_live" not in data or not isinstance(data.get("keep_patient_live"), bool):
        raise FrontendConfigError("缺少 keep_patient_live")
    if not isinstance(patient, str) or patient not in {"", "archive"}:
        raise FrontendConfigError("patient 必须是空或 archive")
    custom = _custom_patient(data.get("patient_custom"))
    if patient and custom is not None:
        raise FrontendConfigError("patient 与 patient_custom 不能同时有值")
    return {
        "answer_mode": mode,
        "reasoning_effort": effort,
        "patient": patient,
        "patient_custom": custom,
        "answer_lang": lang,
        "keep_patient_live": data["keep_patient_live"],
    }


def _resolved_patient(prefs: dict[str, Any]) -> dict[str, Any] | None:
    custom = prefs.get("patient_custom")
    if isinstance(custom, dict):
        return _live_custom(custom)
    name = str(prefs.get("patient") or "")
    if not name:
        return None
    loaded = _patient_from_path(DEMOS / name)
    return loaded or None


def _load_fixed_archive(session: dict[str, Any]) -> dict[str, Any] | None:
    """载入这个 user_id 的密文档案。没有正文时不放进固定槽。"""
    from tools.agent.health.archive import archive_has_text, ensure_demo_user, open_archive
    from tools.agent.session.kit import store_data_dir

    user_id = str(session.get("user_id") or "")
    raw = str(session.get("data_root") or "")
    root = Path(raw) if raw else store_data_dir()
    if user_id in _DEMO_USERS:
        ensure_demo_user(user_id, data_root=root, repo=ROOT)
    plain = open_archive(user_id, data_root=root)
    if not archive_has_text(plain):
        session.pop("patient_live", None)
        return None
    session["patient_live"] = copy.deepcopy(plain)
    return copy.deepcopy(plain)


def _apply_patient_live(session: dict[str, Any], prefs: dict[str, Any]) -> dict[str, Any] | None:
    """换档案立刻改固定槽。已有快照留到下一次 execute。

    keep_patient_live 为真且这次没有点名新档案时，留下会话页里已经读回的固定槽。
    patient 为 archive 时读这个用户自己的密文档案。
    """
    if prefs.get("patient") == "archive" and not prefs.get("patient_custom"):
        _note_archive_mode(session, prefs)
        return _load_fixed_archive(session)
    patient = _resolved_patient(prefs)
    if prefs.get("keep_patient_live") is True and patient is None and session.get("patient_live"):
        return copy.deepcopy(session["patient_live"])
    _note_archive_mode(session, prefs)
    if patient:
        session["patient_live"] = copy.deepcopy(patient)
    else:
        session.pop("patient_live", None)
    return patient


def _user_identity(patient_name: str) -> tuple[str, str, dict[str, Any]]:
    """档案文件决定 user_id 和固定槽。不载入时用 demo_public，不带固定槽。"""
    from tools.agent.session.project import audience_of

    if not patient_name:
        return "demo_public", "public", {}
    path = (DEMOS / patient_name).resolve()
    if path.parent != DEMOS.resolve() or not path.is_file():
        raise FrontendConfigError("没有这份档案")
    user_id = _demo_user_id(path) or "demo_public"
    return user_id, audience_of(user_id, repo=ROOT), _patient_from_path(path)


def _memory_prefs(prefs: dict[str, Any]) -> dict[str, Any]:
    """进程里只留用户选定的五项。keep_patient_live 只作用于这一次请求。"""
    return {
        "answer_mode": prefs["answer_mode"],
        "reasoning_effort": prefs["reasoning_effort"],
        "patient": prefs["patient"],
        "patient_custom": prefs.get("patient_custom"),
        "answer_lang": prefs["answer_lang"],
    }


def _indexed_sessions(session: dict[str, Any]) -> list[dict[str, Any]]:
    user_id = str(session.get("user_id") or "")
    if not user_id:
        return []
    from tools.agent.session.index import list_sessions

    raw = str(session.get("data_root") or "")
    return list_sessions(user_id, data_root=Path(raw) if raw else None)


def user_session_view(session: dict[str, Any] | None, prefs: dict[str, Any]) -> dict[str, Any]:
    """页面只用通过出口的对话。用户标识取会话上已经定死的模拟用户。"""
    from tools.agent.session.user_view import user_dialogs, user_portraits

    if session is None:
        session = {}
    user_id = str(session.get("user_id") or "")
    audience = _audience_of_user(user_id)
    stored = _memory_prefs(prefs)
    from tools.agent.change_chain.host import confirm_payload, status_of

    held = bool(session.get("patient_live")) and not str(stored.get("patient") or "") and not stored.get("patient_custom")
    patients = [
        name for name in patient_names()
        if name not in {"ask_user_replies.yaml", "session_followup_replies.yaml"}
    ]
    receipts = USER.get("receipts")
    return {
        **({"turn_scope": receipts.scope} if receipts and USER.get("session") is session else {}),
        "user_id": user_id,
        "session_id": str(session.get("session_id") or ""),
        "audience": audience,
        "prefs": stored,
        "dialogs": user_dialogs(session, audience) if session else [],
        "portraits": user_portraits(session, audience) if session else [],
        "patients": patients,
        "sessions": _indexed_sessions(session),
        "patient_held": held,
        "connected": True,
        "archive_confirm": confirm_payload(session, user_view=True),
        "archive_status": status_of(session),
    }


def _ensure_live_user(user_id: str) -> None:
    """用户页读会话前先补齐密钥和档案。已有 health.json 不覆盖。"""
    from tools.agent.health.archive import ensure_demo_user
    from tools.agent.session.kit import store_data_dir

    if user_id not in _DEMO_USERS:
        return
    ensure_demo_user(user_id, data_root=store_data_dir(), repo=ROOT)


def open_user_session(
    prefs: dict[str, Any], user_id: str, *, owner: CancelSlot | None = None,
) -> dict[str, Any]:
    """另起空会话。不继承画像、召回和 hint。用户标识只在这里更换。"""
    from tools.agent.session.theme import new_session

    _audience_of_user(user_id)
    _ensure_live_user(user_id)
    with LOCK:
        # 仅允许已占用运行位的本轮为旧调用方首次建会话。
        if USER["running"] and (owner is None or USER.get("cancel") is not owner):
            raise FrontendConfigError("上一问还在跑")
        session = new_session(repo=ROOT, user_id=user_id)
        _apply_patient_live(session, prefs)
        _activate_session(session)
        USER["user_id"] = user_id
        USER["prefs"] = _memory_prefs(prefs)
    return user_session_view(session, prefs)


def current_user_view() -> dict[str, Any]:
    with LOCK:
        session = USER.get("session")
        prefs = dict(USER["prefs"])
        user_id = str(USER["user_id"])
        running = bool(USER["running"])
    if isinstance(session, dict):
        return user_session_view(session, prefs)
    if running:
        raise FrontendConfigError("上一问还在跑")
    from tools.agent.session.files import load_session
    from tools.agent.session.index import latest_session_id

    _ensure_live_user(user_id)
    session_id = latest_session_id(user_id)
    if not session_id:
        return open_user_session(prefs, user_id)
    session = load_session(user_id, session_id)
    with LOCK:
        if USER["running"]:
            raise FrontendConfigError("上一问还在跑")
        current = USER.get("session")
        if isinstance(current, dict):
            session = current
        else:
            _activate_session(session)
    return user_session_view(session, prefs)


def delete_user_session(session_id: str) -> dict[str, Any]:
    """删掉索引里的这一项和它的会话目录。删的是当前这场时，改打开旁边一份；一份不剩就另起空会话。"""
    from tools.agent.change_chain.host import drop_confirm_for
    from tools.agent.session.index import remove_session

    chosen = str(session_id or "").strip()
    if not chosen:
        raise FrontendConfigError("缺少 session_id")
    with LOCK:
        if USER["running"]:
            raise FrontendConfigError("上一问还在跑")
        user_id = str(USER["user_id"])
        prefs = dict(USER["prefs"])
        current = USER.get("session")
    drop_confirm_for(user_id, chosen)
    nxt = remove_session(user_id, chosen)
    if isinstance(current, dict) and str(current.get("session_id") or "") == chosen:
        with LOCK:
            USER["session"] = None
            current = None
    if not nxt:
        return open_user_session(prefs, user_id)
    if isinstance(current, dict) and str(current.get("session_id") or "") == nxt:
        return user_session_view(current, prefs)
    return load_user_session(nxt)


def load_user_session(session_id: str) -> dict[str, Any]:
    """按索引把一份已有会话读进进程。不新建目录，不清它的账本。"""
    from tools.agent.session.files import load_session

    chosen = str(session_id or "").strip()
    if not chosen:
        raise FrontendConfigError("缺少 session_id")
    with LOCK:
        if USER["running"]:
            raise FrontendConfigError("上一问还在跑")
        user_id = str(USER["user_id"])
        prefs = dict(USER["prefs"])
    session = load_session(user_id, chosen)
    with LOCK:
        if USER["running"]:
            raise FrontendConfigError("上一问还在跑")
        _activate_session(session)
    return user_session_view(session, prefs)


def sync_user_prefs(prefs: dict[str, Any]) -> dict[str, Any]:
    """换档案不另起会话，立刻改这一场的固定槽。"""
    with LOCK:
        session = USER.get("session")
        user_id = str(USER["user_id"])
    if not isinstance(session, dict):
        return open_user_session(prefs, user_id)
    _apply_patient_live(session, prefs)
    with LOCK:
        if USER.get("session") is not session:
            raise FrontendConfigError("会话已切换，请刷新核对")
        USER["prefs"] = _memory_prefs(prefs)
    return user_session_view(session, prefs)


def _note_archive_mode(session: dict[str, Any], prefs: dict[str, Any]) -> None:
    """临时档案只记在进程里。切回固定档案时计数归零。"""
    from tools.agent.change_chain.host import note_temp_request, release_temp, temporary_selected

    if prefs.get("patient_custom"):
        note_temp_request(session)
        return
    if temporary_selected(session):
        release_temp(session)


def _health_user_id() -> str:
    with LOCK:
        user_id = str(USER["user_id"])
    _ensure_live_user(user_id)
    return user_id


def read_user_health_log() -> dict[str, Any]:
    """解开当前用户的变更记录。不把密钥交出去。"""
    from tools.agent.health.archive import hold_archive, read_log
    from tools.agent.session.kit import store_data_dir

    user_id = _health_user_id()
    root = store_data_dir()
    with hold_archive(user_id, data_root=root):
        return {"rows": read_log(user_id, data_root=root)}


def load_user_health() -> dict[str, Any]:
    from tools.agent.health.archive import load_archive_form
    from tools.agent.session.kit import store_data_dir

    return load_archive_form(_health_user_id(), data_root=store_data_dir())


def save_user_health(patient: Any, revision: str) -> dict[str, Any]:
    from tools.agent.health.archive import save_archive_form
    from tools.agent.session.kit import store_data_dir

    return save_archive_form(
        _health_user_id(), data_root=store_data_dir(), patient=patient, revision=revision,
    )


def clear_user_health(revision: str) -> dict[str, Any]:
    from tools.agent.health.archive import clear_archive, hold_archive, load_archive_form
    from tools.agent.session.kit import store_data_dir

    user_id = _health_user_id()
    root = store_data_dir()
    with hold_archive(user_id, data_root=root):
        clear_archive(user_id, data_root=root, revision=revision)
        return load_archive_form(user_id, data_root=root)


def export_user_health(passphrase: Any) -> dict[str, str]:
    from tools.agent.health.archive import ArchiveError, export_archive
    from tools.agent.session.kit import store_data_dir

    if not isinstance(passphrase, str) or not passphrase.strip():
        raise ArchiveError("口令不能空")
    if USER.get("bound"):
        from tools.agent.health.local_user import LocalUserError, export_bundle

        try:
            path = export_bundle(store_data_dir(), _health_user_id(), passphrase)
        except LocalUserError as exc:
            raise ArchiveError(str(exc)) from exc
        return {"file": path.name}
    return export_archive(_health_user_id(), data_root=store_data_dir(), passphrase=passphrase)


def import_user_health(data: dict[str, Any]) -> dict[str, Any]:
    from tools.agent.health.archive import (
        ArchiveError,
        hold_archive,
        import_archive,
        load_archive_form,
    )
    from tools.agent.session.kit import store_data_dir

    if USER.get("bound"):
        from tools.agent.health.local_user import LocalUserError, import_bundle

        name = data.get("file")
        passphrase = data.get("passphrase")
        if not isinstance(name, str) or not isinstance(passphrase, str) or Path(name).name != name:
            raise ArchiveError("导出包不合法")
        if not passphrase.strip():
            raise ArchiveError("口令不能空")
        root = store_data_dir()
        try:
            return import_bundle(
                root,
                _health_user_id(),
                root / "exports" / name,
                passphrase,
                confirm=data.get("confirm") is True,
            )
        except LocalUserError as exc:
            raise ArchiveError(str(exc)) from exc
    passphrase = data.get("passphrase")
    health = data.get("health")
    log = data.get("log")
    digest = data.get("hmac")
    if not all(isinstance(item, str) for item in (passphrase, health, log, digest)):
        raise ArchiveError("导出包不合法")
    if not passphrase.strip():
        raise ArchiveError("口令不能空")
    user_id = _health_user_id()
    root = store_data_dir()
    with hold_archive(user_id, data_root=root):
        import_archive(
            user_id,
            data_root=root,
            bundle={"health": health, "log": log, "hmac": digest},
            passphrase=passphrase,
        )
        return load_archive_form(user_id, data_root=root)


def _dispatch_health(path: str, data: Any) -> dict[str, Any]:
    from tools.agent.health.archive import ArchiveError

    if not isinstance(data, dict):
        raise ArchiveError("档案请求不合法")
    if path == "/api/user/health/load":
        return load_user_health()
    if path == "/api/user/health/log":
        return read_user_health_log()
    if path == "/api/user/health/save":
        if "patient" not in data:
            raise ArchiveError("缺少 patient")
        revision = data.get("revision")
        if not isinstance(revision, str):
            raise ArchiveError("缺少档案摘要")
        return save_user_health(data.get("patient"), revision)
    if path == "/api/user/health/clear":
        revision = data.get("revision")
        if not isinstance(revision, str):
            raise ArchiveError("缺少档案摘要")
        return clear_user_health(revision)
    if path == "/api/user/health/export":
        return export_user_health(data.get("passphrase"))
    if path == "/api/user/health/import":
        return import_user_health(data)
    raise ArchiveError("没有这个路径")


def _release_user_turn() -> None:
    """强退和未决提案还要用到开轮快照。其他轮次结束后立即释放。"""
    from tools.agent.change_chain.host import confirm_payload

    with _USER_IDLE:
        session = USER.get("session")
        try:
            if isinstance(session, dict) and not closing() and not confirm_payload(session)["items"]:
                session.pop("turn_snapshot", None)
        finally:
            USER["cancel"] = None
            USER["running"] = False
            _USER_IDLE.notify_all()


def _archive_session(operation_id: Any) -> dict[str, Any]:
    """调用方持有 LOCK，核对后在同一临界区内占用执行位。"""
    from tools.agent.change_chain.host import confirm_payload
    from tools.agent.session.turn_snapshot import assert_accepting

    assert_accepting()
    if USER["running"]:
        raise FrontendConfigError("上一问还在跑")
    session = USER.get("session")
    if (not isinstance(session, dict) or not isinstance(operation_id, str)
            or confirm_payload(session, user_view=True).get("operation_id") != operation_id):
        raise TurnUncertain("确认区已变化，请刷新核对")
    return session


def cancel_user_archive(prefs: dict[str, Any], operation_id: Any) -> dict[str, Any]:
    """丢掉确认区。不写档案。"""
    with LOCK:
        session = _archive_session(operation_id)
        USER["running"] = True
    try:
        from tools.agent.change_chain.host import cancel_confirm

        cancel_confirm(session)
    finally:
        _release_user_turn()
    return user_session_view(session, prefs)


def submit_user_archive(labels: Any, custom: str, prefs: dict[str, Any], operation_id: Any) -> dict[str, Any]:
    """勾选结果。自定义框有字时不写档案。"""
    if not isinstance(labels, list) or any(not isinstance(item, str) for item in labels):
        raise FrontendConfigError("labels 必须是字符串列表")
    from tools.runtime.llm import RunCancelled

    slot = CancelSlot() if str(custom or "").strip() else None
    with LOCK:
        session = _archive_session(operation_id)
        USER["cancel"] = slot
        USER["running"] = True
    try:
        from tools.agent.change_chain.host import submit_confirm

        with ExitStack() as resources:
            if slot is not None:
                bind_job_cancel(slot)
                resources.callback(clear_job_cancel)
            submit_confirm(
                session,
                checked=labels,
                custom=custom,
                answer_lang=prefs["answer_lang"],
                complete_fn=None,
                repo=ROOT,
            )
    except RunCancelled as exc:
        raise FrontendConfigError("已终止") from exc
    finally:
        _release_user_turn()
    return user_session_view(session, prefs)


def resume_demo_user(prefs: dict[str, Any], user_id: str) -> dict[str, Any]:
    """载入这种档案对应的用户。有进行中的会话就打开，没有就新建。"""
    from tools.agent.session.files import load_session
    from tools.agent.session.index import active_session_id
    from tools.agent.session.kit import store_data_dir
    from tools.agent.session.theme import new_session

    _audience_of_user(user_id)
    root = store_data_dir()
    _ensure_live_user(user_id)
    with LOCK:
        if USER["running"]:
            raise FrontendConfigError("上一问还在跑")
    active = active_session_id(user_id, data_root=root)
    if active:
        session = load_session(user_id, active, data_root=root)
    else:
        session = new_session(repo=ROOT, user_id=user_id, data_root=root)
    _apply_patient_live(session, prefs)
    with LOCK:
        if USER["running"]:
            raise FrontendConfigError("上一问还在跑")
        _activate_session(session)
        USER["user_id"] = user_id
        USER["prefs"] = _memory_prefs(prefs)
    return user_session_view(session, prefs)


def run_user_turn(
    query: str, prefs: dict[str, Any], *, client: str = "", receipt: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """把这一句交给主 agent。出口没通过则不把这句放进对话。

    同一问同时写给用户页进度流和操作台事件流。操作台自己的任务在跑时不插进那条流。
    """
    from tools.agent.change_chain.host import finish_pending_write, status_of
    from tools.agent.session.main_turn import run_main_turn
    from tools.agent.session.progress import bind_progress, reset_progress
    from tools.agent.session.turn_snapshot import assert_accepting, capture_turn
    from tools.route.route import RouteError
    from tools.runtime.llm import RunCancelled
    from tools.vector.store import StoreError

    text = str(query or "").strip()
    if not text:
        raise FrontendConfigError("先写下这一句")
    slot = CancelSlot()
    tracer = None
    terminal = "error"
    with LOCK:
        assert_accepting()
        session = USER.get("session")
        receipts = USER.get("receipts")
        if receipt:
            scope, send_id = receipt
            if not session or not receipts or scope != receipts.scope:
                raise TurnUncertain("会话已切换，请刷新核对")
            packed = json.dumps([text, prefs, client], sort_keys=True).encode()
            key = (send_id, hashlib.sha256(packed).digest())
            if send_id in receipts.seen:
                if USER["running"] or key != receipts.latest:
                    raise TurnUncertain("请刷新核对这一问的结果")
                if receipts.library_unavailable:
                    raise LibraryUnavailable()
                if receipts.answer_failed is None:
                    raise TurnUncertain("请刷新核对这一问的结果")
                # 确认区可能已提交或取消，只重建当前视图。
                view = user_session_view(session, USER["prefs"])
                if receipts.answer_failed:
                    view["answer_failed"] = True
                return view
        if USER["running"]:
            raise FrontendConfigError("上一问还在跑")
        if receipts:
            receipts.latest = key if receipt else None
            receipts.answer_failed = None
            receipts.library_unavailable = False
            if receipt:
                receipts.seen.add(send_id)
        user_id = str(USER["user_id"])
        job_busy = JOB["state"] == "running"
        USER["cancel"] = slot
        USER["running"] = True
    try:
        if not isinstance(session, dict):
            opened = open_user_session(prefs, user_id, owner=slot)
            with LOCK:
                session = USER["session"]
            if not isinstance(session, dict):
                raise FrontendConfigError(str(opened))
        audience = _audience_of_user(str(session.get("user_id") or user_id))
        finish_pending_write(session)
        capture_turn(session)
        patient = _apply_patient_live(session, prefs)
        with LOCK:
            USER["prefs"] = _memory_prefs(prefs)
        if not job_busy:
            tracer = begin_user_trace()
        if tracer is not None:
            origin = "像素诊室" if client == "pixel" else "用户界面"
            publish({"kind": "query", "text": text, "patient": "", "action": "execute", "run": 0})
            publish({"kind": "line", "text": "%s发问：%s\n" % (origin, text)})

        def _emit(event: dict[str, Any]) -> None:
            if event.get("type") == "fills" and audience != "professional":
                return
            publish_user(event)

        with ExitStack() as resources:
            token = bind_progress(_emit)
            resources.callback(reset_progress, token)
            bind_job_cancel(slot)
            resources.callback(clear_job_cancel)
            out = run_main_turn(
                query=text,
                answer_mode=prefs["answer_mode"],
                patient=patient,
                audience=audience,
                answer_lang=prefs["answer_lang"],
                repo=ROOT,
                reasoning_effort=None if prefs["answer_mode"] == "rapid" else prefs["reasoning_effort"],
                enable_thinking=False if prefs["answer_mode"] == "rapid" else None,
                session=session,
                user_id=str(session.get("user_id") or user_id),
                tracer=tracer,
            )
        saved = out.get("session")
        if isinstance(saved, dict):
            session = saved
            with LOCK:
                USER["session"] = saved
        no_answer = not str(out.get("projected") or "").strip()
        if no_answer:
            if slot.cancelled:
                raise RunCancelled("已终止")
            chain = status_of(session)
            if chain == "failed":
                raise FrontendConfigError("档案变更提案失败")
            if chain not in {"proposed", "empty"}:
                raise FrontendConfigError("这一问没有通过出口")
        view = user_session_view(session, prefs)
        failed = no_answer and out.get("status") == "failed"
        if receipt:
            with LOCK:
                receipts.answer_failed = failed
        if failed:
            view["answer_failed"] = True
            if tracer is not None:
                publish({"kind": "error", "text": "这一问没有通过出口"})
            return view
        if tracer is not None:
            publish({"kind": "done"})
        terminal = "done"
        return view
    except (RetrievalConfigError, RouteError, StoreError) as exc:
        if receipt:
            with LOCK:
                receipts.library_unavailable = True
        if tracer is not None:
            publish({"kind": "error", "text": str(exc)})
        raise LibraryUnavailable() from exc
    except RunCancelled as exc:
        terminal = "cancelled"
        if tracer is not None:
            publish({"kind": "cancelled", "text": "已终止这一问。"})
        raise FrontendConfigError("已终止") from exc
    except Exception as exc:
        if tracer is not None:
            publish({"kind": "error", "text": str(exc)})
        raise
    finally:
        try:
            publish_user({"type": "turn", "state": terminal})
        finally:
            _release_user_turn()


def cancel_user_turn() -> dict[str, Any]:
    with LOCK:
        slot = USER.get("cancel")
    if isinstance(slot, CancelSlot):
        slot.cancel()
    return current_user_view()


def patient_names() -> list[str]:
    names = []
    for path in sorted(DEMOS.glob("*.yaml")):
        if path.name == "ask_user_replies.yaml":
            continue
        names.append(path.name)
    return names


def reply_catalog() -> dict[str, Path]:
    found: dict[str, Path] = {}
    default = (DEMOS / "ask_user_replies.yaml").resolve()
    if default.is_file() and default.parent == DEMOS.resolve():
        found["demos/ask_user_replies.yaml"] = default
    if REPLY_ASSETS.is_dir():
        for path in sorted(REPLY_ASSETS.glob("m6_replies_*.yaml")):
            resolved = path.resolve()
            if resolved.parent == REPLY_ASSETS.resolve():
                found[f"assets/{path.name}"] = resolved
    return found


def session_reply_catalog() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in sorted(DEMOS.glob("session_followup*.yaml")):
        resolved = path.resolve()
        if resolved.parent == DEMOS.resolve() and resolved.is_file():
            found[f"demos/{path.name}"] = resolved
    return found


def options_payload() -> dict[str, Any]:
    from tools.agent.health.archive import DEMO_PROFILES, demo_user_id
    from tools.agent.thought_chain.config import load_agent, loop_bool, loop_effort, loop_lang

    agent = load_agent(repo=ROOT)
    thinking = loop_bool(agent, "enable_thinking")
    loop = agent["loop"]
    trace = loop["trace"]
    if trace not in {"full", "compact"}:
        raise FrontendConfigError("loop.trace 必须是 full|compact")
    return {
        "chain": "on" if loop_bool(agent, "chain") else "off",
        "reasoning_effort": loop_effort(agent),
        "enable_thinking": "on" if thinking else "off",
        "answer_lang": loop_lang(agent),
        "users": [
            {
                "key": profile,
                "public_id": demo_user_id(profile, "public"),
                "professional_id": demo_user_id(profile, "professional"),
            }
            for profile, _seed in DEMO_PROFILES
        ],
        "trace": trace,
        "ask_replies": list(reply_catalog()),
        "session_followup": list(session_reply_catalog()),
    }


def _console_archive(user_id: str) -> dict[str, Any]:
    """操作台按 user_id 读密文档案。没有正文时返回空映射，不拿 yaml。"""
    from tools.agent.health.archive import archive_has_text, open_archive
    from tools.agent.session.kit import store_data_dir

    _ensure_live_user(user_id)
    plain = open_archive(user_id, data_root=store_data_dir())
    if not archive_has_text(plain):
        return {}
    return plain


def preview_user_archive(user_id: str) -> dict[str, Any]:
    """选中用户后立刻看见这份固定档案。不跑思考链。"""
    audience = _audience_of_user(user_id)
    plain = _console_archive(user_id)
    return {
        "user_id": user_id,
        "audience": audience,
        "slots": flatten_patient(plain),
    }


def _console_session(user_id: str, *, fresh: bool) -> dict[str, Any]:
    """操作台换用户就换到这个用户的会话。同一用户继续用内存里的这一场。"""
    from tools.agent.session.files import load_session
    from tools.agent.session.index import active_session_id
    from tools.agent.session.kit import store_data_dir
    from tools.agent.session.theme import new_session

    root = store_data_dir()
    _ensure_live_user(user_id)
    if fresh:
        return new_session(repo=ROOT, user_id=user_id, data_root=root)
    with LOCK:
        memory = JOB.get("session")
    if (
        isinstance(memory, dict)
        and str(memory.get("user_id") or "") == user_id
        and isinstance(memory.get("slots"), dict)
    ):
        return memory
    active = active_session_id(user_id, data_root=root)
    if active:
        return load_session(user_id, active, data_root=root)
    return new_session(repo=ROOT, user_id=user_id, data_root=root)


def _trace_mode(data: dict[str, Any]) -> str:
    """页面没带 trace 时用 loop.trace。带了就必须是 full 或 compact。"""
    if "trace" not in data or data["trace"] in ("", None):
        from tools.agent.thought_chain.config import load_agent

        loop = load_agent(repo=ROOT)["loop"]
        mode = loop["trace"]
    else:
        mode = data["trace"]
    if mode not in {"full", "compact"}:
        raise FrontendConfigError("trace 必须是 full|compact")
    return mode


def parse_run(data: dict[str, Any]) -> dict[str, Any]:
    """校验前端提交。非法值直接失败，不改成默认。"""
    action = str(data.get("action") or "")
    required = [
        "query",
        "intent",
        "chain",
        "state",
        "reasoning_effort",
        "enable_thinking",
        "answer_lang",
        "user_id",
    ]
    if not action:
        required.extend(["route", "followup_source", "followup_replies", "followup_text", "run_session"])
    missing = [key for key in required if key not in data]
    if missing:
        raise FrontendConfigError("缺少 " + "、".join(missing))
    query = data["query"]
    if not isinstance(query, str):
        raise FrontendConfigError("问题必须是字符串")
    query = query.strip()
    if len(query) > int(RUNTIME["query_max_chars"]):
        raise FrontendConfigError("问题超过 query_max_chars")
    intent = data["intent"]
    if intent not in {"medical", "non_medical"}:
        raise FrontendConfigError("intent 必须是 medical|non_medical")
    chain = data["chain"]
    if chain not in {"on", "off"}:
        raise FrontendConfigError("chain 必须是 on|off")
    fill_mode = data.get("fill_mode") or "comprehensive"
    if fill_mode not in {"comprehensive", "detailed"}:
        raise FrontendConfigError("fill_mode 必须是 comprehensive|detailed")
    state = data.get("state") or "stateless"
    if state not in {"stateless", "stateful"}:
        raise FrontendConfigError("state 必须是 stateless|stateful")
    effort = data["reasoning_effort"]
    if effort not in {"low", "high", "max"}:
        raise FrontendConfigError("reasoning_effort 必须是 low|high|max")
    thinking = data["enable_thinking"]
    if thinking not in {"on", "off"}:
        raise FrontendConfigError("enable_thinking 必须是 on|off")
    lang = data["answer_lang"]
    if lang not in {"zh", "en"}:
        raise FrontendConfigError("answer_lang 必须是 zh|en")
    user_id = data["user_id"]
    if not isinstance(user_id, str):
        raise FrontendConfigError("user_id 不合法")
    if USER.get("bound"):
        if user_id != str(USER["user_id"]):
            raise FrontendConfigError("user_id 不合法")
    elif user_id not in _DEMO_USERS:
        raise FrontendConfigError("user_id 不合法")
    reply_key = data.get("ask_replies", "")
    if not isinstance(reply_key, str):
        raise FrontendConfigError("ask_replies 必须是字符串")
    chain_on = chain == "on"
    question_state = state if intent == "medical" and chain_on else None
    patient_path = None
    reply_path = None
    if reply_key:
        catalog = reply_catalog()
        if reply_key not in catalog:
            raise FrontendConfigError("追问回答不在允许的文件里")
        reply_path = catalog[reply_key]
    if chain_on and thinking == "off":
        raise FrontendConfigError("开启填链时不能关思考开关")
    actions = {"cache", "execute", "fresh"}
    if action and action not in actions:
        raise FrontendConfigError("action 必须是 cache|execute|fresh")
    route = data.get("route") or "fill_chain"
    if not action and route not in {"fill_chain", "full", "rethink"}:
        raise FrontendConfigError("route 必须是 fill_chain|full|rethink")
    followup_source = data.get("followup_source") or "none"
    if followup_source not in {"none", "replies", "manual"}:
        raise FrontendConfigError("followup_source 必须是 none|replies|manual")
    followup_key = data.get("followup_replies") or ""
    if not isinstance(followup_key, str):
        raise FrontendConfigError("followup_replies 必须是字符串")
    followup_text = data.get("followup_text") or ""
    if not isinstance(followup_text, str):
        raise FrontendConfigError("followup_text 必须是字符串")
    run_session = data.get("run_session") or ("on" if action else "")
    if run_session not in {"on", "off"}:
        raise FrontendConfigError("run_session 必须是 on|off")
    if followup_source == "replies" and followup_text.strip():
        raise FrontendConfigError("夹具追问和手工追问不能同用")
    if followup_source == "manual" and followup_key.strip():
        raise FrontendConfigError("夹具追问和手工追问不能同用")
    session_reply_path = None
    session_query = query
    session_replies: list[str] = []
    if action == "cache" and not query:
        raise FrontendConfigError("这一句不能为空")
    if action:
        session_query = query
        session_replies = [query] if query else []
    if not action and route == "fill_chain" and not query:
        raise FrontendConfigError("问题不能为空")
    if route in {"full", "rethink"}:
        if followup_source == "replies":
            catalog = session_reply_catalog()
            if followup_key not in catalog:
                raise FrontendConfigError("会话追问夹具不在允许的文件里")
            session_reply_path = catalog[followup_key]
            from tools.agent.session.probe import load_followup_replies

            lines = load_followup_replies(session_reply_path)
            session_replies = lines
            session_query = "\n".join(lines)
        elif followup_source == "manual":
            session_query = followup_text.strip()
            if not session_query:
                raise FrontendConfigError("手工追问不能为空")
            session_replies = [session_query]
        elif not session_query:
            raise FrontendConfigError("问题不能为空")
        else:
            session_replies = [session_query]
        if intent != "medical":
            raise FrontendConfigError("会话追问只接受 medical")
    return {
        "query": query,
        "session_query": session_query,
        "session_replies": session_replies,
        "intent": intent,
        "chain": chain_on,
        "question_state": question_state,
        "reasoning_effort": effort,
        "enable_thinking": thinking == "on",
        "answer_lang": lang,
        "patient_path": patient_path,
        "patient_name": user_id,
        "user_id": user_id,
        "archive_loaded": False,
        "ask_replies_path": reply_path,
        "ask_replies": reply_key,
        "route": route,
        "action": action,
        "flush": action == "execute",
        "fresh": action == "fresh",
        "trace": _trace_mode(data),
        "one_sentence_chain": data.get("one_sentence_chain") is True,
        "fill_mode": fill_mode,
        "followup_source": followup_source,
        "followup_replies": followup_key,
        "followup_text": followup_text.strip(),
        "run_session": False if action == "portrait_only" else (True if action else run_session == "on"),
        "session_reply_path": session_reply_path,
        "answer_mode": str(data.get("answer_mode") or "").strip(),
    }


def live_board(out: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    disclosed = out.get("disclose")
    if not isinstance(disclosed, dict):
        raise FrontendConfigError("思考链没有返回披露")
    if spec["intent"] == "non_medical":
        flag = "非医学，不走填链"
    elif not spec["chain"]:
        flag = "关闭填链，开场后直答"
    elif spec.get("archive_loaded"):
        flag = "已载入个体档案"
    else:
        flag = "固定档案是空的"
    effort = {"low": "低", "high": "高", "max": "最高"}[spec["reasoning_effort"]]
    meta = [
        ["这一问", spec["query"]],
        ["意图", "医学" if spec["intent"] == "medical" else "非医学"],
        ["填链", "开启" if spec["chain"] else "关闭"],
        ["个体档案", "已载入" if spec.get("archive_loaded") else "空档案"],
        ["思考强度", effort],
        ["思考开关", "开" if spec["enable_thinking"] else "关"],
        ["回答语言", "中文" if spec["answer_lang"] == "zh" else "英文"],
        ["用户", spec.get("user_id") or "未选"],
        ["追踪", spec["trace"]],
        ["一句一链", "开" if spec["one_sentence_chain"] else "关"],
        ["填槽步长", "详细" if spec.get("fill_mode") == "detailed" else "综合"],
    ]
    patient = disclosed.get("patient") if isinstance(disclosed.get("patient"), dict) else {}
    portrait = disclosed.get("portrait") if isinstance(disclosed.get("portrait"), dict) else {}
    board = shell(
        flag,
        flatten_patient(patient),
        meta,
        portrait,
        disclosed.get("opening_recall"),
        disclosed.get("appended_recall"),
    )
    board["projected"] = board["answer"]
    return board


def session_board(out: dict[str, Any], spec: dict[str, Any], patient: dict[str, Any]) -> dict[str, Any]:
    """追问结果铺到查房台。画像链态度与既往块可见。"""
    intent = str(out.get("portrait_intent") or "")
    flags = {
        "cache": "已记入会话窗口",
        "execute": "执行",
        "fresh": "另起空会话",
    }
    intent_zh = {
        "ask_only": "仅追问",
        "apply_current_echo": "采用新画像",
        "reject_current_echo": "拒绝新画像",
    }
    meta = [
        ["这一问", spec["session_query"] or "（确认，不再加一句）"],
        ["动作", spec.get("action") or spec["route"]],
        ["意图", "由主 agent 判断" if spec.get("answer_mode") else ("医学" if spec["intent"] == "medical" else "非医学")],
        ["填链", {
            "rapid": "关闭，关链直答",
            "fast": "关闭，关链直答",
            "auto": "由主 agent 选择",
            "deliberate": "开启",
        }.get(str(spec.get("answer_mode") or ""), "开启" if spec["chain"] else "关闭，直接回答")],
        ["画像态度", intent_zh.get(intent, intent) or "（关链不填画像）"],
        ["跑分析链", "是" if spec["chain"] and spec["run_session"] else "否"],
        ["个体档案", "已载入" if spec.get("archive_loaded") else "空档案"],
        ["回答语言", "中文" if spec["answer_lang"] == "zh" else "英文"],
        ["用户", spec.get("user_id") or "未选"],
        ["追问来源", spec["followup_source"]],
    ]
    portrait = out.get("portrait") if isinstance(out.get("portrait"), dict) else {}
    session_for_flag = out.get("session") if isinstance(out.get("session"), dict) else {}
    route_tools = [
        name
        for row in (session_for_flag.get("routes") or [])
        for name in (row.get("tools") or [])
    ]
    if spec.get("answer_mode"):
        if "execute(direct)" in route_tools:
            flag = "关链直答"
        elif "execute(chain)" in route_tools:
            flag = "跑链"
        elif any(row.get("intent") == "non_medical" for row in (session_for_flag.get("routes") or [])):
            flag = "非医疗直接回答"
        else:
            flag = "已记账"
    elif spec["intent"] != "medical":
        flag = "非医疗直接回答"
    elif not spec["chain"] and str(out.get("status") or "") == "filled":
        flag = "关链直答"
    else:
        key = spec.get("action") or spec["route"]
        flag = flags.get(key, key)
    board = shell(
        flag,
        flatten_patient(patient),
        meta,
        portrait,
        out.get("opening_recall"),
        out.get("appended_recall"),
    )
    board["portrait_intent"] = intent
    board["followup"] = out.get("followup") or {}
    board["projected"] = str(out.get("projected") or board["answer"])
    board["answer"] = board["projected"]
    board["log_record"] = out.get("log_record") or {}
    board["model_raw"] = out.get("model_raw") or {}
    board["harness"] = out.get("harness")
    board["recall_bucket"] = out.get("recall_bucket") or []
    board["session_dialog_id"] = {
        "session_id": str(out.get("session_id") or ""),
        "dialog_id": int(out.get("dialog_id") or 0),
    }
    board["rethink_pre_review"] = out.get("rethink_pre_review")
    board["pending_replies"] = list(out.get("pending_replies") or [])
    board["previous_echo"] = list(out.get("previous_echo") or [])
    board["status"] = str(out.get("status") or "")
    board["tri_state"] = tri_state_rows(out.get("slot_ledger") or {})
    session = out.get("session") if isinstance(out.get("session"), dict) else {}
    board["ledger"] = business_ledger(session)
    board["session_page"] = {
        "portrait": session.get("slots") or {},
        "recall": session.get("recall") or [],
        "hint_collections": list(session.get("hint_collections") or []),
    }
    from tools.agent.session.result import peek_model_context

    bound_user = str(session.get("user_id") or spec.get("user_id") or "")
    shown_audience = _audience_of_user(bound_user) if bound_user else "public"
    board["model_context"] = peek_model_context(session, shown_audience, repo=ROOT)
    board["routes"] = list(session.get("routes") or [])
    return board


def _load_demo_file(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    from tools.agent.thought_chain.patient import load_demo

    demo = load_demo(path)
    if not isinstance(demo, dict):
        raise FrontendConfigError("demo 不是映射")
    return demo


def _patient_from_path(path: Path | None) -> dict[str, Any]:
    demo = _load_demo_file(path)
    if not demo:
        return {}
    patient = demo.get("patient") or demo.get("slots") or {}
    if not isinstance(patient, dict):
        raise FrontendConfigError("demo 缺 patient")
    return patient


def _demo_user_id(path: Path | None) -> str:
    """虚拟用户取 demos 档案的 id。没有档案就没有 user_id。"""
    return str(_load_demo_file(path).get("id") or "")


def run_job(spec: dict[str, Any], slot: CancelSlot) -> None:
    from tools.agent.session.errors import SessionError
    from tools.agent.session.followup import answer_non_medical, cache_query, execute
    from tools.agent.session.reply import speak_and_close
    from tools.agent.session.theme import new_session
    from tools.agent.thought_chain.config import ThoughtChainError
    from tools.agent.thought_chain.loop import run_thought_chain
    from tools.runtime.audit import AuditError
    from tools.runtime.config import ProviderConfigError
    from tools.runtime.llm import ProviderError, RunCancelled

    def emit(event: dict[str, Any]) -> None:
        publish(event)

    bind_job_cancel(slot)
    session_snap = None
    prior_session = None
    board = None
    state, err = "error", "这一问没有收口"
    try:
        with LOCK:
            run_id = int(JOB["run"])
        emit(
            {
                "kind": "query",
                "text": str(spec.get("session_query") or spec.get("query") or ""),
                "patient": str(spec.get("patient_name") or ""),
                "action": str(spec.get("action") or ""),
                "run": run_id,
            }
        )
        action = str(spec.get("action") or "")
        user_id = str(spec["user_id"])
        patient = _console_archive(user_id)
        spec["archive_loaded"] = bool(patient)
        audience = _audience_of_user(user_id)
        if action in {"cache", "execute", "fresh"}:
            with LOCK:
                memory = JOB.get("session")
            if isinstance(memory, dict):
                prior_session = copy.deepcopy(memory)
            bound = _console_session(user_id, fresh=action == "fresh")
            tracer = make_board_trace(emit, spec.get("trace") or "full")
            chain_on = bool(spec["chain"])
            typed = str(spec.get("session_query") or spec.get("query") or "").strip()
            if spec.get("answer_mode") and action != "fresh":
                if not typed:
                    raise FrontendConfigError("先在对话框里写这一句")
                from tools.agent.session.main_turn import run_main_turn

                emit({"kind": "line", "text": "主 agent 按回答模式处理\n"})
                out = run_main_turn(
                    query=typed,
                    answer_mode=str(spec["answer_mode"]),
                    patient=patient or None,
                    fill_mode=spec.get("fill_mode") or "comprehensive",
                    audience=audience,
                    answer_lang=spec["answer_lang"],
                    repo=ROOT,
                    tracer=tracer,
                    session=bound,
                    reasoning_effort=spec["reasoning_effort"],
                    enable_thinking=spec["enable_thinking"],
                    user_id=user_id,
                )
            elif action == "fresh":
                session = bound
                emit({"kind": "line", "text": "已另起空会话\n"})
                out = {
                    "status": "fresh",
                    "session": session,
                    "projected": "",
                    "pending_replies": [],
                    "recall_bucket": [],
                    "slot_ledger": session["slots"],
                    "session_id": session["session_id"],
                    "dialog_id": 0,
                    "portrait": {},
                    "opening_recall": {},
                    "appended_recall": {},
                    "log_record": {},
                    "model_raw": {},
                    "harness": None,
                    "followup": {},
                    "rethink_pre_review": None,
                    "previous_echo": [],
                }
            elif spec["intent"] != "medical":
                if not typed:
                    raise FrontendConfigError("先在对话框里写这一句")
                emit({"kind": "line", "text": "非医疗，直接回答\n"})
                out = answer_non_medical(
                    query=typed,
                    answer_lang=spec["answer_lang"],
                    repo=ROOT,
                    session=bound,
                    tracer=tracer,
                    user_id=user_id,
                    audience=audience,
                )
            elif action == "cache":
                if not typed:
                    raise FrontendConfigError("先在对话框里写这一句")
                emit({"kind": "line", "text": "记入会话窗口\n"})
                out = cache_query(
                    query=typed,
                    repo=ROOT,
                    session=bound,
                    user_id=user_id,
                )
                emit({
                    "kind": "line",
                    "text": "会话窗口已有 %s 句\n" % len(out.get("pending_replies") or []),
                })
            else:
                pending = [
                    str(item).strip()
                    for item in (bound.get("pending_replies") or [])
                    if str(item).strip()
                ]
                if not typed and not pending:
                    raise FrontendConfigError("先写这一句，或先记账")
                mode = "chain" if chain_on else "direct"
                emit({"kind": "line", "text": ("跑链\n" if chain_on else "直答\n")})
                mode_kwargs = {}
                if spec.get("answer_mode"):
                    mode_kwargs["answer_mode"] = spec["answer_mode"]
                out = execute(
                    query=typed,
                    patient=patient or None,
                    mode=mode,
                    fill_mode=spec.get("fill_mode") or "comprehensive",
                    audience=audience,
                    answer_lang=spec["answer_lang"],
                    repo=ROOT,
                    tracer=tracer,
                    session=bound,
                    reasoning_effort=spec["reasoning_effort"],
                    enable_thinking=spec["enable_thinking"],
                    user_id=user_id,
                    **mode_kwargs,
                )
                spoken = speak_and_close(
                    out["session"],
                    typed,
                    str(out.get("tool_message") or ""),
                    answer_lang=spec["answer_lang"],
                    repo=ROOT,
                    complete_fn=None,
                    dialog_id=int(out.get("dialog_id") or 0),
                    failed=out.get("status") != "filled",
                )
                out["projected"] = spoken
                if out.get("status") != "buffering":
                    emit({
                        "kind": "line",
                        "text": "召回桶 %s 条\n" % len(out.get("recall_bucket") or []),
                    })
            session_snap = out.get("session")
            board = session_board(out, spec, patient)
        else:
            if not spec["chain"]:
                raise FrontendConfigError("关链直答请用记账后的执行，并把填链关掉。思考图不再直答。")
            out = run_thought_chain(
                query=spec["query"],
                intent=spec["intent"],
                chain_id="medical",
                patient=patient or None,
                repo=ROOT,
                tracer=make_board_trace(emit, spec.get("trace") or "full"),
                disclose=True,
                chain=True,
                reasoning_effort=spec["reasoning_effort"],
                enable_thinking=spec["enable_thinking"],
                answer_lang=spec["answer_lang"],
            )
            board = live_board(out, spec)
            disclosed = out.get("disclose") if isinstance(out.get("disclose"), dict) else {}
            session_snap = {
                "last_portrait": disclosed.get("portrait"),
                "previous_echo": [],
                "last_echo": None,
                "opening_recall": disclosed.get("opening_recall") or {},
                "appended_recall": disclosed.get("appended_recall") or {},
            }
        state, err = "done", ""
        with LOCK:
            if board is not None:
                JOB["board"] = board
            if session_snap is not None:
                JOB["session"] = session_snap
        emit({"kind": "done"})
    except RunCancelled:
        board, state, err = None, "cancelled", "已终止这一问。"
        session_snap = prior_session
        emit({"kind": "cancelled", "text": err})
    except (
        ThoughtChainError,
        SessionError,
        AuditError,
        ProviderError,
        ProviderConfigError,
        FrontendConfigError,
    ) as exc:
        board, state, err = None, "error", str(exc)
        emit({"kind": "error", "text": err})
    except Exception as exc:
        board, state, err = None, "error", str(exc)
        emit({"kind": "error", "text": err})
    finally:
        with LOCK:
            JOB["state"] = state
            JOB["error"] = err
            if board is not None:
                JOB["board"] = board
            if session_snap is not None:
                JOB["session"] = session_snap
        clear_job_cancel()


class Handler(BaseHTTPRequestHandler):
    """静态页、选项、当前画面，以及一次思考链运行。"""

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s\n" % (fmt % args))

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), TYPES[".json"])

    def _sse_line(self, payload: dict[str, Any] | None = None, *, comment: str | None = None) -> None:
        if comment is not None:
            self.wfile.write((": %s\n\n" % comment).encode("utf-8"))
        else:
            body = json.dumps(payload, ensure_ascii=False)
            self.wfile.write(("data: %s\n\n" % body).encode("utf-8"))
        self.wfile.flush()

    def _stream_events(self) -> None:
        """操作台的 trace full。连接保持打开，用户页和调试任务都写进同一条流。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True
        idle = int(RUNTIME["stream_idle_sec"])
        queue: Queue = Queue()
        with LOCK:
            JOB["subscribers"].append(queue)
            snapshot = list(JOB["buffer"])
        try:
            last = 0
            for item in snapshot:
                if not isinstance(item, dict):
                    continue
                last = int(item.get("seq") or last)
                self._sse_line(public_event(item))
            while True:
                try:
                    item = queue.get(timeout=idle)
                except Empty:
                    self._sse_line(comment="keepalive")
                    continue
                if not isinstance(item, dict):
                    continue
                seq = int(item.get("seq") or 0)
                if seq <= last:
                    continue
                last = seq
                self._sse_line(public_event(item))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        finally:
            with LOCK:
                subscribers = JOB["subscribers"]
                if queue in subscribers:
                    subscribers.remove(queue)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        cap = int(RUNTIME["query_max_chars"]) * 4 + 8192
        if length < 1 or length > cap:
            raise FrontendConfigError("请求体长度不合法")
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise FrontendConfigError("请求体必须是 JSON 对象")
        return data

    def _stale_user_page(self, *, required: bool = False) -> bool:
        """在实际接收请求的用户进程核对旧标签页。进度流只能在地址中带账号。"""
        if not USER.get("bound"):
            return False
        names = self.headers.get_all("X-MediRAG-User", [])
        names.extend(parse_qs(urlparse(self.path).query, keep_blank_values=True).get("page_user", []))
        if (required or names) and names != [USER["user_id"]]:
            self._json(403, {"error": "登录账号已切换，请关闭旧页面"})
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        required = path in {"/api/board", "/api/events", "/api/job"}
        if path.startswith("/api/") and self._stale_user_page(required=required):
            return
        if path == "/api/board":
            self._json(200, current_board())
            return
        if path == "/api/options":
            self._json(200, options_payload())
            return
        if path == "/api/job":
            with LOCK:
                payload = {
                    "state": JOB["state"],
                    "error": JOB["error"],
                    "run": JOB["run"],
                    "patient": JOB["preview"],
                }
            self._json(200, payload)
            return
        if path == "/api/events":
            self._stream_events()
            return
        if path == "/api/user/progress":
            self._stream_user_progress()
            return
        if path == "/api/user/exit-state":
            self._json(200, exit_state())
            return
        if path == "/api/user/health/exports":
            self._json(200, {"files": list_export_files()})
            return
        if path == "/api/user/session":
            try:
                self._json(200, current_user_view())
            except FrontendConfigError as exc:
                self._json(400, {"error": str(exc)})
            except SessionError as exc:
                self._json(400, {"error": str(exc)})
            return
        if path == "/api/patient":
            qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            users = qs.get("user_id") or [""]
            if len(users) != 1 or not users[0]:
                self._json(400, {"error": "user_id 只能有一个"})
                return
            try:
                shown = preview_user_archive(_read_user_id({"user_id": users[0]}))
            except FrontendConfigError as exc:
                self._json(400, {"error": str(exc)})
                return
            with LOCK:
                JOB["preview"] = shown["user_id"]
            self._json(200, shown)
            return
        name = FILES.get(path)
        if name is None:
            self._send(404, "没有这个路径".encode("utf-8"), "text/plain; charset=utf-8")
            return
        file_path = STATIC / name
        self._send(200, file_path.read_bytes(), TYPES[file_path.suffix])

    def _stream_user_progress(self) -> None:
        """用户页的阶段流。先订阅再等事件，空闲时也不关掉，避免错过画像和召回。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True
        idle = int(RUNTIME["stream_idle_sec"])
        queue: Queue = Queue()
        with LOCK:
            running = bool(USER["running"])
            USER["subscribers"].append(queue)
        try:
            self._sse_line(comment="open")
            if not running:
                self._sse_line({"type": "turn", "state": "idle"})
            while True:
                try:
                    item = queue.get(timeout=idle)
                except Empty:
                    self._sse_line(comment="keepalive")
                    continue
                if not isinstance(item, dict):
                    continue
                self._sse_line(item)
        finally:
            with LOCK:
                subscribers = USER["subscribers"]
                if queue in subscribers:
                    subscribers.remove(queue)

    def _user_post(self, path: str) -> None:
        try:
            data = self._read_json()
            if self._stale_user_page():
                return
            if path == "/api/user/debug":
                from tools.agent.session.diagnostics import history
                from tools.agent.session.kit import store_data_dir

                if not USER.get("bound") or data.get("user_id") != USER["user_id"]:
                    raise FrontendConfigError("请先登录会话所属用户")
                if self.headers.get_content_type() != "application/json":
                    raise FrontendConfigError("请使用 JSON 请求")
                self._json(200, history(store_data_dir(), _read_user_id(data), data))
                return
            if path.startswith("/api/user/health/"):
                self._json(200, _dispatch_health(path, data))
                return
            if path == "/api/user/trackers":
                self._json(200, {"keys": preview_tracker_keys(data.get("patient_custom"))})
                return
            if path == "/api/user/cancel":
                self._json(200, cancel_user_turn())
                return
            if path == "/api/user/session/load":
                self._json(200, load_user_session(str(data.get("session_id") or "")))
                return
            if path == "/api/user/session/delete":
                self._json(200, delete_user_session(str(data.get("session_id") or "")))
                return
            if path == "/api/user/shutdown":
                self._json(200, shutdown_user_process(str(data.get("mode") or "")))
                return
            prefs = _read_prefs(data)
            if path == "/api/user/prefs":
                self._json(200, sync_user_prefs(prefs))
                return
            if path == "/api/user/session":
                self._json(200, open_user_session(prefs, _read_user_id(data)))
                return
            if path == "/api/user/resume":
                self._json(200, resume_demo_user(prefs, _read_user_id(data)))
                return
            if path == "/api/user/archive":
                self._json(200, submit_user_archive(
                    data.get("labels"), str(data.get("custom") or ""), prefs, data.get("operation_id"),
                ))
                return
            if path == "/api/user/archive/cancel":
                self._json(200, cancel_user_archive(prefs, data.get("operation_id")))
                return
            self._json(200, run_user_turn(
                str(data.get("query") or ""), prefs, client=str(data.get("client") or ""),
                receipt=_read_receipt(data),
            ))
        except TurnUncertain as exc:
            self._json(412, {"error": str(exc)})
        except (LibraryUnavailable, RetrievalConfigError):
            self._json(424, {"error": "本机医学库暂时不可用"})
        except (FrontendConfigError, SessionError) as exc:
            code = 409 if "上一问" in str(exc) else 400
            self._json(code, {"error": str(exc)})
        except (json.JSONDecodeError, UnicodeError, ValueError) as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            from tools.agent.health.archive import ArchiveError

            if isinstance(exc, ArchiveError) and (
                path.startswith("/api/user/health/")
                or path in {"/api/user/archive", "/api/user/archive/cancel"}
            ):
                self._json(400, {"error": str(exc)})
                return
            self._json(500, {"error": str(exc)})

    def _cancel_job(self) -> None:
        """关掉这一问正在读的模型流。任务线程自己收口，这里不改画面。"""
        with LOCK:
            slot = JOB.get("cancel")
            running = JOB["state"] == "running"
        if not running or not isinstance(slot, CancelSlot):
            self._json(409, {"error": "现在没有在跑的这一问"})
            return
        slot.cancel()
        self._json(202, {"state": "cancelling"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in {"/api/run", "/api/cancel"} and self._stale_user_page(required=True):
            return
        if path == "/api/cancel":
            self._cancel_job()
            return
        if path in {
            "/api/user/debug",
            "/api/user/session",
            "/api/user/session/load",
            "/api/user/session/delete",
            "/api/user/resume",
            "/api/user/turn",
            "/api/user/cancel",
            "/api/user/prefs",
            "/api/user/archive",
            "/api/user/archive/cancel",
            "/api/user/trackers",
            "/api/user/health/load",
            "/api/user/health/log",
            "/api/user/health/save",
            "/api/user/health/clear",
            "/api/user/health/export",
            "/api/user/health/import",
            "/api/user/shutdown",
        }:
            self._user_post(path)
            return
        if path != "/api/run":
            self._send(404, "没有这个路径".encode("utf-8"), "text/plain; charset=utf-8")
            return
        try:
            spec = parse_run(self._read_json())
        except (FrontendConfigError, json.JSONDecodeError, UnicodeError, ValueError) as exc:
            self._json(400, {"error": str(exc)})
            return
        slot = CancelSlot()
        with LOCK:
            if JOB["state"] == "running":
                self._json(409, {"error": "上一问还在跑"})
                return
            JOB["state"] = "running"
            JOB["error"] = ""
            JOB["run"] = int(JOB["run"]) + 1
            JOB["buffer"] = []
            JOB["cancel"] = slot
            run_id = JOB["run"]
        threading.Thread(target=run_job, args=(spec, slot), daemon=True).start()
        self._json(202, {"state": "running", "run": run_id})


def exit_state() -> dict[str, Any]:
    """登录壳用来决定退出要不要弹窗。"""
    from tools.agent.change_chain.host import pending_sessions
    from tools.agent.health.archive import archive_busy
    from tools.agent.session.kit import store_data_dir

    with LOCK:
        running = bool(USER["running"]) or closing()
        user_id = str(USER["user_id"])
    root = store_data_dir()
    busy = archive_busy(user_id, data_root=root) if user_id else False
    return {"running": running, "confirm": bool(pending_sessions(user_id, root)), "archive_busy": busy}


def list_export_files() -> list[str]:
    from tools.agent.session.kit import store_data_dir

    folder = store_data_dir() / "exports"
    if not folder.is_dir():
        return []
    return sorted(path.name for path in folder.glob("*.json") if path.is_file())


def shutdown_user_process(mode: str) -> dict[str, Any]:
    """空闲直接关。强制关闭先回退，再停这个进程。"""
    if not USER.get("bound"):
        raise FrontendConfigError("没有这个路径")
    if mode == "idle":
        from tools.agent.session.turn_snapshot import idle_exit

        state = exit_state()
        if state["running"] or state["confirm"] or state["archive_busy"]:
            raise FrontendConfigError("需要确认强制关闭")
        session = USER.get("session")
        idle_exit(session if isinstance(session, dict) else {})
    elif mode == "force":
        from tools.agent.change_chain.host import pending_sessions
        from tools.agent.health.archive import hold_archive
        from tools.agent.session.kit import store_data_dir
        from tools.agent.session.turn_snapshot import rollback_open_turn
        from tools.runtime.cancel import mark_closing

        mark_closing()
        with _USER_IDLE:
            _USER_IDLE.wait_for(lambda: not USER["running"])
            user_id = str(USER["user_id"])
            session = USER.get("session")
        root = store_data_dir()
        with hold_archive(user_id, data_root=root):
            if isinstance(session, dict):
                rollback_open_turn(session)
            for other in pending_sessions(user_id, root):
                rollback_open_turn(other)
        with LOCK:
            USER["session"] = None
            USER["cancel"] = None
    else:
        raise FrontendConfigError("退出方式不合法")
    from tools.agent.session.diagnostics import end_authorization
    end_authorization()
    threading.Thread(target=_stop_httpd, daemon=True).start()
    return {"closed": True}


def _stop_httpd() -> None:
    import time

    time.sleep(0.05)
    server = HTTPD.get("server")
    if server is not None:
        server.shutdown()


HTTPD: dict[str, Any] = {"server": None}


def main() -> None:
    from tools.retrieval.offsets import maintenance
    from tools.agent.health.archive import ensure_demo_users
    from tools.agent.session.kit import store_data_dir

    bound = ""
    if len(sys.argv) == 3 and sys.argv[1] == "--user":
        bound = sys.argv[2]
    elif len(sys.argv) != 1:
        raise SystemExit("用法：python tools/frontend/server.py [--user 用户编号]")
    RUNTIME.update(load_config())
    if bound:
        USER["bound"] = True
        USER["user_id"] = bound
        listen = int(RUNTIME["user_port"])
    else:
        ensure_demo_users(store_data_dir(), repo=ROOT)
        listen = int(RUNTIME["port"])
    httpd = ThreadingHTTPServer((RUNTIME["bind"], listen), Handler)
    HTTPD["server"] = httpd
    sys.stderr.write(
        "调试界面 http://%s:%s  只在本机。Windows 端请做 SSH 端口转发。\n"
        % (RUNTIME["bind"], listen)
    )
    try:
        with maintenance(ROOT, RUNTIME["lookup_refresh_sec"]):
            httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
