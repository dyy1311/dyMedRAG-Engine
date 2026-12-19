"""主会话执行步骤内的检索诊断。只观察现有结果，不从日志反向构造模型材料。"""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar

from tools.agent.session import diagnostics as d
from tools.runtime.llm import RunCancelled

_SEARCH = ContextVar("retrieval_search", default=None)
_SEARCHES = {"retrieve", "retrieve_sparse", "retrieve_dense"}
_METHODS = _SEARCHES | {"wiki_assemble", "wiki_hang", "lookup_text", "fetch_safety",
                         "wiki_catalog", "wiki_disclose", "direct", "medical", "portrait", "chain"}


def _rows(bucket):
    for book, rows in (bucket or {}).items():
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    yield book, row


def _hits(bucket):
    keys = ("text_id", "unit_id", "vector_id", "corpus_id", "set_id")
    return [{"collection": name, **{k: r[k] for k in keys if isinstance(r.get(k), str)}}
            for name, r in _rows(bucket)]


def _records(bucket, block):
    for book, row in _rows(bucket):
        chain = (row.get("hang") or {}).get("chain") or []
        yield {"book": book, "block": block,
               **{k: row[k] for k in ("text_id", "set_id", "vector_id", "content") if k in row},
               **({"year": row["year"]} if type(row.get("year")) is int else {}),
               **({"history_only": True} if row.get("history_only") is True else {}),
               "units": [{k: node[k] for k in ("unit_id", "unit_title") if k in node}
                         for node in chain if isinstance(node, dict)]}


def _fields(patch):
    if isinstance(patch, dict):
        for group, slots in patch.items():
            if isinstance(slots, dict):
                for key, val in slots.items():
                    if isinstance(val, dict):
                        yield f"{group}.{key}", val


def _references(fields, index):
    for name, val in fields:
        ids = val.get("evidence_ids")
        if isinstance(ids, list):
            for item in ids:
                if isinstance(item, str) and item.strip():
                    yield {"slot": name, "id": item, "matches": list(index.get(item.strip(), {}).values())}


def _current():
    turn = d._ACTIVE.get()
    if turn and turn.step and turn.step.kind == "tool" and turn.step.tool in ("execute(direct)", "execute(chain)"):
        return turn
    return None


class _Event:
    def __init__(self, turn, kind, method, call_no=None):
        turn.retrieval_seq += 1
        self.turn, self.step, self.seq = turn, turn.step, turn.retrieval_seq
        self.kind, self.method, self.call_no = kind, method, call_no
        self.detail = bool(turn.grant and turn.grant.retrieval)
        self.data = {}
        self.candidates = self.hits = self.kept = self.refs = self.missing = self.elapsed = None

    def save(self, state):
        turn = self.turn
        try:
            blob, detail = None, "unavailable" if self.detail else "off"
            if self.detail and turn.key:
                blob = d._seal(turn.key, f"{turn.turn}/retrieval/{self.seq}", self.data)
                detail = "sealed"
            with d._LOCK, d._database(turn.folder) as db:
                db.execute("""
                    INSERT INTO retrieval_events(turn_id,step,seq,call_no,kind,method,state,candidates,hits,
                                                 kept,refs,missing,elapsed_ms,detail_state,sealed)
                    SELECT s.turn_id,s.step,?,?,?,?,?,?,?,?,?,?,?,
                        CASE WHEN d.detail_state='expired' THEN 'expired' ELSE ? END,
                        CASE WHEN d.detail_state='expired' THEN NULL ELSE ? END
                    FROM turn_steps s JOIN decisions d USING(turn_id)
                    WHERE s.turn_id=? AND s.step=? AND d.session_id=?
                    ON CONFLICT(turn_id,seq) DO UPDATE SET state=excluded.state,candidates=excluded.candidates,
                        hits=excluded.hits,kept=excluded.kept,refs=excluded.refs,missing=excluded.missing,
                        elapsed_ms=excluded.elapsed_ms,detail_state=excluded.detail_state,sealed=excluded.sealed
                """, (self.seq, self.call_no, self.kind, self.method, state, self.candidates, self.hits,
                      self.kept, self.refs, self.missing, self.elapsed, detail, blob,
                      turn.turn, self.step.number, turn.sid))
                if blob:
                    d._trim(db)
        except Exception:
            d._GAPS.add(turn.scope)

    def result(self, result, kept):
        try:
            if self.method in _SEARCHES:
                self.hits = sum(1 for _ in _rows(result))
                if self.detail:
                    self.data["hits"] = _hits(result)
            records = list(_records(kept, self.kind))
            self.kept = len(records)
            if self.detail:
                self.data["records"] = records
            if isinstance(result, dict) and result.get("error"):
                self.state = "failed"
            elif self.method in ("wiki_catalog", "wiki_disclose"):
                self.state = "ok" if result else "empty"
            else:
                self.state = "ok" if records else "empty"
        except Exception:
            d._GAPS.add(self.turn.scope)

    def references(self, fields, index):
        refs = list(_references(fields, index))
        self.refs = len(refs)
        self.missing = sum(not ref["matches"] for ref in refs)
        if self.detail:
            self.data["references"] = refs
        self.save("unresolved" if self.missing else "ok")


@contextmanager
def search(kind, method, request):
    turn = _current()
    if turn is None or method not in _METHODS:
        yield None
        return
    event = _Event(turn, kind, method, turn.step.medical_call if kind == "tool" else None)
    if event.detail:
        allowed = ("query", "collections", "set_id", "unit_id", "text_ids", "corpus_id", "level", "assemble_text")
        event.data["request"] = {k: request[k] for k in allowed if k in request}
    event.state = "running"
    event.save("running")
    token = _SEARCH.set(event)
    start = time.monotonic()
    try:
        yield event
    except Exception as exc:
        event.state = "cancelled" if isinstance(exc, RunCancelled) else "failed"
        raise
    finally:
        _SEARCH.reset(token)
        event.elapsed = round((time.monotonic() - start) * 1000)
        event.save(event.state)


def aligned_query(query, collections):
    event = _SEARCH.get()
    if event and event.detail:
        event.data.update(aligned=query, collections=collections)


def before_rerank(groups, query):
    event = _SEARCH.get()
    if event:
        try:
            event.candidates = sum(1 for _ in _rows(groups))
            if event.detail:
                event.data.update(candidates=_hits(groups), rerank_query=query)
        except Exception:
            d._GAPS.add(event.turn.scope)


def model_input(call, opening, appended=None):
    """保存传给模型的两块材料。按本调用与本步骤分别索引，避免跨工具借用编号。"""
    turn = _current()
    if not turn or call.turn is not turn:
        return None
    try:
        event = _Event(turn, "input", call.phase, call.number)
        if call.phase == "medical":
            event.step.medical_call = call.number
        records = [*_records(opening, "opening"), *_records(appended, "appended")]
        event.kept = len(records)
        if event.detail:
            event.data["records"] = records
        index = {}
        for row in records:
            keys = [row.get("text_id"), row.get("set_id"), *(u.get("unit_id") for u in row["units"])]
            source = {"call_no": call.number, "book": row["book"], "text_id": row.get("text_id")}
            for key in keys:
                if isinstance(key, str) and key.strip():
                    index.setdefault(key.strip(), {})[(source["book"], source["text_id"])] = source
        for key, values in index.items():
            event.step.evidence.setdefault(key, {}).update(values)
        event.index = index
        event.references([], index)
        return event
    except Exception:
        d._GAPS.add(turn.scope)
        return None


def declarations(event, action):
    if event is None or action.get("action") != "patch":
        return
    try:
        fields = list(_fields(action.get("portrait_patch")))
        for row in action.get("revisions") or []:
            if isinstance(row, dict):
                fields.append((row.get("slot"), row))
        event.references(fields, event.index)
    except Exception:
        d._GAPS.add(event.turn.scope)


def feedback(flat):
    turn = _current()
    if turn:
        try:
            event = _Event(turn, "feedback", "chain")
            fields = [(name, val) for name, val in _fields(flat)
                      if name in ("summary.final_summary", "summary.if_next") and str(val.get("text") or "").strip()]
            event.references(fields, event.step.evidence)
        except Exception:
            d._GAPS.add(turn.scope)
