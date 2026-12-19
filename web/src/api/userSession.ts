/**
 * 面向用户的会话接口。调试台的 /api/run、画面和思考流不走这里。
 *
 * 成功时响应体就是 UserSessionView。失败时是 JSON：{ "error": "原因" }。
 * 路径还没挂上时，调试服务会回一段非 JSON 的 404，页面把它当成尚未接入。
 */

let apiPrefix = "";
let pageUser = "";

/** 产品页把请求改到登录壳。调试页保持空字符串，仍走 /api。 */
export function setUserApiPrefix(prefix: string, userId?: string): void {
  apiPrefix = prefix;
  if (!prefix) pageUser = "";
  else if (userId !== undefined) pageUser = userId;
}

function pageHeaders(): Record<string, string> {
  return pageUser ? { "X-MediRAG-User": pageUser } : {};
}

function withPrefix(path: string): string {
  return apiPrefix + path;
}

export function userProgressUrl(): string {
  const suffix = pageUser ? "?page_user=" + encodeURIComponent(pageUser) : "";
  return withPrefix("/api/user/progress") + suffix;
}

export const userSessionPaths = {
  session: "/api/user/session",
  load: "/api/user/session/load",
  delete: "/api/user/session/delete",
  resume: "/api/user/resume",
  turn: "/api/user/turn",
  cancel: "/api/user/cancel",
  prefs: "/api/user/prefs",
  archive: "/api/user/archive",
  archiveCancel: "/api/user/archive/cancel",
  trackers: "/api/user/trackers",
  healthLoad: "/api/user/health/load",
  healthLog: "/api/user/health/log",
  healthSave: "/api/user/health/save",
  healthClear: "/api/user/health/clear",
  healthExport: "/api/user/health/export",
  healthImport: "/api/user/health/import",
  progress: "/api/user/progress",
} as const;

/** 8 种档案。空白档沿用原来的两个 user_id，其余按档案名加受众。 */
export const demoProfiles = [
  { key: "blank", publicId: "demo_user_normal", professionalId: "demo_user_professor" },
  { key: "cad_angina", publicId: "demo_cad_angina_normal", professionalId: "demo_cad_angina_professor" },
  { key: "copd_dyspnea", publicId: "demo_copd_dyspnea_normal", professionalId: "demo_copd_dyspnea_professor" },
  { key: "diabetes_glucose", publicId: "demo_diabetes_glucose_normal", professionalId: "demo_diabetes_glucose_professor" },
  { key: "ed_pe", publicId: "demo_ed_pe_normal", professionalId: "demo_ed_pe_professor" },
  { key: "hf_edema", publicId: "demo_hf_edema_normal", professionalId: "demo_hf_edema_professor" },
  { key: "professional_sample", publicId: "demo_professional_sample_normal", professionalId: "demo_professional_sample_professor" },
  { key: "stroke", publicId: "demo_stroke_normal", professionalId: "demo_stroke_professor" },
] as const;

export type DemoProfileKey = (typeof demoProfiles)[number]["key"];
export type DemoUserId =
  | (typeof demoProfiles)[number]["publicId"]
  | (typeof demoProfiles)[number]["professionalId"];
export type Audience = "public" | "professional";

function buildDemoUsers(): Record<DemoUserId, Audience> {
  const out = {} as Record<DemoUserId, Audience>;
  for (const item of demoProfiles) {
    out[item.publicId] = "public";
    out[item.professionalId] = "professional";
  }
  return out;
}

export const demoUsers: Record<DemoUserId, Audience> = buildDemoUsers();

export function profileOf(userId: DemoUserId): DemoProfileKey {
  const found = demoProfiles.find((item) => item.publicId === userId || item.professionalId === userId);
  if (!found) throw new Error("user_id 不合法");
  return found.key;
}

export function audienceOf(userId: DemoUserId): Audience {
  return demoUsers[userId];
}

export function userIdFor(profile: DemoProfileKey, audience: Audience): DemoUserId {
  const found = demoProfiles.find((item) => item.key === profile);
  if (!found) throw new Error("还没有这种档案");
  return audience === "professional" ? found.professionalId : found.publicId;
}

export type AnswerMode = "rapid" | "fast" | "auto" | "deliberate";
export type ReasoningEffort = "low" | "high" | "max";
export type AnswerLang = "zh" | "en";

export type PatientCustom = {
  identity?: { age_band?: string; sex?: string; timezone?: string };
  pe?: {
    height_cm?: string;
    weight_kg?: string;
    vision_left?: string;
    vision_right?: string;
    hearing_left?: string;
    hearing_right?: string;
    left_upper_muscle_strength?: string;
    right_upper_muscle_strength?: string;
    left_lower_muscle_strength?: string;
    right_lower_muscle_strength?: string;
    skin?: string;
    pe_other?: string;
  };
  history?: Partial<Record<(typeof historyKeys)[number], string>>;
  current?: {
    chief_complaint?: string;
    recent_meds?: string;
    allergies?: string;
    diagnosis_anchor?: string;
  };
  investigations?: {
    laboratory?: string;
    imaging?: string;
    ancillary?: string;
    pathology?: string;
  };
  trackers?: {
    glucose_log?: string;
    bp_log?: string;
    dyspnea_cough_sputum_log?: string;
    angina_log?: string;
    ejaculation_time_log?: string;
    erection_log?: string;
    intercourse_log?: string;
  };
};

/** 用户选定、主 agent 不能改的项。急速模式下思考强度不生效，字段仍照送。 */
export type UserPrefs = {
  answer_mode: AnswerMode;
  reasoning_effort: ReasoningEffort;
  /** 空字符串是不载入。archive 是载入这个用户的固定档案。 */
  patient: string;
  /** 临时档案。与 patient 不能同时非空。 */
  patient_custom: PatientCustom | null;
  answer_lang: AnswerLang;
};

export type PortraitSlot = {
  name: string;
  kind: "personal" | "medical";
  text: string;
};

export type RecallCite = {
  name: string;
  text_id: string;
  excerpt: string;
};

export type SlotFill = {
  name: string;
  text: string;
  evidence: string[];
};

export type AnswerTrace = {
  portrait_updated: number;
  recall_count: number;
  portrait_slots: PortraitSlot[];
  thought_steps: string[];
  recalls: RecallCite[];
  fills: SlotFill[];
};

export type UserDialog = {
  dialog_id: number;
  user_query: string;
  ai_answer: string;
  trace: AnswerTrace;
};

export type SessionTab = {
  session_id: string;
  title: string;
  active: boolean;
};

export type UserSessionView = {
  turn_scope?: string;
  user_id: string;
  session_id: string;
  audience: Audience;
  prefs: UserPrefs;
  dialogs: UserDialog[];
  portraits: PortraitSlot[];
  patients: string[];
  /** 这个用户名下的会话选项卡。顺序跟索引一致。 */
  sessions: SessionTab[];
  /** 档案下拉是空的，但会话页里还有读回的固定槽。 */
  patient_held: boolean;
  /** 路由已挂上，但主 agent 还没接时为 false。页面不把这当成已经能回答。 */
  connected: boolean;
  /** 确认区只在这一次响应里。dialog_id 为 0 表示当前没有条目。 */
  archive_confirm: ArchiveConfirm;
  /** 这一轮变更链的结果。没有跑过是 none。 */
  archive_status: ArchiveStatus;
  /** 同轮提案仍然有效，问答分支未能给出正文。 */
  answer_failed?: boolean;
};

export type ArchiveItem = {
  label: string;
  before: string;
  after: string;
};

export type ArchiveConfirm = {
  operation_id?: string;
  committed_labels?: string[];
  dialog_id: number;
  items: ArchiveItem[];
};

export type ArchiveStatus = "none" | "empty" | "proposed" | "failed";

export class UserSessionPending extends Error {
  constructor() {
    super("用户会话接口尚未接入");
    this.name = "UserSessionPending";
  }
}

export class UserRequestError extends Error {
  status: number;
  reason: string;

  constructor(status: number, reason: string) {
    super(reason);
    this.name = "UserRequestError";
    this.status = status;
    this.reason = reason;
  }
}

const answerModes = ["rapid", "fast", "auto", "deliberate"] as const;
const archiveStatuses = ["none", "empty", "proposed", "failed"] as const;
const efforts = ["low", "high", "max"] as const;
const langs = ["zh", "en"] as const;
const audiences = ["public", "professional"] as const;
const portraitKinds = ["personal", "medical"] as const;
const userIds = demoProfiles.flatMap((item) => [item.publicId, item.professionalId]) as readonly DemoUserId[];

export function asDemoUserId(value: string): DemoUserId | null {
  return (userIds as readonly string[]).includes(value) ? (value as DemoUserId) : null;
}

function readSessionUserId(value: unknown): string {
  const userId = readString(value, "user_id").trim();
  if ((userIds as readonly string[]).includes(userId)) return userId;
  if (/^[0-9a-f]{32}$/.test(userId)) return userId;
  fail("user_id");
}
const historyKeys = [
  "past_history", "personal_history", "disclosed_symptoms", "past_meds", "surgery", "major_disease_treatment",
] as const;
const customGroups = ["identity", "pe", "history", "current", "investigations", "trackers"] as const;
const customKeys: Record<(typeof customGroups)[number], string[]> = {
  identity: ["age_band", "sex", "timezone"],
  pe: ["height_cm", "weight_kg", "vision_left", "vision_right", "hearing_left", "hearing_right", "left_upper_muscle_strength", "right_upper_muscle_strength", "left_lower_muscle_strength", "right_lower_muscle_strength", "skin", "pe_other"],
  history: [...historyKeys],
  current: ["chief_complaint", "recent_meds", "allergies", "diagnosis_anchor"],
  investigations: ["laboratory", "imaging", "ancillary", "pathology"],
  trackers: ["glucose_log", "bp_log", "dyspnea_cough_sputum_log", "angina_log", "ejaculation_time_log", "erection_log", "intercourse_log"],
};

function fail(field: string): never {
  throw new Error(`用户会话的 ${field} 不合法`);
}

function readObject(value: unknown, field: string): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) fail(field);
  return value as Record<string, unknown>;
}

function readString(value: unknown, field: string): string {
  if (typeof value !== "string") fail(field);
  return value;
}

function readEnum<T extends string>(value: unknown, field: string, allowed: readonly T[]): T {
  if (typeof value !== "string" || !allowed.includes(value as T)) fail(field);
  return value as T;
}

function readCount(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) fail(field);
  return value;
}

function readCustom(value: unknown): PatientCustom | null {
  if (value === null) return null;
  const raw = readObject(value, "patient_custom");
  const extra = Object.keys(raw).filter(
    (key) => !customGroups.includes(key as (typeof customGroups)[number]),
  );
  if (extra.length > 0) fail("patient_custom");
  const custom: PatientCustom = {};
  for (const group of customGroups) {
    if (!(group in raw)) continue;
    const payload = readObject(raw[group], `patient_custom.${group}`);
    const allowed = customKeys[group];
    for (const key of Object.keys(payload)) {
      if (!allowed.includes(key)) fail(`patient_custom.${group}.${key}`);
    }
    const section: Record<string, string> = {};
    for (const [key, item] of Object.entries(payload)) {
      section[key] = readString(item, `patient_custom.${group}.${key}`);
    }
    custom[group] = section;
  }
  return custom;
}

function readTrace(value: unknown, field: string): AnswerTrace {
  const raw = readObject(value, field);
  for (const key of ["portrait_updated", "recall_count", "portrait_slots", "thought_steps", "recalls", "fills"]) {
    if (!(key in raw)) fail(field);
  }
  if (!Array.isArray(raw.portrait_slots)) fail(`${field}.portrait_slots`);
  if (!Array.isArray(raw.thought_steps)) fail(`${field}.thought_steps`);
  if (!Array.isArray(raw.recalls)) fail(`${field}.recalls`);
  if (!Array.isArray(raw.fills)) fail(`${field}.fills`);
  const steps = raw.thought_steps.map((item, index) =>
    readString(item, `${field}.thought_steps[${index}]`),
  );
  if (steps.length > 20) fail(`${field}.thought_steps`);
  return {
    portrait_updated: readCount(raw.portrait_updated, `${field}.portrait_updated`),
    recall_count: readCount(raw.recall_count, `${field}.recall_count`),
    portrait_slots: raw.portrait_slots.map((item, index) => {
      const row = readObject(item, `${field}.portrait_slots[${index}]`);
      const name = readString(row.name, `${field}.portrait_slots[${index}].name`).trim();
      if (!name) fail(`${field}.portrait_slots[${index}].name`);
      return {
        name,
        kind: readEnum(row.kind, `${field}.portrait_slots[${index}].kind`, portraitKinds),
        text: readString(row.text, `${field}.portrait_slots[${index}].text`),
      };
    }),
    thought_steps: steps,
    recalls: raw.recalls.map((item, index) => {
      const row = readObject(item, `${field}.recalls[${index}]`);
      const textId = readString(row.text_id, `${field}.recalls[${index}].text_id`).trim();
      if (!textId) fail(`${field}.recalls[${index}].text_id`);
      return {
        name: readString(row.name, `${field}.recalls[${index}].name`).trim(),
        text_id: textId,
        excerpt: readString(row.excerpt, `${field}.recalls[${index}].excerpt`),
      };
    }),
    fills: raw.fills.map((item, index) => {
      const row = readObject(item, `${field}.fills[${index}]`);
      const name = readString(row.name, `${field}.fills[${index}].name`).trim();
      if (!name) fail(`${field}.fills[${index}].name`);
      if (!Array.isArray(row.evidence)) fail(`${field}.fills[${index}].evidence`);
      return {
        name,
        text: readString(row.text, `${field}.fills[${index}].text`),
        evidence: row.evidence.map((one: unknown, at: number) =>
          readString(one, `${field}.fills[${index}].evidence[${at}]`).trim(),
        ).filter((one: string) => one.length > 0),
      };
    }),
  };
}

/** 把后端响应收成页面只用的视图。缺字段直接失败，不补默认会话。 */
export function readUserSession(payload: unknown): UserSessionView {
  const body = readObject(payload, "响应");
  const scope = body.turn_scope;
  if (scope !== undefined && (typeof scope !== "string" || !/^[a-f0-9]{32}$/.test(scope))) fail("turn_scope");
  const audience = readEnum(body.audience, "audience", audiences);
  const userId = readSessionUserId(body.user_id);
  const demoId = asDemoUserId(userId);
  if (demoId && demoUsers[demoId] !== audience) fail("audience");
  const prefsRaw = readObject(body.prefs, "prefs");
  if (!("patient_custom" in prefsRaw)) fail("patient_custom");
  const prefs: UserPrefs = {
    answer_mode: readEnum(prefsRaw.answer_mode, "answer_mode", answerModes),
    reasoning_effort: readEnum(prefsRaw.reasoning_effort, "reasoning_effort", efforts),
    patient: readString(prefsRaw.patient, "patient"),
    patient_custom: readCustom(prefsRaw.patient_custom),
    answer_lang: readEnum(prefsRaw.answer_lang, "answer_lang", langs),
  };
  if (prefs.patient !== "" && prefs.patient !== "archive") fail("patient");
  if (prefs.patient.trim() && prefs.patient_custom) fail("patient");
  if (!Array.isArray(body.dialogs)) fail("dialogs");
  const dialogs = body.dialogs.map((item, index) => {
    const row = readObject(item, `dialogs[${index}]`);
    const dialogId = row.dialog_id;
    if (typeof dialogId !== "number" || !Number.isInteger(dialogId) || dialogId < 1) {
      fail(`dialogs[${index}].dialog_id`);
    }
    const userQuery = readString(row.user_query, `dialogs[${index}].user_query`);
    const answer = readString(row.ai_answer, `dialogs[${index}].ai_answer`);
    if (!userQuery.trim() || !answer.trim()) fail(`dialogs[${index}]`);
    if (!("trace" in row)) fail(`dialogs[${index}].trace`);
    return {
      dialog_id: dialogId,
      user_query: userQuery,
      ai_answer: answer,
      trace: readTrace(row.trace, `dialogs[${index}].trace`),
    };
  });
  if (!Array.isArray(body.patients)) fail("patients");
  const patients = body.patients.map((item, index) => {
    const name = readString(item, `patients[${index}]`).trim();
    if (!name) fail(`patients[${index}]`);
    return name;
  });
  if (body.answer_failed !== undefined && typeof body.answer_failed !== "boolean") fail("answer_failed");
  if (typeof body.connected !== "boolean") fail("connected");
  if (typeof body.patient_held !== "boolean") fail("patient_held");
  if (!Array.isArray(body.sessions)) fail("sessions");
  const sessions = body.sessions.map((item, index) => {
    const row = readObject(item, `sessions[${index}]`);
    const id = readString(row.session_id, `sessions[${index}].session_id`).trim();
    const title = readString(row.title, `sessions[${index}].title`).trim();
    if (!id || !title) fail(`sessions[${index}]`);
    if (typeof row.active !== "boolean") fail(`sessions[${index}].active`);
    return { session_id: id, title, active: row.active };
  });
  const sessionId = readString(body.session_id, "session_id").trim();
  if (!sessionId) fail("session_id");
  if (!Array.isArray(body.portraits)) fail("portraits");
  const portraits = body.portraits.map((item, index) => {
    const row = readObject(item, `portraits[${index}]`);
    const name = readString(row.name, `portraits[${index}].name`).trim();
    if (!name) fail(`portraits[${index}].name`);
    return {
      name,
      kind: readEnum(row.kind, `portraits[${index}].kind`, portraitKinds),
      text: readString(row.text, `portraits[${index}].text`),
    };
  });
  return {
    user_id: userId,
    session_id: sessionId,
    ...(scope ? { turn_scope: scope } : {}),
    audience,
    prefs,
    dialogs,
    portraits,
    patients,
    sessions,
    patient_held: body.patient_held,
    connected: body.connected,
    archive_confirm: readArchiveConfirm(body.archive_confirm),
    archive_status: readEnum(body.archive_status, "archive_status", archiveStatuses),
    ...(body.answer_failed === true ? { answer_failed: true } : {}),
  };
}

function readArchiveConfirm(value: unknown): ArchiveConfirm {
  const row = readObject(value, "archive_confirm");
  const dialogId = readCount(row.dialog_id, "archive_confirm.dialog_id");
  if (!Array.isArray(row.items)) fail("archive_confirm.items");
  const items = row.items.map((item, index) => {
    const packed = readObject(item, `archive_confirm.items[${index}]`);
    return {
      label: readString(packed.label, `archive_confirm.items[${index}].label`),
      before: readString(packed.before, `archive_confirm.items[${index}].before`),
      after: readString(packed.after, `archive_confirm.items[${index}].after`),
    };
  });
  if (items.length > 0 && dialogId < 1) fail("archive_confirm.dialog_id");
  const operation = row.operation_id;
  if (operation !== undefined && (typeof operation !== "string" || !/^[a-f0-9]{32}$/.test(operation) || !items.length)) {
    fail("archive_confirm.operation_id");
  }
  const proposal = { dialog_id: dialogId, items, ...(operation ? { operation_id: operation } : {}) };
  const committed = row.committed_labels;
  if (committed === undefined) return proposal;
  const labels = new Set(items.map((item) => item.label));
  if (!Array.isArray(committed) || committed.some((label) => !labels.delete(label))) {
    fail("archive_confirm.committed_labels");
  }
  return { ...proposal, committed_labels: committed };
}

/** 旧名字。页面和测试都从这里读视图。 */
export const parseUserSession = readUserSession;

export function buildTurnBody(input: {
  query: string;
  prefs: UserPrefs;
  keepPatient: boolean;
  client?: "pixel";
  receipt?: { turn_scope: string; send_id: string };
}) {
  const query = input.query.trim();
  if (!query) throw new Error("先写下这一句");
  if (typeof input.keepPatient !== "boolean") throw new Error("缺少 keep_patient_live");
  if (input.prefs.patient.trim() && input.prefs.patient_custom) {
    throw new Error("patient 与 patient_custom 不能同时有值");
  }
  return {
    query,
    answer_mode: input.prefs.answer_mode,
    reasoning_effort: input.prefs.reasoning_effort,
    patient: input.prefs.patient,
    patient_custom: input.prefs.patient_custom,
    answer_lang: input.prefs.answer_lang,
    keep_patient_live: input.keepPatient,
    ...input.receipt,
    ...(input.client ? { client: input.client } : {}),
  };
}

export function buildSessionBody(prefs: UserPrefs, userId: string) {
  if (prefs.patient.trim() && prefs.patient_custom) {
    throw new Error("patient 与 patient_custom 不能同时有值");
  }
  return { ...prefs, user_id: userId, keep_patient_live: false };
}

export function buildLoadBody(sessionId: string) {
  const id = sessionId.trim();
  if (!id) throw new Error("缺少 session_id");
  return { session_id: id };
}

async function readBody(res: Response): Promise<unknown> {
  const text = await res.text();
  if (res.status === 404) {
    try {
      JSON.parse(text);
    } catch {
      throw new UserSessionPending();
    }
  }
  let payload: unknown;
  try {
    payload = text ? JSON.parse(text) : null;
  } catch {
    throw new UserRequestError(res.ok ? 0 : res.status, "网络错误");
  }
  if (!res.ok) {
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      throw new UserRequestError(res.status, "网络错误");
    }
    const record = payload as Record<string, unknown>;
    const reason = typeof record.error === "string" ? record.error.trim() : "";
    if (!reason) throw new UserRequestError(res.status, "网络错误");
    throw new UserRequestError(res.status, reason);
  }
  return payload;
}

async function postJson(path: string, body: unknown): Promise<UserSessionView> {
  let res: Response;
  try {
    res = await fetch(withPrefix(path), {
      method: "POST",
      headers: { ...pageHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new UserRequestError(0, "网络错误");
  }
  const view = readUserSession(await readBody(res));
  if (!view.connected) throw new UserSessionPending();
  return view;
}

async function getSession(path: string, headers: HeadersInit): Promise<UserSessionView> {
  let res: Response;
  try {
    res = await fetch(path, { cache: "no-store", headers });
  } catch {
    throw new UserRequestError(0, "网络错误");
  }
  const view = readUserSession(await readBody(res));
  if (!view.connected) throw new UserSessionPending();
  return view;
}

export function fetchUserSession(): Promise<UserSessionView> {
  return getSession(withPrefix(userSessionPaths.session), pageHeaders());
}

/** 短地址尚未绑定用户，只询问登录壳，不能回落到独立演示服务。 */
export async function currentLogin(): Promise<string | null> {
  try {
    const view = await getSession("/home-api" + userSessionPaths.session, {});
    return view.user_id;
  } catch (error) {
    if (error instanceof UserRequestError && error.status === 400 && error.reason === "还没有登录") return null;
    throw error;
  }
}

/** 重载同一场也会更新服务端回执作用域，打开页面时只在确需切换时加载。 */
export async function openPageSession(userId: string, sessionId: string | undefined, signal: AbortSignal) {
  const current = await fetchUserSession();
  signal.throwIfAborted();
  if (current.user_id !== userId) throw new Error("会话和当前使用者不一致");
  if (!sessionId || current.session_id === sessionId) return current;
  const next = await loadUserSession(sessionId);
  if (next.user_id !== userId || next.session_id !== sessionId) throw new Error("没有打开指定会话");
  return next;
}

export async function sendUserTurn(input: {
  query: string;
  prefs: UserPrefs;
  keepPatient: boolean;
  client?: "pixel";
  receipt?: { turn_scope: string; send_id: string };
}): Promise<UserSessionView> {
  return postJson(userSessionPaths.turn, buildTurnBody(input));
}

export async function startEmptySession(
  prefs: UserPrefs,
  userId: string,
): Promise<UserSessionView> {
  return postJson(userSessionPaths.session, buildSessionBody(prefs, userId));
}

export async function resumeDemoUser(prefs: UserPrefs, userId: DemoUserId): Promise<UserSessionView> {
  return postJson(userSessionPaths.resume, buildSessionBody(prefs, userId));
}

export async function loadUserSession(sessionId: string): Promise<UserSessionView> {
  return postJson(userSessionPaths.load, buildLoadBody(sessionId));
}

export async function deleteUserSession(sessionId: string): Promise<UserSessionView> {
  return postJson(userSessionPaths.delete, buildLoadBody(sessionId));
}

/** 问服务端：按已给诊断和病史，这一刻该留下哪些追踪槽。 */
export async function previewOpenTrackers(draft: Record<string, string>): Promise<string[]> {
  const history: Record<string, string> = {};
  for (const key of historyKeys) {
    const text = (draft[key] ?? "").trim();
    if (text) history[key] = text;
  }
  const anchor = (draft.diagnosis_anchor ?? "").trim();
  const patientCustom: PatientCustom = {};
  if (Object.keys(history).length > 0) patientCustom.history = history;
  if (anchor) patientCustom.current = { diagnosis_anchor: anchor };
  let res: Response;
  try {
    res = await fetch(withPrefix(userSessionPaths.trackers), {
      method: "POST",
      headers: { ...pageHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify({ patient_custom: Object.keys(patientCustom).length > 0 ? patientCustom : null }),
    });
  } catch {
    throw new UserRequestError(0, "网络错误");
  }
  const payload = await readBody(res);
  const record = readObject(payload, "响应");
  if (!Array.isArray(record.keys)) fail("keys");
  return record.keys.map((item, index) => readString(item, `keys[${index}]`));
}

export async function syncUserPrefs(prefs: UserPrefs, keepPatient: boolean): Promise<UserSessionView> {
  if (typeof keepPatient !== "boolean") throw new Error("缺少 keep_patient_live");
  return postJson(userSessionPaths.prefs, { ...prefs, keep_patient_live: keepPatient });
}

export async function cancelUserTurn(): Promise<UserSessionView> {
  return postJson(userSessionPaths.cancel, {});
}

export async function cancelArchiveConfirm(input: {
  operationId?: string;
  prefs: UserPrefs;
  keepPatient: boolean;
}): Promise<UserSessionView> {
  return postJson(userSessionPaths.archiveCancel, {
    operation_id: input.operationId,
    ...input.prefs,
    keep_patient_live: input.keepPatient,
  });
}

export async function submitArchiveConfirm(input: {
  operationId?: string;
  labels: string[];
  custom: string;
  prefs: UserPrefs;
  keepPatient: boolean;
}): Promise<UserSessionView> {
  return postJson(userSessionPaths.archive, {
    operation_id: input.operationId,
    ...input.prefs,
    keep_patient_live: input.keepPatient,
    labels: input.labels,
    custom: input.custom,
  });
}

export type HealthForm = {
  patient: PatientCustom;
  keys: string[];
  revision: string;
};

export type HealthBundle = {
  health: string;
  log: string;
  hmac: string;
};

const healthGroups = ["identity", "pe", "history", "current", "investigations", "trackers"] as const;

async function postHealth(path: string, body: unknown): Promise<unknown> {
  let res: Response;
  try {
    res = await fetch(withPrefix(path), {
      method: "POST",
      headers: { ...pageHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new UserRequestError(0, "网络错误");
  }
  return readBody(res);
}

function readHealthForm(payload: unknown): HealthForm {
  const record = readObject(payload, "响应");
  const source = readObject(record.patient, "patient");
  const patient: PatientCustom = {};
  for (const group of healthGroups) {
    if (!(group in source)) continue;
    const section = readObject(source[group], group);
    const cleaned: Record<string, string> = {};
    for (const [key, value] of Object.entries(section)) {
      cleaned[key] = readString(value, `${group}.${key}`);
    }
    (patient as Record<string, Record<string, string>>)[group] = cleaned;
  }
  if (!Array.isArray(record.keys)) fail("keys");
  return {
    patient,
    keys: record.keys.map((item, index) => readString(item, `keys[${index}]`)),
    revision: readString(record.revision, "revision"),
  };
}

const logSources = ["dialog", "form", "clear"] as const;

export type HealthLogRow = {
  at: string;
  source: (typeof logSources)[number];
  dialog_id: string;
  label: string;
  before: string;
  after: string;
};

function readHealthLog(payload: unknown): HealthLogRow[] {
  const record = readObject(payload, "响应");
  if (!Array.isArray(record.rows)) fail("rows");
  return record.rows.map((item, index) => {
    const row = readObject(item, `rows[${index}]`);
    return {
      at: readString(row.at, `rows[${index}].at`),
      source: readEnum(row.source, `rows[${index}].source`, logSources),
      dialog_id: readString(row.dialog_id, `rows[${index}].dialog_id`),
      label: readString(row.label, `rows[${index}].label`),
      before: readString(row.before, `rows[${index}].before`),
      after: readString(row.after, `rows[${index}].after`),
    };
  });
}

export async function loadHealthArchive(): Promise<HealthForm> {
  return readHealthForm(await postHealth(userSessionPaths.healthLoad, {}));
}

export async function loadHealthLog(): Promise<HealthLogRow[]> {
  return readHealthLog(await postHealth(userSessionPaths.healthLog, {}));
}

export async function saveHealthArchive(patient: PatientCustom | null, revision: string): Promise<HealthForm> {
  return readHealthForm(await postHealth(userSessionPaths.healthSave, { patient, revision }));
}

export async function clearHealthArchive(revision: string): Promise<HealthForm> {
  return readHealthForm(await postHealth(userSessionPaths.healthClear, { revision }));
}

export async function exportHealthArchive(passphrase: string): Promise<HealthBundle> {
  const record = readObject(await postHealth(userSessionPaths.healthExport, { passphrase }), "响应");
  return {
    health: readString(record.health, "health"),
    log: readString(record.log, "log"),
    hmac: readString(record.hmac, "hmac"),
  };
}

export async function importHealthArchive(bundle: HealthBundle, passphrase: string): Promise<HealthForm> {
  return readHealthForm(await postHealth(userSessionPaths.healthImport, { ...bundle, passphrase }));
}

export async function listLocalExports(): Promise<string[]> {
  const response = await fetch(withPrefix("/api/user/health/exports"), { headers: pageHeaders() });
  const payload: unknown = await response.json();
  const record = readObject(payload, "响应");
  if (!Array.isArray(record.files)) fail("files");
  return record.files.map((item, index) => readString(item, `files[${index}]`));
}

export async function exportLocalArchive(passphrase: string): Promise<string> {
  const record = readObject(await postHealth(userSessionPaths.healthExport, { passphrase }), "响应");
  return readString(record.file, "file");
}

export async function importLocalArchive(
  file: string,
  passphrase: string,
  confirm: boolean,
): Promise<{ opened: boolean; written: boolean }> {
  const record = readObject(
    await postHealth(userSessionPaths.healthImport, { file, passphrase, confirm }),
    "响应",
  );
  return { opened: record.opened === true, written: record.written === true };
}
