import { useState } from "react";
import { Button } from "@/components/ui/button";

export type NetworkAttempt = {
  network_id: string;
  parent: string;
  parent_ref: string;
  attempt: number;
  started: number;
  stream: number;
  state: string;
  http_status: number | null;
  parts: number;
  elapsed_ms: number | null;
  detail_state: string;
};
export type NetworkDetail = {
  parameters?: Record<string, unknown>;
  fragments?: string[];
  response_model?: string;
  finish_reason?: string;
  usage?: { total_tokens?: number; prompt_tokens?: number; completion_tokens?: number };
};

const states: Record<string, string> = {
  running: "进行中或未记录结局",
  ok: "已返回",
  http_error: "HTTP 错误",
  timeout: "超时",
  connection_error: "连接失败",
  stream_error: "流中断",
  invalid_response: "响应解析失败",
  cancelled: "已取消",
  unconfirmed: "结束未确认",
  failed: "调用异常",
};
const missing: Record<string, string> = {
  off: "未开启详情",
  expired: "原文已清理",
  unavailable: "原文不可用",
};

function origin(item: NetworkAttempt, proposals: { event_id: string }[]) {
  const ref = item.parent_ref;
  switch (item.parent) {
    case "first":
      return "首次决策";
    case "step":
      return "决策步骤 " + ref;
    case "reply":
      return ref === "1" ? "首稿" : "改写稿";
    case "summary":
      return "摘要记录 " + ref;
    case "executor":
      return "工具调用 " + ref;
    case "proposal": {
      const i = proposals.findIndex((e) => e.event_id === ref);
      return i < 0 ? "提案重排" : "提案记录 " + (i + 1);
    }
    default:
      return "未知来源";
  }
}

function Contents({ data }: { data: NetworkDetail }) {
  return (
    <div className="min-w-0 space-y-2 rounded-md bg-muted p-3">
      <strong>已解密 · 仅供本人查看</strong>
      <p className="break-all">
        返回模型 {data.response_model ?? "未知"} · 完成原因 {data.finish_reason ?? "未知"}
      </p>
      <p>
        输入 {data.usage?.prompt_tokens ?? "未知"} · 输出 {data.usage?.completion_tokens ?? "未知"}{" "}
        · 总 token {data.usage?.total_tokens ?? "未知"}
      </p>
      <pre className="whitespace-pre-wrap break-all">
        {JSON.stringify(data.parameters, null, 2)}
      </pre>
      <strong>公开正文片段</strong>
      {data.fragments?.length ? (
        <ol className="max-h-80 space-y-1 overflow-auto">
          {data.fragments.map((text, i) => (
            <li className="flex gap-2" key={i}>
              <span className="text-muted-foreground">{i + 1}</span>
              <pre className="min-w-0 whitespace-pre-wrap break-all">{text}</pre>
            </li>
          ))}
        </ol>
      ) : (
        <p>未记录到公开正文片段</p>
      )}
    </div>
  );
}

export function NetworkHistory({
  items,
  proposals,
  selected,
  busy,
  select,
}: {
  items: NetworkAttempt[];
  proposals: { event_id: string }[];
  selected?: { network_id?: string; data: NetworkDetail };
  busy: boolean;
  select: (id?: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const issues = items.filter((e) => !["ok", "running"].includes(e.state)).length;
  return (
    <section className="min-w-0 space-y-2 rounded-md border bg-muted/30 p-3">
      <button
        type="button"
        disabled={busy}
        aria-expanded={expanded}
        className="flex w-full flex-wrap items-center justify-between gap-2 text-left font-semibold"
        onClick={() => {
          if (expanded && selected?.network_id) select();
          setExpanded(!expanded);
        }}
      >
        <span>
          网络尝试 · {items.length} 次{issues > 0 && " · 需核对 " + issues + " 次"}
        </span>
        <span className="text-xs text-muted-foreground">{expanded ? "收起" : "展开"}</span>
      </button>
      {expanded && (
        <>
          <p className="text-xs text-muted-foreground">
            每个来源单独计次。HTTP 200 仍可能流中断。仅反映客户端尝试，计费以供应商为准。
          </p>
          {items.map((item, i) => {
            const open = selected?.network_id === item.network_id;
            return (
              <div key={item.network_id} className="min-w-0 space-y-2 border-t pt-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <strong>
                      {origin(item, proposals)} · 第 {item.attempt} 次
                    </strong>
                    <p>
                      <span
                        className={
                          item.state === "ok"
                            ? "text-emerald-700 dark:text-emerald-400"
                            : "text-amber-800 dark:text-amber-300"
                        }
                      >
                        {states[item.state] ?? item.state}
                      </span>
                      {" · HTTP "}
                      {item.http_status ?? "未知"} · {item.stream ? "流式" : "非流式"}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {new Date(item.started * 1000).toLocaleTimeString()} ·{" "}
                      {item.elapsed_ms == null ? "耗时未知" : item.elapsed_ms + " ms"} ·{" "}
                      {item.parts} 个片段
                    </p>
                  </div>
                  {item.detail_state === "sealed" ? (
                    <Button
                      disabled={busy}
                      variant="outline"
                      onClick={() => select(open ? undefined : item.network_id)}
                    >
                      {open ? "隐藏原文" : "解密尝试 " + (i + 1)}
                    </Button>
                  ) : (
                    <span>{missing[item.detail_state]}</span>
                  )}
                </div>
                {open && <Contents data={selected.data} />}
              </div>
            );
          })}
        </>
      )}
    </section>
  );
}
