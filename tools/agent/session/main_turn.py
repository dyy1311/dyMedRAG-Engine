"""主 agent 一轮：逐件选择工具，复用同一笔原话，统一收口。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tools.agent.session import context_cfg, diagnostics
from tools.agent.session.errors import SessionError
from tools.agent.session.result import summary_turn
from tools.agent.session.theme import new_session


def _choose_system(tools: list[str], answer_lang: str, *, repo: Path | None, cfg=None) -> str:
    """说明只覆盖当前模式允许的工具。句子来自 context.prompts 和 context.tools。"""
    from tools.agent.session.context_cfg import context_prompt, tool_note

    lang = answer_lang if answer_lang in {"zh", "en"} else "zh"
    cfg = cfg if cfg is not None else context_cfg.load_context_config(repo=repo)
    head = context_prompt("choose", lang, cfg=cfg)
    body = "\n".join(tool_note(name, lang, cfg=cfg) for name in tools)
    return head + "\n" + body


def _choose_one(
    query: str,
    tools: list[str],
    *,
    repo: Path | None,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    cfg: dict[str, Any] | None = None,
    state: _Actions | None = None,
    material: str = "",
    left: int | None = None,
    context: str | None = None,
    session: dict[str, Any] | None = None,
    audience: str = "public",
) -> tuple[str, str, dict[str, Any]]:
    """主循环同时校验本轮任务。急速模式只使用返回的意图。"""
    from tools.runtime.llm import complete

    cfg = cfg if cfg is not None else context_cfg.load_context_config(repo=repo)
    system = _choose_system(tools, answer_lang, repo=repo, cfg=cfg)
    listed = "、".join(tools) if tools else "（无）"
    user = f"原话：{query}\n可用工具：{listed}\n已拿回的材料：{material or '（无）'}"
    if left is not None:
        user += f"\n还剩回看次数：{left}"
    if session is not None:
        from tools.agent.session.result import format_model_context
        user += "\n" + (context if context is not None else format_model_context(
            session, query, audience, repo=repo, complete_fn=complete_fn,
        ))
        if session.get("temp_archive_active"):
            from tools.agent.change_chain.host import temp_choose_note
            user += "\n" + temp_choose_note(answer_lang)
    if state is not None:
        user += "\n" + state.summary()

    call = complete_fn or complete
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    while True:
        response = diagnostics.call_choice(call, messages, slot="llm_session_main", repo=repo)
        try:
            decision = _parse_choice(response, cfg, state)
        except SessionError as exc:
            if state is not None and state.has_results:
                # 非法选择只结束轮转。原任务均已尝试，空选不会触发补做。
                diagnostics.choice_rejected(exc)
                return state.intent, "", {}
            if state is None or state.tasks is not None or state.rejected:
                raise
            diagnostics.choice_rejected(exc)
            state.rejected += 1
            if state.exhausted:
                raise
            # 保留原始请求，避免把未校验的模型输出带入纠正提示。
            correction = (
                "Invalid first decision. Return one corrected JSON with intent, tasks and a listed tool "
                "or an empty string. Check args. Never use read_portrait or read_recall for non_medical."
                if answer_lang == "en" else
                "首次决策无效。请重新输出一个 JSON，包含 intent、tasks 和 tool。检查参数，工具只能选名单内的一项或空字符串。"
                "non_medical 禁选 read_portrait 和 read_recall。"
            )
            messages = [{"role": "system", "content": system + "\n" + correction}, messages[1]]
        else:
            diagnostics.choice_accepted(decision[1])
            return decision


def _parse_choice(response, cfg, state: _Actions | None) -> tuple[str, str, dict[str, Any]]:
    """仅校验模型返回。调用失败或取消不属于决策协议错误。"""
    import json
    from tools.agent.session.context_cfg import take_tool_args

    raw = str(response or "").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SessionError("主 agent 没有返回 JSON") from exc
    if not isinstance(data, dict):
        raise SessionError("主 agent 没有返回 JSON")
    intent = data.get("intent")
    if intent not in ("medical", "non_medical"):
        raise SessionError("主 agent 的 intent 非法")
    tool = data.get("tool", "")
    if not isinstance(tool, str):
        raise SessionError("主 agent 的 tool 必须是字符串")
    try:
        args = take_tool_args(tool, data.get("args"), cfg=cfg) if tool else {}
    except context_cfg.ContextConfigError as exc:
        raise SessionError(str(exc)) from exc
    if state is not None:
        state.validate_tasks(data, intent, tool)
    return intent, tool, args


def _fit_mode(tool: str, allowed: list[str]) -> str:
    """模式不允许的执行方式，改成该模式允许的那一种。"""
    if tool == "execute(chain)" and tool not in allowed and "execute(direct)" in allowed:
        return "execute(direct)"
    if tool == "execute(direct)" and tool not in allowed and "execute(chain)" in allowed:
        return "execute(chain)"
    return tool


@summary_turn()
@diagnostics.observe_turn
def run_main_turn(
    *,
    query: str,
    answer_mode: str,
    patient: dict[str, Any] | None = None,
    fill_mode: str = "comprehensive",
    audience: str = "public",
    answer_lang: str = "zh",
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
    tracer=None,
    session: dict[str, Any] | None = None,
    log_dir: Path | None = None,
    reasoning_effort: str | None = None,
    enable_thinking: bool | None = None,
    user_id: str | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """判断后按查页上限连续回看，再写给用户的话。"""
    from tools.agent.session.context_cfg import load_context_config
    from tools.agent.session.followup import cache_query, execute
    from tools.agent.session.ledger import bind_user, note_route
    from tools.agent.session.modes import run_rapid_turn
    from tools.agent.session.progress import stage
    from tools.agent.session.reply import answer_non_medical, record_execution_reply, speak_and_close
    from tools.agent.session.result import _pack, _prior_query, format_model_context
    from tools.agent.change_chain import host
    from tools.runtime.llm import RunCancelled

    if not answer_mode:
        raise SessionError("run_main_turn 必须收到 answer_mode")
    cfg = load_context_config(repo=repo)
    if answer_mode not in cfg["modes"]:
        raise SessionError(f"未知回答模式 {answer_mode}")
    if session is None and (answer_mode != "rapid" or user_id):
        session = new_session(repo=repo, user_id=user_id, data_root=data_root)
    elif session is not None:
        bind_user(session, user_id, data_root=data_root)
    if session is not None:
        # 直接调用主循环时没有网页服务的快照步骤。
        host.finish_pending_write(session)
    diagnostics.begin(session, answer_mode)
    if answer_mode == "rapid":
        return run_rapid_turn(
            query=query, patient=patient, fill_mode=fill_mode, audience=audience,
            answer_lang=answer_lang, repo=repo, complete_fn=complete_fn, tracer=tracer,
            session=session, log_dir=log_dir, reasoning_effort=reasoning_effort,
            user_id=user_id, data_root=data_root,
        )
    allowed = list(cfg["modes"][answer_mode])
    state = _Actions(cfg["task_loop_rounds"], cfg["state_lookup_rounds"])
    host.begin_turn(session, query, answer_lang)
    stage("intake", "start", text=query)
    try:
        # 选择器重复使用开轮窗口，避免把中途的提案原文当作行动摘要回灌。
        context = format_model_context(session, query, audience, repo=repo, complete_fn=complete_fn)

        def decide():
            return _choose_one(
                query, allowed, repo=repo, cfg=cfg, answer_lang=answer_lang, complete_fn=complete_fn,
                left=state.lookup_limit - state.lookups, material="\n".join(state.pieces),
                state=state, session=session, audience=audience, context=context,
            )

        decision = decide()
    finally:
        stage("intake", "done")

    dialog_id = None
    try:
        while not state.exhausted:
            intent, chosen, args = decision
            if intent == "medical":
                state.intent = intent
            tool = _fit_mode(chosen, allowed) if chosen else state.next_required(allowed)
            if not tool:
                break
            source = "required" if not chosen else "model" if chosen == tool else "adapted"
            inputs = args if tool in _LOOKUPS else {**args, "query": query}
            if tool not in allowed or (state.intent == "non_medical" and tool in _MEDICAL_ONLY):
                reason = f"{answer_mode} 不允许 {tool}" if tool not in allowed else "非医疗句不进入执行"
                diagnostics.start_tool(tool, source, inputs)
                diagnostics.finish_tool("rejected", reason=reason)
                if state.has_results:
                    break
                raise SessionError(reason)

            if dialog_id is None:
                dialog_id = _user_dialog(session, query)
            diagnostics.start_tool(tool, source, inputs)
            reason = state.refusal(tool)
            if reason:
                state.reject(tool, reason)
                diagnostics.finish_tool("rejected", reason=reason)
            elif tool == "archive_write":
                if not state.archive_attempted:
                    host.reject_model_write(session, dialog_id)
                reason = "仅用户确认后才能写入"
                state.reject(tool, reason)
                diagnostics.finish_tool("rejected", reason=reason)
                if state.has_results:
                    break
            elif tool == "model_archive_change":
                host.run_model_change(
                    session, dialog_id, query=query, answer_lang=answer_lang,
                    complete_fn=complete_fn, repo=repo, points=str(args.get("points") or ""), chosen=chosen,
                )
                proposal = host.confirm_payload(session)
                count = len(proposal["items"])
                status = host.status_of(session)
                diagnostics.finish_tool(status, result=proposal if status == "proposed" else None)
                state.record(tool, f"{status}，{count} 条提案，尚未写入", failed=status == "failed")
            elif tool in _EXECUTE:
                state.result = execute(
                    dialog_id=dialog_id, query=query, patient=patient,
                    mode="direct" if tool == _EXECUTE[0] else "chain", fill_mode=fill_mode,
                    intent="medical", audience=audience, answer_lang=answer_lang,
                    repo=repo, complete_fn=complete_fn, tracer=tracer, session=session,
                    log_dir=log_dir, reasoning_effort=reasoning_effort,
                    enable_thinking=enable_thinking, answer_mode=answer_mode, chosen=chosen,
                )
                session = state.result["session"]
                failed = state.result.get("status") != "filled"
                diagnostics.finish_tool("failed" if failed else "ok", result=state.result.get("tool_message"))
                state.record(tool, "执行失败" if failed else "已有回答材料", failed=failed)
            elif tool == "cache_query":
                cache_query(query=query, dialog_id=dialog_id, repo=repo, session=session, log_dir=log_dir)
                diagnostics.finish_tool("ok")
                state.record(tool, "已缓存")
                break
            elif tool in _LOOKUPS:
                state.lookup(session, dialog_id, tool, args, repo, answer_mode)
            else:
                diagnostics.finish_tool("rejected", reason=f"未知工具 {tool}")
                raise SessionError(f"未知工具 {tool}")
            # 空选后只检查剩余任务。补做沿用本次空选，不再请求一次决策。
            if chosen and not state.exhausted:
                decision = decide()

        pending = state.pending
        if pending:
            # 工具或拒绝次数用尽。保留已取得的结果，不以周期对照替代遗漏的任务。
            diagnostics.host_issues(*(f"{task}_unattempted" for task in pending))
            if "archive_change" in pending:
                session["archive_status"] = "failed"

        if dialog_id is None:
            out = answer_non_medical(
                query=query, answer_lang=answer_lang, repo=repo, complete_fn=complete_fn,
                session=session, tracer=tracer, audience=audience,
            )
            dialog_id = out["dialog_id"]
        else:
            out = state.result
            cached = "cache_query" in state.tools
            spoken = ""
            if state.executed or cached or not state.archive_attempted:
                failed = out.get("status") != "filled" if out is not None else state.exhausted and not cached
                material = str(out.get("tool_message") or "") if out is not None else "\n".join(state.pieces)
                spoken = speak_and_close(
                    session, query, material, answer_lang=answer_lang, repo=repo,
                    complete_fn=complete_fn, dialog_id=dialog_id, audience=audience,
                    failed=failed, guidance=cached,
                )
            if out is None:
                archive_only = state.archive_attempted and not pending and host.status_of(session) in {"proposed", "empty"}
                out = _pack(
                    session, status="filled" if spoken or archive_only else "failed",
                    intent=None, followup={}, projected=spoken, messages=[], review=None,
                    record={}, run_chain=False, mode="turn", prior_query=_prior_query(session, dialog_id),
                    raw={}, harness=None,
                )
            else:
                out["dialog_id"] = dialog_id
                record_execution_reply(out, spoken)

        note_route(session, dialog_id, state.intent, state.tools)
        out["model_raw"] = {**(out.get("model_raw") or {}), "tools": state.tools, "lookups": state.lookups}
        if pending:
            out["status"] = "failed"
        elif not state.archive_attempted:
            host.after_answer(session, dialog_id, out["projected"], answer_lang=answer_lang,
                              complete_fn=complete_fn, repo=repo)
        return out
    except RunCancelled:
        if dialog_id is not None and host.confirm_payload(session)["dialog_id"] == dialog_id:
            host.drop_confirm(session)
            session["archive_status"] = "none"
        raise


_EXECUTE = ("execute(direct)", "execute(chain)")
_LOOKUPS = {"read_ledger", "read_portrait", "read_recall"}
_MEDICAL_ONLY = {*_EXECUTE, "cache_query", "read_portrait", "read_recall", "archive_write"}


@dataclass
class _Actions:
    """单轮状态。拒绝不占工具配额，但单独受相同上限约束。"""
    limit: int
    lookup_limit: int
    intent: str = "non_medical"
    tools: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    pieces: list[str] = field(default_factory=list)
    lookups: int = 0
    tasks: frozenset[str] | None = None
    rejected: int = 0
    result: dict[str, Any] | None = None

    @property
    def exhausted(self) -> bool:
        return len(self.tools) >= self.limit or self.rejected >= self.limit

    @property
    def executed(self) -> bool:
        return self.result is not None

    @property
    def archive_attempted(self) -> bool:
        return "model_archive_change" in self.tools

    def validate_tasks(self, data: dict[str, Any], intent: str, tool: str) -> None:
        """首次由模型声明，本轮后续选择只能沿用同一组目标。"""
        tasks = self.tasks
        if self.tasks is None or "tasks" in data:
            raw = data.get("tasks")
            if not isinstance(raw, list) or any(t not in ("answer", "archive_change") for t in raw):
                raise SessionError("tasks 必须是由 answer、archive_change 组成的数组")
            tasks = frozenset(raw)
            if len(tasks) != len(raw) or (self.tasks is not None and tasks != self.tasks):
                raise SessionError("tasks 不能重复或在本轮中途变更")
        if not tasks and not tool and (intent == "medical" or self.intent == "medical"):
            raise SessionError("医疗句 tasks 为空时须明确选择缓存追问或先回看")
        if "answer" in tasks and intent != "medical":
            raise SessionError("tasks 含 answer 时 intent 必须为 medical")
        if tool in _EXECUTE and "answer" not in tasks:
            raise SessionError("tasks 未声明 answer，不能执行医学回答")
        if tool == "model_archive_change" and "archive_change" not in tasks:
            raise SessionError("tasks 未声明 archive_change，不能对照档案")
        # 首次误选医学回看时还没有动作，沿用一次纠正预算。
        if self.tasks is None and intent == "non_medical" and tool in _LOOKUPS and tool in _MEDICAL_ONLY:
            raise SessionError("非医疗句的回看 tool 只能是 read_ledger")
        self.tasks = tasks

    @property
    def pending(self) -> set[str]:
        """尚未尝试的目标。失败结果单独保留，不自动重跑。"""
        remaining = set(self.tasks or ())
        if self.executed:
            remaining.discard("answer")
        if self.archive_attempted:
            remaining.discard("archive_change")
        return remaining

    @property
    def has_results(self) -> bool:
        """空目标回看没有任务结果。已尝试的失败也保留，不能重做。"""
        return bool(self.tasks) and not self.pending

    def next_required(self, allowed: list[str]) -> str:
        pending = self.pending
        if "archive_change" in pending:
            return "model_archive_change"
        if "answer" in pending:
            for name in _EXECUTE:
                if name in allowed:
                    return name
            raise SessionError("当前模式无可用执行工具")
        return ""

    def summary(self) -> str:
        done = "\n".join(self.notes) or "（无）"
        text = f"本轮行动：{done}\n剩余工具次数：{self.limit - len(self.tools)}"
        if self.tasks is not None:
            text += f"\ntasks={','.join(sorted(self.tasks)) or '-'} pending={','.join(sorted(self.pending)) or '-'}"
        return text

    def refusal(self, tool: str) -> str:
        if self.tasks and tool == "cache_query":
            return "已声明本轮任务，不能缓存结束"
        if self.executed and tool in _EXECUTE:
            return "本轮已经执行过回答"
        if self.archive_attempted and tool == "model_archive_change":
            return "本轮已经对照过档案"
        if tool in _LOOKUPS and self.lookups >= self.lookup_limit:
            return "回看次数已用尽"
        return ""

    def reject(self, tool: str, reason: str) -> None:
        self.rejected += 1
        self.notes.append(f"{tool} failed：{reason}")

    def record(self, tool: str, note: str, *, failed: bool = False) -> None:
        self.tools.append(tool)
        status = "failed" if failed else "ok"
        self.notes.append(f"{tool} {status}：{note}")

    def lookup(self, session, dialog_id, tool, args, repo, answer_mode) -> None:
        from tools.agent.session.ledger import read_ledger, record_lookup
        from tools.agent.session.lookup import read_portrait, read_recall

        self.lookups += 1
        try:
            if tool == "read_ledger":
                material = read_ledger(session, args.get("dialog_id"), keywords=args.get("keywords", ""),
                                       repo=repo, answer_mode=answer_mode)
            else:
                read = read_portrait if tool == "read_portrait" else read_recall
                material = read(session, repo=repo, answer_mode=answer_mode)
        except SessionError as exc:
            diagnostics.finish_tool("failed", reason=str(exc))
            self.record(tool, "回看失败", failed=True)
        else:
            record_lookup(session, dialog_id, tool, str(material), repo=repo, args=args)
            diagnostics.finish_tool("ok", result=material)
            self.pieces.append(str(material))
            self.record(tool, f"取回 {len(material)} 条")


def _user_dialog(session: dict[str, Any], query: str) -> int:
    from tools.agent.session.ledger import append_user_query
    from tools.agent.session.theme import push_dialog

    dialog_id = push_dialog(session, query)
    append_user_query(session, dialog_id, query)
    return dialog_id
