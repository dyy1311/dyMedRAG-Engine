export type RunAction = "cache" | "execute" | "fresh";

export type RunFields = {
  action: RunAction;
  query: string;
  intent: "medical" | "non_medical";
  chain: "on" | "off";
  trace: "full" | "compact";
  reasoningEffort: "low" | "high" | "max";
  enableThinking: "on" | "off";
  answerLang: "zh" | "en";
  userId: string;
  answerMode?: "" | "rapid" | "fast" | "auto" | "deliberate";
};

export type AnswerMode = NonNullable<RunFields["answerMode"]>;

/** 回答模式决定意图、填链和思考开关。急速关链且关闭思考，快速只关链直答，从容只跑链，自动由主 agent 选。 */
export function controlsForAnswerMode(mode: Exclude<AnswerMode, "">): {
  chain: "on" | "off" | "agent";
  thinking: "on" | "off";
} {
  if (mode === "rapid" || mode === "fast") {
    return { chain: "off", thinking: mode === "rapid" ? "off" : "on" };
  }
  if (mode === "deliberate") return { chain: "on", thinking: "on" };
  return { chain: "agent", thinking: "on" };
}

/** 组装现有调试服务的 /api/run 请求体。选定回答模式后，填链和思考开关改由模式决定。 */
export function buildRunBody(fields: RunFields) {
  const locked = fields.answerMode ? controlsForAnswerMode(fields.answerMode) : null;
  const chain = !locked || locked.chain === "agent" ? fields.chain : locked.chain;
  const thinking = locked ? locked.thinking : chain === "on" ? "on" : fields.enableThinking;
  return {
    action: fields.action,
    query: fields.query.trim(),
    intent: fields.intent,
    chain,
    state: fields.userId ? "stateful" : "stateless",
    trace: fields.trace,
    reasoning_effort: fields.reasoningEffort,
    enable_thinking: thinking,
    answer_lang: fields.answerLang,
    user_id: fields.userId,
    ...(fields.answerMode ? { answer_mode: fields.answerMode } : {}),
  };
}
