#!/usr/bin/env python3
"""终端里的调试轮次。数字选设置和动作，追踪打在这个终端。会话留在这次进程里。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.agent.session.errors import SessionError  # noqa: E402
from tools.agent.session.followup import cache_query, execute  # noqa: E402
from tools.agent.session.theme import new_session  # noqa: E402
from tools.agent.thought_chain.config import ThoughtChainError, load_agent, loop_bool, loop_effort, loop_lang  # noqa: E402
from tools.agent.thought_chain.patient import load_demo  # noqa: E402
from tools.agent.thought_chain.trace import default_trace  # noqa: E402
from tools.runtime.config import ProviderConfigError  # noqa: E402
from tools.runtime.llm import ProviderError  # noqa: E402


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "0"


def _patient(name: str) -> dict:
    if not name:
        return {}
    path = Path(name)
    if not path.is_file():
        path = ROOT / "demos" / name
    demo = load_demo(path)
    patient = demo.get("patient") or demo.get("slots") or {}
    if not isinstance(patient, dict):
        raise ThoughtChainError("demo 缺 patient")
    return patient


def main() -> int:
    agent = load_agent(repo=ROOT)
    chain_on = loop_bool(agent, "chain")
    effort = loop_effort(agent)
    thinking = True
    fill_mode = "comprehensive"
    patient_name = ""
    query = ""
    session = None
    print("调试轮次。追踪打在这个终端。会话只留在这次进程里。", flush=True)

    def _window() -> list[str]:
        if not isinstance(session, dict):
            return []
        return [str(item).strip() for item in (session.get("pending_replies") or []) if str(item).strip()]

    def _window_text(rows: list[str]) -> str:
        if not rows:
            return "会话窗口（空）"
        lines = ["会话窗口"]
        lines.extend(f"  {index}. {text}" for index, text in enumerate(rows, 1))
        return "\n".join(lines)

    def _cache(text: str) -> None:
        nonlocal session
        print("# 记账", flush=True)
        try:
            out = cache_query(query=text, repo=ROOT, session=session)
        except (ThoughtChainError, SessionError, ProviderError, ProviderConfigError, OSError) as exc:
            print(f"# 失败 {exc}", flush=True)
            return
        session = out.get("session")
        print(_window_text(_window()), flush=True)

    def _execute() -> None:
        nonlocal session, query
        print("# 执行 " + ("跑链" if chain_on else "直答"), flush=True)
        tracer = default_trace(mode="full", summarize=True)
        try:
            patient = _patient(patient_name)
            out = execute(
                query=query,
                patient=patient,
                mode="chain" if chain_on else "direct",
                fill_mode=fill_mode,
                answer_lang=loop_lang(agent),
                repo=ROOT,
                tracer=tracer,
                session=session,
                reasoning_effort=effort,
                enable_thinking=thinking,
            )
        except (ThoughtChainError, SessionError, ProviderError, ProviderConfigError, OSError) as exc:
            print(f"# 失败 {exc}", flush=True)
            return
        session = out.get("session")
        if chain_on and out.get("status") == "filled":
            review = ((out.get("harness") or {}).get("self_review") or {})
            adopted = "、".join(row.get("slot") or "" for row in review.get("adopted") or []) or "无"
            skipped = "、".join(row.get("slot") or "" for row in review.get("skipped") or []) or "无"
            print(f"# 采纳 {adopted}", flush=True)
            print(f"# 置信度不足 {skipped}", flush=True)
        elif not chain_on and out.get("status") == "filled":
            print("# 直答已回填个人画像", flush=True)
        if out.get("status") == "failed":
            print("# 失败 " + str((out.get("model_raw") or {}).get("error") or ""), flush=True)
        print(
            f"# 状态 {out.get('status')} 对话 {out.get('dialog_id')} 召回桶 {len(out.get('recall_bucket') or [])}条",
            flush=True,
        )
        print(_window_text(_window()), flush=True)
        if out.get("projected"):
            print(out["projected"], flush=True)
        if out.get("status") == "filled":
            query = ""

    while True:
        print(
            "\n".join(
                [
                    f"1 填链 {'开' if chain_on else '关'}",
                    f"2 思考强度 {effort}",
                    f"3 思维 {'开' if thinking else '关'}",
                    f"11 填槽步长 {'详细' if fill_mode == 'detailed' else '综合'}",
                    f"5 个体档案 {patient_name or 'demos/ed_pe.yaml'}",
                    f"6 这一句 {query or '（空）'}",
                    "7 记账",
                    "8 执行",
                    "9 新会话",
                    "0 退出",
                    _window_text(_window()),
                ]
            ),
            flush=True,
        )
        choice = _ask("> ")
        if choice == "0":
            return 0
        if choice == "1":
            chain_on = not chain_on
            continue
        if choice == "2":
            nxt = _ask("思考强度 low|high|max: ")
            if nxt not in {"low", "high", "max"}:
                print("必须是 low|high|max", flush=True)
                continue
            effort = nxt
            continue
        if choice == "3":
            thinking = not thinking
            continue
        if choice == "11":
            fill_mode = "detailed" if fill_mode == "comprehensive" else "comprehensive"
            continue
        if choice == "5":
            patient_name = _ask("demos 下的文件名，空表示不载入: ")
            continue
        if choice == "6":
            query = _ask("这一句: ")
            continue
        if choice == "7":
            sentence = query or _ask("记账: ")
            if not sentence:
                print("这一句不能为空", flush=True)
                continue
            _cache(sentence)
            continue
        if choice == "8":
            if not query and not _window():
                print("先写这一句，或先选 7 记账", flush=True)
                continue
            _execute()
            continue
        if choice == "9":
            session = new_session(repo=ROOT)
            query = ""
            print("# 已另起空会话 " + session["session_id"], flush=True)
            continue
        print("没有这个编号", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
