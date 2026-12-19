import { StreamedText } from "@/user/StreamedText";
import { useAnswerStream } from "@/user/useAnswerStream";
import { sendOnEnter } from "@/user/sendOnEnter";
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "@tanstack/react-router";

import {
  asDemoUserId,
  audienceOf,
  userProgressUrl,
  cancelUserTurn,
  deleteUserSession,
  demoProfiles,
  fetchUserSession,
  loadUserSession,
  openPageSession,
  profileOf,
  resumeDemoUser,
  sendUserTurn,
  setUserApiPrefix,
  startEmptySession,
  cancelArchiveConfirm,
  submitArchiveConfirm,
  syncUserPrefs,
  userIdFor,
  UserRequestError,
  UserSessionPending,
  type AnswerLang,
  type AnswerMode,
  type Audience,
  type DemoProfileKey,
  type DemoUserId,
  type ReasoningEffort,
  type UserPrefs,
  type UserSessionView,
} from "@/api/userSession";
import { Button } from "@/components/ui/button";
import { useClientProduct, useReportClientSession } from "@/user/clientContext";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { splitExitText } from "@/user/exitText";
import {
  deleteCopy,
  discardCopy,
  modeHint,
  modeLabel,
  archiveOrganizing,
  archiveResult,
  pickStageCopy,
  profileLabel,
  text,
  stageNames, type StageName,
} from "@/user/copy";
import { useArchiveDraft } from "@/user/useArchiveDraft";
import { draftToCustom, emptyDraft, formFields, useOpenTrackers, writeDraftField, type ProfileDraft } from "@/user/patientForm";
import { TimezoneField } from "@/user/TimezoneField";
import { emptyQueue, queueReducer, type QueueItem, type QueueState } from "@/user/queue";
import { shouldRetry, wrappedFailure } from "@/user/retry";
import { contentFirst, hasSlotText, professionalDetail, traceLines } from "@/user/traceLines";

const initialPrefs: UserPrefs = {
  answer_mode: "auto",
  reasoning_effort: "low",
  patient: "archive",
  patient_custom: null,
  answer_lang: "zh",
};

const rewriteHeight = 220;
const rewriteMin = 96;
const rewriteView = 0.45;

type LocalStatus = "sending" | "queued" | "retrying" | "failed" | "uncertain" | "stopped";

type LocalTurn = {
  clientId: string;
  query: string;
  prefs: UserPrefs;
  status: LocalStatus;
  note: string;
  detail: string;
};

let localSeq = 0;

function nextId(): string {
  localSeq += 1;
  return `local-${localSeq}`;
}

type ChatProps = {
  product?: { userId: string; displayName: string; audience: Audience };
  /** 后门。疾病档案按钮在这里，并按可读的演示编号换地址。 */
  lab?: boolean;
  sessionId?: string;
};

export function ClientChat() {
  return <UserChat product={useClientProduct()} />;
}

export function ClientLab() {
  const { sessionId } = useParams({ strict: false }) as { sessionId?: string };
  return <UserChat lab product={useClientProduct()} sessionId={sessionId} />;
}

export function UserChat(props: ChatProps = {}) {
  return <ChatSession key={JSON.stringify([props.product?.userId, props.sessionId])} {...props} />;
}

function ChatSession({ product, lab = false, sessionId }: ChatProps) {
  const navigate = useNavigate();
  const productId = product?.userId;
  const [prefs, setPrefs] = useState<UserPrefs>(initialPrefs);
  const [draftUser, setDraftUser] = useState<DemoUserId>("demo_user_normal");
  const [sessionUser, setSessionUser] = useState<DemoUserId>("demo_user_normal");
  const [query, setQuery] = useState("");
  const [session, setSession] = useState<UserSessionView | null>(null);
  const [locals, setLocals] = useState<LocalTurn[]>([]);
  const [queue, setQueue] = useState<QueueState>(emptyQueue);
  const [stageLines, setStageLines] = useState<string[]>([]);
  const [liveFills, setLiveFills] = useState<Array<{ name: string; text: string; evidence: string[] }>>([]);
  const { stream, approve, settleStream } = useAnswerStream();
  const approved = stream && stream.dialogId === undefined ? splitExitText(stream.answer) : null;
  const [remoteQuery, setRemoteQuery] = useState("");
  const [remoteFailed, setRemoteFailed] = useState(false);
  const [pending, setPending] = useState(false);
  const [loadNote, setLoadNote] = useState("");
  const [portraitOpen, setPortraitOpen] = useState(false);
  const [profileNotice, setProfileNotice] = useState(false);
  const [userNotice, setUserNotice] = useState(false);
  const [customOpen, setCustomOpen] = useState(false);
  const [draft, setDraft] = useState<ProfileDraft>(emptyDraft());
  const trackerPreview = useOpenTrackers(draft, customOpen);
  const [stick, setStick] = useState(true);
  const [discardOpen, setDiscardOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const {
    archiveItems, archiveChecked, toggleAll, toggleArchive, archiveCustom, setArchiveCustom,
    selectableCount, needsNote, refreshConfirm,
  } = useArchiveDraft(session, setSession);
  const [destination, setDestination] = useState<"new" | "load" | "profile">("new");
  const loadTarget = useRef("");
  const runningRef = useRef(false);
  const pausedRef = useRef(false);
  const queueRef = useRef(queue);
  const stopRef = useRef<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const seenDialogs = useRef<Set<number>>(new Set());
  const stageLang = useRef<AnswerLang>("zh");
  const stageIndex = useRef<Partial<Record<StageName, number>>>({});
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const asideRef = useRef<HTMLElement>(null);
  const portraitButtonRef = useRef<HTMLButtonElement>(null);
  const lang = prefs.answer_lang;


  useEffect(() => {
    document.title = "dyMed";
  }, []);

  useEffect(() => {
    setUserApiPrefix(productId ? "/home-api" : "");
    const controller = new AbortController();
    const incoming = productId && sessionId
      ? openPageSession(productId, sessionId, controller.signal)
      : fetchUserSession();
    incoming
      .then(async (view) => {
        if (controller.signal.aborted) return;
        let next = view;
        if (!productId && !asDemoUserId(view.user_id)) {
          next = await resumeDemoUser(
            { ...view.prefs, patient: "archive", patient_custom: null },
            "demo_user_normal",
          );
        }
        if (controller.signal.aborted) return;
        if (productId && next.user_id !== productId) {
          setSession(null);
          setLoadNote("会话和当前使用者不一致");
          return;
        }
        setSession(next);
        setPrefs(next.prefs);
        setLoadNote("");
        const demo = asDemoUserId(next.user_id);
        if (demo) {
          setSessionUser(demo);
          setDraftUser(demo);
        }
        seenDialogs.current = new Set(next.dialogs.map((row) => row.dialog_id));
      })
      .catch((reason: Error) => {
        if (controller.signal.aborted) return;
        if (reason instanceof UserSessionPending) setPending(true);
        else setLoadNote(reason.message);
      });
    return () => controller.abort();
  }, [productId, sessionId]);

  const revision = useRef(0);
  const applyView = useCallback((view: UserSessionView, submitted = false) => {
    if (productId && view.user_id !== productId) return;
    revision.current++;
    setSession(view);
    settleStream(view.dialogs.at(-1), submitted);
    setRemoteQuery("");
    const demo = asDemoUserId(view.user_id);
    if (demo) setSessionUser(demo);
    seenDialogs.current = new Set(view.dialogs.map((row) => row.dialog_id));
  }, [productId, settleStream]);

  const currentSession = session?.session_id;
  const audience = session?.audience;
  useEffect(() => {
    if (pending || currentSession === undefined || typeof EventSource === "undefined") return;
    const source = new EventSource(userProgressUrl());
    let closed = false;
    const sync = () => {
      if (runningRef.current || document.visibilityState === "hidden") return;
      const request = ++revision.current;
      void fetchUserSession()
        .then((view) => {
          if (!closed && !runningRef.current && request === revision.current) applyView(view);
        })
        .catch(() => undefined);
    };
    source.onopen = sync;
    document.addEventListener("visibilitychange", sync);
    window.addEventListener("focus", sync);
    source.onmessage = (event) => {
      const data = JSON.parse(String(event.data)) as {
        type?: string;
        stage?: StageName;
        state?: string;
        text?: string;
        approved?: boolean;
        items?: unknown;
      };
      if (data.type === "turn") {
        setStageLines([]);
        setLiveFills([]);
        if (!runningRef.current) setRemoteFailed(data.state === "error");
        if (data.state === "done" || data.state === "error") sync();
        if (data.state !== "done") {
          settleStream(undefined);
          setRemoteQuery("");
        }
        return;
      }
      if (data.type === "delta") {
        if (data.approved === true && data.text) {
          approve(data.text);
          setStageLines([]);
          setLiveFills([]);
        }
        return;
      }
      if (data.type === "fills") {
        if (audience !== "professional" || !Array.isArray(data.items)) return;
        const next = data.items.flatMap((item) => {
          if (!item || typeof item !== "object") return [];
          const row = item as { name?: unknown; text?: unknown; evidence?: unknown };
          if (typeof row.name !== "string" || !row.name.trim() || typeof row.text !== "string") return [];
          const evidence = Array.isArray(row.evidence)
            ? row.evidence.filter((one): one is string => typeof one === "string" && one.trim().length > 0)
            : [];
          return [{ name: row.name.trim(), text: row.text, evidence }];
        });
        if (next.length > 0) setLiveFills((prev) => [...prev, ...next]);
        return;
      }
      if (data.type === "archive") {
        if (data.state === "done") {
          const organizing = new Set([...archiveOrganizing.zh, ...archiveOrganizing.en]);
          setStageLines((prev) => prev.filter((line) => !organizing.has(line)));
          return;
        }
        if (data.text) {
          setStageLines((prev) => (prev[prev.length - 1] === data.text ? prev : [...prev, data.text as string]));
        }
        return;
      }
      if (data.type !== "stage" || !data.stage || !stageNames.includes(data.stage)) return;
      if (data.state === "start") {
        if (data.stage === "intake" && data.text && !runningRef.current) {
          setRemoteFailed(false);
          setRemoteQuery(data.text);
        }
        const picked = pickStageCopy(
          data.stage,
          stageLang.current,
          () => Math.floor(Math.random() * 4),
          stageIndex.current[data.stage],
        );
        stageIndex.current[data.stage] = picked.index;
        setStageLines((prev) => (prev[prev.length - 1] === picked.text ? prev : [...prev, picked.text]));
      }
    };
    return () => {
      closed = true;
      document.removeEventListener("visibilitychange", sync);
      window.removeEventListener("focus", sync);
      source.close();
    };
  }, [pending, currentSession, audience, applyView, approve, settleStream]);

  const followAnswer = useCallback(() => {
    if (!stick) return;
    if (endRef.current && typeof endRef.current.scrollIntoView === "function") {
      endRef.current.scrollIntoView({ block: "end" });
    }
  }, [stick]);

  useEffect(followAnswer, [followAnswer, session?.dialogs.length, locals.length, stream, stageLines.length, liveFills.length]);

  useReportClientSession(product && !lab ? session?.session_id : undefined);

  function dispatchQueue(action: Parameters<typeof queueReducer>[1]) {
    const next = queueReducer(queueRef.current, action);
    queueRef.current = next;
    setQueue(next);
    return next;
  }

  function patchLocal(clientId: string, patch: Partial<LocalTurn>) {
    setLocals((prev) => prev.map((row) => (row.clientId === clientId ? { ...row, ...patch } : row)));
  }

  function holdConfirm(view: UserSessionView) {
    const holding = view.archive_confirm.items.length > 0;
    pausedRef.current = holding;
    if (holding) dispatchQueue({ type: "pause" });
  }

  async function execute(item: QueueItem, attempt: number, releasePause: boolean, retryId?: string) {
    const before = seenDialogs.current;
    if (!attempt) stopRef.current = null;
    const scope = session?.turn_scope;
    const receipt = scope ? { turn_scope: scope, send_id: retryId ?? crypto.randomUUID().replaceAll("-", "") } : undefined;
    runningRef.current = true;
    setRemoteFailed(false);
    stageLang.current = item.prefs.answer_lang;
    const status: LocalStatus = attempt > 0 ? "retrying" : "sending";
    const note =
      text(item.prefs.answer_lang, retryId ? "checking" : attempt > 0 ? "retry" : "neutral");
    setLocals((prev) => {
      const exists = prev.some((row) => row.clientId === item.clientId);
      const row: LocalTurn = {
        clientId: item.clientId,
        query: item.query,
        prefs: item.prefs,
        status,
        note,
        detail: "",
      };
      return exists ? prev.map((itemRow) => (itemRow.clientId === item.clientId ? row : itemRow)) : [...prev, row];
    });
    setStageLines([]);
    setLiveFills([]);
    try {
      const view = await sendUserTurn({
        receipt,
        query: item.query,
        prefs: item.prefs,
        keepPatient: false,
      });
      const appeared = view.dialogs.some((row) => !before.has(row.dialog_id));
      const chain = view.archive_status !== "none";
      if (!appeared && !chain && !view.answer_failed) throw new UserRequestError(412, "请核对这一问的结果");
      runningRef.current = false;
      if (needsNote) setLoadNote("");
      if (view.answer_failed) {
        patchLocal(item.clientId, { status: "failed", note: text(item.prefs.answer_lang, "failed") });
      } else {
        setLocals((prev) => prev.filter((row) => row.clientId !== item.clientId));
      }
      applyView(view, appeared && !view.answer_failed);
      setStageLines([]);
      setLiveFills([]);
      const holding = view.archive_confirm.items.length > 0;
      if (holding) {
        pausedRef.current = true;
        dispatchQueue({ type: "pause" });
      } else if (releasePause && !stopRef.current) {
        pausedRef.current = false;
        dispatchQueue({ type: "resume" });
      }
      if (!holding) pump();
    } catch (reason) {
      if (stopRef.current === item.clientId || (reason instanceof UserRequestError && reason.reason === "已终止")) {
        runningRef.current = false;
        pausedRef.current = true;
        dispatchQueue({ type: "pause" });
        patchLocal(item.clientId, {
          status: "stopped",
          note: text(item.prefs.answer_lang, "stopped"),
          detail: "",
        });
        setStageLines([]);
        setLiveFills([]);
        return;
      }
      if (reason instanceof UserRequestError && reason.status === 409) {
        runningRef.current = false;
        pausedRef.current = true;
        dispatchQueue({ type: "pause" });
        dispatchQueue({ type: "unshift", item });
        setLocals((prev) => prev.filter((row) => row.clientId !== item.clientId));
        return;
      }
      const statusCode = reason instanceof UserRequestError ? reason.status : 0;
      const errorText = reason instanceof UserRequestError ? reason.reason : "网络错误";
      if (reason instanceof UserSessionPending) {
        runningRef.current = false;
        setPending(true);
        patchLocal(item.clientId, { status: "failed", note: text(item.prefs.answer_lang, "pending") });
        return;
      }
      const uncertain = statusCode === 0 || statusCode >= 500 || statusCode === 412;
      if ((!uncertain || receipt) && shouldRetry({ status: statusCode, error: errorText, attempt })) {
        await execute(item, attempt + 1, releasePause, uncertain ? receipt?.send_id : undefined);
        return;
      }
      if (needsNote && statusCode === 400) {
        await refreshConfirm(reason);
        setLoadNote("");
      }
      runningRef.current = false;
      if (uncertain || statusCode === 424) {
        pausedRef.current = true;
        dispatchQueue({ type: "pause" });
        patchLocal(item.clientId, {
          status: "uncertain",
          note: text(
            item.prefs.answer_lang,
            statusCode === 424 ? "libraryUnavailable" : "uncertain",
          ),
        });
        setStageLines([]);
        setLiveFills([]);
        settleStream(undefined);
        return;
      }
      const wrapped =
        statusCode === 400 && errorText !== "这一问没有通过出口"
          ? wrappedFailure(item.prefs.answer_lang, errorText)
          : { title: text(item.prefs.answer_lang, "failed"), detail: "" };
      patchLocal(item.clientId, { status: "failed", note: wrapped.title, detail: wrapped.detail });
      setStageLines([]);
      setLiveFills([]);
      if (!pausedRef.current) pump();
    }
  }

  function pump() {
    if (runningRef.current || pausedRef.current) return;
    const next = queueRef.current.items[0];
    if (!next) return;
    dispatchQueue({ type: "shift" });
    void execute(next, 0, false);
  }

  function sendItem(item: QueueItem) {
    // 有待确认条目时，后来的消息不能越过已暂停的队列。
    if (runningRef.current || (archiveItems.length > 0 && queueRef.current.items.length > 0)) {
      dispatchQueue({ type: "enqueue", item });
      return;
    }
    const release = pausedRef.current;
    void execute(item, 0, release);
  }

  function send() {
    const body = query.trim();
    if (!body || pending || stopping || !session) return;
    const snap = prefs;
    setQuery("");
    inputRef.current?.focus();
    sendItem({ clientId: nextId(), query: body, prefs: { ...snap } });
  }

  async function choosePatient(value: string) {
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
      applyView(view);
    } catch (reason) {
      const error = reason instanceof UserRequestError ? reason : new UserRequestError(0, "网络错误");
      const wrapped = wrappedFailure(lang, error.reason);
      setLoadNote(`${wrapped.title} ${wrapped.detail}`);
    }
  }

  async function cancelArchive() {
    try {
      const view = await cancelArchiveConfirm({
        operationId: session?.archive_confirm.operation_id,
        prefs,
        keepPatient: false,
      });
      applyView(view);
      setLoadNote("");
      setArchiveCustom("");
      if (!stopRef.current) {
        pausedRef.current = false;
        dispatchQueue({ type: "resume" });
        pump();
      }
    } catch (reason) {
      await refreshConfirm(reason);
      const error = reason instanceof UserRequestError ? reason : new UserRequestError(0, "网络错误");
      setLoadNote(error.reason);
    }
  }

  async function submitArchive() {
    try {
      const view = await submitArchiveConfirm({
        operationId: session?.archive_confirm.operation_id,
        labels: archiveChecked,
        custom: archiveCustom,
        prefs,
        keepPatient: false,
      });
      applyView(view);
      setLoadNote("");
      setArchiveCustom("");
      const holding = view.archive_confirm.items.length > 0;
      if (holding) {
        pausedRef.current = true;
        dispatchQueue({ type: "pause" });
      } else if (!stopRef.current) {
        pausedRef.current = false;
        dispatchQueue({ type: "resume" });
        pump();
      }
    } catch (reason) {
      await refreshConfirm(reason);
      const error = reason instanceof UserRequestError ? reason : new UserRequestError(0, "网络错误");
      setLoadNote(error.reason);
    }
  }

  function saveCustom() {
    const custom = draftToCustom(draft, trackerPreview.keys);
    const next = { ...prefs, patient: "", patient_custom: custom };
    setPrefs(next);
    setCustomOpen(false);
    setProfileNotice(true);
    void syncUserPrefs(next, false)
      .then((view) => applyView(view))
      .catch(() => undefined);
  }

  async function stop() {
    const active = locals.find((row) => row.status === "sending" || row.status === "retrying");
    if (!active || stopping) return;
    stopRef.current = active.clientId;
    setStopping(true);
    pausedRef.current = true;
    dispatchQueue({ type: "pause" });
    const before = new Set(session?.dialogs.map((row) => row.dialog_id) ?? []);
    try {
      const view = await cancelUserTurn();
      if (stopRef.current !== active.clientId) return;
      const appeared = view.dialogs.some((row) => !before.has(row.dialog_id));
      if (appeared) {
        applyView(view);
        setLocals((prev) => prev.filter((row) => row.clientId !== active.clientId));
        setStageLines([]);
        setLiveFills([]);
        return;
      }
      patchLocal(active.clientId, { status: "stopped", note: text(active.prefs.answer_lang, "stopped"), detail: "" });
      setStageLines([]);
      setLiveFills([]);
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "";
      setLoadNote(message);
    } finally {
      setStopping(false);
    }
  }

  function resume() {
    if (archiveItems.length > 0) return;
    pausedRef.current = false;
    dispatchQueue({ type: "resume" });
    pump();
  }

  async function loadProfile(profile: DemoProfileKey) {
    const currentDemo = product ? asDemoUserId(product.userId) : null;
    const userId = userIdFor(profile, currentDemo ? audienceOf(currentDemo) : audienceOf(draftUser));
    if (lab && product) {
      void navigate({ to: "/client/$userId/lab", params: { userId } });
      return;
    }
    if (userId === session?.user_id) return;
    loadTarget.current = userId;
    setDestination("profile");
    if (runningRef.current) return;
    if (queueRef.current.items.length > 0 && !discardOpen) {
      setDiscardOpen(true);
      return;
    }
    setDiscardOpen(false);
    try {
      const view = await resumeDemoUser(
        { ...prefs, patient: "archive", patient_custom: null },
        userId,
      );
      setLocals([]);
      dispatchQueue({ type: "clear" });
      setPortraitOpen(false);
      setUserNotice(false);
      applyView(view);
      holdConfirm(view);
      setPrefs(view.prefs);
      const demo = asDemoUserId(view.user_id);
      if (demo) setDraftUser(demo);
      setQuery("");
    } catch (reason) {
      const error = reason instanceof UserRequestError ? reason : new UserRequestError(0, "网络错误");
      const wrapped = wrappedFailure(lang, error.reason);
      setLoadNote(`${wrapped.title} ${wrapped.detail}`);
    }
  }

  async function freshSession() {
    setDestination("new");
    if (runningRef.current) return;
    if (queueRef.current.items.length > 0 && !discardOpen) {
      setDiscardOpen(true);
      return;
    }
    setDiscardOpen(false);
    try {
      const opening =
        !product && draftUser !== session?.user_id
          ? { ...prefs, patient: "archive" as const, patient_custom: null }
          : prefs;
      const view = await startEmptySession(opening, product ? product.userId : draftUser);
      setLocals([]);
      dispatchQueue({ type: "clear" });
      setPortraitOpen(false);
      setUserNotice(false);
      applyView(view);
      holdConfirm(view);
      setQuery("");
      if (lab && product && view.session_id) {
        void navigate({
          to: "/client/$userId/lab/$sessionId",
          params: { userId: product.userId, sessionId: view.session_id },
        });
      }
    } catch (reason) {
      const error = reason instanceof UserRequestError ? reason : new UserRequestError(0, "网络错误");
      const wrapped = wrappedFailure(lang, error.reason);
      setLoadNote(`${wrapped.title} ${wrapped.detail}`);
    }
  }

  async function openSession(sessionId: string) {
    if (!sessionId || sessionId === session?.session_id) return;
    loadTarget.current = sessionId;
    setDestination("load");
    if (runningRef.current) return;
    if (queueRef.current.items.length > 0 && !discardOpen) {
      setDiscardOpen(true);
      return;
    }
    setDiscardOpen(false);
    if (lab && product) {
      void navigate({
        to: "/client/$userId/lab/$sessionId",
        params: { userId: product.userId, sessionId },
      });
      return;
    }
    try {
      const view = await loadUserSession(sessionId);
      setLocals([]);
      dispatchQueue({ type: "clear" });
      setPortraitOpen(false);
      setUserNotice(false);
      applyView(view);
      holdConfirm(view);
      setPrefs(view.prefs);
      setQuery("");
    } catch (reason) {
      const error = reason instanceof UserRequestError ? reason : new UserRequestError(0, "网络错误");
      const wrapped = wrappedFailure(lang, error.reason);
      setLoadNote(`${wrapped.title} ${wrapped.detail}`);
    }
  }

  async function removeCurrent() {
    const sessionId = session?.session_id;
    if (runningRef.current || !sessionId) return;
    if (!deleteOpen) {
      setDeleteOpen(true);
      return;
    }
    setDeleteOpen(false);
    try {
      const view = await deleteUserSession(sessionId);
      setLocals([]);
      dispatchQueue({ type: "clear" });
      setPortraitOpen(false);
      setUserNotice(false);
      applyView(view);
      holdConfirm(view);
      setPrefs(view.prefs);
      setQuery("");
      if (lab && product) {
        void navigate({
          to: view.session_id ? "/client/$userId/lab/$sessionId" : "/client/$userId/lab",
          params: { userId: product.userId, sessionId: view.session_id },
        });
      }
    } catch (reason) {
      const error = reason instanceof UserRequestError ? reason : new UserRequestError(0, "网络错误");
      const wrapped = wrappedFailure(lang, error.reason);
      setLoadNote(`${wrapped.title} ${wrapped.detail}`);
    }
  }

  function togglePortrait() {
    setPortraitOpen((open) => {
      const next = !open;
      window.setTimeout(() => {
        if (next) asideRef.current?.focus();
        else portraitButtonRef.current?.focus();
      }, 0);
      return next;
    });
  }

  const running = locals.some((row) => row.status === "sending" || row.status === "retrying");
  const professional = session?.audience === "professional";
  const personal = contentFirst(session?.portraits.filter((slot) => slot.kind === "personal" && slot.text.trim()) ?? []);
  const medical = contentFirst(session?.portraits.filter((slot) => slot.kind === "medical" && slot.text.trim()) ?? []);
  const personalReady = personal.some((slot) => hasSlotText(slot.text));
  const medicalReady = medical.some((slot) => hasSlotText(slot.text));
  const formStatus = pending ? text(lang, "pending") : loadNote;
  const profileValue =
    customOpen || prefs.patient_custom ? "custom" : prefs.patient === "archive" ? "archive" : "__blank__";
  const routeDemo = product ? asDemoUserId(product.userId) : draftUser;
  const answerSetup = [
    product ? null : audienceOf(draftUser) === "professional" ? text(lang, "professorUser") : text(lang, "normalUser"),
    modeLabel(lang, prefs.answer_mode),
    prefs.answer_mode === "rapid" ? null : `${text(lang, "effort")} ${text(lang, prefs.reasoning_effort)}`,
    text(lang, prefs.answer_lang),
  ]
    .filter((item) => item !== null)
    .join(" · ");

  return (
    <div className={`surface-page mx-auto flex w-full max-w-6xl flex-col ${product && !lab ? "h-full" : "h-svh"}`}>
      {product && !lab ? null : (
      <header className="flex items-center justify-between gap-3 border-b bg-background px-4 py-3">
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex min-w-0 flex-col">
            <h1 className="page-title text-lg">dyMed</h1>
            {lab && product ? (
              <p className="truncate text-xs text-muted-foreground">后门：{product.userId}</p>
            ) : session ? (
              <p className="text-xs text-muted-foreground">{text(lang, "currentSession")}</p>
            ) : null}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {lab ? null : (
            <Link to="/home" className="nav-link">
              {text(lang, "healthArchive")}
            </Link>
          )}
          {professional ? (
            <Button
              ref={portraitButtonRef}
              type="button"
              variant="outline"
              className="lg:hidden"
              aria-label={portraitOpen ? text(lang, "closePortrait") : text(lang, "openPortrait")}
              onClick={togglePortrait}
            >
              {portraitOpen ? text(lang, "closePortrait") : text(lang, "openPortrait")}
            </Button>
          ) : null}
        </div>
      </header>
      )}
      {product && !lab ? null : (
      <div role="tablist" aria-label={text(lang, "userTypes")} className="flex flex-wrap gap-1 border-b px-4 py-2">
        {demoProfiles.map((item) => (
          <button
            key={item.key}
            type="button"
            role="tab"
            aria-selected={routeDemo !== null && profileOf(routeDemo) === item.key}
            disabled={running || pending}
            className={`rounded-sm px-2.5 py-1 text-sm ${
              routeDemo !== null && profileOf(routeDemo) === item.key
                ? "bg-foreground text-background"
                : "text-muted-foreground hover:bg-muted"
            }`}
            onClick={() => void loadProfile(item.key)}
          >
            {profileLabel(lang, item.key)}
          </button>
        ))}
      </div>
      )}
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <div role="tablist" aria-label={text(lang, "sessions")} className="flex min-w-0 flex-1 flex-wrap gap-1">
          {(session?.sessions ?? []).map((row) => (
            <button
              key={row.session_id}
              type="button"
              role="tab"
              aria-selected={row.session_id === session?.session_id}
              disabled={running || pending}
              className={`max-w-48 truncate rounded-sm px-2.5 py-1 text-sm ${
                row.session_id === session?.session_id ? "bg-foreground text-background" : "text-muted-foreground hover:bg-muted"
              }`}
              onClick={() => void openSession(row.session_id)}
            >
              {row.title}
            </button>
          ))}
        </div>
        <Button type="button" variant="outline" disabled={running || pending} onClick={() => void freshSession()}>
          {text(lang, "newSession")}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={running || pending || !session?.session_id}
          onClick={() => void removeCurrent()}
        >
          {text(lang, "deleteSession")}
        </Button>
        {product && !lab && professional ? (
          <Button
            ref={portraitButtonRef}
            type="button"
            variant="outline"
            className="lg:hidden"
            aria-label={portraitOpen ? text(lang, "closePortrait") : text(lang, "openPortrait")}
            onClick={togglePortrait}
          >
            {portraitOpen ? text(lang, "closePortrait") : text(lang, "openPortrait")}
          </Button>
        ) : null}
      </div>
      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <section className="flex min-h-0 min-w-0 flex-1 flex-col">
          <div
            ref={listRef}
            className="min-h-0 flex-1 overflow-y-auto px-4 py-4"
            onScroll={(event) => {
              const node = event.currentTarget;
              setStick(node.scrollHeight - node.scrollTop - node.clientHeight < 48);
            }}
          >
            <div className="mx-auto flex max-w-3xl flex-col gap-5">
              {session && session.dialogs.length === 0 && locals.length === 0 && !approved ? (
                <p className="px-1 pt-6 text-sm text-muted-foreground">{text(lang, "emptyChat")}</p>
              ) : null}
              {session?.dialogs.map((row) => (
                <ServerBubble
                  key={row.dialog_id}
                  row={row}
                  audience={session.audience}
                  lang={lang}
                  startedAt={stream?.dialogId === row.dialog_id ? stream.startedAt : undefined}
                  onGrow={followAnswer}
                />
              ))}
              {locals.map((row) => (
                <article key={row.clientId} className="msg-user border-dashed">
                  <p className="whitespace-pre-wrap text-sm">{row.query}</p>
                  {row.status === "failed" || row.status === "uncertain" || (!approved && stageLines.length === 0) ? (
                    <p role="status" className="mt-2 text-sm text-muted-foreground">
                      {row.note}
                    </p>
                  ) : null}
                  {row.detail ? <p className="text-sm text-muted-foreground">{row.detail}</p> : null}
                  {row.status === "failed" ? (
                    <Button type="button" className="mt-2" disabled={stopping} onClick={() => sendItem({ ...row, clientId: nextId() })}>
                      {text(lang, "sendAgain")}
                    </Button>
                  ) : null}
                </article>
              ))}
              {queue.items.map((item) => (
                <article key={item.clientId} className="msg-user">
                  <p className="whitespace-pre-wrap text-sm">{item.query}</p>
                  <p className="text-xs text-muted-foreground">
                    {modeLabel(item.prefs.answer_lang, item.prefs.answer_mode)} · {item.prefs.answer_lang}
                  </p>
                  <p className="text-sm">{text(item.prefs.answer_lang, "queued")}</p>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => {
                      dispatchQueue({ type: "delete", clientId: item.clientId });
                      setLocals((prev) => prev.filter((row) => row.clientId !== item.clientId));
                    }}
                  >
                    {text(lang, "delete")}
                  </Button>
                </article>
              ))}
              {remoteFailed && !locals.some((row) => row.status === "failed") ? (
                <p role="status">{text(lang, "failed")}</p>
              ) : null}
              {remoteQuery ? (
                <article className="msg-user">
                  <p className="whitespace-pre-wrap text-sm">{remoteQuery}</p>
                </article>
              ) : null}
              {approved ? (
                <article className="msg-assistant">
                  {approved.lead ? <p role="alert" className="mb-2 text-sm font-medium">{approved.lead}</p> : null}
                  <p className="whitespace-pre-wrap text-sm leading-6">
                    <StreamedText body={approved.body} startedAt={stream?.startedAt} onGrow={followAnswer} />
                  </p>
                  {approved.label ? <p className="mt-2 text-xs text-muted-foreground">{approved.label}</p> : null}
                </article>
              ) : null}
              {stageLines.length > 0 || liveFills.length > 0 ? (
                <div className="flex flex-col gap-2">
                  {stageLines.map((line, index) => (
                    <StageWait key={`${index}-${line}`} text={line} />
                  ))}
                  {contentFirst(liveFills).map((fill, index) => (
                    <SlotFillBlock key={`${index}-${fill.name}`} fill={fill} />
                  ))}
                </div>
              ) : null}
              <div ref={endRef} />
            </div>
          </div>
          {!stick ? (
            <Button type="button" variant="outline" className="mx-auto my-2" onClick={() => setStick(true)}>
              {text(lang, "latest")}
            </Button>
          ) : null}
          <form
            className="composer-dock"
            onSubmit={(event) => {
              event.preventDefault();
              send();
            }}
          >
            <div className="mx-auto flex max-w-3xl flex-col gap-2">
              <details className="text-xs text-muted-foreground">
                <summary className="cursor-pointer rounded-md px-1 py-1 hover:bg-muted">
                  {answerSetup}
                </summary>
              <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {product && !lab ? null : (
                <Field label={text(lang, "currentUser")}>
                  <Choice
                    value={audienceOf(draftUser)}
                    onChange={(value) => {
                      const next = userIdFor(profileOf(draftUser), value as Audience);
                      if (lab && product && routeDemo) {
                        void navigate({
                          to: "/client/$userId/lab",
                          params: { userId: userIdFor(profileOf(routeDemo), value as Audience) },
                        });
                        return;
                      }
                      setDraftUser(next);
                      setUserNotice(next !== sessionUser);
                    }}
                    items={[
                      ["public", text(lang, "normalUser")],
                      ["professional", text(lang, "professorUser")],
                    ]}
                  />
                </Field>
                )}
                <Field label={text(lang, "mode")}>
                  <Choice
                    value={prefs.answer_mode}
                    onChange={(value) =>
                      setPrefs((prev) => ({ ...prev, answer_mode: value as AnswerMode }))
                    }
                    items={(["rapid", "fast", "auto", "deliberate"] as AnswerMode[]).map((id) => [
                      id,
                      modeLabel(lang, id),
                    ])}
                  />
                </Field>
                {prefs.answer_mode === "rapid" ? null : (
                  <Field label={text(lang, "effort")}>
                    <Choice
                      value={prefs.reasoning_effort}
                      onChange={(value) =>
                        setPrefs((prev) => ({ ...prev, reasoning_effort: value as ReasoningEffort }))
                      }
                      items={[
                        ["low", text(lang, "low")],
                        ["high", text(lang, "high")],
                        ["max", text(lang, "max")],
                      ]}
                    />
                  </Field>
                )}
                <Field label={text(lang, "language")}>
                  <Choice
                    value={prefs.answer_lang}
                    onChange={(value) =>
                      setPrefs((prev) => ({ ...prev, answer_lang: value as AnswerLang }))
                    }
                    items={[
                      ["zh", text(lang, "zh")],
                      ["en", text(lang, "en")],
                    ]}
                  />
                </Field>
                <div className="flex flex-wrap items-center gap-3 self-end pb-1">
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={profileValue === "archive"}
                      onChange={(event) => void choosePatient(event.target.checked ? "archive" : "")}
                    />
                    <span>{text(lang, "loadArchive")}</span>
                  </label>
                  <Button
                    type="button"
                    variant={profileValue === "custom" ? "default" : "outline"}
                    onClick={() => void choosePatient("custom")}
                  >
                    {text(lang, "customProfile")}
                  </Button>
                </div>
              </div>
              <p className="mt-2">{modeHint(lang, prefs.answer_mode)}</p>
              </details>
              <p
                role="status"
                className={`text-sm ${profileValue === "archive" ? "font-medium text-primary" : "text-muted-foreground"}`}
              >
                {profileValue === "archive"
                  ? text(lang, "archiveStateLoaded")
                  : profileValue === "custom"
                    ? text(lang, "archiveStateCustom")
                    : text(lang, "skipArchive")}
              </p>
              {profileNotice ? (
                <p className="flex items-center justify-between gap-3 text-sm">
                  <span>{text(lang, "profileNotice")}</span>
                  <Button type="button" variant="outline" onClick={() => setProfileNotice(false)}>
                    {text(lang, "close")}
                  </Button>
                </p>
              ) : null}
              {userNotice ? <p className="text-sm">{text(lang, "userLater")}</p> : null}
              {archiveItems.length > 0 ? (
                <fieldset className="panel flex flex-col gap-2 text-sm">
                  <legend>{text(lang, needsNote ? "archiveRetryTitle" : "archiveTitle")}</legend>
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      disabled={!selectableCount}
                      checked={selectableCount > 0 && archiveChecked.length === selectableCount}
                      onChange={toggleAll}
                    />
                    <span>{text(lang, "archiveAll")}</span>
                  </label>
                  <RewritePane label={text(lang, "archiveResize")}>
                    {archiveItems.map((item) => (
                      <label key={item.label} className="flex items-start gap-2">
                        <input
                          type="checkbox"
                          disabled={item.committed}
                          checked={archiveChecked.includes(item.label)}
                          onChange={() => toggleArchive(item.label)}
                        />
                        <span className="flex min-w-0 flex-1 flex-col gap-1">
                          <span>{item.label}{item.committed && " · " + text(lang, "archiveCommitted")}</span>
                          {item.grouped && <span>{text(lang, "archiveGrouped")}</span>}
                          <span className="block rounded-md bg-muted px-2 py-1 text-muted-foreground">
                            <span className="font-medium">{text(lang, "archiveBefore")}</span>
                            <span className="mt-0.5 block whitespace-pre-wrap">{item.before || "—"}</span>
                          </span>
                          <span className="block rounded-md bg-foreground px-2 py-1 text-background">
                            <span className="font-medium">{text(lang, "archiveAfter")}</span>
                            {item.after.map((line, index) => (
                              <span key={index} className="mt-0.5 block whitespace-pre-wrap">{line}</span>
                            ))}
                          </span>
                        </span>
                      </label>
                    ))}
                  </RewritePane>
                  <label className="flex flex-col gap-1">
                    <span>{text(lang, "archiveCustom")}</span>
                    <input
                      className="field-control"
                      disabled={!selectableCount} value={archiveCustom}
                      onChange={(event) => setArchiveCustom(event.target.value)}
                    />
                  </label>
                  <div className="flex gap-2">
                    <Button type="button" className="flex-1" onClick={() => void submitArchive()}>
                      {text(lang, needsNote && !archiveChecked.length ? "archiveNote" : "confirm")}
                    </Button>
                    <Button type="button" variant="outline" onClick={() => void cancelArchive()}>
                      {text(lang, needsNote ? "archiveCancelPending" : "archiveCancel")}
                    </Button>
                  </div>
                </fieldset>
              ) : null}
              <Textarea
                ref={inputRef}
                value={query}
                placeholder={text(lang, "placeholder")}
                title={text(lang, "sendKeys")}
                onKeyDown={sendOnEnter}
                onChange={(event) => setQuery(event.target.value)}
              />
              <div className="flex flex-wrap gap-2">
                <Button type="submit" disabled={pending || stopping || !session || query.trim() === ""}>
                  {text(lang, "send")}
                </Button>
                {running ? (
                  <Button type="button" variant="destructive" disabled={stopping} onClick={() => void stop()}>
                    {text(lang, "stop")}
                  </Button>
                ) : null}
                {queue.paused && queue.items.length > 0 ? (
                  <Button type="button" variant="outline" disabled={stopping || archiveItems.length > 0} onClick={resume}>
                    {text(lang, "resume")}
                  </Button>
                ) : null}
              </div>
              <p role="status" className="min-h-5 text-sm">
                {formStatus || (!running && archiveResult(lang, session?.archive_status))}
              </p>
            </div>
          </form>
        </section>
        {professional ? (
          <aside
            ref={asideRef}
            tabIndex={-1}
            className={`min-h-0 w-full overflow-y-auto border-t px-4 py-4 lg:w-80 lg:border-t-0 lg:border-l ${portraitOpen ? "block" : "hidden lg:block"}`}
            aria-label={text(lang, "personal")}
          >
            {personal.length === 0 && medical.length === 0 ? (
              <p className="text-sm text-muted-foreground">{text(lang, "emptyProfile")}</p>
            ) : (
              <>
                {medicalReady ? <PortraitBlock title={text(lang, "medical")} slots={medical} /> : null}
                {personalReady ? <PortraitBlock title={text(lang, "personal")} slots={personal} /> : null}
                {!medicalReady && medical.length > 0 ? <PortraitBlock title={text(lang, "medical")} slots={medical} /> : null}
                {!personalReady && personal.length > 0 ? <PortraitBlock title={text(lang, "personal")} slots={personal} /> : null}
              </>
            )}
          </aside>
        ) : null}
      </div>
      {customOpen ? (
        <div className="fixed inset-0 z-20 flex items-end justify-center bg-black/30 p-4 sm:items-center">
          <form
            className="sheet max-h-[80vh] max-w-lg overflow-y-auto"
            onSubmit={(event) => {
              event.preventDefault();
              saveCustom();
            }}
          >
            <h2 className="mb-3 text-base font-medium">{text(lang, "customProfile")}</h2>
            <div className="flex flex-col gap-3">
              {formFields(trackerPreview.keys).map((field) => (
                <label key={field.key} className="flex flex-col gap-1 text-sm">
                  <span>{lang === "en" ? field.en : field.zh}</span>
                  {field.key === "timezone" ? (
                    <TimezoneField
                      className="field-control"
                      value={draft.timezone ?? ""}
                      onChange={(zone) => setDraft((prev) => writeDraftField(prev, "timezone", zone))}
                    />
                  ) : (
                    <input
                      className="field-control"
                      value={draft[field.key] ?? ""}
                      onChange={(event) =>
                        setDraft((prev) => writeDraftField(prev, field.key, event.target.value))
                      }
                    />
                  )}
                </label>
              ))}
            </div>
            {trackerPreview.error ? (
              <p role="status" className="mt-3 text-sm">
                {trackerPreview.error}
              </p>
            ) : null}
            <div className="mt-4 flex gap-2">
              <Button type="submit">{text(lang, "confirm")}</Button>
              <Button type="button" variant="outline" onClick={() => setCustomOpen(false)}>
                {text(lang, "close")}
              </Button>
            </div>
          </form>
        </div>
      ) : null}
      {deleteOpen ? (
        <div className="fixed inset-0 z-20 flex items-center justify-center bg-black/30 p-4">
          <div className="sheet max-w-sm">
            <p>{deleteCopy(lang)}</p>
            <div className="mt-4 flex gap-2">
              <Button type="button" onClick={() => void removeCurrent()}>
                {text(lang, "confirm")}
              </Button>
              <Button type="button" variant="outline" onClick={() => setDeleteOpen(false)}>
                {text(lang, "close")}
              </Button>
            </div>
          </div>
        </div>
      ) : null}
      {discardOpen ? (
        <div className="fixed inset-0 z-20 flex items-center justify-center bg-black/30 p-4">
          <div className="sheet max-w-sm">
            <p>{discardCopy(lang, queue.items.length, destination)}</p>
            <div className="mt-4 flex gap-2">
              <Button
                type="button"
                onClick={() =>
                  void (destination === "load"
                    ? openSession(loadTarget.current)
                    : destination === "profile"
                      ? loadProfile(profileOf(loadTarget.current as DemoUserId))
                      : freshSession())
                }
              >
                {text(lang, "confirm")}
              </Button>
              <Button type="button" variant="outline" onClick={() => setDiscardOpen(false)}>
                {text(lang, "close")}
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function rewriteCap(value: number): number {
  const cap = Math.max(rewriteMin, Math.round(window.innerHeight * rewriteView));
  return Math.min(cap, Math.max(rewriteMin, value));
}

/** 改写条目在框内滚动。底边可拖，高度不超过窗口的一部分，上面的对话留得住。 */
function RewritePane({ label, children }: { label: string; children: ReactNode }) {
  const [height, setHeight] = useState(rewriteHeight);
  const drag = useRef<{ y: number; height: number } | null>(null);

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    drag.current = { y: event.clientY, height };
    event.currentTarget.setPointerCapture(event.pointerId);
    event.preventDefault();
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    const start = drag.current;
    if (!start) return;
    setHeight(rewriteCap(start.height + (event.clientY - start.y)));
  }

  function onPointerUp() {
    drag.current = null;
  }

  return (
    <div className="flex flex-col gap-1">
      <div className="overflow-y-auto pr-1" style={{ height }}>
        <div className="flex flex-col gap-2">{children}</div>
      </div>
      <div
        role="separator"
        tabIndex={0}
        aria-orientation="horizontal"
        aria-valuemin={rewriteMin}
        aria-valuenow={height}
        aria-label={label}
        className="flex h-3 cursor-ns-resize touch-none items-center justify-center rounded-sm border border-dashed"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
          if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
          event.preventDefault();
          const step = event.key === "ArrowDown" ? 24 : -24;
          setHeight((value) => rewriteCap(value + step));
        }}
      >
        <span className="h-1 w-8 rounded-full bg-muted-foreground/40" />
      </div>
    </div>
  );
}

function SlotFillBlock({ fill }: { fill: { name: string; text: string; evidence: string[] } }) {
  return (
    <div className="font-mono text-xs leading-5 text-muted-foreground">
      <p># {fill.name}</p>
      <p className="whitespace-pre-wrap">{fill.text || "（空）"}</p>
      <p>证据: {fill.evidence.length > 0 ? fill.evidence.join(" ") : "（无）"}</p>
    </div>
  );
}

function StageWait({ text: label }: { text: string }) {
  return (
    <p role="status" className="stage-wait flex items-center gap-2 text-sm text-muted-foreground">
      <span className="stage-wait-dot" aria-hidden="true" />
      <span>{label}</span>
    </p>
  );
}

function ServerBubble({
  startedAt,
  onGrow,
  row,
  audience,
  lang,
}: {
  startedAt?: number;
  onGrow: () => void;
  row: UserSessionView["dialogs"][number];
  audience: UserSessionView["audience"];
  lang: AnswerLang;
}) {
  const parts = splitExitText(row.ai_answer);
  const counts = traceLines(row.trace, audience, lang);
  const detail = audience === "professional" ? professionalDetail(row.trace) : { recalls: [], steps: [], fills: [] };
  const showBasis = counts.length > 0 || detail.recalls.length > 0 || detail.steps.length > 0 || detail.fills.length > 0;
  return (
    <div className="flex flex-col gap-3">
      <article className="msg-user">
        <p className="whitespace-pre-wrap text-sm">{row.user_query}</p>
      </article>
      <article className="msg-assistant">
        {parts.lead ? (
          <p role="alert" className="mb-2 text-sm font-medium">
            {parts.lead}
          </p>
        ) : null}
        {parts.body ? (
          <p className="whitespace-pre-wrap text-sm leading-6">
            <StreamedText body={parts.body} startedAt={startedAt} onGrow={onGrow} />
          </p>
        ) : null}
        {showBasis ? (
          <div className="mt-2 text-sm text-muted-foreground">
            {counts.map((line) => (
              <p key={line}>{line}</p>
            ))}
            {audience === "professional" && (detail.recalls.length > 0 || detail.steps.length > 0) ? (
              <details>
                <summary>{text(lang, "basis")}</summary>
                {detail.recalls.length > 0 ? <p>{text(lang, "passageScope")}</p> : null}
                {detail.recalls.map((line, index) => (
                  <p key={`${index}-${line}`} className="whitespace-pre-wrap">
                    {line}
                  </p>
                ))}
                {detail.steps.length > 0 ? <p>{text(lang, "steps")}</p> : null}
                {detail.steps.map((name) => (
                  <p key={name}>{name}</p>
                ))}
              </details>
            ) : null}
            {audience === "professional" && detail.fills.length > 0 ? (
              <details className="mt-2">
                <summary>{text(lang, "slotFills")}</summary>
                {detail.fills.map((fill, index) => (
                  <SlotFillBlock key={`${index}-${fill.name}`} fill={fill} />
                ))}
              </details>
            ) : null}
          </div>
        ) : null}
        {parts.label ? <p className="mt-2 text-xs text-muted-foreground">{parts.label}</p> : null}
      </article>
    </div>
  );
}

function PortraitBlock({
  title,
  slots,
}: {
  title: string;
  slots: UserSessionView["portraits"];
}) {
  return (
    <section className="mb-6">
      <h2 className="mb-2 text-sm font-medium">{title}</h2>
      <dl className="flex flex-col gap-3">
        {slots.map((slot) => (
          <div key={slot.name}>
            <dt className="text-xs text-muted-foreground">{slot.name}</dt>
            <dd className="whitespace-pre-wrap text-sm">{slot.text}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="grid grid-cols-[max-content_minmax(0,1fr)] items-center gap-2 text-xs text-muted-foreground">
      <span>{label}</span>
      {children}
    </label>
  );
}

function Choice({
  value,
  items,
  onChange,
}: {
  value: string;
  items: Array<[string, string]>;
  onChange: (value: string) => void;
}) {
  const labels = Object.fromEntries(items);
  return (
    <Select items={labels} value={value} onValueChange={(next) => onChange(next ?? value)}>
      <SelectTrigger className="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {items.map(([itemValue, label]) => (
          <SelectItem key={itemValue} value={itemValue}>
            {label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
