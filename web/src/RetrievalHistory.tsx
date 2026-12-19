import { useState } from "react";
import { Button } from "@/components/ui/button";

export type RetrievalEvent = {
  step: number;
  seq: number;
  call_no: number | null;
  kind: "opening" | "tool" | "input" | "feedback";
  method: string;
  state: string;
  detail_state: string;
  candidates: number | null;
  hits: number | null;
  kept: number | null;
  refs: number | null;
  missing: number | null;
  elapsed_ms: number | null;
};

type RecordRow = {
  book: string;
  block: string;
  text_id: string;
  history_only?: boolean;
  year?: number;
  set_id?: string;
  vector_id?: string;
  content?: string;
  units: { unit_id?: string; unit_title?: string }[];
};

type Hit = {
  collection: string;
  text_id?: string;
  unit_id?: string;
  vector_id?: string;
  corpus_id?: string;
};
export type RetrievalDetail = {
  request?: Record<string, unknown>;
  aligned?: string;
  collections?: string[];
  rerank_query?: string;
  candidates?: Hit[];
  hits?: Hit[];
  records?: RecordRow[];
  references?: {
    slot: string;
    id: string;
    matches: { call_no: number; book: string; text_id: string }[];
  }[];
};

const labels: Record<string, string> = {
  opening: "开场检索",
  tool: "工具查询",
  input: "模型输入",
  feedback: "反馈槽编号",
  retrieve: "混合检索",
  retrieve_sparse: "稀疏检索",
  retrieve_dense: "稠密检索",
  fetch_safety: "说明书",
  direct: "直答",
  medical: "医学分析",
  chain: "思考链",
  running: "进行中或未记录结局",
  failed: "检索失败",
  cancelled: "已取消",
  empty: "没有新增材料",
  off: "未开启详情",
  expired: "原文已清理",
  unavailable: "原文不可用",
};

function Counts({ event: e }: { event: RetrievalEvent }) {
  if (e.kind === "opening" || e.kind === "tool") {
    const counts = [
      e.candidates != null && "候选 " + e.candidates,
      e.hits != null && "返回 " + e.hits,
      e.kept != null && (e.kind === "opening" ? "保留 " : "新增 ") + e.kept,
      e.elapsed_ms != null && e.elapsed_ms + " ms",
    ];
    return <p>{counts.filter(Boolean).join(" · ")}</p>;
  }
  const input = e.kind === "input";
  return (
    <p>
      {input && "传入 " + e.kept + " 条 · "}
      {e.method === "direct"
        ? "直答没有结构化引用字段"
        : e.refs
          ? (input ? "模型声明 " : "反馈槽保留 ") + e.refs + " 个编号"
          : input
            ? "未记录到声明编号"
            : "反馈槽未提供编号"}
      {!!e.missing && (
        <span className="text-amber-800 dark:text-amber-300">
          {" "}
          · {input ? "本次输入未见 " : "本步骤输入未见 "}
          {e.missing}
        </span>
      )}
    </p>
  );
}

function HitList({ title, items }: { title: string; items?: Hit[] }) {
  if (!items?.length) return null;
  return (
    <details>
      <summary className="cursor-pointer">
        {title} · {items.length} 条
      </summary>
      <ol className="list-inside list-decimal">
        {items.map((h, i) => (
          <li key={i}>
            {[h.collection, h.corpus_id, h.unit_id, h.text_id, h.vector_id]
              .filter(Boolean)
              .join(" / ")}
          </li>
        ))}
      </ol>
    </details>
  );
}

function Contents({ data }: { data: RetrievalDetail }) {
  return (
    <div className="min-w-0 space-y-2 rounded-md bg-muted p-3 break-all">
      <strong>已解密 · 仅供本人查看</strong>
      {data.request && (
        <>
          <p>检索参数</p>
          <pre className="whitespace-pre-wrap break-all">
            {JSON.stringify(data.request, null, 2)}
          </pre>
        </>
      )}
      {data.aligned != null && <p>检索词 · {data.aligned}</p>}
      {data.collections && <p>实际检索表 · {data.collections.join("、")}</p>}
      {data.rerank_query != null && <p>重排查询 · {data.rerank_query}</p>}
      <HitList title="重排前候选" items={data.candidates} />
      <HitList title="检索返回" items={data.hits} />
      {data.references?.map((r, i) => (
        <div key={i} className="border-t pt-2">
          <strong>
            {r.slot} · {r.id}
          </strong>
          {r.matches.length ? (
            r.matches.map((m, j) => (
              <p key={j}>
                工具调用 {m.call_no} · {m.book} · {m.text_id}
              </p>
            ))
          ) : (
            <p>对应输入中未找到</p>
          )}
        </div>
      ))}
      {!!data.records?.length && (
        <ol className="max-h-96 space-y-3 overflow-y-auto">
          {data.records.map((r, i) => (
            <li key={i} className="border-t pt-2">
              <strong>
                {r.history_only === true
                  ? "历史材料，仅供回顾"
                  : r.block === "appended" ? "追加" : r.block === "tool" ? "工具新增" : "开场"} ·{" "}
                {r.book} · {r.text_id}
              </strong>
              {r.set_id && <p>说明书 · {r.set_id}</p>}
              {r.book.startsWith("L2-SPL-") && Number.isInteger(r.year) && (
                <p>说明书目录年份 {r.year}</p>
              )}
              {r.vector_id && <p>向量 · {r.vector_id}</p>}
              {r.units.map((u, j) => (
                <p key={j}>
                  {u.unit_title} · {u.unit_id}
                </p>
              ))}
              <pre className="whitespace-pre-wrap break-all">{r.content}</pre>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function RetrievalHistory({
  items,
  selected,
  busy,
  select,
}: {
  items: RetrievalEvent[];
  selected?: { retrieval_seq?: number; data: RetrievalDetail };
  busy: boolean;
  select: (seq?: number) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const issues = items.filter((e) =>
    ["failed", "cancelled", "unresolved"].includes(e.state),
  ).length;
  return (
    <section className="min-w-0 space-y-2 rounded-md border bg-muted/30 p-3">
      <button
        type="button"
        disabled={busy}
        aria-expanded={expanded}
        className="flex w-full flex-wrap items-center justify-between gap-2 text-left font-semibold"
        onClick={() => {
          if (expanded && selected?.retrieval_seq) select();
          setExpanded(!expanded);
        }}
      >
        <span>
          检索与证据 · {items.length} 条{issues > 0 && " · 需核对 " + issues + " 条"}
        </span>
        <span className="text-xs text-muted-foreground">{expanded ? "收起" : "展开"}</span>
      </button>
      {expanded && (
        <>
          <p className="text-xs text-muted-foreground">
            模型输入可能包含历史材料。编号匹配只说明材料可见，无法证明最终回答逐句引用或结论正确。
          </p>
          {items.map((e) => {
            const open = selected?.retrieval_seq === e.seq;
            return (
              <div key={e.seq} className="min-w-0 space-y-2 border-t pt-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0 break-words">
                    <strong>
                      步骤 {e.step}
                      {e.call_no ? " · 工具调用 " + e.call_no : ""} · {labels[e.kind]} ·{" "}
                      {labels[e.method] ?? e.method}
                    </strong>
                    <Counts event={e} />
                    {labels[e.state] && (
                      <p className="text-amber-800 dark:text-amber-300">{labels[e.state]}</p>
                    )}
                  </div>
                  {e.detail_state === "sealed" ? (
                    <Button
                      variant="outline"
                      disabled={busy}
                      onClick={() => select(open ? undefined : e.seq)}
                    >
                      {open ? "隐藏原文" : "解密检索记录 " + e.seq}
                    </Button>
                  ) : (
                    <span>{labels[e.detail_state]}</span>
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
