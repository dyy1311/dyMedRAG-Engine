"""用户本机诊断。观察主循环决策、工具、起草、改写、出口、提案确认、摘要和工具内调用，禁止从会话或模型工具反向读取。"""
from __future__ import annotations

import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import NamedTuple

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tools.agent.session.errors import SessionError
from tools.agent.session.files import resolve_root
from tools.agent.session.index import read_index
from tools.runtime.llm import RunCancelled
from tools.runtime.llm_trace import observe_attempts


class _Grant(NamedTuple):
    replies: bool = False
    steps: bool = False
    proposals: bool = False
    summaries: bool = False
    executor_calls: bool = False
    network: bool = False
    retrieval: bool = False


_LOCK = threading.RLock()
_ENABLED: dict[tuple[Path, str], _Grant] = {}
_GAPS: set[tuple[Path, str]] = set()
_ACTIVE: ContextVar[Decision | None] = ContextVar("active_decision", default=None)
_DAY = 86400
_BUDGET = 100 * 1024 * 1024
_PAGE = 25
_SCHEMA = """CREATE TABLE IF NOT EXISTS decisions (
    turn_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, dialog_id INTEGER,
    started REAL NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('rapid','fast','auto','deliberate')),
    chosen TEXT, model_state TEXT NOT NULL CHECK(model_state IN ('waiting','running','returned','failed','cancelled')),
    host_state TEXT NOT NULL CHECK(host_state IN ('waiting','valid','invalid_json','invalid_tasks',
                                                 'invalid_tool','rejected','failed')),
    outcome TEXT NOT NULL CHECK(outcome IN ('running','filled','failed','cancelled')),
    rolled_back INTEGER NOT NULL DEFAULT 0 CHECK(rolled_back IN (0,1)),
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB
)"""


_REPLY_SCHEMA = """CREATE TABLE IF NOT EXISTS reply_attempts (
    turn_id TEXT NOT NULL REFERENCES decisions(turn_id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL CHECK(attempt IN (1,2)),
    model_state TEXT NOT NULL CHECK(model_state IN ('running','returned','failed','cancelled')),
    host_state TEXT NOT NULL CHECK(host_state IN ('waiting','accepted','rejected','repeated')),
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB, PRIMARY KEY (turn_id, attempt)
)"""


_STEP_SCHEMA = """CREATE TABLE IF NOT EXISTS turn_steps (
    turn_id TEXT NOT NULL REFERENCES decisions(turn_id) ON DELETE CASCADE,
    step INTEGER NOT NULL CHECK(step>0), choice_no INTEGER CHECK(choice_no>0),
    kind TEXT NOT NULL CHECK(kind IN ('choice','tool')),
    source TEXT NOT NULL CHECK(source IN ('model','adapted','required','rapid','periodic')),
    tool TEXT, state TEXT NOT NULL CHECK(state IN ('running','returned','valid','invalid_json','invalid_tool',
        'invalid_tasks','rejected','ok','failed','cancelled','proposed','empty')),
    started REAL NOT NULL, elapsed_ms INTEGER CHECK(elapsed_ms>=0),
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB, PRIMARY KEY (turn_id, step)
)"""


_HOST_ISSUE_SCHEMA = """CREATE TABLE IF NOT EXISTS host_issues (
    turn_id TEXT NOT NULL REFERENCES decisions(turn_id) ON DELETE CASCADE,
    code TEXT NOT NULL, step INTEGER,
    CHECK ((step IS NULL AND code IN ('answer_unattempted','archive_change_unattempted'))
        OR (step IS NOT NULL AND code IN ('archive_materials_failed','archive_chain_failed','archive_points_dropped'))),
    PRIMARY KEY(turn_id,code),
    FOREIGN KEY(turn_id,step) REFERENCES turn_steps(turn_id,step) ON DELETE CASCADE
)"""


_PROPOSAL_SCHEMA = """CREATE TABLE IF NOT EXISTS proposal_events (
    event_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, step INTEGER NOT NULL, operation_id TEXT NOT NULL,
    at REAL NOT NULL, count INTEGER NOT NULL CHECK(count>=0), total INTEGER NOT NULL CHECK(total>=count),
    state TEXT NOT NULL CHECK(state IN ('requested','written','write_failed','sync_uncertain','noted',
        'note_failed','revising','returned','revised','revision_failed','revision_cancelled','cancelled',
        'cancel_failed','discarded','rejected','skipped')),
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB,
    FOREIGN KEY(turn_id,step) REFERENCES turn_steps(turn_id,step) ON DELETE CASCADE
)"""
_SUMMARY_SCHEMA = """CREATE TABLE IF NOT EXISTS summary_events (
    turn_id TEXT NOT NULL REFERENCES decisions(turn_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL CHECK(seq>0), stage TEXT NOT NULL CHECK(stage IN ('choice','draft','rewrite')),
    state TEXT NOT NULL CHECK(state IN ('running','returned','saved','blank','failed','cancelled',
                                        'save_failed','supplement')),
    first_id INTEGER NOT NULL, last_id INTEGER NOT NULL, target INTEGER,
    before_id INTEGER NOT NULL, after_id INTEGER NOT NULL, from_id INTEGER, to_id INTEGER,
    omitted INTEGER NOT NULL CHECK(omitted>=0),
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB, PRIMARY KEY(turn_id,seq)
)"""
_EXECUTOR_SCHEMA = """CREATE TABLE IF NOT EXISTS executor_calls (
    turn_id TEXT NOT NULL, step INTEGER NOT NULL, call_no INTEGER NOT NULL CHECK(call_no>0),
    phase TEXT NOT NULL CHECK(phase IN ('archive','direct','portrait','medical','chain','rewrite')),
    state TEXT NOT NULL CHECK(state IN ('running','returned','parsed','rejected','failed','cancelled')),
    elapsed_ms INTEGER CHECK(elapsed_ms>=0),
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB, PRIMARY KEY(turn_id,call_no),
    FOREIGN KEY(turn_id,step) REFERENCES turn_steps(turn_id,step) ON DELETE CASCADE
)"""
_NETWORK_SCHEMA = """CREATE TABLE IF NOT EXISTS network_attempts (
    network_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL REFERENCES decisions(turn_id) ON DELETE CASCADE,
    parent TEXT NOT NULL CHECK(parent IN ('first','step','reply','summary','executor','proposal')),
    parent_ref TEXT NOT NULL, attempt INTEGER NOT NULL CHECK(attempt>0),
    started REAL NOT NULL, stream INTEGER NOT NULL CHECK(stream IN (0,1)),
    http_status INTEGER, parts INTEGER NOT NULL CHECK(parts>=0), elapsed_ms INTEGER CHECK(elapsed_ms>=0),
    state TEXT NOT NULL CHECK(state IN ('running','ok','http_error','timeout','connection_error','stream_error',
                                        'invalid_response','cancelled','unconfirmed','failed')),
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB
)"""
_RETRIEVAL_SCHEMA = """CREATE TABLE IF NOT EXISTS retrieval_events (
    turn_id TEXT NOT NULL, step INTEGER NOT NULL, seq INTEGER NOT NULL CHECK(seq>0),
    call_no INTEGER, kind TEXT NOT NULL CHECK(kind IN ('opening','tool','input','feedback')),
    method TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('running','ok','empty','failed','cancelled','unresolved')),
    candidates INTEGER, hits INTEGER, kept INTEGER, refs INTEGER, missing INTEGER, elapsed_ms INTEGER,
    detail_state TEXT NOT NULL CHECK(detail_state IN ('off','sealed','expired','unavailable')),
    sealed BLOB, PRIMARY KEY(turn_id,seq),
    FOREIGN KEY(turn_id,step) REFERENCES turn_steps(turn_id,step) ON DELETE CASCADE
)"""
_CHILD_TABLES = ("reply_attempts", "turn_steps", "proposal_events", "summary_events", "executor_calls",
                 "network_attempts", "retrieval_events")


def _seal(key, identity, payload):
    nonce = secrets.token_bytes(12)
    plain = json.dumps(payload, ensure_ascii=False).encode()
    return nonce + AESGCM(key).encrypt(nonce, plain, identity.encode())


def _reply_id(turn, attempt):
    return f"{turn}/reply/{attempt}"


def _key(folder: Path, sid: str) -> bytes:
    # 注册口令是随机生成的 128 位值。按用途、用户、会话与档案导出密钥分离。
    from tools.agent.health.local_user import _passphrase_line

    phrase = _passphrase_line(folder)
    if not re.fullmatch(r"[0-9a-f]{4}(?:-[0-9a-f]{4}){7}", phrase):
        raise SessionError("注册口令不可用")
    scope = f"medirag/decision/v1/{folder.name}/{sid}".encode()
    return hmac.digest(phrase.encode(), scope, "sha256")


@contextmanager
def _database(folder):
    if not folder.is_dir():
        raise SessionError("没有这位用户")
    directory = folder / "debug"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "history.sqlite3"
    with closing(sqlite3.connect(path, timeout=0.1)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(_SCHEMA)
        db.execute(_REPLY_SCHEMA)
        db.execute(_STEP_SCHEMA)
        db.execute(_HOST_ISSUE_SCHEMA)
        db.execute(_PROPOSAL_SCHEMA)
        db.execute(_SUMMARY_SCHEMA)
        db.execute(_EXECUTOR_SCHEMA)
        db.execute(_NETWORK_SCHEMA)
        db.execute(_RETRIEVAL_SCHEMA)
        db.execute("CREATE INDEX IF NOT EXISTS by_network_turn ON network_attempts(turn_id)")
        db.execute("CREATE INDEX IF NOT EXISTS by_proposal_turn ON proposal_events(turn_id,step)")
        db.execute("CREATE INDEX IF NOT EXISTS by_start ON decisions(started)")
        now = time.time()
        db.execute("DELETE FROM decisions WHERE started < ?", (now - 30 * _DAY,))
        for table in _CHILD_TABLES:
            db.execute(f"UPDATE {table} SET sealed=NULL, detail_state='expired' "
                       "WHERE turn_id IN (SELECT turn_id FROM decisions WHERE started < ?) "
                       "AND sealed IS NOT NULL", (now - 7 * _DAY,))
        db.execute("UPDATE decisions SET sealed=NULL, detail_state='expired' "
                   "WHERE started < ? AND sealed IS NOT NULL", (now - 7 * _DAY,))
        yield db


def _trim(db):
    # 各类诊断记录共享用户额度。先清最早已结束轮次的整组原文，状态保留。
    size = db.execute("SELECT coalesce(sum(length(sealed)),0) FROM decisions").fetchone()[0]
    for table in _CHILD_TABLES:
        size += db.execute(f"SELECT coalesce(sum(length(sealed)),0) FROM {table}").fetchone()[0]
    if size <= _BUDGET:
        return
    rows = db.execute("""
        WITH sizes AS (
            SELECT turn_id, length(sealed) AS n FROM decisions
            UNION ALL SELECT turn_id, length(sealed) FROM reply_attempts
            UNION ALL SELECT turn_id, length(sealed) FROM turn_steps
            UNION ALL SELECT turn_id, length(sealed) FROM proposal_events
            UNION ALL SELECT turn_id, length(sealed) FROM summary_events
            UNION ALL SELECT turn_id, length(sealed) FROM executor_calls
            UNION ALL SELECT turn_id, length(sealed) FROM network_attempts
            UNION ALL SELECT turn_id, length(sealed) FROM retrieval_events
        )
        SELECT d.turn_id, sum(s.n) AS bytes FROM decisions d JOIN sizes s USING(turn_id)
        GROUP BY d.turn_id HAVING bytes>0 ORDER BY d.outcome='running', d.started
    """).fetchall()
    for turn, count in rows:
        db.execute("UPDATE decisions SET sealed=NULL,detail_state='expired' WHERE turn_id=?", (turn,))
        for table in _CHILD_TABLES:
            db.execute(f"UPDATE {table} SET sealed=NULL,detail_state='expired' "
                       "WHERE turn_id=? AND sealed IS NOT NULL", (turn,))
        size -= count
        if size <= _BUDGET:
            break


class Decision:
    def __init__(self, session, mode):
        self.folder = resolve_root(session) / "users" / session["user_id"]
        self.sid = session["session_id"]
        self.scope = self.folder, self.sid
        self.turn = secrets.token_hex(16)
        self.mode = mode
        self.model = self.host = "waiting"
        self.outcome = "running"
        self.detail = "off"
        self.session = session
        self.previous = len(session["queries"])
        self.chosen = self.dialog = None
        self.key = None
        self.grant = None
        self.include_replies = self.include_steps = False
        self.choice_no = 1
        self.sequence = 0
        self.summary_seq = 0
        self.call_no = 0
        self.retrieval_seq = 0
        self.step = None
        self.reply = None
        self.messages = None
        self.response = None

    def save(self, *, start=False, payload=False):
        """只更新已有轮次。清除后，迟到的返回不能重新创建该行。"""
        with _LOCK:
            try:
                if start and self.scope in _ENABLED:
                    self.grant = _ENABLED[self.scope]
                    self.include_replies, self.include_steps = self.grant.replies, self.grant.steps
                    try:
                        self.key = _key(*self.scope)
                    except Exception:
                        self.detail = "unavailable"
                        _GAPS.add(self.scope)
                sealed = None
                if payload and self.key and self.messages is not None:
                    sealed = _seal(self.key, self.turn, {"messages": self.messages, "response": self.response})
                    self.detail = "sealed"
                with _database(self.folder) as db:
                    if start:
                        db.execute("INSERT INTO decisions(turn_id,session_id,started,mode,model_state,"
                                   "host_state,outcome,detail_state) VALUES(?,?,?,?,?,?,?,?)",
                                   (self.turn, self.sid, time.time(), self.mode, self.model,
                                    self.host, self.outcome, self.detail))
                    else:
                        db.execute("UPDATE decisions SET model_state=?,host_state=?,outcome=?,dialog_id=?,"
                                   "chosen=? WHERE turn_id=? AND session_id=?",
                                   (self.model, self.host, self.outcome, self.dialog, self.chosen, self.turn, self.sid))
                        if sealed:
                            db.execute("UPDATE decisions SET detail_state='sealed',sealed=? "
                                       "WHERE turn_id=? AND session_id=? AND detail_state!='expired'",
                                       (sealed, self.turn, self.sid))
                            _trim(db)
            except Exception:
                _GAPS.add(self.scope)

    def fail(self, exc):
        cancelled = isinstance(exc, RunCancelled)
        self.outcome = "cancelled" if cancelled else "failed"
        if self.model == "running":
            self.model = self.outcome
        if self.host == "waiting" and self.model != "waiting":
            self.host = _choice_error(exc) if self.model == "returned" else "failed"
        if self.step:
            if self.step.kind == "choice" and self.step.state == "returned" and not cancelled:
                reason = str(exc) if isinstance(exc, SessionError) else ""
                self.step.finish(self, _choice_error(exc), reason=reason)
            else:
                self.step.finish(self, self.outcome)


def _choice_error(exc):
    if not isinstance(exc, SessionError):
        return "failed"
    if isinstance(exc.__cause__, json.JSONDecodeError):
        return "invalid_json"
    if "tasks" in str(exc):
        return "invalid_tasks"
    if "tool" in str(exc):
        return "invalid_tool"
    return "rejected"


class _Step:
    """主循环串行推进。一次选择可以关联多次动作，周期对照独立于选择。"""

    def __init__(self, turn, kind, source, tool=None):
        from tools.agent.session.context_cfg import MODE_TOOLS

        turn.sequence += 1
        self.number = turn.sequence
        self.evidence = {}
        self.medical_call = None
        self.choice = None if source == "periodic" else turn.choice_no
        self.kind, self.source = kind, source
        self.tool = tool if tool in MODE_TOOLS else None
        self.started, self.clock = time.time(), time.monotonic()
        self.state = "running"
        self.payload = {} if turn.include_steps and turn.key else None
        turn.step = self

    def save(self, turn, *, done=False, **content):
        try:
            blob = None
            detail = "unavailable" if turn.include_steps else "off"
            if self.payload is not None:
                self.payload.update(content)
                blob = _seal(turn.key, f"{turn.turn}/step/{self.number}", self.payload)
                detail = "sealed"
            elapsed = round((time.monotonic() - self.clock) * 1000) if done else None
            with _LOCK, _database(turn.folder) as db:
                db.execute("""
                    INSERT INTO turn_steps(turn_id,step,choice_no,kind,source,tool,state,started,elapsed_ms,
                                           detail_state,sealed)
                    SELECT turn_id,?,?,?,?,?,?,?,?,
                           CASE WHEN detail_state='expired' THEN 'expired' ELSE ? END,
                           CASE WHEN detail_state='expired' THEN NULL ELSE ? END
                    FROM decisions WHERE turn_id=? AND session_id=?
                    ON CONFLICT(turn_id,step) DO UPDATE SET tool=excluded.tool,state=excluded.state,
                        elapsed_ms=excluded.elapsed_ms,detail_state=excluded.detail_state,sealed=excluded.sealed
                """, (self.number, self.choice, self.kind, self.source, self.tool, self.state, self.started,
                      elapsed, detail, blob, turn.turn, turn.sid))
                if blob:
                    _trim(db)
        except Exception:
            _GAPS.add(turn.scope)

    def finish(self, turn, state, **content):
        self.state = state
        self.save(turn, done=True, **content)
        turn.step = None


def start_tool(tool, source, args):
    turn = _ACTIVE.get()
    if turn:
        step = _Step(turn, "tool", source, tool)
        step.save(turn, args=args, result=None, reason="")


def finish_tool(state, *, result=None, reason=""):
    turn = _ACTIVE.get()
    if turn and turn.step and turn.step.kind == "tool":
        turn.step.finish(turn, state, result=result, reason=reason)


def host_issues(*codes):
    """只存宿主固定分类。次数耗尽发生在工具结束后，不挂到上一步。"""
    turn = _ACTIVE.get()
    if not turn or not codes:
        return
    step = turn.step.number if turn.step else None
    try:
        with _LOCK, _database(turn.folder) as db:
            db.executemany("""
                INSERT INTO host_issues(turn_id,code,step)
                SELECT turn_id,?,? FROM decisions WHERE turn_id=? AND session_id=?
                ON CONFLICT(turn_id,code) DO NOTHING
            """, [(code, step, turn.turn, turn.sid) for code in codes])
    except Exception:
        _GAPS.add(turn.scope)


def observe_turn(run):
    """一次主循环一个上下文。即使在分配对话号前抛错，也能关联到首次决策。"""
    @wraps(run)
    def observed(**kwargs):
        token = _ACTIVE.set(None)
        try:
            result = run(**kwargs)
            record = _ACTIVE.get()
            if record:
                record.outcome = "filled" if result.get("status") == "filled" else "failed"
            return result
        except Exception as exc:
            record = _ACTIVE.get()
            if record:
                record.fail(exc)
            raise
        finally:
            record = _ACTIVE.get()
            _ACTIVE.reset(token)
            if record:
                record.key = record.reply = None
                queries = record.session["queries"]
                if len(queries) > record.previous:
                    record.dialog = queries[record.previous]["dialog_id"]
                record.save()

    return observed


def begin(session, mode):
    if session and session.get("user_id"):
        record = Decision(session, mode)
        record.save(start=True)
        if "turn_snapshot" in session:
            session["turn_snapshot"]["turn_id"] = record.turn
        _ACTIVE.set(record)


def network_attempts(parent, ref, *, area=None):
    """仅在调用适配器的作用域建立绑定。提案重排可在原主循环结束后发生。"""
    if area is not None:
        origin = area.get("proposal_origin")
        if not origin or not ref:
            return observe_attempts(None, details=False)
        scope, turn_id, _, grant = origin
        key = None
    else:
        turn = _ACTIVE.get()
        if turn is None or ref is None:
            return observe_attempts(None, details=False)
        scope, turn_id, grant, key = turn.scope, turn.turn, turn.grant, turn.key
    folder, sid = scope
    required = {"step": "steps", "reply": "replies", "summary": "summaries",
                "executor": "executor_calls", "proposal": "proposals"}
    enabled = bool(grant and grant.network and (parent == "first" or getattr(grant, required[parent])))
    if area is not None and grant is not _ENABLED.get(scope):
        enabled = False
    network_id = None

    def save(attempt, state):
        nonlocal network_id
        try:
            if state == "running":
                network_id = secrets.token_hex(16)
            with _LOCK, _database(folder) as db:
                blob, detail = None, "off"
                if enabled and (area is None or grant is _ENABLED.get(scope)):
                    try:
                        secret = _key(folder, sid) if area is not None else key
                        blob = _seal(secret, f"{turn_id}/network/{network_id}", attempt.detail)
                        detail = "sealed"
                    except Exception:
                        detail = "unavailable"
                        _GAPS.add(scope)
                cutoff = time.time() - 7 * _DAY
                db.execute("""
                    INSERT INTO network_attempts(network_id,turn_id,parent,parent_ref,attempt,started,stream,
                                                 http_status,parts,elapsed_ms,state,detail_state,sealed)
                    SELECT ?,turn_id,?,?,?,?,?,?,?,?,?,
                        CASE WHEN detail_state='expired' OR started<? THEN 'expired' ELSE ? END,
                        CASE WHEN detail_state='expired' OR started<? THEN NULL ELSE ? END
                    FROM decisions WHERE turn_id=? AND session_id=?
                    ON CONFLICT(network_id) DO UPDATE SET http_status=excluded.http_status,
                        parts=excluded.parts,elapsed_ms=excluded.elapsed_ms,state=excluded.state,
                        detail_state=excluded.detail_state,sealed=excluded.sealed
                """, (network_id, parent, str(ref), attempt.number, attempt.started, attempt.stream,
                      attempt.http_status, attempt.parts, attempt.elapsed_ms, state,
                      cutoff, detail, cutoff, blob, turn_id, sid))
                if blob:
                    _trim(db)
        except Exception:
            _GAPS.add(scope)

    return observe_attempts(save, details=enabled)


def call_choice(call, messages, **kwargs):
    record = _ACTIVE.get()
    if record is None:
        return call(messages, **kwargs)
    if record.model != "waiting":
        record.choice_no += 1
        step = _Step(record, "choice", "model")
        step.save(record, messages=[dict(m) for m in messages], response=None, reason="")
        with network_attempts("step", step.number):
            raw = call(messages, **kwargs)
        step.state = "returned"
        step.save(record, response=raw)
        return raw
    record.model = "running"
    if record.key:
        record.messages = [dict(m) for m in messages]
    record.save(payload=True)
    try:
        with network_attempts("first", 1):
            raw = call(messages, **kwargs)
        record.model = "returned"
        if record.key:
            record.response = raw
        record.save(payload=True)
        return raw
    finally:
        record.messages = record.response = None
        if not (record.grant and any(record.grant)):
            record.key = None


def choice_rejected(exc):
    """恢复交付时仍按原始选择编号保存协议错误。"""
    record = _ACTIVE.get()
    if record is None:
        return
    if record.step and record.step.kind == "choice":
        record.step.finish(record, _choice_error(exc), reason=str(exc))
    elif record.host == "waiting":
        record.host = _choice_error(exc)
        record.save()


def choice_accepted(tool):
    from tools.agent.session.context_cfg import MODE_TOOLS

    record = _ACTIVE.get()
    if record and record.host == "waiting":
        record.host = "valid"
        record.chosen = tool if tool in MODE_TOOLS else None
        record.save()
    elif record and record.step and record.step.kind == "choice":
        record.step.tool = tool if tool in MODE_TOOLS else None
        record.step.finish(record, "valid")


class _Reply:
    """一次起草或改写。只有明确授权后才把消息和原稿留到出口裁决。"""

    def __init__(self, turn, attempt, messages):
        self.attempt = attempt
        self.model = "running"
        self.detail = "off"
        self.payload = None
        if turn.include_replies:
            if turn.key:
                self.payload = {"messages": [dict(m) for m in messages], "response": None,
                                "reason": "", "visible": ""}
                self.detail = "sealed"
            else:
                self.detail = "unavailable"

    def save(self, turn, host="waiting"):
        try:
            blob = None
            if self.payload:
                blob = _seal(turn.key, _reply_id(turn.turn, self.attempt), self.payload)
            with _LOCK, _database(turn.folder) as db:
                # 仅在父轮次仍存在时写入。清空后迟到的模型返回无法恢复已删记录。
                db.execute("""
                    INSERT INTO reply_attempts(turn_id,attempt,model_state,host_state,detail_state,sealed)
                    SELECT turn_id, ?, ?, ?,
                           CASE WHEN detail_state='expired' THEN 'expired' ELSE ? END,
                           CASE WHEN detail_state='expired' THEN NULL ELSE ? END
                    FROM decisions WHERE turn_id=? AND session_id=?
                    ON CONFLICT(turn_id,attempt) DO UPDATE SET
                        model_state=excluded.model_state, host_state=excluded.host_state,
                        detail_state=excluded.detail_state, sealed=excluded.sealed
                """, (self.attempt, self.model, host, self.detail, blob, turn.turn, turn.sid))
                if blob:
                    _trim(db)
        except Exception:
            _GAPS.add(turn.scope)


def call_reply(call, messages, *, rewrite, **kwargs):
    turn = _ACTIVE.get()
    if turn is None:
        return call(messages, **kwargs)
    reply = turn.reply = _Reply(turn, 2 if rewrite else 1, messages)
    reply.save(turn)
    try:
        with network_attempts("reply", reply.attempt):
            raw = call(messages, **kwargs)
    except Exception as exc:
        reply.model = "cancelled" if isinstance(exc, RunCancelled) else "failed"
        reply.save(turn)
        turn.reply = None
        raise
    reply.model = "returned"
    if reply.payload:
        reply.payload["response"] = raw
    reply.save(turn)
    return raw


def reply_checked(*, visible="", reason="", repeated=False):
    turn = _ACTIVE.get()
    if turn is None or turn.reply is None:
        return
    reply, turn.reply = turn.reply, None
    if reply.payload:
        reply.payload.update(visible=visible, reason=reason)
    reply.save(turn, "accepted" if visible else "repeated" if repeated else "rejected")


class ExecutorCall:
    """只跟随当前工具。一次公开返回可以被解析器拒绝，再由工具决定是否重试。"""

    def __init__(self, phase):
        turn = _ACTIVE.get()
        self.turn = None
        if not turn or not turn.step or turn.step.kind != "tool":
            return
        self.turn = turn
        turn.call_no += 1
        self.number, self.step, self.phase = turn.call_no, turn.step.number, phase
        self.authorized = bool(turn.grant and turn.grant.executor_calls)
        self.payload = {}
        self.elapsed = None

    def _save(self, state, **content):
        turn = self.turn
        if turn is None:
            return
        try:
            blob = None
            detail = "unavailable" if self.authorized else "off"
            if self.authorized and turn.key:
                if "messages" in content:
                    content["messages"] = [dict(m) for m in content["messages"]]
                self.payload.update(content)
                blob = _seal(turn.key, f"{turn.turn}/executor/{self.number}", self.payload)
                detail = "sealed"
            with _LOCK, _database(turn.folder) as db:
                db.execute("""
                    INSERT INTO executor_calls(turn_id,step,call_no,phase,state,elapsed_ms,detail_state,sealed)
                    SELECT s.turn_id,s.step,?,?,?,?,
                           CASE WHEN d.detail_state='expired' THEN 'expired' ELSE ? END,
                           CASE WHEN d.detail_state='expired' THEN NULL ELSE ? END
                    FROM turn_steps s JOIN decisions d USING(turn_id)
                    WHERE s.turn_id=? AND s.step=? AND s.kind='tool' AND d.session_id=?
                    ON CONFLICT(turn_id,call_no) DO UPDATE SET state=excluded.state,
                        elapsed_ms=excluded.elapsed_ms, detail_state=excluded.detail_state,sealed=excluded.sealed
                """, (self.number, self.phase, state, self.elapsed, detail, blob, turn.turn, self.step, turn.sid))
                if blob:
                    _trim(db)
        except Exception:
            _GAPS.add(turn.scope)

    def invoke(self, call, messages, **kwargs):
        if not self.turn:
            return call(messages, **kwargs)
        self._save("running", messages=messages, response=None)
        started = time.monotonic()
        try:
            with network_attempts("executor", self.number):
                raw = call(messages, **kwargs)
        except Exception as exc:
            self.elapsed = round((time.monotonic() - started) * 1000)
            self._save("cancelled" if isinstance(exc, RunCancelled) else "failed")
            raise
        self.elapsed = round((time.monotonic() - started) * 1000)
        self._save("returned", response=raw)
        return raw

    def checked(self, error):
        self._save("parsed" if error is None else "rejected", reason=error)

    def parse(self, parser, raw, **kwargs):
        from tools.agent.thought_chain.config import ThoughtChainError

        try:
            value = parser(raw, **kwargs)
        except ThoughtChainError as exc:
            self.checked(str(exc))
            raise
        self.checked(None)
        return value


class SummaryEvent:
    """一次逐句折叠或一次实际回补。独立构造上下文和调试预览不建记录。"""

    def __init__(self, session, stage, ids, n, through, *, target=None, supplement=None, omitted=0):
        turn = _ACTIVE.get()
        self.turn = None
        if turn is None or turn.session is not session:
            return
        self.turn = turn
        turn.summary_seq += 1
        self.seq = turn.summary_seq
        self.stage, self.target, self.before = stage, target, through
        self.first, self.last = ids[-n], ids[-1]
        self.start = supplement[0] if supplement else None
        self.end = supplement[-1] if supplement else None
        self.omitted = omitted
        self.authorized = bool(turn.grant and turn.grant.summaries)
        self.payload = {}

    def save(self, state, **content):
        turn = self.turn
        if turn is None:
            return
        try:
            blob = None
            detail = "unavailable" if self.authorized else "off"
            if self.authorized and turn.key:
                self.payload.update(content)
                blob = _seal(turn.key, f"{turn.turn}/summary/{self.seq}", self.payload)
                detail = "sealed"
            after = self.target if state == "saved" else self.before
            with _LOCK, _database(turn.folder) as db:
                db.execute("""
                    INSERT INTO summary_events(turn_id,seq,stage,state,first_id,last_id,target,before_id,
                                               after_id,from_id,to_id,omitted,detail_state,sealed)
                    SELECT turn_id,?,?,?,?,?,?,?,?,?,?,?,
                           CASE WHEN detail_state='expired' THEN 'expired' ELSE ? END,
                           CASE WHEN detail_state='expired' THEN NULL ELSE ? END
                    FROM decisions WHERE turn_id=? AND session_id=?
                    ON CONFLICT(turn_id,seq) DO UPDATE SET state=excluded.state,after_id=excluded.after_id,
                        detail_state=excluded.detail_state,sealed=excluded.sealed
                """, (self.seq, self.stage, state, self.first, self.last, self.target, self.before, after,
                      self.start, self.end, self.omitted, detail, blob, turn.turn, turn.sid))
                if blob:
                    _trim(db)
        except Exception:
            _GAPS.add(turn.scope)


def proposal_origin():
    """只在产生提案的工具内部绑定归属。确认区不持有密钥或整个主循环对象。"""
    record = _ACTIVE.get()
    if record and record.step and record.step.tool in {"model_archive_change", "host_archive_change"}:
        return record.scope, record.turn, record.step.number, record.grant
    return None


def proposal_event(area, state, selected=(), **content):
    """确认可以晚于主轮次。用原步骤关联，不让诊断失败干预档案或账本事务。"""
    origin = area.get("proposal_origin")
    if not origin:
        return
    scope, turn, step, grant = origin
    folder, sid = scope
    with _LOCK:
        try:
            with _database(folder) as db:
                parent = db.execute(
                    "SELECT d.started,d.detail_state FROM decisions d JOIN turn_steps s USING(turn_id) "
                    "WHERE d.session_id=? AND d.turn_id=? AND s.step=?", (sid, turn, step),
                ).fetchone()
                if not parent:
                    return  # 已清空或到期，不恢复父记录
                event = secrets.token_hex(16)
                blob, detail = None, "off"
                now = time.time()
                # 重新开启的授权不能追补之前的提案。身份比较只在当前进程内有效。
                if grant and grant.proposals and grant is _ENABLED.get(scope) and content:
                    if parent["detail_state"] == "expired" or parent["started"] < now - 7 * _DAY:
                        detail = "expired"
                    else:
                        try:
                            blob = _seal(_key(folder, sid), f"{turn}/proposal/{event}", content)
                            detail = "sealed"
                        except Exception:
                            detail = "unavailable"
                            _GAPS.add(scope)
                db.execute("""
                    INSERT INTO proposal_events
                        (event_id,turn_id,step,operation_id,at,count,total,state,detail_state,sealed)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                """, (event, turn, step, area["operation_id"], now, len(selected), len(area["items"]),
                      state, detail, blob))
                if blob:
                    _trim(db)
                return event
        except Exception:
            _GAPS.add(scope)


def note_rollback(session, turn_id):
    if not turn_id:
        return
    folder = resolve_root(session) / "users" / session["user_id"]
    with _LOCK:
        try:
            with _database(folder) as db:
                db.execute("UPDATE decisions SET rolled_back=1 WHERE session_id=? AND turn_id=?",
                           (session["session_id"], turn_id))
        except Exception:
            _GAPS.add((folder, session["session_id"]))


def _history(db, scope, data):
    folder, sid = scope
    action = data.get("action")
    turn = data.get("turn_id")
    if action == "detail":
        if "retrieval_seq" in data:
            seq = data["retrieval_seq"]
            if ({"step", "attempt", "event_id", "summary_seq", "call_no", "network_id"}.intersection(data)
                    or type(seq) is not int or not 0 < seq < 2**63):
                raise SessionError("检索记录编号无效")
            row = db.execute("SELECT r.sealed FROM retrieval_events r JOIN decisions d USING(turn_id) "
                             "WHERE d.session_id=? AND r.turn_id=? AND r.seq=?", (sid, turn, seq)).fetchone()
            identity = f"{turn}/retrieval/{seq}"
        elif "network_id" in data:
            network_id = data["network_id"]
            if ({"step", "attempt", "event_id", "summary_seq", "call_no"}.intersection(data)
                    or not isinstance(network_id, str) or not re.fullmatch("[0-9a-f]{32}", network_id)):
                raise SessionError("网络尝试编号无效")
            row = db.execute("SELECT n.sealed FROM network_attempts n JOIN decisions d USING(turn_id) "
                             "WHERE d.session_id=? AND n.turn_id=? AND n.network_id=?",
                             (sid, turn, network_id)).fetchone()
            identity = f"{turn}/network/{network_id}"
        elif "call_no" in data:
            number = data["call_no"]
            if ({"step", "attempt", "event_id", "summary_seq"}.intersection(data)
                    or type(number) is not int or not 0 < number < 2**63):
                raise SessionError("工具内部调用编号无效")
            row = db.execute("SELECT c.sealed FROM executor_calls c JOIN decisions d USING(turn_id) "
                             "WHERE d.session_id=? AND c.turn_id=? AND c.call_no=?", (sid, turn, number)).fetchone()
            identity = f"{turn}/executor/{number}"
        elif "summary_seq" in data:
            seq = data["summary_seq"]
            if ({"step","attempt","event_id"}.intersection(data) or type(seq) is not int or not 0 < seq < 2**63):
                raise SessionError("摘要记录编号无效")
            row = db.execute("SELECT s.sealed FROM summary_events s JOIN decisions d USING(turn_id) "
                             "WHERE d.session_id=? AND s.turn_id=? AND s.seq=?", (sid, turn, seq)).fetchone()
            identity = f"{turn}/summary/{seq}"
        elif "event_id" in data:
            event = data["event_id"]
            if ("step" in data or "attempt" in data or not isinstance(event, str)
                    or not re.fullmatch("[0-9a-f]{32}", event)):
                raise SessionError("提案事件编号无效")
            row = db.execute("SELECT e.sealed FROM proposal_events e JOIN decisions d USING(turn_id) "
                             "WHERE d.session_id=? AND e.turn_id=? AND e.event_id=?", (sid, turn, event)).fetchone()
            identity = f"{turn}/proposal/{event}"
        elif "step" in data:
            step = data["step"]
            if "attempt" in data or type(step) is not int or not 0 < step < 2**63:
                raise SessionError("步骤序号无效")
            row = db.execute("SELECT s.sealed FROM turn_steps s JOIN decisions d USING(turn_id) "
                             "WHERE d.session_id=? AND s.turn_id=? AND s.step=?", (sid, turn, step)).fetchone()
            identity = f"{turn}/step/{step}"
        elif "attempt" in data:
            attempt = data["attempt"]
            if type(attempt) is not int or attempt not in (1, 2):
                raise SessionError("稿件序号无效")
            row = db.execute("SELECT r.sealed FROM reply_attempts r JOIN decisions d USING(turn_id) "
                             "WHERE d.session_id=? AND r.turn_id=? AND r.attempt=?", (sid, turn, attempt)).fetchone()
            identity = _reply_id(turn, attempt)
        else:
            row = db.execute("SELECT sealed FROM decisions WHERE session_id=? AND turn_id=?", (sid, turn)).fetchone()
            identity = turn
        if not row or not row[0]:
            raise SessionError("该轮没有可读原文")
        blob = row[0]
        plain = AESGCM(_key(folder, sid)).decrypt(blob[:12], blob[12:], identity.encode())
        return json.loads(plain)
    if action == "enable":
        if data.get("consent") is not True:
            raise SessionError("请先授权记录详细原文")
        _key(folder, sid)
    elif action == "clear":
        db.execute("DELETE FROM decisions WHERE session_id=?", (sid,))
    elif action not in {"list", "disable"}:
        raise SessionError("不支持的日志操作")
    sql = ("SELECT turn_id,started,dialog_id,mode,chosen,model_state,host_state,outcome,rolled_back,detail_state "
           "FROM decisions WHERE session_id=?")
    args = [sid]
    if data.get("before"):
        sql += " AND rowid < (SELECT rowid FROM decisions WHERE session_id=? AND turn_id=?)"
        args.extend([sid, data["before"]])
    if data.get("failed_only") is True:
        sql += """ AND (outcome IN ('failed','cancelled') OR host_state NOT IN ('waiting','valid') OR EXISTS (
            SELECT 1 FROM reply_attempts r WHERE r.turn_id=decisions.turn_id AND
            (r.model_state IN ('failed','cancelled') OR r.host_state IN ('rejected','repeated')))
            OR EXISTS (SELECT 1 FROM host_issues h WHERE h.turn_id=decisions.turn_id)
            OR EXISTS (SELECT 1 FROM turn_steps s WHERE s.turn_id=decisions.turn_id AND
                s.state IN ('failed','cancelled','rejected','invalid_json','invalid_tasks','invalid_tool'))
            OR EXISTS (SELECT 1 FROM proposal_events e WHERE e.turn_id=decisions.turn_id AND
                e.state IN ('write_failed','sync_uncertain','note_failed','revision_failed','revision_cancelled',
                            'cancelled','cancel_failed','discarded','rejected'))
            OR EXISTS (SELECT 1 FROM retrieval_events q WHERE q.turn_id=decisions.turn_id AND
                q.state IN ('failed','cancelled','unresolved'))
            OR EXISTS (SELECT 1 FROM network_attempts n WHERE n.turn_id=decisions.turn_id AND
                n.state NOT IN ('ok','running'))
            OR EXISTS (SELECT 1 FROM executor_calls c WHERE c.turn_id=decisions.turn_id AND
                c.state IN ('rejected','failed','cancelled'))
            OR EXISTS (SELECT 1 FROM summary_events f WHERE f.turn_id=decisions.turn_id AND
                f.state IN ('blank','failed','cancelled','save_failed')))"""
    rows = db.execute(sql + " ORDER BY rowid DESC LIMIT ?", (*args, _PAGE+1)).fetchall()
    page = {row["turn_id"]: {**row, "replies": [], "steps": [], "proposals": [], "summaries": [], "executor_calls": [],
                             "network_attempts": [], "retrieval_events": [], "host_issues": []}
            for row in rows[:_PAGE]}
    if page:
        placeholders = ",".join("?" for _ in page)
        for item in db.execute(f"SELECT turn_id,code,step FROM host_issues WHERE turn_id IN ({placeholders}) "
                               "ORDER BY code", tuple(page)):
            page[item["turn_id"]]["host_issues"].append({"code": item["code"], "step": item["step"]})
        for item in db.execute("SELECT turn_id,attempt,model_state,host_state,detail_state FROM reply_attempts "
                               f"WHERE turn_id IN ({placeholders}) ORDER BY attempt", tuple(page)):
            fields = dict(item)
            page[fields.pop("turn_id")]["replies"].append(fields)
        for item in db.execute("SELECT turn_id,step,choice_no,kind,source,tool,state,started,elapsed_ms,detail_state "
                               f"FROM turn_steps WHERE turn_id IN ({placeholders}) ORDER BY step", tuple(page)):
            fields = dict(item)
            page[fields.pop("turn_id")]["steps"].append(fields)
        for item in db.execute("SELECT turn_id,step,event_id,operation_id,at,count,total,state,detail_state "
                               f"FROM proposal_events WHERE turn_id IN ({placeholders}) ORDER BY rowid", tuple(page)):
            fields = dict(item)
            page[fields.pop("turn_id")]["proposals"].append(fields)
        for item in db.execute("SELECT turn_id,step,seq,call_no,kind,method,state,candidates,hits,kept,refs,"
                               "missing,elapsed_ms,detail_state FROM retrieval_events "
                               f"WHERE turn_id IN ({placeholders}) ORDER BY seq", tuple(page)):
            fields = dict(item)
            page[fields.pop("turn_id")]["retrieval_events"].append(fields)
        for item in db.execute("SELECT turn_id,network_id,parent,parent_ref,attempt,started,stream,http_status,"
                               "parts,elapsed_ms,state,detail_state FROM network_attempts "
                               f"WHERE turn_id IN ({placeholders}) ORDER BY rowid", tuple(page)):
            fields = dict(item)
            page[fields.pop("turn_id")]["network_attempts"].append(fields)
        for item in db.execute("SELECT turn_id,step,call_no,phase,state,elapsed_ms,detail_state "
                               f"FROM executor_calls WHERE turn_id IN ({placeholders}) ORDER BY call_no", tuple(page)):
            fields = dict(item)
            page[fields.pop("turn_id")]["executor_calls"].append(fields)
        for item in db.execute("SELECT turn_id,seq,stage,state,first_id,last_id,target,before_id,after_id,"
                               "from_id,to_id,omitted,detail_state FROM summary_events "
                               f"WHERE turn_id IN ({placeholders}) ORDER BY seq", tuple(page)):
            fields = dict(item)
            page[fields.pop("turn_id")]["summaries"].append(fields)
    return {"more": len(rows) > _PAGE, "rows": list(page.values())}


def history(root, uid, data):
    sid = data.get("session_id")
    if not sid or not any(r["session_id"] == sid for r in read_index(uid, data_root=root)["sessions"]):
        raise SessionError("没有这份会话")
    scope = root / "users" / uid, sid
    try:
        with _LOCK:
            action = data.get("action")
            # 停止授权不依赖磁盘健康，开启授权必须等数据库事务成功。
            if action in {"disable", "clear"}:
                _ENABLED.pop(scope, None)
            with _database(scope[0]) as db:
                result = _history(db, scope, data)
            if action == "detail":
                return result
            if action == "enable":
                _ENABLED[scope] = _Grant(data.get("include_replies") is True, data.get("include_steps") is True,
                                         data.get("include_proposals") is True, data.get("include_summaries") is True,
                                         data.get("include_executor_calls") is True,
                                         data.get("include_network") is True,
                                         data.get("include_retrieval") is True)
            if action == "clear":
                _GAPS.discard(scope)
            grant = _ENABLED.get(scope, _Grant())
            return {**result, "enabled": scope in _ENABLED, "gap": scope in _GAPS,
                    "include_replies": grant.replies, "include_steps": grant.steps,
                    "include_proposals": grant.proposals, "include_summaries": grant.summaries,
                    "include_executor_calls": grant.executor_calls, "include_network": grant.network,
                    "include_retrieval": grant.retrieval}
    except SessionError:
        raise
    except Exception:
        raise SessionError("诊断库或注册口令不可用，记录可能不完整") from None


def clear_session(root, uid, sid):
    """在删除会话之前清除独立记录。已有用户没有诊断库时不建文件。"""
    folder = root / "users" / uid
    with _LOCK:
        if (folder / "debug" / "history.sqlite3").exists():
            history(root, uid, {"session_id": sid, "action": "clear"})
        _ENABLED.pop((folder, sid), None)
        _GAPS.discard((folder, sid))


def end_authorization():
    with _LOCK:
        _ENABLED.clear()
