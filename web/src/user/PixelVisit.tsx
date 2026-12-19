/**
 * /pixel 上的诊室。首页和调试台不从这里走。
 * 进度仍是 /api/user/progress，医师只说页面已经有的阶段文案、正文和计数句。
 */

import { StreamedText } from "@/user/StreamedText";
import { useAnswerStream } from "@/user/useAnswerStream";
import { sendOnEnter } from "@/user/sendOnEnter";
import { useEffect, useRef, useState, type RefObject } from "react";
import { Link, useParams, useRouterState } from "@tanstack/react-router";

import {
  asDemoUserId,
  audienceOf,
  cancelUserTurn,
  demoProfiles,
  fetchUserSession,
  loadUserSession,
  resumeDemoUser,
  setUserApiPrefix,
  userProgressUrl,
  profileOf,
  sendUserTurn,
  startEmptySession,
  cancelArchiveConfirm,
  submitArchiveConfirm,
  syncUserPrefs,
  userIdFor,
  UserRequestError,
  UserSessionPending,
  type AnswerLang,
  type AnswerMode,
  type AnswerTrace,
  type Audience,
  type DemoProfileKey,
  type DemoUserId,
  type ReasoningEffort,
  type UserPrefs,
  type UserSessionView,
} from "@/api/userSession";
import { useClientProduct } from "@/user/clientContext";
import { archiveResult, clinicCue, modeHint, modeLabel, profileLabel, reasonLine, text, stageNames, type StageName } from "@/user/copy";
import { splitExitText } from "@/user/exitText";
import { useArchiveDraft } from "@/user/useArchiveDraft";
import { draftToCustom, emptyDraft, formFields, useOpenTrackers, writeDraftField, type ProfileDraft } from "@/user/patientForm";
import { TimezoneField } from "@/user/TimezoneField";
import { mountRoom, type Room } from "../../../side/pixel-room/src/engine.ts";

import "@vp-tw/cjk-web-fonts-fusion-pixel-font/dist/12px/proportional/zh_hans/Fusion-Pixel-12px-Proportional-Simplified-Chinese.css";
import "./pixelStage.css";

const HISTORY = "病史汇报医师";
const SENIOR = "高年资医师";
const sheetSizes = [12, 24, 36, 48] as const;
const speechRates = [1, 1.5, 2, 3] as const;

function readSpeechRate(): (typeof speechRates)[number] {
  const saved = Number(localStorage.getItem("pixel-speech-rate"));
  if (saved === 1 || saved === 1.5 || saved === 2 || saved === 3) return saved;
  return 1;
}

function readSheetSize(): (typeof sheetSizes)[number] {
  const saved = Number(localStorage.getItem("pixel-sheet-size"));
  if (saved === 12 || saved === 24 || saved === 36 || saved === 48) return saved;
  return 24;
}

const initialPrefs: UserPrefs = {
  answer_mode: "auto",
  reasoning_effort: "low",
  patient: "archive",
  patient_custom: null,
  answer_lang: "zh",
};

function Stage({ hostRef }: { hostRef: RefObject<HTMLDivElement | null> }) {
  return (
    <div ref={hostRef} className="pixel-room pixel-stage">
      <div className="stage-slot">
      <div className="stage" id="stage">
        <canvas id="room" width={640} height={400} aria-hidden="true" />
        <div className="board">
          <p className="kicker">世界事件</p>
          <p id="board-text">这一主题还没有输入。</p>
        </div>
        <div id="badge-A" className="badge" hidden>
          动作
        </div>
        <div id="badge-B" className="badge" hidden>
          动作
        </div>
        <div id="dialog-P" className="bubble" hidden>
          <p className="bubble-name">病人</p>
          <p id="dialog-P-text" />
        </div>
        <div id="name-A" className="name">
          病史汇报医师
        </div>
        <div id="name-B" className="name">
          高年资医师
        </div>
        <div id="dialog" className="dialog" hidden>
          <p id="dialog-name" className="dialog-name" />
          <p id="dialog-text" />
        </div>
      </div>
      </div>
    </div>
  );
}

export function ClientPixel() {
  const { sessionId } = useParams({ strict: false }) as { sessionId?: string };
  return <PixelVisit sessionId={sessionId} product={useClientProduct()} />;
}

export function PixelVisit({
  product,
  sessionId,
}: {
  product?: { userId: string; displayName: string; audience: Audience };
  sessionId?: string;
} = {}) {
  const fromLab = useRouterState({
    select: (state) => state.location.state.from === "lab",
  });
  const hostRef = useRef<HTMLDivElement>(null);
  const roomRef = useRef<Room | null>(null);
  const streamedRef = useRef(false);
  const langRef = useRef<AnswerLang>("zh");
  const stageIndex = useRef<Partial<Record<StageName, number>>>({});
  const askedRef = useRef("");
  const seenRef = useRef<Set<number>>(new Set());
  const productId = product?.userId;
  const [prefs, setPrefs] = useState<UserPrefs>(initialPrefs);
  const [draftUser, setDraftUser] = useState<DemoUserId>("demo_user_normal");
  const [session, setSession] = useState<UserSessionView | null>(null);
  const [query, setQuery] = useState("");
  const [running, setRunning] = useState(false);
  const [status, setStatus] = useState("");
  const { stream, approve, settleStream } = useAnswerStream();
  const [sheetSize, setSheetSize] = useState<(typeof sheetSizes)[number]>(readSheetSize);
  const [speechRate, setSpeechRate] = useState<(typeof speechRates)[number]>(readSpeechRate);
  const [lit, setLit] = useState<Set<string>>(new Set());
  const [look, setLook] = useState(false);
  const [profileNotice, setProfileNotice] = useState(false);
  const [customOpen, setCustomOpen] = useState(false);
  const [draft, setDraft] = useState<ProfileDraft>(emptyDraft());
  const trackerPreview = useOpenTrackers(draft, customOpen);
  const {
    archiveItems, archiveChecked, toggleAll, toggleArchive, archiveCustom, setArchiveCustom,
    selectableCount, needsNote, refreshConfirm,
  } = useArchiveDraft(session, setSession);
  const [confirming, setConfirming] = useState(false);
  const lang = prefs.answer_lang;
  const profileValue = customOpen || prefs.patient_custom ? "custom" : prefs.patient === "archive" ? "archive" : "__blank__";

  useEffect(() => {
    document.title = "像素会诊室";
    const host = hostRef.current;
    if (!host) return;
    const room = mountRoom({ root: host, layout: "stage", keys: false, view: 1 });
    room.setSpeechRate(readSpeechRate());
    roomRef.current = room;
    return () => {
      room.dispose();
      roomRef.current = null;
    };
  }, []);

  useEffect(() => {
    const plate = hostRef.current?.querySelector("#name-A");
    plate?.classList.toggle("look-aside", look);
  }, [look]);

  useEffect(() => {
    if (running) return;
    const board = hostRef.current?.querySelector("#board-text");
    if (!board) return;
    const last = session?.dialogs[session.dialogs.length - 1]?.user_query.trim() ?? "";
    board.textContent = last || "这一主题还没有输入。";
  }, [session, running]);

  function settle(view: UserSessionView, dialogId: number): void {
    if (seenRef.current.has(dialogId)) return;
    seenRef.current.add(dialogId);
    const room = roomRef.current;
    const row = view.dialogs.find((item) => item.dialog_id === dialogId);
    if (!room || !row) return;
    const parts = splitExitText(row.ai_answer);
    if (!streamedRef.current) {
      if (parts.lead) room.answer(SENIOR, parts.lead);
      if (parts.body) room.answer(SENIOR, parts.body);
    }
    room.finishAnswer();
    room.releaseAnswer();
    streamedRef.current = false;
    settleStream(row, true);
    const names = row.trace.portrait_slots.map((slot) => slot.name);
    const professional = view.audience === "professional" && names.length > 0;
    setLook(professional);
    setLit(professional ? new Set(names) : new Set());
  }

  useEffect(() => {
    let cancelled = false;
    setUserApiPrefix(productId ? "/home-api" : "");
    const incoming = sessionId ? loadUserSession(sessionId) : fetchUserSession();
    incoming
      .then(async (view) => {
        if (cancelled) return;
        if (productId) {
          if (view.user_id !== productId) {
            setSession(null);
            setStatus("会话和当前使用者不一致");
            return;
          }
          setSession(view);
          setPrefs(view.prefs);
          langRef.current = view.prefs.answer_lang;
          seenRef.current = new Set(view.dialogs.map((row) => row.dialog_id));
          return;
        }
        const demo = asDemoUserId(view.user_id);
        const aligned = demo
          ? view
          : await resumeDemoUser(
              { ...view.prefs, patient: "archive", patient_custom: null },
              "demo_user_normal",
            );
        if (cancelled) return;
        const shown = asDemoUserId(aligned.user_id);
        if (shown) setDraftUser(shown);
        setSession(aligned);
        setPrefs(aligned.prefs);
        langRef.current = aligned.prefs.answer_lang;
        seenRef.current = new Set(aligned.dialogs.map((row) => row.dialog_id));
      })
      .catch((reason: Error) => {
        if (!cancelled) setStatus(reason instanceof UserSessionPending ? text("zh", "pending") : reason.message);
      });
    return () => {
      cancelled = true;
    };
  }, [productId, sessionId]);

  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    const source = new EventSource(userProgressUrl());
    source.onmessage = (event) => {
      const room = roomRef.current;
      const data = JSON.parse(String(event.data)) as {
        type?: string;
        stage?: StageName;
        state?: string;
        text?: string;
        approved?: boolean;
      };
      if (!room) return;
      if (data.type === "archive") {
        setStatus(data.state === "done" ? "" : data.text || "");
        return;
      }
      if (data.type === "cache" && data.text) {
        room.cue(HISTORY, data.text);
        return;
      }
      if (data.type === "turn") {
        if (data.state === "cancelled") {
          room.silence();
          setStatus(text(langRef.current, "stopped"));
          setRunning(false);
        } else if (data.state === "error") {
          room.silence();
          setStatus(text(langRef.current, "failed"));
          setRunning(false);
        }
        if (data.state === "done" || data.state === "error") {
          if (data.state === "done") setStatus("");
          void fetchUserSession()
            .then((view) => {
              setSession(view);
              setPrefs(view.prefs);
              const fresh = view.dialogs.find((row) => !seenRef.current.has(row.dialog_id));
              if (view.answer_failed) setStatus(text(view.prefs.answer_lang, "failed"));
              else if (data.state === "done" && fresh) settle(view, fresh.dialog_id);
            })
            .catch(() => undefined);
        }
        return;
      }
      if (data.type === "delta") {
        if (data.approved !== true || !data.text || streamedRef.current) return;
        approve(data.text);
        const parts = splitExitText(data.text);
        if (parts.lead) room.answer(SENIOR, parts.lead);
        if (parts.body) room.answer(SENIOR, parts.body);
        streamedRef.current = true;
        return;
      }
      if (data.type !== "stage" || !data.stage || !stageNames.includes(data.stage) || data.state !== "start") {
        return;
      }
      if (data.stage === "intake") {
        room.silence();
        const asked = (data.text || "").trim();
        if (asked && asked !== askedRef.current) {
          askedRef.current = asked;
          room.ask(asked);
        }
        return;
      }
      const cueStage = data.stage;
      if (cueStage === "writing") return;
      const next = (stageIndex.current[cueStage] ?? -1) + 1;
      stageIndex.current[cueStage] = next;
      const line = clinicCue(cueStage, langRef.current, next);
      const speaker = cueStage === "analysis" || cueStage === "draft" ? SENIOR : HISTORY;
      setStatus(line);
      room.cue(speaker, line);
    };
    return () => source.close();
  }, []);

  const latest = session?.dialogs[session.dialogs.length - 1];
  const pendingAnswer = stream && stream.dialogId === undefined;
  const shown = pendingAnswer ? stream.answer : latest?.ai_answer;
  const parts = shown ? splitExitText(shown) : null;
  const professional = session?.audience === "professional";

  async function choosePatient(value: string): Promise<void> {
    setProfileNotice(true);
    if (value === "custom") {
      setCustomOpen(true);
      setPrefs((prev) => ({ ...prev, patient: "" }));
      return;
    }
    const next = {
      ...prefs,
      patient: value === "archive" ? "archive" : "",
      patient_custom: null,
    };
    setPrefs(next);
    setCustomOpen(false);
    try {
      const view = await syncUserPrefs(next, false);
      setSession(view);
      setPrefs(view.prefs);
    } catch (reason) {
      setStatus(reason instanceof Error ? reason.message : text(lang, "rejected"));
    }
  }

  function saveCustom(): void {
    const custom = draftToCustom(draft, trackerPreview.keys);
    const next = { ...prefs, patient: "", patient_custom: custom };
    setPrefs(next);
    setCustomOpen(false);
    setProfileNotice(true);
    void syncUserPrefs(next, false)
      .then((view) => {
        setSession(view);
        setPrefs(view.prefs);
      })
      .catch((reason: Error) => setStatus(reason.message));
  }

  async function send(): Promise<void> {
    const room = roomRef.current;
    const spoken = query.trim();
    if (!spoken || running || confirming) return;
    setStatus("");
    settleStream(undefined);
    setLook(false);
    setLit(new Set());
    streamedRef.current = false;
    if (room) {
      room.silence();
      askedRef.current = spoken;
      room.ask(spoken);
    }
    setRunning(true);
    setStatus(text(lang, "neutral"));
    try {
      const keepPatient = Boolean(session?.patient_held) && prefs.patient === "" && !prefs.patient_custom;
      const view = await sendUserTurn({ query: spoken, prefs, keepPatient, client: "pixel" });
      const fresh = view.dialogs.find((row) => !seenRef.current.has(row.dialog_id));
      setSession(view);
      setPrefs(view.prefs);
      setQuery("");
      setStatus(view.answer_failed ? text(lang, "failed") : "");
      if (!view.answer_failed && fresh) settle(view, fresh.dialog_id);
      seenRef.current = new Set(view.dialogs.map((row) => row.dialog_id));
    } catch (reason) {
      room?.silence();
      if (needsNote && reason instanceof UserRequestError && reason.status === 400) await refreshConfirm(reason);
      const message = reason instanceof Error ? reasonLine(lang, reason.message) : text(lang, "failed");
      setStatus(reason instanceof UserRequestError && reason.reason === "已终止" ? text(lang, "stopped") : message);
    } finally {
      setRunning(false);
    }
  }

  async function cancelArchive(): Promise<void> {
    if (running || confirming) return;
    setConfirming(true);
    try {
      const keepPatient = Boolean(session?.patient_held) && prefs.patient === "" && !prefs.patient_custom;
      const view = await cancelArchiveConfirm({
        operationId: session?.archive_confirm.operation_id,
        prefs, keepPatient,
      });
      setSession(view);
      setPrefs(view.prefs);
      setArchiveCustom("");
      setStatus("");
      seenRef.current = new Set(view.dialogs.map((row) => row.dialog_id));
    } catch (reason) {
      await refreshConfirm(reason);
      setStatus(reason instanceof Error ? reason.message : text(lang, "failed"));
    } finally {
      setConfirming(false);
    }
  }

  async function submitArchive(): Promise<void> {
    if (running || confirming) return;
    setConfirming(true);
    try {
      const keepPatient = Boolean(session?.patient_held) && prefs.patient === "" && !prefs.patient_custom;
      const view = await submitArchiveConfirm({
        operationId: session?.archive_confirm.operation_id,
        labels: archiveChecked,
        custom: archiveCustom,
        prefs,
        keepPatient,
      });
      const fresh = view.dialogs.find((row) => !seenRef.current.has(row.dialog_id));
      setSession(view);
      setPrefs(view.prefs);
      setArchiveCustom("");
      setStatus("");
      if (fresh) settle(view, fresh.dialog_id);
      seenRef.current = new Set(view.dialogs.map((row) => row.dialog_id));
    } catch (reason) {
      await refreshConfirm(reason);
      setStatus(reason instanceof Error ? reason.message : text(lang, "failed"));
    } finally {
      setConfirming(false);
    }
  }

  async function stop(): Promise<void> {
    try {
      const view = await cancelUserTurn();
      setSession(view);
    } catch (reason) {
      setStatus(reason instanceof Error ? reason.message : text(lang, "stopped"));
    }
  }

  async function loadProfile(profile: DemoProfileKey): Promise<void> {
    const userId = userIdFor(profile, audienceOf(draftUser));
    if (userId === session?.user_id) return;
    try {
      const view = await resumeDemoUser(
        { ...prefs, patient: "archive", patient_custom: null },
        userId,
      );
      roomRef.current?.clear();
      streamedRef.current = false;
      seenRef.current = new Set(view.dialogs.map((row) => row.dialog_id));
      setLook(false);
      setLit(new Set());
      settleStream(undefined);
      setSession(view);
      setPrefs(view.prefs);
      const demo = asDemoUserId(view.user_id);
      if (demo) setDraftUser(demo);
      setStatus("");
    } catch (reason) {
      setStatus(reason instanceof Error ? reason.message : text(lang, "rejected"));
    }
  }

  async function fresh(): Promise<void> {
    const opening =
      !product && draftUser !== session?.user_id
        ? { ...prefs, patient: "archive" as const, patient_custom: null }
        : prefs;
    const view = await startEmptySession(opening, product ? product.userId : draftUser);
    roomRef.current?.clear();
    streamedRef.current = false;
    seenRef.current = new Set();
    setLook(false);
    setLit(new Set());
    settleStream(undefined);
    setSession(view);
    setPrefs(view.prefs);
    setStatus("");
  }

  return (
    <div className={product && !fromLab ? "pixel-visit is-embedded" : "pixel-visit"}>
      <div className="pixel-layout">
        <div className="pixel-column">
          {product && !fromLab ? null : (
          <p className="pixel-back">
            {product && fromLab && sessionId ? (
              <Link to="/client/$userId/lab/$sessionId" params={{ userId: product.userId, sessionId }}>
                返回后门
              </Link>
            ) : product && fromLab ? (
              <Link to="/client/$userId/lab" params={{ userId: product.userId }}>
                返回后门
              </Link>
            ) : product ? (
              <Link to="/client/$userId" params={{ userId: product.userId }}>
                返回对话
              </Link>
            ) : (
              <Link to="/home">返回对话</Link>
            )}
          </p>
          )}
          <Stage hostRef={hostRef} />
          <div className="pixel-room pixel-stage">
            <label className="pixel-sheet-size">
              语速
              <select
                value={speechRate}
                onChange={(event) => {
                  const next = Number(event.target.value) as (typeof speechRates)[number];
                  setSpeechRate(next);
                  localStorage.setItem("pixel-speech-rate", String(next));
                  roomRef.current?.setSpeechRate(next);
                }}
              >
                <option value={1}>1x</option>
                <option value={1.5}>1.5x</option>
                <option value={2}>2x</option>
                <option value={3}>3x</option>
              </select>
              {text(lang, "sheetSize")}
              <select
                value={sheetSize}
                onChange={(event) => {
                  const next = Number(event.target.value) as (typeof sheetSizes)[number];
                  setSheetSize(next);
                  localStorage.setItem("pixel-sheet-size", String(next));
                }}
              >
                {sheetSizes.map((size) => (
                  <option key={size} value={size}>
                    {size}
                  </option>
                ))}
              </select>
            </label>
            <div className="pixel-sheet" style={{ fontSize: sheetSize, lineHeight: `${sheetSize * 1.5}px` }}>
              {parts?.lead ? <p role="alert">{parts.lead}</p> : null}
              {parts?.body ? (
                <p className="pixel-answer">
                  <StreamedText body={parts.body} startedAt={shown === stream?.answer ? stream?.startedAt : undefined} />
                </p>
              ) : null}
              {!shown ? <p>还没有对话。</p> : null}
              {parts?.label ? <p className="pixel-label">{parts.label}</p> : null}
            </div>
            <p className="pixel-status" role="status">
              {status || (!running && archiveResult(lang, session?.archive_status))}
            </p>
            {archiveItems.length > 0 ? (
              <fieldset className="pixel-archive">
                <legend>{text(lang, needsNote ? "archiveRetryTitle" : "archiveTitle")}</legend>
                <label>
                  <input
                    type="checkbox"
                    disabled={!selectableCount}
                    checked={selectableCount > 0 && archiveChecked.length === selectableCount}
                    onChange={toggleAll}
                  />
                  <span>{text(lang, "archiveAll")}</span>
                </label>
                {archiveItems.map((item) => (
                  <label key={item.label}>
                    <input
                      type="checkbox"
                      disabled={item.committed}
                      checked={archiveChecked.includes(item.label)}
                      onChange={() => toggleArchive(item.label)}
                    />
                    <span>
                      <span>{item.label}{item.committed && " · " + text(lang, "archiveCommitted")}</span>
                      {item.grouped && <span>{text(lang, "archiveGrouped")}</span>}
                      <span>
                        {text(lang, "archiveBefore")} {item.before || "—"}
                      </span>
                      {item.after.map((line, index) => (
                        <span key={index}>{text(lang, "archiveAfter")} {line}</span>
                      ))}
                    </span>
                  </label>
                ))}
                <label className="pixel-archive-custom">
                  <span>{text(lang, "archiveCustom")}</span>
                  <input disabled={!selectableCount} value={archiveCustom} onChange={(event) => setArchiveCustom(event.target.value)} />
                </label>
                <button type="button" disabled={running || confirming} onClick={() => void submitArchive()}>
                  {text(lang, needsNote && !archiveChecked.length ? "archiveNote" : "confirm")}
                </button>
                <button type="button" disabled={running || confirming} onClick={() => void cancelArchive()}>
                  {text(lang, needsNote ? "archiveCancelPending" : "archiveCancel")}
                </button>
              </fieldset>
            ) : null}
            <form
              className="pixel-form"
              onSubmit={(event) => {
                event.preventDefault();
                void send();
              }}
            >
              <div className="pixel-fields">
                {product ? (
                  <p>
                    {text(lang, "whoAmI")}：{product.displayName} —{" "}
                    {product.audience === "professional" ? text(lang, "professorUser") : text(lang, "normalUser")}
                  </p>
                ) : (
                  <>
                    <label>
                      {text(lang, "currentUser")}
                      <select
                        value={audienceOf(draftUser)}
                        onChange={(event) => {
                          const next = userIdFor(profileOf(draftUser), event.target.value as Audience);
                          setDraftUser(next);
                        }}
                      >
                        <option value="public">{text(lang, "normalUser")}</option>
                        <option value="professional">{text(lang, "professorUser")}</option>
                      </select>
                    </label>
                    <label>
                      {text(lang, "userTypes")}
                      <select
                        value={profileOf(draftUser)}
                        onChange={(event) => void loadProfile(event.target.value as DemoProfileKey)}
                      >
                        {demoProfiles.map((item) => (
                          <option key={item.key} value={item.key}>
                            {profileLabel(lang, item.key)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </>
                )}
                <label>
                  {text(lang, "mode")}
                  <select
                    value={prefs.answer_mode}
                    onChange={(event) =>
                      setPrefs((prev) => ({ ...prev, answer_mode: event.target.value as AnswerMode }))
                    }
                  >
                    {(["rapid", "fast", "auto", "deliberate"] as AnswerMode[]).map((id) => (
                      <option key={id} value={id}>
                        {modeLabel(lang, id)}
                      </option>
                    ))}
                  </select>
                </label>
                {prefs.answer_mode === "rapid" ? null : (
                  <label>
                    {text(lang, "effort")}
                    <select
                      value={prefs.reasoning_effort}
                      onChange={(event) =>
                        setPrefs((prev) => ({
                          ...prev,
                          reasoning_effort: event.target.value as ReasoningEffort,
                        }))
                      }
                    >
                      <option value="low">{text(lang, "low")}</option>
                      <option value="high">{text(lang, "high")}</option>
                      <option value="max">{text(lang, "max")}</option>
                    </select>
                  </label>
                )}
                <label className="pixel-check">
                  <input
                    type="checkbox"
                    checked={profileValue === "archive"}
                    onChange={(event) => void choosePatient(event.target.checked ? "archive" : "")}
                  />
                  <span>{text(lang, "loadArchive")}</span>
                </label>
                <button type="button" onClick={() => void choosePatient("custom")}>
                  {text(lang, "customProfile")}
                </button>
              </div>
              <p>{modeHint(lang, prefs.answer_mode)}</p>
              <p
                role="status"
                className={
                  profileValue === "archive"
                    ? "pixel-archive-loaded"
                    : profileValue === "custom"
                      ? "pixel-archive-custom"
                      : "pixel-archive-none"
                }
              >
                {profileValue === "archive"
                  ? text(lang, "archiveStateLoaded")
                  : profileValue === "custom"
                    ? text(lang, "archiveStateCustom")
                    : text(lang, "archiveStateNone")}
              </p>
              {profileNotice ? (
                <p>
                  {text(lang, "profileNotice")}
                  <button type="button" onClick={() => setProfileNotice(false)}>
                    {text(lang, "close")}
                  </button>
                </p>
              ) : null}
              <textarea
                value={query}
                placeholder={text(lang, "placeholder")}
                title={text(lang, "sendKeys")}
                onKeyDown={sendOnEnter}
                onChange={(event) => setQuery(event.target.value)}
              />
              <div className="pixel-actions">
                <button type="submit" disabled={running || confirming || query.trim() === ""}>
                  {text(lang, "send")}
                </button>
                <button type="button" disabled={running} onClick={() => void fresh()}>
                  {text(lang, "newSession")}
                </button>
                {running ? (
                  <button type="button" onClick={() => void stop()}>
                    {text(lang, "stop")}
                  </button>
                ) : null}
              </div>
              {!product && draftUser !== session?.user_id ? <p>{text(lang, "userLater")}</p> : null}
            </form>
          </div>
        </div>
        {session && professional ? (
          <aside className="pixel-aside" aria-label={text(lang, "personal")}>
            <PortraitList
              title={text(lang, "personal")}
              slots={session.portraits.filter((slot) => slot.kind === "personal" && slot.text.trim())}
              lit={lit}
            />
            <PortraitList
              title={text(lang, "medical")}
              slots={session.portraits.filter((slot) => slot.kind === "medical" && slot.text.trim())}
              lit={lit}
            />
            {latest && !pendingAnswer ? <TraceNames trace={latest.trace} lang={lang} /> : null}
          </aside>
        ) : null}
      </div>
      {customOpen ? (
        <form
          className="pixel-custom"
          onSubmit={(event) => {
            event.preventDefault();
            saveCustom();
          }}
        >
          <h2>{text(lang, "customProfile")}</h2>
          {formFields(trackerPreview.keys).map((field) => (
            <label key={field.key}>
              <span>{lang === "en" ? field.en : field.zh}</span>
              {field.key === "timezone" ? (
                <TimezoneField
                  value={draft.timezone ?? ""}
                  onChange={(zone) => setDraft((prev) => writeDraftField(prev, "timezone", zone))}
                />
              ) : (
                <input
                  value={draft[field.key] ?? ""}
                  onChange={(event) => setDraft((prev) => writeDraftField(prev, field.key, event.target.value))}
                />
              )}
            </label>
          ))}
          {trackerPreview.error ? <p role="status">{trackerPreview.error}</p> : null}
          <div className="pixel-actions">
            <button type="submit">{text(lang, "confirm")}</button>
            <button type="button" onClick={() => setCustomOpen(false)}>
              {text(lang, "close")}
            </button>
          </div>
        </form>
      ) : null}
    </div>
  );
}

function PortraitList({
  title,
  slots,
  lit,
}: {
  title: string;
  slots: UserSessionView["portraits"];
  lit: Set<string>;
}) {
  return (
    <section>
      <h2>{title}</h2>
      {slots.length === 0 ? <p>还没有内容。</p> : null}
      {slots.map((slot) => (
        <dl key={slot.name} className={lit.has(slot.name) ? "pixel-slot lit" : "pixel-slot"}>
          <dt>{slot.name}</dt>
          <dd>{slot.text}</dd>
        </dl>
      ))}
    </section>
  );
}

function TraceNames({ trace, lang }: { trace: AnswerTrace; lang: AnswerLang }) {
  if (trace.thought_steps.length === 0 && trace.portrait_slots.length === 0) return null;
  return (
    <details>
      <summary>{text(lang, "basis")}</summary>
      {trace.portrait_slots.map((slot) => (
        <p key={slot.name}>{slot.name}</p>
      ))}
      {trace.thought_steps.map((name) => (
        <p key={name}>{name}</p>
      ))}
    </details>
  );
}
