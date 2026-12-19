import { useCallback, useState } from "react";
import type { UserDialog } from "@/api/userSession";

type AnswerStream = { answer: string; startedAt: number; dialogId?: number };

/** 进度和正式回执共用一次显示起点。只有本次发送的回执可以在没有进度时启动。 */
export function useAnswerStream() {
  const [stream, setStream] = useState<AnswerStream | null>(null);

  const approve = useCallback((answer: string) => {
    const startedAt = performance.now();
    setStream((prev) => prev?.answer === answer ? prev : { answer, startedAt });
  }, []);

  const settleStream = useCallback((row: UserDialog | undefined, submitted = false) => {
    const now = performance.now();
    setStream((prev) => {
      if (!row) return null;
      if (prev?.answer === row.ai_answer && (prev.dialogId === undefined || prev.dialogId === row.dialog_id)) {
        return { ...prev, dialogId: row.dialog_id };
      }
      return submitted ? { answer: row.ai_answer, startedAt: now, dialogId: row.dialog_id } : null;
    });
  }, []);

  return { stream, approve, settleStream };
}
