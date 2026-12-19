/** 把依据摘要收成页面上的行。普通受众只有计数。 */

import type { AnswerLang, AnswerTrace, Audience, RecallCite, SlotFill } from "@/api/userSession";

import { portraitCount, recallCount } from "./copy";

export function traceLines(trace: AnswerTrace, audience: Audience, lang: AnswerLang): string[] {
  const lines: string[] = [];
  if (trace.portrait_updated > 0) lines.push(portraitCount(lang, trace.portrait_updated));
  if (trace.recall_count > 0) lines.push(recallCount(lang, trace.recall_count));
  if (audience !== "professional") return lines;
  return lines;
}

export function recallCiteLine(row: RecallCite): string {
  const name = row.name || row.text_id;
  return row.excerpt ? `${name}\n${row.excerpt}` : name;
}

const blankSlot = new Set(["none", "keep", "无", "未涉及", "不涉及", "skip", "跳过", "n/a", "na"]);

export function hasSlotText(text: string): boolean {
  const value = text.trim();
  if (!value) return false;
  if (blankSlot.has(value) || blankSlot.has(value.toLowerCase())) return false;
  if (value.toLowerCase().startsWith("none")) return false;
  return true;
}

/** 有正文的在前，空槽和 none/keep 在后。两组里原来的先后不变。 */
export function contentFirst<T extends { text: string }>(rows: T[]): T[] {
  const filled: T[] = [];
  const empty: T[] = [];
  for (const row of rows) {
    (hasSlotText(row.text) ? filled : empty).push(row);
  }
  return [...filled, ...empty];
}

export function professionalDetail(trace: AnswerTrace): { recalls: string[]; steps: string[]; fills: SlotFill[] } {
  return {
    recalls: trace.recalls.map(recallCiteLine),
    steps: [...trace.thought_steps],
    fills: contentFirst(trace.fills),
  };
}
