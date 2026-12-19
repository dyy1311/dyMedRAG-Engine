/** 哪些失败自动再发一次。页面再把原因包成用户能读的句子。 */

import type { AnswerLang } from "@/api/userSession";

import { reasonLine, text } from "./copy";

const exitFailure = "这一问没有通过出口";
const cancelled = "已终止";

export function shouldRetry(input: { status: number; error: string; attempt: number }): boolean {
  if (input.attempt >= 1) return false;
  if (input.error === cancelled) return false;
  if (input.status === 400 && input.error === exitFailure) return true;
  if (input.status >= 500) return true;
  if (input.status === 0) return true;
  return false;
}

export function wrappedFailure(lang: AnswerLang, reason: string): { title: string; detail: string } {
  return { title: text(lang, "rejected"), detail: reasonLine(lang, reason) };
}
