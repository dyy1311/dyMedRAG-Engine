export type TraceEvent = {
  kind: string;
  text?: string;
};

export type DialogStamp = {
  session_id: string;
  dialog_id: number;
};

export type SlotState = {
  text: string;
  session_dialog_id: DialogStamp;
};

export type BoardPayload = {
  error?: string;
  projected?: string;
  answer?: string;
  pending_replies?: string[];
  recall_bucket?: unknown[];
  session_dialog_id?: { session_id?: string; dialog_id?: number | string };
  tri_state?: Array<{
    name?: string;
    previous?: Array<string | Partial<SlotState>>;
    last?: string | Partial<SlotState>;
    current?: string | Partial<SlotState>;
  }>;
  flag?: string;
  internal?: string;
  opening_recall?: unknown;
  appended_recall?: unknown;
  ledger?: LedgerEvent[];
  session_page?: {
    portrait?: unknown;
    recall?: RecallRow[];
    hint_collections?: string[];
  };
  model_context?: ModelContext;
  routes?: RouteRow[];
  /** user：正在看用户页这场；debug：操作台自己跑的一场。 */
  source?: "user" | "debug" | "empty";
};

export type RouteRow = {
  dialog_id?: number;
  intent?: string;
  tools?: string[];
};

export type ModelContext = {
  user_id?: string;
  audience?: string;
  user_query?: string;
  dialog_summary?: string;
  visible_turns?: number;
  window?: LedgerEvent[][];
};

export type LedgerEvent = {
  seq?: number;
  dialog_id?: number;
  type?: string;
  body?: { text?: string; message?: string; tool?: string; state?: string };
};

export type RecallRow = {
  book?: string;
  year?: string | number;
  text_id?: string;
};

export type Screen = {
  error: string;
  answer: string;
  pending: string[];
  dialogId: string;
  recallCount: number;
  trace: string[];
  busy: boolean;
  flag: string;
  internal: string;
  triState: Array<{
    name: string;
    previous: SlotState[];
    last: SlotState;
    current: SlotState;
  }>;
  ledger: LedgerEvent[];
  hints: string[];
  recallRows: RecallRow[];
  modelUserId: string;
  modelAudience: string;
  modelSummary: string;
  modelWindow: LedgerEvent[][];
  visibleTurns: number;
  routes: RouteRow[];
};

export function emptyScreen(): Screen {
  return {
    error: "",
    answer: "",
    pending: [],
    dialogId: "",
    recallCount: 0,
    trace: [],
    busy: false,
    flag: "",
    internal: "",
    triState: [],
    ledger: [],
    hints: [],
    recallRows: [],
    modelUserId: "",
    modelAudience: "",
    modelSummary: "",
    modelWindow: [],
    visibleTurns: 0,
    routes: [],
  };
}

/** 记账必须有句子。执行可以带本句，也可以只用会话窗口里已经记下的句子。另起会话随时可以。正在跑时不能再提交。 */
/** 工具反馈把工具名写在正文前面。其它类型仍先显示正文。 */
export function ledgerEventText(row: LedgerEvent): string {
  const tool = String(row.body?.tool ?? "");
  const text = String(row.body?.text || row.body?.message || "");
  if (row.type === "tool_feedback" && tool) {
    return text ? `${tool}：${text}` : tool;
  }
  return text || tool;
}

export function canSubmit(input: {
  action: string;
  query: string;
  pending: string[];
  busy: boolean;
}): boolean {
  if (input.busy) return false;
  const query = input.query.trim();
  if (input.action === "fresh") return true;
  if (input.action === "execute") return query.length > 0 || input.pending.length > 0;
  return query.length > 0;
}

/** 把服务端事件按到达顺序接进思考过程。keepalive 和结束标记不追加正文。 */
export function appendTrace(lines: string[], event: TraceEvent): string[] {
  if (event.kind !== "thinking" && event.kind !== "content" && event.kind !== "line") {
    return lines;
  }
  return [...lines, event.text ?? ""];
}

/** 失败响应只写入错误。已有回答保持不动，不写成空成功。 */
export function applyHttpError(screen: Screen, status: number, body: { error?: string }): Screen {
  const error = typeof body.error === "string" && body.error ? body.error : `提交失败 ${status}`;
  return { ...screen, error, busy: false };
}

function emptyStamp(): DialogStamp {
  return { session_id: "", dialog_id: 0 };
}

function readState(raw: string | Partial<SlotState> | undefined): SlotState {
  if (typeof raw === "string") {
    return { text: raw, session_dialog_id: emptyStamp() };
  }
  const stamp = raw?.session_dialog_id;
  return {
    text: String(raw?.text ?? ""),
    session_dialog_id: {
      session_id: String(stamp?.session_id ?? ""),
      dialog_id: Number(stamp?.dialog_id ?? 0),
    },
  };
}

function readPrevious(raw: Array<string | Partial<SlotState>> | undefined): SlotState[] {
  if (!Array.isArray(raw)) return [];
  return raw.map((item) => readState(item));
}

/** 画面只采用调试服务返回的字段。 */
export function applyBoard(screen: Screen, board: BoardPayload): Screen {
  const bucket = Array.isArray(board.recall_bucket) ? board.recall_bucket : [];
  const dialog = board.session_dialog_id?.dialog_id;
  const pending = Array.isArray(board.pending_replies)
    ? board.pending_replies.map((item) => String(item))
    : [];
  const ledger = Array.isArray(board.ledger) ? board.ledger : [];
  const page = board.session_page;
  const hints = Array.isArray(page?.hint_collections)
    ? page.hint_collections.map((item) => String(item))
    : [];
  const recallRows = Array.isArray(page?.recall) ? page.recall : [];
  const model = board.model_context;
  const modelWindow = Array.isArray(model?.window) ? model.window : [];
  const modelSummary = String(model?.dialog_summary ?? "");
  const visibleTurns = Number(model?.visible_turns ?? 0);
  const modelUserId = String(model?.user_id ?? "");
  const modelAudience = String(model?.audience ?? "");
  const routes = Array.isArray(board.routes) ? board.routes : [];
  const triState = Array.isArray(board.tri_state)
    ? board.tri_state.map((row) => ({
        name: String(row.name ?? ""),
        previous: readPrevious(row.previous),
        last: readState(row.last),
        current: readState(row.current),
      }))
    : [];
  return {
    ...screen,
    error: "",
    answer: String(board.projected || board.answer || ""),
    pending,
    dialogId: dialog === undefined || dialog === null ? "" : String(dialog),
    recallCount: bucket.length,
    busy: false,
    flag: String(board.flag ?? ""),
    internal: String(board.internal ?? ""),
    triState,
    ledger,
    hints,
    recallRows,
    modelUserId,
    modelAudience,
    modelSummary,
    modelWindow,
    visibleTurns,
    routes,
  };
}
