/** 首页文案。回答语言决定用中文还是英文。 */

import type { AnswerLang, ArchiveStatus, DemoProfileKey } from "@/api/userSession";

export const stageNames = ["intake", "portrait", "retrieval", "analysis", "draft", "writing"] as const;
export type StageName = (typeof stageNames)[number];

const stages: Record<StageName, Record<AnswerLang, string[]>> = {
  intake: {
    zh: ["正在理解你的问题…", "正在整理你刚才说的…", "正在确认这次要回答什么…", "正在读你的描述…"],
    en: [
      "Reading your question…",
      "Getting the details straight…",
      "Working out what you need…",
      "Going through what you wrote…",
    ],
  },
  portrait: {
    zh: ["正在绘制用户画像…", "正在梳理你的个人情况…", "正在对照既往信息…", "正在更新这次的情况记录…"],
    en: [
      "Building your health profile…",
      "Reviewing your background…",
      "Comparing this with earlier details…",
      "Updating the picture for this visit…",
    ],
  },
  retrieval: {
    zh: ["正在查阅医学图书馆…", "正在检索相关医学资料…", "正在核对指南与教材…", "正在查找可引用的依据…"],
    en: [
      "Checking the medical library…",
      "Looking up relevant medical sources…",
      "Cross-checking guidelines and textbooks…",
      "Finding sources to support the answer…",
    ],
  },
  analysis: {
    zh: ["正在深度医学分析…", "正在逐步推理…", "正在核对机制与诊断线索…", "正在整理分析结论…"],
    en: [
      "Working through the medical analysis…",
      "Reasoning step by step…",
      "Checking mechanisms and diagnostic clues…",
      "Putting the analysis together…",
    ],
  },
  draft: {
    zh: ["正在依据资料起草回答…", "正在整理答复要点…", "正在拟写回答…", "正在准备答复草稿…"],
    en: ["Drafting an answer from the sources…", "Outlining your answer…", "Preparing a first draft…", "Putting the evidence into words…"],
  },
  writing: {
    zh: ["正在组织回答…", "正在把结论写成你能看懂的话…", "正在整理给用户的说明…", "正在收尾这次回答…"],
    en: [
      "Writing the answer…",
      "Putting the findings into plain language…",
      "Preparing your explanation…",
      "Finishing this answer…",
    ],
  },
};

const lines = {
  neutral: { zh: "正在处理。", en: "Working on it." },
  checking: { zh: "正在核对发送结果。", en: "Checking whether your message went through." },
  libraryUnavailable: {
    zh: "本机医学库暂时不可用。请检查资料库和检索服务。刷新会清空队列，请先复制待发送消息。恢复后刷新，核对对话和待确认条目，再决定是否重新提问。",
    en: "The local medical library is unavailable. Check the library and search service. Copy queued messages before refreshing, as this clears the queue. Once restored, refresh and review the conversation and pending changes before asking again.",
  },
  uncertain: {
    zh: "还无法确认结果。请刷新核对对话和待确认条目，再决定是否重新提问。",
    en: "The result is unclear. Refresh and check the conversation and pending changes before asking again.",
  },
  retry: {
    zh: "很抱歉模型运行出错，正在为您重新发送..",
    en: "Sorry, the model run failed. Sending it once more.",
  },
  failed: {
    zh: "很抱歉模型无法完成当前要求，请尝试更换模型思考模式/强度等再重试",
    en: "Sorry, the model could not complete this request. Try another answer mode or reasoning effort.",
  },
  stopped: { zh: "已停止这一问。", en: "This turn was stopped." },
  pending: {
    zh: "还不能回答。会话服务接入后，回答会出现在这里。",
    en: "Not ready yet. Answers will appear here once the session service is connected.",
  },
  profileNotice: {
    zh: "换档案不会删除当前医学状态评估记忆，若新开始请另起新会话",
    en: "Changing the profile keeps the current medical state. Start a new session if you want a clean one.",
  },
  queued: { zh: "待发送", en: "Queued" },
  delete: { zh: "删除", en: "Delete" },
  resume: { zh: "继续发送", en: "Resume sending" },
  sendAgain: { zh: "重新发送", en: "Send again" },
  basis: { zh: "本轮资料与步骤", en: "Passages and steps for this turn" },
  passageScope: {
    zh: "只列本轮首次加入会话的片段。重复命中不再列出，列出的片段也可能未被引用。",
    en: "Only passages first added to this session during this turn are shown. Repeat matches are omitted. The answer may cite only some of these passages or none at all.",
  },
  steps: { zh: "思考步骤", en: "Reasoning steps" },
  slotFills: { zh: "填槽", en: "Filled slots" },
  personal: { zh: "个人画像", en: "Personal profile" },
  medical: { zh: "医学画像", en: "Medical profile" },
  emptyProfile: { zh: "还没有内容。", en: "Nothing yet." },
  emptyChat: { zh: "还没有对话。", en: "No conversation yet." },
  rejected: { zh: "这次没有发出去。", en: "This was not sent." },
  missingProfile: { zh: "没有这份档案。", en: "This profile was not found." },
  badMode: { zh: "这个回答模式不能用。", en: "That answer mode is not available." },
  badEffort: { zh: "这个思考强度不能用。", en: "That reasoning effort is not available." },
  badLang: { zh: "这个回答语言不能用。", en: "That answer language is not available." },
  emptyQuery: { zh: "先写下这一句。", en: "Write a message first." },
  userLater: {
    zh: "更换用户会在另起会话后生效。",
    en: "The new user applies when you start a new session.",
  },
  sendKeys: { zh: "Enter 发送，Shift+Enter 换行", en: "Enter to send, Shift+Enter for a new line" },
  send: { zh: "发送", en: "Send" },
  sessions: { zh: "会话", en: "Sessions" },
  deleteSession: { zh: "删除会话", en: "Delete session" },
  holdProfile: { zh: "沿用会话里的档案", en: "Keep the saved profile" },
  newSession: { zh: "另起空会话", en: "New empty session" },
  stop: { zh: "停止", en: "Stop" },
  openPortrait: { zh: "查看画像", en: "View profile" },
  pixelRoom: { zh: "像素诊疗室", en: "Pixel clinic" },
  healthArchive: { zh: "健康档案", en: "Health archive" },
  backChat: { zh: "返回对话", en: "Back to chat" },
  saveArchive: { zh: "保存", en: "Save" },
  clearArchive: { zh: "清空档案", en: "Clear archive" },
  exportArchive: { zh: "导出", en: "Export" },
  importArchive: { zh: "导入", en: "Import" },
  passphrase: { zh: "口令", en: "Passphrase" },
  archiveEmpty: { zh: "本轮没有需要确认的档案变更。", en: "No archive changes need confirmation this turn." },
  archiveFailed: { zh: "档案变更提案失败", en: "Could not prepare archive changes." },
  archiveSaved: { zh: "已保存", en: "Saved" },
  archiveExported: { zh: "已导出", en: "Exported" },
  archiveCleared: { zh: "已清空", en: "Cleared" },
  archiveImported: { zh: "已导入", en: "Imported" },
  logTitle: { zh: "变更记录", en: "Change log" },
  logEmpty: { zh: "还没有变更记录", en: "No changes yet" },
  logDialog: { zh: "对话", en: "Dialog" },
  logForm: { zh: "手改", en: "Hand edit" },
  logClear: { zh: "清空", en: "Clear" },
  sheetSize: { zh: "字号", en: "Text size" },
  closePortrait: { zh: "收起画像", en: "Hide profile" },
  latest: { zh: "回到最新", en: "Back to latest" },
  mode: { zh: "回答模式", en: "Answer mode" },
  effort: { zh: "思考强度", en: "Reasoning effort" },
  language: { zh: "回答语言", en: "Answer language" },
  zh: { zh: "中文", en: "Chinese" },
  en: { zh: "英文", en: "English" },
  low: { zh: "低", en: "Low" },
  high: { zh: "高", en: "High" },
  max: { zh: "最高", en: "Max" },
  currentUser: { zh: "当前用户", en: "Current user" },
  normalUser: { zh: "普通用户", en: "General user" },
  professorUser: { zh: "专业用户", en: "Professional user" },
  currentSession: { zh: "当前会话", en: "Current session" },
  patient: { zh: "个体档案", en: "Patient profile" },
  noProfile: { zh: "档案为空", en: "No profile" },
  loadArchive: { zh: "载入个人档案", en: "Load personal archive" },
  archiveStateLoaded: { zh: "个人档案已载入", en: "Personal archive loaded" },
  archiveStateCustom: { zh: "自定义档案载入", en: "Custom archive loaded" },
  archiveStateNone: { zh: "未载入档案", en: "No archive loaded" },
  skipArchive: { zh: "不载入个人档案", en: "Do not load personal archive" },
  userTypes: { zh: "用户类型", en: "User type" },
  customProfile: { zh: "临时自定义档案", en: "Custom profile" },
  placeholder: { zh: "写下这一句", en: "Write this message" },
  close: { zh: "关闭", en: "Close" },
  confirm: { zh: "确认", en: "Confirm" },
  archiveCancel: { zh: "取消更改", en: "Cancel changes" },
  archiveRetryTitle: { zh: "档案提交与补记", en: "Record and conversation updates" },
  archiveCommitted: { zh: "已提交，待补记反馈", en: "Submitted, awaiting conversation update" },
  archiveNote: { zh: "补记反馈", en: "Update conversation" },
  archiveNoteRequired: {
    zh: "上一轮档案已写入，请先补记反馈再发送",
    en: "The previous record was saved. Choose Update conversation before sending again.",
  },
  archiveNoteInterrupted: {
    zh: "上一轮档案补记未完成，请核对变更记录，恢复本机存储后再发送",
    en: "The conversation update is still pending. Check the record log and restore local storage before sending again.",
  },
  archiveCancelPending: { zh: "取消未提交项", en: "Cancel pending changes" },
  archiveTitle: { zh: "可以写入档案的条目", en: "Lines that can go into the archive" },
  archiveGrouped: { zh: "勾选后将一并写入以下记录。", en: "Select to save all the following records together." },
  archiveAll: { zh: "全选", en: "Select all" },
  archiveCustom: { zh: "自定义", en: "Custom" },
  archiveBefore: { zh: "现在", en: "Now" },
  archiveAfter: { zh: "改成", en: "Change to" },
  archiveResize: { zh: "拖拽调整改写槽高度", en: "Drag to resize the rewrite slots" },
  homeTitle: { zh: "选择使用者", en: "Choose a person" },
  homeEmpty: { zh: "还没有使用者。先建立第一个。", en: "No one is here yet. Create the first person." },
  homeName: { zh: "显示名", en: "Display name" },
  homePassword: { zh: "登录密码", en: "Password" },
  homePasswordOptional: { zh: "可以不设", en: "Optional" },
  homeAudience: { zh: "普通或专业", en: "General or professional" },
  homeCreate: { zh: "建立", en: "Create" },
  homeEnter: { zh: "进入", en: "Enter" },
  homeAdd: { zh: "新增使用者", en: "Add a person" },
  homeDelete: { zh: "删除这个使用者", en: "Delete this person" },
  homePassphraseOnce: { zh: "请记下这把口令。它写在该用户目录的 passphrase.txt，之后登录页不再显示。", en: "Write down this passphrase. It is stored as passphrase.txt in that person's folder and will not be shown again." },
  homeLogout: { zh: "退出", en: "Sign out" },
  homeStay: { zh: "留下", en: "Stay" },
  homeForce: { zh: "强制关闭", en: "Force close" },
  homeForceHint: { zh: "这一轮还没结束。强制关闭会丢掉未确认的档案更改，并把这一轮的会话退回去。", en: "This turn is still open. Force close drops unconfirmed archive edits and restores this turn's session files." },
  whoAmI: { zh: "当前使用者", en: "Signed in as" },
} as const;

/** 变更链整理提示。服务端按 dialog_id 抽一句，页面原样显示。 */
export const archiveOrganizing: Record<AnswerLang, readonly string[]> = {
  zh: [
    "正在整理近期对话的用户画像。",
    "正在核对本轮画像和健康档案。",
    "正在整理可以写入档案的条目。",
  ],
  en: [
    "Organizing the portrait from this conversation.",
    "Checking the portrait against the health archive.",
    "Preparing archive entries from this conversation.",
  ],
};

export type CopyKey = keyof typeof lines;

const modes = {
  rapid: {
    zh: "急速",
    en: "Rapid",
    hint: {
      zh: "发出后直接回答，不会先问还要不要补充。思考强度隐藏。",
      en: "Answers directly. It does not ask whether to add more. Reasoning effort is hidden.",
    },
  },
  fast: {
    zh: "快速",
    en: "Fast",
    hint: {
      zh: "可以先把情况问清，然后直接回答。",
      en: "Can clarify the situation first, then answer directly.",
    },
  },
  auto: {
    zh: "自动",
    en: "Auto",
    hint: {
      zh: "由助手决定继续问、直接回答，或做逐步分析。",
      en: "The assistant decides whether to ask more, answer directly, or analyze step by step.",
    },
  },
  deliberate: {
    zh: "深思熟虑",
    en: "Deliberate",
    hint: {
      zh: "可以先把情况问清，再做逐步分析后回答。",
      en: "Can clarify the situation first, then answer after a step-by-step analysis.",
    },
  },
} as const;

const reasons: Record<string, CopyKey> = {
  "上一轮档案已写入，请先补记反馈再发送": "archiveNoteRequired",
  "上一轮档案补记未完成，请核对变更记录，恢复本机存储后再发送": "archiveNoteInterrupted",
  "档案变更提案失败": "archiveFailed",
  "没有这份档案": "missingProfile",
  "answer_mode 不合法": "badMode",
  "reasoning_effort 不合法": "badEffort",
  "answer_lang 不合法": "badLang",
  "先写下这一句": "emptyQuery",
};

export function text(lang: AnswerLang, key: CopyKey): string {
  return lines[key][lang];
}

export function archiveResult(lang: AnswerLang, status?: ArchiveStatus): string {
  if (status === "failed") return text(lang, "archiveFailed");
  if (status === "empty") return text(lang, "archiveEmpty");
  return "";
}

export function modeLabel(lang: AnswerLang, mode: keyof typeof modes): string {
  return modes[mode][lang];
}

export function modeHint(lang: AnswerLang, mode: keyof typeof modes): string {
  return modes[mode].hint[lang];
}

const clinicCues: Record<Exclude<StageName, "intake">, Record<AnswerLang, string[]>> = {
  portrait: {
    zh: [
      "我把你这次说的誊到病历上……",
      "翻翻以前的记录，对一下这次多了什么……",
      "个人情况我先一条条记清楚……",
      "病历夹打开了，我对照着写……",
    ],
    en: [
      "I am writing this visit into the chart……",
      "Checking the old notes against what you just said……",
      "Let me set down your details one by one……",
      "The chart is open. I am matching the lines……",
    ],
  },
  retrieval: {
    zh: [
      "我去书架上把相关的章节抽出来……",
      "指南和教材我对着找……",
      "能引用的依据我先拣出来……",
      "图书馆那一架我去翻……",
    ],
    en: [
      "I am pulling the relevant chapters off the shelf……",
      "Checking the guidelines against the textbooks……",
      "Sorting out what we can actually cite……",
      "I will look through that stack in the library……",
    ],
  },
  analysis: {
    zh: [
      "我先把你的情况理一理……",
      "我顺着这条病理往下想……",
      "机制我在脑子里过一遍……",
      "先别急着下结论，我再核一核……",
    ],
    en: [
      "I am following this mechanism through……",
      "Running the process through once more……",
      "Laying out the cases we still have to separate……",
      "Not rushing the conclusion. Checking it again……",
    ],
  },
  draft: {
    zh: ["资料查好了，我来起草回答……", "我把查到的内容写进草稿……", "我先整理答复的要点……", "我来拟写答复……"],
    en: ["I have the sources. I will draft an answer……", "I am working on the draft……", "Let me outline the key points……", "I am putting the evidence into words……"],
  },
  writing: {
    zh: [
      "我把要告诉你的话理一理……",
      "结论我换成你听得懂的说法……",
      "哪句先说、哪句后说，我排一下……",
      "话到嘴边了，我组织好再讲……",
    ],
    en: [
      "Let me put what I owe you in order……",
      "Turning the conclusion into plain words……",
      "Deciding which sentence comes first……",
      "The words are ready. I will say them clearly……",
    ],
  },
};

export function stageCatalog(stage: StageName, lang: AnswerLang): string[] {
  return stages[stage][lang];
}

export function clinicCue(stage: Exclude<StageName, "intake">, lang: AnswerLang, index: number): string {
  const catalog = clinicCues[stage][lang];
  const at = ((index % catalog.length) + catalog.length) % catalog.length;
  return catalog[at];
}

export function pickStageCopy(
  stage: StageName,
  lang: AnswerLang,
  rng: () => number,
  previous?: number,
): { text: string; index: number } {
  const catalog = stages[stage][lang];
  let index = Math.floor(rng());
  if (!Number.isInteger(index) || index < 0 || index >= catalog.length) {
    index = 0;
  }
  if (previous !== undefined && index === previous) {
    index = (index + 1) % catalog.length;
  }
  return { text: catalog[index], index };
}

export function deleteCopy(lang: AnswerLang): string {
  if (lang === "zh") return "删除后，这一份会话的账本和索引记录都会去掉。";
  return "This removes the session ledger and its index entry.";
}

// 按钮上的叫法取自 demos/*.yaml 开头的病名，不把文件名直接给读者看。
const profileNames: Record<DemoProfileKey, Record<AnswerLang, string>> = {
  blank: { zh: "空白档案", en: "Blank archive" },
  cad_angina: { zh: "冠心病心绞痛", en: "CAD angina" },
  copd_dyspnea: { zh: "慢阻肺气促", en: "COPD dyspnea" },
  diabetes_glucose: { zh: "2型糖尿病", en: "Type 2 diabetes" },
  ed_pe: { zh: "勃起障碍与早泄", en: "Erectile dysfunction and premature ejaculation" },
  hf_edema: { zh: "慢性心衰水肿", en: "Heart failure edema" },
  professional_sample: { zh: "专业样例", en: "Professional sample" },
  stroke: { zh: "缺血性脑卒中", en: "Ischemic stroke" },
};

export function profileLabel(lang: AnswerLang, key: DemoProfileKey): string {
  return profileNames[key][lang];
}

export function discardCopy(
  lang: AnswerLang,
  count: number,
  action: "new" | "load" | "profile" = "new",
): string {
  if (action === "profile") {
    if (lang === "zh") return `切换用户会丢弃 ${count} 条待发送消息。`;
    return `Switching user discards ${count} queued messages.`;
  }
  if (action === "load") {
    if (lang === "zh") return `加载会话会丢弃 ${count} 条待发送消息。`;
    return `Loading a session discards ${count} queued messages.`;
  }
  if (lang === "zh") return `另起空会话会丢弃 ${count} 条待发送消息。`;
  return `A new empty session discards ${count} queued messages.`;
}

export function portraitCount(lang: AnswerLang, count: number): string {
  if (lang === "zh") return `画像更新 ${count} 项`;
  return `${count} profile items updated`;
}

export function recallCount(lang: AnswerLang, count: number): string {
  if (lang === "zh") return `本轮新增 ${count} 条医学资料片段`;
  return `${count} medical passage${count === 1 ? "" : "s"} added this turn`;
}

export function reasonLine(lang: AnswerLang, reason: string): string {
  const key = reasons[reason];
  return key ? text(lang, key) : reason;
}
