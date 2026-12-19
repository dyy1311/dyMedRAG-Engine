import { QueryClient, QueryClientProvider, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { motion } from "motion/react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import {
  debugApiBase,
  fetchBoard,
  fetchJob,
  fetchOptions,
  fetchPatient,
  postCancel,
  postRun,
} from "@/api/client";
import { demoProfiles, openPageSession, userIdFor, type Audience, type DemoProfileKey } from "@/api/userSession";
import { useClientPerson } from "@/user/clientContext";
import { profileLabel } from "@/user/copy";
import { buildRunBody, controlsForAnswerMode, type RunAction } from "@/api/runBody";
import {
  appendTrace,
  applyBoard,
  applyHttpError,
  canSubmit,
  emptyScreen,
  ledgerEventText,
  type Screen,
  type SlotState,
} from "@/api/screen";
import { DecisionHistory } from "@/DecisionHistory";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

const actions: Array<{ id: RunAction; label: string }> = [
  { id: "cache", label: "记账" },
  { id: "execute", label: "执行" },
  { id: "fresh", label: "新会话" },
];

export function ClientDebug() {
  const person = useClientPerson();
  const { sessionId } = useParams({ strict: false }) as { sessionId?: string };
  return <SessionConsole key={sessionId} userId={person.user_id} sessionId={sessionId} />;
}

function SessionConsole({ userId, sessionId }: { userId: string; sessionId?: string }) {
  const [client] = useState(() => new QueryClient());
  const [active, setActive] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void openPageSession(userId, sessionId, signal)
      .then((view) => {
        if (!signal.aborted) setActive(view.session_id);
      })
      .catch(() => {
        if (!signal.aborted) setError("无法打开这场会话，请刷新或重新选择。");
      });
    return () => controller.abort();
  }, [userId, sessionId]);
  if (error) return <p role="alert">{error}</p>;
  if (!active) return <p role="status">正在打开会话…</p>;
  return (
    <QueryClientProvider client={client}>
      <Console userId={userId} sessionId={active} />
    </QueryClientProvider>
  );
}

export function Console({ userId: fixedUserId, sessionId }: { userId?: string; sessionId?: string } = {}) {
  const queryClient = useQueryClient();
  const options = useQuery({ queryKey: ["options"], queryFn: fetchOptions });
  const boardQuery = useQuery({
    queryKey: ["board"],
    queryFn: fetchBoard,
    refetchInterval: 2000,
  });
  const [query, setQuery] = useState("");
  const [intent, setIntent] = useState<"medical" | "non_medical">("medical");
  const [selectedChain, setChain] = useState<"on" | "off">();
  const [selectedEffort, setEffort] = useState<"low" | "high" | "max">();
  const [selectedThinking, setThinking] = useState<"on" | "off">();
  const [selectedLang, setLang] = useState<"zh" | "en">();
  const [selectedTrace, setTraceMode] = useState<"full" | "compact">();
  const chain = selectedChain ?? options.data?.chain ?? "on";
  const effort = selectedEffort ?? options.data?.reasoning_effort ?? "low";
  const thinking = selectedThinking ?? options.data?.enable_thinking ?? "off";
  const lang = selectedLang ?? options.data?.answer_lang ?? "zh";
  const traceMode = selectedTrace ?? options.data?.trace ?? "full";
  const [profile, setProfile] = useState<DemoProfileKey>("blank");
  const [audience, setAudience] = useState<Audience>("public");
  const [answerMode, setAnswerMode] = useState<"" | "rapid" | "fast" | "auto" | "deliberate">("");
  const [screen, setScreen] = useState<Screen>(emptyScreen());
  const [stopping, setStopping] = useState(false);
  const sourceRef = useRef<EventSource | null>(null);
  const stopWanted = useRef(false);

  useEffect(() => {
    document.title = "dyMed 操作台";
    if (typeof EventSource === "undefined") return;
    const source = new EventSource(`${debugApiBase()}/api/events`);
    sourceRef.current = source;
    source.onmessage = (message) => {
      const event = JSON.parse(message.data) as { kind: string; text?: string };
      if (event.kind === "reset") {
        setScreen((prev) => ({ ...prev, trace: [] }));
        return;
      }
      if (event.kind === "cancelled") {
        stopWanted.current = false;
        setStopping(false);
        setScreen((prev) => ({
          ...prev,
          busy: false,
          error: event.text || "已终止这一问。",
        }));
        return;
      }
      if (event.kind === "done" || event.kind === "error") {
        stopWanted.current = false;
        setStopping(false);
        if (event.kind === "error") {
          setScreen((prev) => applyHttpError(prev, 500, { error: event.text || "这一问失败" }));
        }
        void fetchBoard().then((board) => {
          setScreen((prev) => {
            const next = applyBoard({ ...prev, busy: false }, board);
            return board.source === "user" ? { ...next, trace: prev.trace } : next;
          });
          void queryClient.invalidateQueries({ queryKey: ["board"] });
        });
        return;
      }
      setScreen((prev) => ({ ...prev, trace: appendTrace(prev.trace, event) }));
    };
    return () => {
      source.close();
      if (sourceRef.current === source) sourceRef.current = null;
    };
  }, [queryClient]);

  const userId = fixedUserId || userIdFor(profile, audience);
  const patientQuery = useQuery({
    queryKey: ["patient", userId],
    queryFn: () => fetchPatient(userId),
  });

  const shown = useMemo(() => {
    const board = boardQuery.data;
    if (!board || screen.busy) return screen;
    if (board.source === "user" || (screen.trace.length === 0 && !screen.error)) {
      const next = applyBoard(screen, board);
      return board.source === "user" ? { ...next, trace: screen.trace, busy: screen.busy } : next;
    }
    return screen;
  }, [boardQuery.data, screen]);

  const modeLock = answerMode ? controlsForAnswerMode(answerMode) : null;
  const thinkingLocked = !modeLock && chain === "on";
  const chainShown = modeLock?.chain === "on" || modeLock?.chain === "off" ? modeLock.chain : modeLock ? "__agent__" : chain;
  const thinkingShown = modeLock ? modeLock.thinking : thinkingLocked ? "on" : thinking;
  const pending = shown.pending;
  const submit = useMutation({
    mutationFn: async (action: RunAction) => {
      const job = await fetchJob();
      if (job.state === "running") {
        throw Object.assign(new Error(job.error || "上一问还在跑"), { status: 409 });
      }
      if (!canSubmit({ action, query, pending, busy: false })) {
        throw new Error(action === "execute" ? "先写这一句，或先记账" : "先在对话框里写这一句。");
      }
      const body = buildRunBody({
        action,
        query,
        intent,
        chain: chainShown === "__agent__" ? chain : chainShown,
        trace: traceMode,
        reasoningEffort: effort,
        enableThinking: thinkingShown,
        answerLang: lang,
        userId,
        answerMode,
      });
      const res = await postRun(body);
      const payload: unknown = await res.json();
      const record =
        payload !== null && typeof payload === "object" && !Array.isArray(payload)
          ? (payload as { error?: string })
          : {};
      if (!res.ok) {
        const error = new Error(record.error || `提交失败 ${res.status}`) as Error & {
          status: number;
          body: { error?: string };
        };
        error.status = res.status;
        error.body = record;
        throw error;
      }
      return action;
    },
    onMutate: () => {
      stopWanted.current = false;
      setStopping(false);
      setScreen((prev) => ({
        ...prev,
        busy: true,
        error: "",
        trace: [],
      }));
    },
    onSuccess: () => {
      if (stopWanted.current) {
        void postCancel().catch(() => {
          // 这一问若已经结束，事件流会送来 done 或 cancelled。
        });
      }
      setQuery("");
    },
    onError: (error: Error & { status?: number; body?: { error?: string } }) => {
      stopWanted.current = false;
      setStopping(false);
      if (typeof error.status === "number") {
        setScreen((prev) =>
          applyHttpError(prev, error.status ?? 0, error.body ?? { error: error.message }),
        );
        return;
      }
      setScreen((prev) => applyHttpError(prev, 0, { error: error.message }));
    },
  });

  async function stopRun(): Promise<void> {
    stopWanted.current = true;
    setStopping(true);
    try {
      await postCancel();
    } catch (error) {
      const message = error instanceof Error ? error.message : "终止失败";
      if (message.includes("没有在跑")) return;
      stopWanted.current = false;
      setStopping(false);
      setScreen((prev) => ({ ...prev, error: message }));
    }
  }

  return (
    <main className="mx-auto flex min-h-svh max-w-6xl flex-col gap-4 p-4">
      <header className="flex items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-medium">dyMed 操作台</h1>
          <p className="text-sm text-muted-foreground">
            {boardQuery.data?.source === "user"
              ? "这一页正在看用户界面的同一场会话：画像三态、总表、召回、滑窗和思考过程会跟着用户页更新。"
              : "Linux 端页面把这一句交给已经在跑的 Python 调试服务。Windows 端经 SSH 端口转发打开。"}
          </p>
        </div>
        <div className="flex items-center gap-3">
          {fixedUserId && sessionId ? (
            <Link
              to="/client/$userId/lab/$sessionId"
              params={{ userId: fixedUserId, sessionId }}
              className="text-sm text-muted-foreground underline-offset-4 hover:underline"
            >
              回到后门
            </Link>
          ) : fixedUserId ? (
            <Link
              to="/client/$userId/lab"
              params={{ userId: fixedUserId }}
              className="text-sm text-muted-foreground underline-offset-4 hover:underline"
            >
              回到后门
            </Link>
          ) : null}
          {fixedUserId ? (
            <Link
              to="/client/$userId"
              params={{ userId: fixedUserId }}
              className="text-sm text-muted-foreground underline-offset-4 hover:underline"
            >
              返回对话
            </Link>
          ) : (
            <Link to="/home" className="text-sm text-muted-foreground underline-offset-4 hover:underline">
              用户界面
            </Link>
          )}
          <Badge variant="secondary">{shown.flag || "尚未跑这一问"}</Badge>
        </div>
      </header>
      {fixedUserId && sessionId && (
        <DecisionHistory key={fixedUserId + "/" + sessionId} userId={fixedUserId} sessionId={sessionId} />
      )}
      <Card>
        <CardHeader>
          <CardTitle>这一句</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <Textarea
            value={query}
            placeholder="写这一句后可直接执行，也可先记账"
            onChange={(event) => setQuery(event.target.value)}
          />
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="意图">
              <Choice
                value={answerMode ? "__agent__" : intent}
                disabled={Boolean(answerMode)}
                onChange={(value) => setIntent(value as "medical" | "non_medical")}
                items={
                  answerMode
                    ? [["__agent__", "由主 agent 判断"]]
                    : [
                        ["medical", "医学"],
                        ["non_medical", "非医学"],
                      ]
                }
              />
            </Field>
            <Field label="填链">
              <Choice
                value={chainShown}
                disabled={Boolean(answerMode)}
                onChange={(value) => setChain(value as "on" | "off")}
                items={
                  modeLock?.chain === "agent"
                    ? [["__agent__", "由主 agent 选择"]]
                    : [
                        ["on", "开启"],
                        ["off", "关闭，开场后直答"],
                      ]
                }
              />
            </Field>
            <Field label="思考强度">
              <Choice
                value={effort}
                disabled={modeLock?.thinking === "off"}
                onChange={(value) => setEffort(value as "low" | "high" | "max")}
                items={[
                  ["low", "低"],
                  ["high", "高"],
                  ["max", "最高"],
                ]}
              />
            </Field>
            <Field label="思考开关">
              <Choice
                value={thinkingShown}
                disabled={Boolean(answerMode) || thinkingLocked}
                onChange={(value) => setThinking(value as "on" | "off")}
                items={[
                  ["off", "关"],
                  ["on", "开"],
                ]}
              />
            </Field>
            <Field label="回答语言">
              <Choice
                value={lang}
                onChange={(value) => setLang(value as "zh" | "en")}
                items={[
                  ["zh", "中文"],
                  ["en", "英文"],
                ]}
              />
            </Field>
            {fixedUserId ? (
              <Field label="当前用户">
                <p className="text-sm">{fixedUserId}</p>
              </Field>
            ) : (
              <>
                <Field label="用户类型">
                  <Choice
                    value={profile}
                    onChange={(value) => setProfile(value as DemoProfileKey)}
                    items={demoProfiles.map((item) => [item.key, profileLabel("zh", item.key)] as [string, string])}
                  />
                </Field>
                <Field label="当前用户">
                  <Choice
                    value={audience}
                    onChange={(value) => setAudience(value as Audience)}
                    items={[
                      ["public", "普通用户"],
                      ["professional", "专业用户"],
                    ]}
                  />
                </Field>
              </>
            )}
            <Field label="回答模式">
              <Choice
                value={answerMode || "__hand__"}
                onChange={(value) =>
                  setAnswerMode(value === "__hand__" ? "" : (value as "rapid" | "fast" | "auto" | "deliberate"))
                }
                items={[
                  ["__hand__", "手选记账或执行"],
                  ["rapid", "急速"],
                  ["fast", "快速"],
                  ["auto", "自动"],
                  ["deliberate", "从容"],
                ]}
              />
            </Field>
            <Field label="追踪">
              <Choice
                value={traceMode}
                onChange={(value) => setTraceMode(value as "full" | "compact")}
                items={[
                  ["full", "full 思维与动作"],
                  ["compact", "compact 槽位与总结"],
                ]}
              />
            </Field>
          </div>
          <p className="text-sm text-muted-foreground">
            {pending.length
              ? `会话窗口：${pending.map((text, index) => `${index + 1}. ${text}`).join("  ")}`
              : "会话窗口是空的。"}
          </p>
          <div className="flex flex-wrap gap-2">
            {answerMode ? (
              <Button
                type="button"
                disabled={!query.trim() || shown.busy || submit.isPending}
                onClick={() => submit.mutate("execute")}
              >
                发送
              </Button>
            ) : null}
            {(answerMode ? actions.filter((item) => item.id === "fresh") : actions).map((item) => (
              <Button
                key={item.id}
                type="button"
                disabled={
                  !canSubmit({ action: item.id, query, pending, busy: shown.busy }) ||
                  submit.isPending
                }
                onClick={() => submit.mutate(item.id)}
              >
                {item.label}
              </Button>
            ))}
            {shown.busy ? (
              <Button type="button" variant="destructive" onClick={() => void stopRun()}>
                终止
              </Button>
            ) : null}
          </div>
          <p role="status" className="text-sm">
            {shown.error || (stopping ? "正在终止这一问。" : shown.busy ? "正在跑这一问。" : "")}
          </p>
          {options.error ? (
            <p className="text-sm text-destructive">{options.error.message}</p>
          ) : null}
        </CardContent>
      </Card>
      <section className="grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle>长期槽</CardTitle>
          </CardHeader>
          <CardContent className="text-sm">
            {patientQuery.isError ? (
              <p>{patientQuery.error.message}</p>
            ) : patientQuery.data && Object.keys(patientQuery.data).length > 0 ? (
              Object.entries(patientQuery.data).map(([key, value]) => (
                <p key={key}>
                  {key}：{value}
                </p>
              ))
            ) : (
              "这个用户的固定档案是空的。"
            )}
          </CardContent>
        </Card>
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>用户可见的收口</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="whitespace-pre-wrap">{shown.answer || "这一问还没有面向用户的收口"}</p>
            <p className="mt-2 text-sm text-muted-foreground">
              对话 {shown.dialogId || "（无）"} · 召回桶 {shown.recallCount} 条
            </p>
            <p className="mt-2 text-sm">{shown.internal || "内部工作槽空"}</p>
          </CardContent>
        </Card>
      </section>
      <Card>
        <CardHeader>
          <CardTitle>主 agent 意图路由</CardTitle>
        </CardHeader>
        <CardContent className="text-sm">
          {shown.routes.length === 0 ? (
            <p>这一问还没有主 agent 的路由。</p>
          ) : (
            <ul>
              {shown.routes.map((row, index) => (
                <li key={`${row.dialog_id ?? index}-${index}`}>
                  第 {row.dialog_id} 句：{row.intent === "medical" ? "医疗" : "非医疗"}
                  {row.tools && row.tools.length > 0 ? ` → ${row.tools.join("、")}` : " → 直接回答"}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>业务总账</CardTitle>
        </CardHeader>
        <CardContent className="overflow-auto text-sm">
          {shown.ledger.length === 0 ? (
            <p>还没有总表流水。</p>
          ) : (
            <table className="w-full border-collapse">
              <thead>
                <tr>
                  <th className="border-b p-1 text-left">序</th>
                  <th className="border-b p-1 text-left">句</th>
                  <th className="border-b p-1 text-left">类型</th>
                  <th className="border-b p-1 text-left">正文</th>
                </tr>
              </thead>
              <tbody>
                {shown.ledger.map((row) => (
                  <tr key={row.seq}>
                    <td className="border-b p-1 align-top">{row.seq}</td>
                    <td className="border-b p-1 align-top">{row.dialog_id}</td>
                    <td className="border-b p-1 align-top">{row.type}</td>
                    <td className="border-b p-1 align-top">
                      {ledgerEventText(row)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="mt-2 text-muted-foreground">用户原话和宿主放行的结果共 {shown.ledger.length} 笔。下方展示上下文预览。</p>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>送给模型的上下文</CardTitle>
        </CardHeader>
        <CardContent className="overflow-auto text-sm">
          <p>用户：{shown.modelUserId || "（无）"}</p>
          <p>受众：{shown.modelAudience || "（无）"}</p>
          <p className="mt-3 font-medium">对话摘要</p>
          <p className="mt-1 whitespace-pre-wrap">
            {shown.modelSummary || "滑窗还没让出句子，没有摘要。"}
          </p>
          <p className="mt-3 font-medium">
            滑窗{shown.visibleTurns > 0 ? `（最近 ${shown.visibleTurns} 句）` : ""}
          </p>
          {shown.modelWindow.length === 0 ? (
            <p className="mt-1">滑窗是空的。</p>
          ) : (
            <ul className="mt-1">
              {shown.modelWindow.map((events, index) => (
                <li key={events[0]?.dialog_id ?? index} className="mt-2">
                  <p>第 {events[0]?.dialog_id ?? index + 1} 句</p>
                  {events.map((row) => (
                    <p key={row.seq} className="text-muted-foreground">
                      {row.type}：{ledgerEventText(row)}
                    </p>
                  ))}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>外置页</CardTitle>
        </CardHeader>
        <CardContent className="text-sm">
          <p>提示集合：{shown.hints.length === 0 ? "（空）" : shown.hints.join("、")}</p>
          {shown.recallRows.length === 0 ? (
            <p className="mt-2">召回桶是空的。</p>
          ) : (
            <ul className="mt-2">
              {shown.recallRows.map((row) => (
                <li key={row.text_id}>
                  {row.book || "（无标题）"} {row.year || ""} {row.text_id}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>画像三态</CardTitle>
        </CardHeader>
        <CardContent className="overflow-auto text-sm">
          {shown.triState.length === 0 ? (
            <p>还没有画像三态。</p>
          ) : (
            <table className="w-full border-collapse">
              <thead>
                <tr>
                  <th className="border-b p-1 text-left">槽</th>
                  <th className="border-b p-1 text-left">previous</th>
                  <th className="border-b p-1 text-left">last</th>
                  <th className="border-b p-1 text-left">current</th>
                </tr>
              </thead>
              <tbody>
                {shown.triState.map((row) => (
                  <tr key={row.name}>
                    <td className="border-b p-1 align-top">{row.name}</td>
                    <td className="border-b p-1 align-top">
                      {row.previous.length === 0 ? (
                        <StateCell state={{ text: "", session_dialog_id: { session_id: "", dialog_id: 0 } }} />
                      ) : (
                        row.previous.map((state) => (
                          <StateCell key={state.session_dialog_id.dialog_id} state={state} />
                        ))
                      )}
                    </td>
                    <td className="border-b p-1 align-top">
                      <StateCell state={row.last} />
                    </td>
                    <td className="border-b p-1 align-top">
                      <StateCell state={row.current} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>
      <motion.section initial={{ opacity: 0 }} animate={{ opacity: 1 }}>
        <Card>
          <CardHeader>
            <CardTitle>思考过程</CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="whitespace-pre-wrap text-sm">
              {shown.trace.join("") || "还没有这一问的过程。"}
            </pre>
          </CardContent>
        </Card>
      </motion.section>
    </main>
  );
}

function StateCell({ state }: { state: SlotState }) {
  const stamp = state.session_dialog_id;
  const mark = stamp.session_id ? `${stamp.session_id} · 对话 ${stamp.dialog_id}` : "无戳";
  return (
    <div>
      <p className="whitespace-pre-wrap">{state.text || "空"}</p>
      <p className="mt-1 text-xs text-muted-foreground">{mark}</p>
    </div>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-sm">
      <span>{label}</span>
      {children}
    </label>
  );
}

function Choice({
  value,
  items,
  disabled,
  onChange,
}: {
  value: string;
  items: Array<[string, string]>;
  disabled?: boolean;
  onChange: (value: string) => void;
}) {
  return (
    <Select value={value} disabled={disabled} onValueChange={(next) => onChange(next ?? "")}>
      <SelectTrigger className="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {items.map(([itemValue, label]) => (
          <SelectItem key={itemValue || "empty"} value={itemValue}>
            {label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
