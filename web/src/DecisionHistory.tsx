import { useEffect, useEffectEvent, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

import { RetrievalHistory, type RetrievalDetail, type RetrievalEvent } from "./RetrievalHistory";
import { NetworkHistory, type NetworkAttempt, type NetworkDetail } from "./NetworkHistory";

type Reply = {
  attempt: 1 | 2;
  model_state: string;
  host_state: string;
  detail_state: string;
};
const sources = {
  model: "模型指定",
  required: "宿主补做",
  adapted: "宿主按模式调整",
  rapid: "急速模式",
  periodic: "宿主周期对照",
};

type Step = {
  step: number;
  kind: "choice" | "tool";
  choice_no: number | null;
  source: keyof typeof sources;
  tool: string | null;
  state: string;
  elapsed_ms: number | null;
  detail_state: string;
};

type ExecutorCall = {
  step: number;
  call_no: number;
  phase: string;
  state: string;
  elapsed_ms: number | null;
  detail_state: string;
};

const phases: Record<string, string> = {
  portrait: "画像",
  medical: "医学分析",
  chain: "思考链",
  direct: "直答",
  rewrite: "复写选择",
  archive: "档案对照",
};
const callStates: Record<string, string> = {
  running: "进行中或未收到返回",
  returned: "已返回，解析结果未知",
  failed: "调用失败",
  cancelled: "已取消",
  parsed: "解析通过",
  rejected: "校验未通过",
};

type ProposalEvent = {
  step: number;
  event_id: string;
  state: string;
  at: number;
  count: number;
  total: number;
  detail_state: string;
};

const proposalLabels: Record<string, string> = {
  requested: "已提交勾选，等待写入结果",
  written: "档案已写入",
  write_failed: "写入失败，请核对档案",
  sync_uncertain: "文件已写，目录同步待核对",
  noted: "会话记账完成",
  note_failed: "会话补记失败，档案已写入",
  revising: "已请求重排",
  returned: "重排模型已返回",
  revised: "提案已重排，未写入",
  revision_failed: "重排失败",
  revision_cancelled: "重排已中止",
  cancelled: "取消剩余提案",
  cancel_failed: "取消失败",
  discarded: "宿主已丢弃待确认项",
  rejected: "勾选无效，未提交",
  skipped: "未勾选，未提交",
};

function ProposalHistory({
  events,
  open,
  busy,
  select,
}: {
  events: ProposalEvent[];
  open?: string;
  busy: boolean;
  select: (eventId: string) => void;
}) {
  return (
    <section className="space-y-2 rounded-md border bg-muted/30 p-3">
      <h4 className="font-semibold">档案提案处理记录</h4>
      <p className="text-xs text-muted-foreground">
        条数按当次提案计算。取消只影响待确认项，已写入的条目仍保留。
      </p>
      <ol className="divide-y">
        {events.map((event, index) => (
          <li
            key={event.event_id}
            className="flex flex-wrap items-center justify-between gap-2 py-2"
          >
            <div className="min-w-0 space-y-1">
              <div className="text-xs text-muted-foreground">
                记录 {index + 1} · 来自步骤 {event.step} ·{" "}
                {new Date(event.at * 1000).toLocaleString()}
              </div>
              <p
                className={
                  event.state === "written"
                    ? "font-semibold text-emerald-700 dark:text-emerald-400"
                    : event.state.endsWith("_failed") || event.state === "sync_uncertain"
                      ? "font-semibold text-amber-800 dark:text-amber-300"
                      : ""
                }
              >
                {proposalLabels[event.state]} · {event.count}/{event.total} 条
              </p>
            </div>
            {event.detail_state === "sealed" ? (
              <Button variant="outline" disabled={busy} onClick={() => select(event.event_id)}>
                {open === event.event_id ? "隐藏原文" : "解密提案记录 " + (index + 1)}
              </Button>
            ) : (
              event.detail_state !== "off" && <span>{labels[event.detail_state]}</span>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

type SummaryEvent = {
  seq: number;
  stage: "choice" | "draft" | "rewrite";
  state: string;
  target: number | null;
  first_id: number;
  last_id: number;
  before_id: number;
  after_id: number;
  from_id: number | null;
  to_id: number | null;
  omitted: number;
  detail_state: string;
};

const summaryStages = { choice: "决策前", draft: "首稿前", rewrite: "改写前" };
const summaryStates: Record<string, string> = {
  running: "进行中或未收到返回",
  returned: "已返回，保存结果未知",
  saved: "已保存",
  blank: "返回空白，本轮暂停",
  failed: "摘要失败，本轮暂停",
  cancelled: "已取消",
  save_failed: "保存失败",
};

function SummaryHistory({
  events,
  open,
  busy,
  select,
}: {
  events: SummaryEvent[];
  open?: number;
  busy: boolean;
  select: (seq: number) => void;
}) {
  return (
    <section className="space-y-2 rounded-md border bg-muted/30 p-3">
      <h4 className="font-semibold">摘要与临时回补</h4>
      <p className="text-xs text-muted-foreground">
        进度为当时已保存到的对话号。临时回补不推进进度。
      </p>
      <ol className="divide-y">
        {events.map((event) => (
          <li key={event.seq} className="flex flex-wrap items-center justify-between gap-2 py-2">
            <div className="min-w-0 space-y-1">
              <div className="text-xs text-muted-foreground">
                记录 {event.seq} · {summaryStages[event.stage]} · 滑窗 {event.first_id}–
                {event.last_id}
              </div>
              {event.state === "supplement" ? (
                <p>
                  临时回补对话 {event.from_id}–{event.to_id} · 更早未展示 {event.omitted} 条
                </p>
              ) : (
                <p
                  className={
                    event.state === "saved"
                      ? "text-emerald-700 dark:text-emerald-400"
                      : "text-amber-800 dark:text-amber-300"
                  }
                >
                  对话 {event.target} · {summaryStates[event.state]} · 进度 {event.before_id} →{" "}
                  {event.after_id}
                </p>
              )}
            </div>
            {event.detail_state === "sealed" ? (
              <Button variant="outline" disabled={busy} onClick={() => select(event.seq)}>
                {open === event.seq ? "隐藏原文" : "解密摘要记录 " + event.seq}
              </Button>
            ) : (
              <span>{labels[event.detail_state]}</span>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

type Selection = {
  attempt?: number;
  step?: number;
  event_id?: string;
  summary_seq?: number;
  call_no?: number;
  retrieval_seq?: number;
  network_id?: string;
};

const issueLabels = {
  answer_unattempted: "次数已用尽，未执行医学回答",
  archive_change_unattempted: "次数已用尽，未执行档案对照",
  archive_materials_failed: "档案对照材料准备失败",
  archive_chain_failed: "档案变更链执行失败",
  archive_points_dropped: "变更链丢弃了档案要点",
};

type Decision = {
  host_issues?: { code: keyof typeof issueLabels; step: number | null }[];
  retrieval_events?: RetrievalEvent[];
  network_attempts?: NetworkAttempt[];
  summaries?: SummaryEvent[];
  steps?: Step[];
  executor_calls?: ExecutorCall[];
  proposals?: ProposalEvent[];
  replies?: Reply[];
  turn_id: string;
  started: number;
  dialog_id: number | null;
  mode: string;
  chosen: string | null;
  model_state: string;
  host_state: string;
  outcome: string;
  rolled_back: number;
  detail_state: string;
};
type History = {
  enabled: boolean;
  include_replies: boolean;
  include_steps: boolean;
  include_proposals: boolean;
  include_summaries: boolean;
  include_executor_calls: boolean;
  include_network: boolean;
  include_retrieval: boolean;
  gap: boolean;
  more: boolean;
  rows: Decision[];
};
type Detail = NetworkDetail &
  RetrievalDetail & {
    supplement?: string;
    saved_text?: string;
    items?: { label: string; before: string; after: string }[];
    messages?: { role: string; content: string }[];
    response?: string | null;
    args?: Record<string, unknown>;
    result?: unknown;
    reason?: string;
    visible?: string;
  };
type Action = "list" | "enable" | "disable" | "detail" | "clear";

const labels: Record<string, string> = {
  waiting: "待处理",
  running: "进行中或未记录结局",
  returned: "已返回",
  valid: "校验通过",
  invalid_tasks: "任务声明错误",
  invalid_json: "JSON 解析失败",
  invalid_tool: "工具无效",
  rejected: "拒绝",
  accepted: "已放行",
  repeated: "原样复述被拒",
  failed: "失败",
  filled: "已完成",
  proposed: "提案待确认（生成时）",
  empty: "无变更",
  ok: "成功",
  cancelled: "已取消",
  off: "未录原文",
  expired: "原文已清理",
  unavailable: "原文缺失",
};

export function DecisionHistory({ userId, sessionId }: { userId: string; sessionId: string }) {
  const [history, setHistory] = useState<History>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [prompt, setPrompt] = useState<"enable" | "clear">();
  const [failedOnly, setFailedOnly] = useState(false);
  const [detail, setDetail] = useState<Selection & { id: string; data: Detail }>();
  const request = useRef(0);

  async function load(
    action: Action,
    turnId?: string,
    before?: string,
    failed = failedOnly,
    selection?: Selection,
  ) {
    const id = ++request.current;
    setError("");
    setBusy(true);
    setPrompt(undefined);
    setDetail(undefined);
    try {
      const response = await fetch("/home-api/api/user/debug", {
        method: "POST",
        cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user_id: userId,
          session_id: sessionId,
          action,
          turn_id: turnId,
          consent: action === "enable",
          include_replies: action === "enable",
          include_steps: action === "enable",
          include_proposals: action === "enable",
          include_summaries: action === "enable",
          include_executor_calls: action === "enable",
          include_network: action === "enable",
          include_retrieval: action === "enable",
          ...selection,
          failed_only: failed,
          before,
        }),
      });
      const data = await response.json();
      if (id !== request.current) return;
      if (!response.ok) throw new Error(data.error || "无法读取调用历史");
      if (action === "detail" && turnId) {
        if (!document.hidden) setDetail({ id: turnId, ...selection, data });
      } else {
        setHistory((prev) =>
          before && prev ? { ...data, rows: [...prev.rows, ...data.rows] } : data,
        );
      }
    } catch (e) {
      if (id === request.current) setError(e instanceof Error ? e.message : "无法读取调用历史");
    } finally {
      if (id === request.current) setBusy(false);
    }
  }

  const refresh = useEffectEvent(() => load("list"));
  const invalidate = useEffectEvent(() => {
    request.current++;
  });

  useEffect(() => {
    // 等页面挂载稳定后再读列表，避免开发模式二次挂载重复请求。
    const initial = window.setTimeout(refresh, 0);
    const hide = () => {
      if (document.hidden) setDetail(undefined);
    };
    document.addEventListener("visibilitychange", hide);
    return () => {
      window.clearTimeout(initial);
      invalidate();
      document.removeEventListener("visibilitychange", hide);
    };
  }, [userId, sessionId]);

  function isFirstChoice(row: Decision) {
    return (
      detail?.id === row.turn_id &&
      !detail.attempt &&
      !detail.step &&
      !detail.event_id &&
      !detail.summary_seq &&
      !detail.call_no &&
      !detail.network_id &&
      !detail.retrieval_seq
    );
  }

  function renderStep(row: Decision, item: Step) {
    const open = detail?.id === row.turn_id && detail.step === item.step;
    const label =
      item.kind === "choice"
        ? "决策 " +
          item.choice_no +
          " · " +
          (item.tool || (item.state === "valid" ? "空选" : "未通过校验或未完成"))
        : (item.choice_no ? "决策 " + item.choice_no + " · " : "") +
          sources[item.source] +
          " · " +
          item.tool;
    const status =
      item.kind === "tool" && item.state === "rejected" ? "已拒绝，未执行" : labels[item.state];
    return (
      <div
        key={item.step}
        className="flex flex-wrap items-center justify-between gap-2 border-t pt-2"
      >
        <p
          className={
            "min-w-0 break-words " +
            (["ok", "valid", "empty"].includes(item.state)
              ? ""
              : "text-amber-800 dark:text-amber-300")
          }
        >
          <strong>步骤 {item.step}</strong> · {label} · {status}
          {item.elapsed_ms != null && (
            <span className="ml-2 inline-block text-xs text-muted-foreground">
              {item.elapsed_ms} ms
            </span>
          )}
        </p>
        {item.detail_state === "sealed" ? (
          <Button
            variant="outline"
            disabled={busy}
            onClick={() =>
              open
                ? setDetail(undefined)
                : load("detail", row.turn_id, undefined, failedOnly, { step: item.step })
            }
          >
            {open ? "隐藏原文" : "解密步骤 " + item.step}
          </Button>
        ) : (
          <span>{labels[item.detail_state]}</span>
        )}
        {row.executor_calls
          ?.filter((c) => c.step === item.step)
          .map((c) => {
            const selected = detail?.id === row.turn_id && detail.call_no === c.call_no;
            return (
              <div
                key={c.call_no}
                className="flex w-full flex-wrap items-center justify-between gap-2 border-l-2 pl-3"
              >
                <p
                  className={
                    c.state === "parsed"
                      ? "text-muted-foreground"
                      : "text-amber-800 dark:text-amber-300"
                  }
                >
                  调用 {c.call_no} · {phases[c.phase] ?? c.phase} · {callStates[c.state] ?? c.state}
                  {c.elapsed_ms != null && " · " + c.elapsed_ms + " ms"}
                </p>
                {c.detail_state === "sealed" ? (
                  <Button
                    disabled={busy}
                    variant="outline"
                    onClick={() =>
                      selected
                        ? setDetail(undefined)
                        : load("detail", row.turn_id, undefined, failedOnly, { call_no: c.call_no })
                    }
                  >
                    {selected ? "隐藏原文" : "解密调用 " + c.call_no}
                  </Button>
                ) : (
                  <span>{labels[c.detail_state]}</span>
                )}
              </div>
            );
          })}
      </div>
    );
  }

  return (
    <Card className="min-w-0">
      <CardHeader>
        <CardTitle>调用历史 · 决策、工具与回答</CardTitle>
        <p className="text-sm text-muted-foreground">
          仅供本人查看。按轮次核对摘要与临时回补、模型选择、工具动作、稿件和档案提案。工具内部调用按步骤展开。解析通过只表示通过当前格式检查。展开网络尝试可查重试和流中断。展开检索与证据可核对模型输入和证据编号。
        </p>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" disabled={busy} onClick={() => load("list")}>
            刷新记录
          </Button>
          {history && (
            <>
              {history.enabled ? (
                <Button disabled={busy} onClick={() => load("disable")}>
                  停止详细记录
                </Button>
              ) : (
                <Button
                  disabled={busy}
                  onClick={() => {
                    setDetail(undefined);
                    setPrompt("enable");
                  }}
                >
                  开启详细记录
                </Button>
              )}
              <Button
                variant="outline"
                disabled={busy}
                onClick={() => {
                  setDetail(undefined);
                  setPrompt("clear");
                }}
              >
                清空本会话日志
              </Button>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={failedOnly}
                  disabled={busy}
                  onChange={(e) => {
                    setFailedOnly(e.target.checked);
                    void load("list", undefined, undefined, e.target.checked);
                  }}
                />
                含失败或取消（包括改写后通过）
              </label>
            </>
          )}
        </div>
        {prompt && (
          <div
            role="alert"
            className="space-y-3 rounded-lg border-2 border-amber-500 bg-amber-50 p-4 text-amber-950"
          >
            {prompt === "enable" ? (
              <>
                <strong>授权记录敏感原文</strong>
                <p>
                  从下一轮起，主会话各次决策、起草和改写的完整请求消息与原始返回，工具参数、回看材料和工具反馈，包括待确认提案、被拒草稿、拒绝原因及最终放行的回答，都会用注册口令加密保存在本机。内容可能包含健康档案和对话。查看时系统会自动读取口令，解密并在此页直接显示原文。请留意屏幕共享。
                </p>
                <p>
                  还会保存检索参数、候选与命中编号、实际召回材料（含历史正文）和证据编号，可能包含健康信息。
                </p>
                <p>
                  每次模型网络尝试还会记录调用参数、公开正文片段和可用的用量，包含中断前的内容。不会记录认证头或隐藏推理。
                </p>
                <p>
                  工具内部调用将保存完整请求（可能含画像、档案和召回材料）、模型原始返回和格式校验拒因。
                </p>
                <p>
                  也会记录摘要请求（含上一份摘要和历史对话）、模型原始返回、已保存正文和临时回补原文。
                </p>
                <p>
                  还会记录新提案的勾选结果、重排请求和原始返回、已写入或取消的条目。停止后不再记录这些提案的后续原文。
                </p>
                <p>
                  有权读取整个用户目录的人也能取得口令。原文最多保留 7
                  天。退出登录后停止采集，已记录内容仍可查看。
                </p>
              </>
            ) : (
              <strong>将停止详细记录并永久清除本会话的调用历史。对话和档案保留。</strong>
            )}
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => load(prompt)}>
                {prompt === "enable" ? "授权并开启" : "确认清空"}
              </Button>
              <Button variant="outline" onClick={() => setPrompt(undefined)}>
                取消
              </Button>
            </div>
          </div>
        )}
        {history?.enabled && (
          <p className="rounded-md bg-amber-100 p-3 font-semibold text-amber-950">
            详细记录已开启 · 首次决策{history.include_replies && "、稿件"}
            {history.include_steps && "、后续决策与工具"}
            {history.include_proposals && "、提案处理"}
            {history.include_summaries && "、摘要与回补"}
            {history.include_executor_calls && "、工具内部调用"}
            {history.include_network && "、网络尝试"}
            {history.include_retrieval && "、检索与证据"}
            {(!history.include_steps ||
              !history.include_replies ||
              !history.include_proposals ||
              !history.include_summaries ||
              !history.include_executor_calls ||
              !history.include_network ||
              !history.include_retrieval) &&
              "（停止后可重新授权完整范围）"}{" "}
            · 点击查看会解密上屏
          </p>
        )}
        {history?.gap && <p role="alert">本次登录期间有记录未完整保存，请检查磁盘和注册口令。</p>}
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        {history?.rows.length === 0 && <p>暂无符合条件的调用记录。</p>}
        {history?.rows.map((row) => (
          <article key={row.turn_id} className="min-w-0 space-y-2 rounded-lg border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <strong>
                {new Date(row.started * 1000).toLocaleString()} · {row.mode} ·{" "}
                {row.dialog_id ? "对话 " + row.dialog_id : "未关联对话"}{" "}
                {row.rolled_back ? " · 已回滚" : ""}
              </strong>
              {row.detail_state === "sealed" ? (
                <Button
                  variant="outline"
                  disabled={busy}
                  onClick={() =>
                    isFirstChoice(row) ? setDetail(undefined) : load("detail", row.turn_id)
                  }
                >
                  {isFirstChoice(row) ? "隐藏原文" : "解密查看原文"}
                </Button>
              ) : (
                <span>{labels[row.detail_state]}</span>
              )}
            </div>
            <p>
              {row.model_state === "waiting" ? (
                "首次决策 · 尚未发起"
              ) : (
                <>
                  首次决策 · 模型 {labels[row.model_state]}{" "}
                  {row.chosen || (row.host_state === "valid" ? "空选" : "")} · 宿主{" "}
                  {labels[row.host_state]}
                </>
              )}{" "}
              · 本轮 {labels[row.outcome]}
            </p>
            {row.host_issues?.map(({ code, step }) => (
              <p key={code} className="text-amber-800 dark:text-amber-300">
                {step != null && `步骤 ${step} · `}
                {issueLabels[code]}
              </p>
            ))}
            {row.summaries && row.summaries.length > 0 && (
              <SummaryHistory
                events={row.summaries}
                busy={busy}
                open={detail?.id === row.turn_id ? detail.summary_seq : undefined}
                select={(summary_seq) =>
                  detail?.id === row.turn_id && detail.summary_seq === summary_seq
                    ? setDetail(undefined)
                    : load("detail", row.turn_id, undefined, failedOnly, { summary_seq })
                }
              />
            )}
            {row.steps?.filter((s) => s.source !== "periodic").map((s) => renderStep(row, s))}
            {row.replies?.map((reply) => {
              const title = reply.attempt === 1 ? "首稿" : "改写稿";
              const open = detail?.id === row.turn_id && detail.attempt === reply.attempt;
              return (
                <div
                  key={reply.attempt}
                  className="flex flex-wrap items-center justify-between gap-2 border-t pt-2"
                >
                  <p>
                    <strong>{title}</strong> · 模型 {labels[reply.model_state]} · 出口{" "}
                    <span
                      className={
                        reply.host_state === "accepted"
                          ? "text-emerald-700 dark:text-emerald-400"
                          : "text-amber-800 dark:text-amber-300"
                      }
                    >
                      {reply.model_state !== "returned" ? "未到达" : labels[reply.host_state]}
                    </span>
                  </p>
                  {reply.detail_state === "sealed" ? (
                    <Button
                      variant="outline"
                      disabled={busy}
                      onClick={() =>
                        open
                          ? setDetail(undefined)
                          : load("detail", row.turn_id, undefined, failedOnly, {
                              attempt: reply.attempt,
                            })
                      }
                    >
                      {open ? "隐藏原文" : "解密" + title}
                    </Button>
                  ) : (
                    <span>{labels[reply.detail_state]}</span>
                  )}
                </div>
              );
            })}
            {row.steps?.filter((s) => s.source === "periodic").map((s) => renderStep(row, s))}
            {row.proposals && row.proposals.length > 0 && (
              <ProposalHistory
                events={row.proposals}
                busy={busy}
                open={detail?.id === row.turn_id ? detail.event_id : undefined}
                select={(event_id) =>
                  detail?.id === row.turn_id && detail.event_id === event_id
                    ? setDetail(undefined)
                    : load("detail", row.turn_id, undefined, failedOnly, { event_id })
                }
              />
            )}
            <p className="break-all font-mono text-xs text-muted-foreground">{row.turn_id}</p>
            {!!row.retrieval_events?.length && (
              <RetrievalHistory
                items={row.retrieval_events}
                busy={busy}
                selected={detail?.id === row.turn_id ? detail : undefined}
                select={(retrieval_seq) =>
                  retrieval_seq
                    ? load("detail", row.turn_id, undefined, failedOnly, { retrieval_seq })
                    : setDetail(undefined)
                }
              />
            )}
            {!!row.network_attempts?.length && (
              <NetworkHistory
                items={row.network_attempts}
                proposals={row.proposals ?? []}
                busy={busy}
                selected={detail?.id === row.turn_id ? detail : undefined}
                select={(network_id) =>
                  network_id
                    ? load("detail", row.turn_id, undefined, failedOnly, { network_id })
                    : setDetail(undefined)
                }
              />
            )}
            {detail?.id === row.turn_id && !detail.network_id && !detail.retrieval_seq && (
              <div className="space-y-2 rounded-md bg-muted p-3">
                <strong className="block">
                  {detail.call_no
                    ? "工具内部调用 " + detail.call_no
                    : detail.summary_seq
                      ? "摘要记录 " + detail.summary_seq
                      : detail.event_id
                        ? "提案记录 " +
                          ((row.proposals?.findIndex((e) => e.event_id === detail.event_id) ?? -1) +
                            1)
                        : detail.step
                          ? "步骤 " + detail.step
                          : detail.attempt === 1
                            ? "首稿"
                            : detail.attempt === 2
                              ? "改写稿"
                              : "首次决策"}
                  已解密 · 仅供本人查看
                </strong>
                {detail.data.items?.map((item, index) => (
                  <div className="space-y-1 border-t pt-2" key={index}>
                    <div className="font-medium">
                      {index + 1}. {item.label}
                    </div>
                    <pre className="whitespace-pre-wrap break-all">{item.after}</pre>
                    {item.before && (
                      <pre className="whitespace-pre-wrap break-all text-muted-foreground">
                        提案中的原值 · {item.before}
                      </pre>
                    )}
                  </div>
                ))}
                {detail.data.args && (
                  <>
                    <strong className="block">工具参数</strong>
                    <pre className="whitespace-pre-wrap break-all">
                      {JSON.stringify(detail.data.args, null, 2)}
                    </pre>
                    {detail.data.result != null && (
                      <>
                        <strong>工具反馈</strong>
                        <pre className="whitespace-pre-wrap break-all">
                          {typeof detail.data.result === "string"
                            ? detail.data.result
                            : JSON.stringify(detail.data.result, null, 2)}
                        </pre>
                      </>
                    )}
                  </>
                )}
                {detail.data.messages?.map((m, i) => (
                  <div key={i}>
                    <div>{m.role}</div>
                    <pre className="whitespace-pre-wrap break-all">{m.content}</pre>
                  </div>
                ))}
                {"response" in detail.data && (
                  <>
                    <div>模型原始返回</div>
                    <pre className="whitespace-pre-wrap break-all">
                      {detail.data.response ?? "没有收到完整返回"}
                    </pre>
                  </>
                )}
                {detail.data.saved_text && (
                  <>
                    <strong>已保存的摘要</strong>
                    <pre className="whitespace-pre-wrap break-all">{detail.data.saved_text}</pre>
                  </>
                )}
                {detail.data.supplement && (
                  <>
                    <strong>本次临时回补原文</strong>
                    <pre className="whitespace-pre-wrap break-all">{detail.data.supplement}</pre>
                  </>
                )}
                {detail.data.reason && (
                  <>
                    <strong>
                      {detail.step || detail.call_no ? "校验或执行原因" : "宿主拒绝原因"}
                    </strong>
                    <pre className="whitespace-pre-wrap break-all">{detail.data.reason}</pre>
                  </>
                )}
                {detail.data.visible && (
                  <>
                    <strong>出口放行正文</strong>
                    <pre className="whitespace-pre-wrap break-all">{detail.data.visible}</pre>
                  </>
                )}
              </div>
            )}
          </article>
        ))}
        {history?.more && (
          <Button
            disabled={busy}
            onClick={() => load("list", undefined, history.rows.at(-1)?.turn_id)}
          >
            更早记录
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
