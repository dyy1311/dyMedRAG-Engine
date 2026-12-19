#!/usr/bin/env python3
"""会话 CLI。--mode cache 记账，execute 执行，fresh 另起空会话。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.agent.session.errors import SessionError  # noqa: E402
from tools.agent.session.followup import cache_query, execute  # noqa: E402
from tools.agent.session.probe_trace import ProbeTrace  # noqa: E402
from tools.agent.thought_chain.config import (  # noqa: E402
    ThoughtChainError,
    apply_loop_overrides,
    load_agent,
    loop_int,
    loop_lang,
)
from tools.agent.thought_chain.trace import TRACE_MODES, default_trace  # noqa: E402
from tools.agent.thought_chain.patient import load_demo  # noqa: E402
from tools.runtime.audit import AuditError  # noqa: E402
from tools.runtime.config import ProviderConfigError  # noqa: E402
from tools.runtime.llm import ProviderError  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="会话窗口。--mode cache 记账；execute 执行；fresh 另起空会话。"
    )
    p.add_argument("--mode", required=True, choices=("cache", "execute", "fresh"))
    p.add_argument(
        "--query",
        default="",
        help="本轮问题。未给 --followup-replies / --followup-stdin 时必填",
    )
    p.add_argument("--prior-query", default="", dest="prior_query")
    p.add_argument("--patient", type=Path, default=None)
    p.add_argument(
        "--last-portrait",
        type=Path,
        default=None,
        dest="last_portrait",
        help="上一轮 disclose JSON 或整份画像。rethink 必填",
    )
    p.add_argument("--opening-recall", type=Path, default=None, dest="opening_recall")
    p.add_argument("--appended-recall", type=Path, default=None, dest="appended_recall")
    p.add_argument("--previous-echo", type=Path, default=None, dest="previous_echo")
    src = p.add_mutually_exclusive_group()
    src.add_argument(
        "--followup-replies",
        type=Path,
        default=None,
        dest="followup_replies",
        help="YAML 夹具，须有非空 replies 字符串列表。不可与 --followup-stdin 同用",
    )
    src.add_argument(
        "--followup-stdin",
        action="store_true",
        dest="followup_stdin",
        help="从 stdin 读人工一行。不可与 --followup-replies 同用",
    )
    p.add_argument(
        "--skip-chain",
        action="store_true",
        dest="skip_chain",
        help="只跑个人画像链，不进入医学画像链",
    )
    p.add_argument(
        "--one-sentence-chain",
        action="store_true",
        dest="one_sentence_chain",
        help="调试开关。已停用，记账和执行分开传 --mode。",
    )
    p.add_argument(
        "--fill-mode",
        choices=("comprehensive", "detailed"),
        default="comprehensive",
        dest="fill_mode",
        help="完整填写的步长。comprehensive=综合，detailed=一槽一步。复写不看这个开关。缺省综合",
    )
    p.add_argument(
        "--flush",
        action="store_true",
        dest="flush",
        help="execute 时使用。cache 不执行。",
    )
    p.add_argument("--audience", choices=("public", "professional"), default="public")
    p.add_argument("--answer-lang", choices=("zh", "en"), default=None, dest="answer_lang")
    p.add_argument(
        "--trace",
        choices=("full", "compact"),
        default=None,
        help="覆盖 agent_config.loop.trace。full=stderr 流式监测模型输出；compact=stdout 只打槽位原文、证据。缺省读 yaml",
    )
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def load_followup_replies(path: Path) -> list[str]:
    """会话追问夹具。replies 必须是非空字符串列表，不是 ask_user 的槽映射。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "replies" not in data:
        raise SessionError("追问夹具必须是含 replies 的映射")
    replies = data["replies"]
    if not isinstance(replies, list) or not replies:
        raise SessionError("replies 必须是非空列表")
    out: list[str] = []
    for item in replies:
        if not isinstance(item, str) or not item.strip():
            raise SessionError("replies 每项必须是非空字符串")
        out.append(item.strip())
    return out


def load_snapshot(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {
            "portrait": None,
            "opening_recall": {},
            "appended_recall": {},
            "previous_echo": [],
            "last_echo": None,
            "slot_ledger": None,
            "pending_replies": [],
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SessionError("画像文件必须是 JSON 对象")
    if isinstance(data.get("portrait"), dict):
        return {
            "portrait": data["portrait"],
            "opening_recall": data.get("opening_recall") or {},
            "appended_recall": data.get("appended_recall") or {},
            "previous_echo": list(data.get("previous_echo") or []),
            "last_echo": data.get("last_echo"),
            "slot_ledger": data.get("slot_ledger"),
            "pending_replies": list(data.get("pending_replies") or []),
        }
    return {
        "portrait": data,
        "opening_recall": {},
        "appended_recall": {},
        "previous_echo": [],
        "last_echo": None,
        "slot_ledger": None,
        "pending_replies": [],
    }


def load_json_map(path: Path | None, *, empty: Any) -> Any:
    if path is None:
        return empty
    data = json.loads(path.read_text(encoding="utf-8"))
    return data


def load_patient(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    demo = load_demo(path)
    patient = demo.get("patient") or demo.get("slots") or {}
    if not isinstance(patient, dict):
        raise SessionError("demo 缺 patient")
    return patient


def queries_from_args(args: argparse.Namespace) -> list[str]:
    if args.followup_replies is not None and args.followup_stdin:
        raise SessionError("--followup-replies 与 --followup-stdin 不能同用")
    if args.followup_replies is not None:
        return load_followup_replies(args.followup_replies)
    if args.followup_stdin:
        line = sys.stdin.readline()
        if not line or not line.strip():
            raise SessionError("stdin 没有读到追问原文")
        return [line.strip()]
    query = str(args.query or "").strip()
    if not query:
        raise SessionError("未给追问源时 --query 必填")
    return [query]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        turns = queries_from_args(args)
        snap = load_snapshot(args.last_portrait)
        if args.opening_recall is not None:
            snap["opening_recall"] = load_json_map(args.opening_recall, empty={})
        if args.appended_recall is not None:
            snap["appended_recall"] = load_json_map(args.appended_recall, empty={})
        if args.previous_echo is not None:
            snap["previous_echo"] = load_json_map(args.previous_echo, empty=[])
        patient = load_patient(args.patient)
        agent = load_agent(repo=repo)
        apply_loop_overrides(agent)
        loop = agent.get("loop")
        if not isinstance(loop, dict) or loop.get("trace") not in TRACE_MODES:
            raise ThoughtChainError("agent_config.loop.trace 须是 full|compact")
        trace_mode = args.trace or str(loop["trace"])
        tracer = default_trace(mode=trace_mode, summarize=True)
        tracer.excerpt_books = loop_int(agent, "trace_excerpt_books")
        tracer.excerpt_hits = loop_int(agent, "trace_excerpt_hits")
        tracer.excerpt_chars = loop_int(agent, "trace_excerpt_chars")
        tracer.event_chars = loop_int(agent, "trace_event_chars")
        lang = args.answer_lang or loop_lang(agent)
    except (SessionError, ThoughtChainError) as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    try:
        last_portrait = snap["portrait"]
        opening = dict(snap["opening_recall"] or {})
        appended = dict(snap["appended_recall"] or {})
        out: dict[str, Any] | None = None
        session = None
        probe_trace = ProbeTrace(repo / "logs" / "session_probe_trace.md")
        print(f"[trace] {probe_trace.path}", file=sys.stderr)
        if args.mode == "fresh":
            from tools.agent.session.theme import new_session

            session = new_session(repo=repo)
            print(session["session_id"], flush=True)
            return 0
        for text in turns:
            out = cache_query(query=text, repo=repo, session=session)
            session = out.get("session")
        if args.mode == "execute":
            out = execute(
                patient=patient,
                mode="direct" if args.skip_chain else "chain",
                fill_mode=args.fill_mode,
                audience=args.audience,
                answer_lang=lang,
                repo=repo,
                tracer=tracer,
                session=session,
            )
            session = out.get("session")
            last_portrait = out.get("last_portrait") or last_portrait
        elif out is not None and out.get("status") == "buffering":
            last_portrait = out.get("last_portrait") or last_portrait
        assert out is not None
        review = ((out.get("harness") or {}).get("self_review") or {})
        adopted = "、".join(row.get("slot") or "" for row in review.get("adopted") or []) or "无"
        skipped = "、".join(row.get("slot") or "" for row in review.get("skipped") or []) or "无"
        print(f"采纳: {adopted}")
        print(f"置信度不足: {skipped}")
        print("回填后的单态画像已在结果 portrait 中")
        if trace_mode == "full":
            print(json.dumps(out, ensure_ascii=False, indent=2))
    except (SessionError, ThoughtChainError, AuditError, ProviderError, ProviderConfigError) as exc:
        print(f"会话追问失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
