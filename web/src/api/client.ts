import type { BoardPayload } from "./screen";

export type OptionsPayload = {
  chain: "on" | "off";
  reasoning_effort: "low" | "high" | "max";
  enable_thinking: "on" | "off";
  answer_lang: "zh" | "en";
  users: Array<{ key: string; public_id: string; professional_id: string }>;
  trace: "full" | "compact";
};

let debugBase = "";

/** 监测某个用户时，调试请求走登录壳，再转到那个人的服务。 */
export function setDebugApiBase(base: string): void {
  debugBase = base;
}

export function debugApiBase(): string {
  return debugBase;
}

function debugUrl(path: string): string {
  return debugBase + path;
}

async function readJson(res: Response): Promise<Record<string, unknown>> {
  const payload: unknown = await res.json();
  if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
    throw new Error(`提交失败 ${res.status}`);
  }
  return payload as Record<string, unknown>;
}

export async function fetchOptions(): Promise<OptionsPayload> {
  const res = await fetch(debugUrl("/api/options"));
  const payload = await readJson(res);
  if (!res.ok) throw new Error(String(payload.error || `选项 ${res.status}`));
  return payload as OptionsPayload;
}

export async function fetchBoard(): Promise<BoardPayload> {
  const res = await fetch(debugUrl("/api/board"));
  const payload = await readJson(res);
  if (!res.ok) throw new Error(String(payload.error || `画面 ${res.status}`));
  return payload as BoardPayload;
}

export async function fetchJob(): Promise<{ state: string; error: string }> {
  const res = await fetch(debugUrl("/api/job"));
  const payload = await readJson(res);
  if (!res.ok) throw new Error(String(payload.error || `任务 ${res.status}`));
  return {
    state: String(payload.state ?? ""),
    error: String(payload.error ?? ""),
  };
}

export async function postRun(body: unknown): Promise<Response> {
  return fetch(debugUrl("/api/run"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function postCancel(): Promise<void> {
  const res = await fetch(debugUrl("/api/cancel"), { method: "POST" });
  const payload = await readJson(res);
  if (!res.ok) throw new Error(String(payload.error || `终止失败 ${res.status}`));
}

export async function fetchPatient(userId: string): Promise<Record<string, string>> {
  const res = await fetch(debugUrl(`/api/patient?user_id=${encodeURIComponent(userId)}`));
  const payload = await readJson(res);
  if (!res.ok) throw new Error(String(payload.error || `固定档案 ${res.status}`));
  const slots = payload.slots;
  if (slots === null || typeof slots !== "object" || Array.isArray(slots)) return {};
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(slots)) out[key] = String(value ?? "");
  return out;
}
