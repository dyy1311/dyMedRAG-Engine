// 帧循环和会诊室画面。事件仍然是 { t, kind, source, text }，时间是唯一锚点。
// 剧本不再写死：世界事件和两位医师的发言由会话模块送进来。

import { DOCTOR_A, DOCTOR_B, PAL_A, PAL_B, PAL_P, PATIENT } from "./sprites";

export type Kind = "speak" | "act" | "world";

export type RoomEvent = {
  t: number;
  kind: Kind;
  source: string;
  text: string;
  rest?: boolean;
};

const W = 640;
const H = 400;
const SCALE = 4;
const HORIZON = 300;
// 整页会诊室放大 2 倍。嵌进 /pixel 时用 1 倍，尺寸写在调用处。
const HOLD = 5.5;
// 槽位往往在一秒内到齐。对话框不跟到达时刻走，先排进队列，一句说完、淡出，再放下一句。
const SPEECH_HOLD = 1.8;
const SPEECH_PER_CHAR = 0.045;
const SPEECH_HOLD_MAX = 6;
const SPEECH_FADE = 0.9;
const SPEECH_GAP = 0.4;
const SPEECH_PAGE = 72;
const KIND_LABEL: Record<Kind, string> = { speak: "发言", act: "动作", world: "世界事件" };
const WHO: Record<string, "A" | "B"> = { "病史汇报医师": "A", "高年资医师": "B" };

const POS = { ax: 88, bx: 552, feet: 356, px: 308, pFeet: 280 };

type Face = { text: string; until: number };
type SpeechLine = { key: "A" | "B"; text: string; rest?: boolean; cue?: boolean };
type ShownSpeech = SpeechLine & { phase: "hold" | "fade"; left: number };

function speechPages(text: string): string[] {
  const clean = text.replace(/\s+/g, "").trim();
  if (!clean) return [];
  const pages: string[] = [];
  let rest = clean;
  while (rest.length > SPEECH_PAGE) {
    let cut = -1;
    for (const mark of ["。", "！", "？", "；", "，", "、"]) {
      const at = rest.lastIndexOf(mark, SPEECH_PAGE);
      if (at >= 8) {
        cut = at + 1;
        break;
      }
    }
    if (cut < 0) cut = SPEECH_PAGE;
    pages.push(rest.slice(0, cut));
    rest = rest.slice(cut);
  }
  if (rest) pages.push(rest);
  return pages;
}

export type Room = {
  clock: number;
  playing: boolean;
  admit(ev: RoomEvent): void;
  clear(): void;
  silence(): void;
  ask(text: string): void;
  releaseAnswer(): void;
  /** 当前这句说完后留在台上，不再淡出。 */
  holdLast(): void;
  /** 阶段提示。打断当前这句，不留在回答后面。 */
  cue(source: string, text: string): void;
  /** 把回答按页排进对话框。第一页会换掉还停着的阶段提示。 */
  answer(source: string, text: string): void;
  /** 回答说完后，留住最后一页，不再停在阶段提示上。 */
  finishAnswer(): void;
  setSpeechRate(rate: number): void;
  dispose(): void;
};

export type RoomMount = {
  root: ParentNode;
  /** full 是独立会诊室整页。stage 只留画布、气泡和姓名牌。 */
  layout: "full" | "stage";
  keys: boolean;
  view: number;
};

export function mountRoom(mount: RoomMount): Room {
  const { root, layout, keys, view } = mount;
  const full = layout === "full";

  function must<T extends HTMLElement>(id: string): T {
    const el = root.querySelector<T>("#" + id);
    if (!el) throw new Error("缺少 " + id);
    return el;
  }

  const canvas = must<HTMLCanvasElement>("room");
  const ctxOrNull = canvas.getContext("2d");
  if (!ctxOrNull) throw new Error("这台浏览器没有平面画布");
  const ctx: CanvasRenderingContext2D = ctxOrNull;
  ctx.imageSmoothingEnabled = false;

  const stage = must<HTMLElement>("stage");
  const boardText = must<HTMLElement>("board-text");
  const log = full ? must<HTMLOListElement>("log") : null;
  const track = full ? must<HTMLElement>("track") : null;
  const playhead = full ? must<HTMLElement>("playhead") : null;
  const clockEl = full ? must<HTMLElement>("clock") : null;
  const stateEl = full ? must<HTMLElement>("state") : null;
  const pauseBtn = full ? must<HTMLButtonElement>("pause") : null;
  const progressEl = full ? must<HTMLElement>("progress") : null;
  const events: RoomEvent[] = [];
  const ticks: HTMLElement[] = [];
  let clock = 0;
  let cursor = 0;
  let playing = false;
  let speed = 1;
  let speechRate = 1;
  let last = 0;

  function scaled(seconds: number): number {
    return seconds / speechRate;
  }

  function holdFor(text: string): number {
    return scaled(Math.min(SPEECH_HOLD_MAX, SPEECH_HOLD + text.length * SPEECH_PER_CHAR));
  }
  let raf = 0;
  const live: Record<"A" | "B", { act: Face | null }> = {
    A: { act: null },
    B: { act: null },
  };
  const pending: SpeechLine[] = [];
  let shown: ShownSpeech | null = null;
  let gap = 0;
  let patientText = "";
  let patientOpen = false;
  let answerSettled = false;

  function formatClock(sec: number): string {
    const t = 8 * 3600 + Math.max(0, Math.floor(sec));
    const h = Math.floor(t / 3600) % 24;
    const m = Math.floor((t % 3600) / 60);
    const s = t % 60;
    return [h, m, s].map((n) => String(n).padStart(2, "0")).join(":");
  }

  function duration(): number {
    if (!events.length) return 6;
    return events[events.length - 1].t + 6;
  }

  function pin(id: string, x: number, y: number): void {
    const el = must<HTMLElement>(id);
    el.style.left = x * view + "px";
    el.style.top = y * view + "px";
  }

  function placeOverlays(): void {
    const docTop = POS.feet - DOCTOR_A.length * SCALE;
    const patTop = POS.pFeet - PATIENT.length * SCALE;
    pin("badge-A", POS.ax, docTop + 8);
    pin("badge-B", POS.bx, docTop + 8);
    pin("name-A", POS.ax, docTop);
    pin("name-B", POS.bx, docTop);
    pin("dialog-P", POS.px, patTop);
  }

  function blit(rows: string[], left: number, top: number, pal: Record<string, string>): void {
    for (let j = 0; j < rows.length; j++) {
      const row = rows[j];
      for (let i = 0; i < row.length; i++) {
        const ch = row[i];
        if (ch === ".") continue;
        ctx.fillStyle = pal[ch];
        ctx.fillRect(left + i * SCALE, top + j * SCALE, SCALE, SCALE);
      }
    }
  }

  function drawActor(
    rows: string[],
    centerX: number,
    feetY: number,
    pal: Record<string, string>,
    phase: number,
    talking: boolean,
  ): void {
    const h = rows.length * SCALE;
    const left = centerX - (rows[0].length * SCALE) / 2;
    const wave = clock * (talking ? 16 : 6) + phase;
    const bob = Math.sin(wave) > 0 ? 0 : SCALE;
    const top = feetY - h - bob;
    ctx.fillStyle = "#b7a07e";
    ctx.fillRect(centerX - SCALE * 5, feetY - SCALE, SCALE * 10, SCALE);
    blit(rows, left, top, pal);
  }

  function fill(x: number, y: number, w: number, h: number, color: string): void {
    ctx.fillStyle = color;
    ctx.fillRect(x, y, w, h);
  }

  function drawRoom(): void {
    fill(0, 0, W, HORIZON, "#d5e2dc");
    fill(0, HORIZON - 16, W, 16, "#c3cfc9");
    fill(0, HORIZON, W, H - HORIZON, "#c6b396");
    fill(0, HORIZON, W, SCALE, "#a89070");
    for (let x = 0; x < W; x += SCALE * 8) {
      fill(x, HORIZON, SCALE, H - HORIZON, "#b7a484");
    }
    fill(32, 24, 80, 64, "#f7f5f0");
    fill(36, 28, 72, 56, "#9ec3d4");
    fill(70, 28, 4, 56, "#f7f5f0");
    fill(36, 54, 72, 4, "#f7f5f0");
    fill(588, 36, 40, 112, "#7d6249");
    fill(594, 44, 28, 40, "#c4a882");
    fill(594, 92, 28, 40, "#c4a882");
    fill(616, 60, 4, 4, "#1c2422");
    fill(616, 108, 4, 4, "#1c2422");
  }

  function drawBed(): void {
    fill(208, 168, 16, 132, "#7d6249");
    fill(208, 284, 212, 16, "#7d6249");
    fill(224, 248, 188, 36, "#f7f5f0");
    fill(228, 232, 64, 32, "#fffdf8");
    fill(456, 216, 8, 84, "#7d6249");
    fill(436, 196, 48, 32, "#1c2422");
    fill(440, 200, 40, 20, "#9ec3d4");
    const n = Math.floor(clock * 4) % 6;
    fill(444 + n * 4, 208, 12, 4, "#1f6f66");
  }

  function isTalking(key: "A" | "B"): boolean {
    return !!(shown && shown.key === key && shown.phase === "hold");
  }

  function dropSpeech(): void {
    pending.splice(0, pending.length);
    shown = null;
    gap = 0;
  }

  function speechClosed(): boolean {
    return pending.some((line) => line.rest) || shown?.rest === true;
  }

  function startNext(): void {
    const next = pending.shift();
    if (!next) return;
    shown = { key: next.key, text: next.text, phase: "hold", left: holdFor(next.text), rest: next.rest };
  }

  function enqueueSpeech(key: "A" | "B", text: string, rest = false): void {
    if (speechClosed()) return;
    const pages = speechPages(text);
    pages.forEach((page, index) => {
      pending.push({ key, text: page, rest: rest && index === pages.length - 1 });
    });
    if (!shown && gap <= 0) startNext();
  }

  function advanceSpeech(dt: number): void {
    if (shown?.rest) return;
    if (shown) {
      shown.left -= dt;
      if (shown.left <= 0) {
        if (shown.phase === "hold") {
          shown.phase = "fade";
          shown.left = scaled(SPEECH_FADE);
        } else {
          shown = null;
          gap = scaled(SPEECH_GAP);
        }
      }
    }
    if (!shown) {
      if (gap > 0) gap -= dt;
      if (gap <= 0) startNext();
    }
  }

  function draw(): void {
    drawRoom();
    drawBed();
    drawActor(PATIENT, POS.px, POS.pFeet, PAL_P, 2, patientOpen && !shown);
    fill(284, 268, 88, 16, "#5d8494");
    drawActor(DOCTOR_A, POS.ax, POS.feet, PAL_A, 0, isTalking("A"));
    drawActor(DOCTOR_B, POS.bx, POS.feet, PAL_B, 1.4, isTalking("B"));
  }

  function renderClock(): void {
    if (!clockEl || !playhead) return;
    clockEl.textContent = formatClock(clock);
    playhead.style.left = Math.min(100, (clock / duration()) * 100) + "%";
  }

  function renderProgress(): void {
    if (!progressEl) return;
    progressEl.textContent = cursor + " / " + events.length;
  }

  function speechBusy(): boolean {
    if (shown?.rest && pending.length === 0) return false;
    return shown !== null || pending.length > 0 || gap > 0;
  }

  function renderTransport(): void {
    if (!stateEl || !pauseBtn) return;
    const ended = !playing && events.length > 0 && cursor >= events.length && !speechBusy();
    if (ended) {
      stateEl.textContent = "本段已结束";
      pauseBtn.textContent = "已结束";
      pauseBtn.disabled = true;
    } else if (playing) {
      stateEl.textContent = "进行中";
      pauseBtn.textContent = "暂停";
      pauseBtn.disabled = false;
    } else {
      stateEl.textContent = "已暂停";
      pauseBtn.textContent = "继续";
      pauseBtn.disabled = false;
    }
  }

  function syncFaces(): void {
    const speaker = shown ? shown.key : "";
    (["A", "B"] as const).forEach((key) => {
      const actor = live[key];
      const badge = must<HTMLElement>("badge-" + key);
      badge.hidden = !(actor.act && clock < actor.act.until);
      must<HTMLElement>("name-" + key).classList.toggle("talking", speaker === key);
    });
    maybeHidePatient();
    const bubble = must<HTMLElement>("dialog-P");
    bubble.hidden = !patientOpen;
    must<HTMLElement>("dialog-P-text").textContent = patientOpen ? patientText : "";
    const dialog = must<HTMLElement>("dialog");
    const name = must<HTMLElement>("dialog-name");
    const text = must<HTMLElement>("dialog-text");
    dialog.hidden = !shown;
    if (shown) {
      dialog.dataset.who = shown.key;
      name.textContent = shown.key === "A" ? "病史汇报医师" : "高年资医师";
      text.textContent = shown.text;
      dialog.style.opacity = shown.phase === "hold" ? "1" : String(Math.max(0, shown.left / SPEECH_FADE));
    } else {
      delete dialog.dataset.who;
      name.textContent = "";
      text.textContent = "";
      dialog.style.opacity = "";
    }
  }

  function appendLog(ev: RoomEvent): void {
    if (!log) return;
    const li = document.createElement("li");
    li.className = ev.kind;
    const time = document.createElement("time");
    time.textContent = formatClock(ev.t);
    const who = document.createElement("b");
    who.textContent = ev.source;
    const kind = document.createElement("em");
    kind.textContent = KIND_LABEL[ev.kind];
    const text = document.createElement("span");
    text.textContent = ev.text;
    if (ev.kind === "world") li.dataset.dialog = "dialog-P";
    li.append(time, who, kind, text);
    const prev = log.querySelector(".current");
    if (prev) prev.classList.remove("current");
    li.classList.add("current");
    const stick = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
    log.appendChild(li);
    if (stick) log.scrollTop = log.scrollHeight;
  }

  function present(ev: RoomEvent, index: number): void {
    const key = WHO[ev.source];
    if (key && ev.kind === "speak") enqueueSpeech(key, ev.text, ev.rest === true);
    if (key && ev.kind === "act") live[key].act = { text: ev.text, until: ev.t + HOLD };
    if (ev.kind === "world") {
      patientText = ev.text;
      patientOpen = true;
      boardText.textContent = ev.text;
    }
    // 舞台布局没有时间轴，刻度只在完整诊室里存在
    if (ticks[index]) ticks[index].classList.add("lit");
    appendLog(ev);
    renderProgress();
    syncFaces();
  }

  function addTick(ev: RoomEvent): void {
    if (!track) return;
    const mark = document.createElement("i");
    mark.className = "tick " + ev.kind;
    mark.style.left = (ev.t / duration()) * 100 + "%";
    mark.title = formatClock(ev.t) + " " + ev.source;
    track.appendChild(mark);
    ticks.push(mark);
    ticks.forEach((tick, i) => {
      tick.style.left = (events[i].t / duration()) * 100 + "%";
    });
  }

  function catchUp(): void {
    while (cursor < events.length && events[cursor].t <= clock) {
      present(events[cursor], cursor);
      cursor += 1;
    }
  }

  function maybeHidePatient(): void {
    if (!patientOpen || !answerSettled || speechBusy()) return;
    if (cursor < events.length) return;
    patientOpen = false;
  }

  function ask(text: string): void {
    const trimmed = text.trim();
    if (!trimmed) return;
    answerSettled = false;
    admit({ t: clock, kind: "world", source: "世界", text: trimmed });
  }

  function releaseAnswer(): void {
    answerSettled = true;
    syncFaces();
  }

  function holdLast(): void {
    if (shown) shown.rest = true;
  }

  function pushPages(source: string, text: string, restLast: boolean): void {
    const key = WHO[source];
    if (!key) return;
    const pages = speechPages(text);
    pages.forEach((page, index) => {
      pending.push({ key, text: page, rest: restLast && index === pages.length - 1 });
    });
    if (!shown && gap <= 0) startNext();
    playing = true;
  }

  function cue(source: string, text: string): void {
    const spoken = text.trim();
    if (!spoken) return;
    dropSpeech();
    pushPages(source, spoken, false);
    if (shown) shown.cue = true;
    else if (pending.length) pending[pending.length - 1].cue = true;
  }

  function answer(source: string, text: string): void {
    const spoken = text.trim();
    if (!spoken) return;
    if (shown?.cue || pending.some((line) => line.cue)) dropSpeech();
    pushPages(source, spoken, false);
  }

  function finishAnswer(): void {
    const lastLine = pending[pending.length - 1];
    if (lastLine && !lastLine.cue) lastLine.rest = true;
    else if (shown && !shown.cue) shown.rest = true;
  }

  function setSpeechRate(rate: number): void {
    if (rate > 0) speechRate = rate;
  }

  function reset(play: boolean): void {
    clock = 0;
    cursor = 0;
    playing = false;
    last = performance.now();
    live.A = { act: null };
    live.B = { act: null };
    dropSpeech();
    patientOpen = false;
    patientText = "";
    answerSettled = play && events.length > 0;
    log?.replaceChildren();
    ticks.forEach((tick) => tick.classList.remove("lit"));
    boardText.textContent = events.length ? "这一主题还没有输入。" : boardText.textContent;
    if (!events.length) boardText.textContent = "这一主题还没有输入。";
    syncFaces();
    renderProgress();
    renderClock();
    if (play) {
      catchUp();
      playing = events.length > 0;
    }
    renderTransport();
  }

  function clear(): void {
    events.splice(0, events.length);
    ticks.forEach((tick) => tick.remove());
    ticks.splice(0, ticks.length);
    boardText.textContent = "这一主题还没有输入。";
    reset(false);
  }

  function silence(): void {
    dropSpeech();
    syncFaces();
  }

  function admit(ev: RoomEvent): void {
    events.push(ev);
    addTick(ev);
    catchUp();
    playing = true;
    renderTransport();
  }

  function toggle(): void {
    if (!playing && cursor >= events.length && !speechBusy()) return;
    playing = !playing;
    last = performance.now();
    renderTransport();
  }

  function step(): void {
    if (cursor >= events.length) return;
    playing = false;
    clock = events[cursor].t;
    present(events[cursor], cursor);
    cursor += 1;
    renderClock();
    renderTransport();
  }

  function frame(now: number): void {
    if (!last) last = now;
    const realDt = Math.min(0.1, (now - last) / 1000);
    last = now;
    if (playing) {
      const scriptDone = cursor >= events.length && clock >= duration();
      if (!scriptDone) clock += realDt * speed;
      catchUp();
      advanceSpeech(realDt * speed);
      if (scriptDone && !speechBusy()) {
        clock = duration();
        playing = false;
        renderTransport();
      }
    }
    syncFaces();
    renderClock();
    draw();
    raf = requestAnimationFrame(frame);
  }

  function onKey(e: KeyboardEvent): void {
    const target = e.target;
    if (target instanceof HTMLElement && target.closest("button, textarea, select, input")) return;
    if (e.code === "Space") {
      if (e.repeat) return;
      e.preventDefault();
      toggle();
    } else if (e.code === "ArrowRight") {
      e.preventDefault();
      step();
    }
  }

  placeOverlays();
  stage.classList.add("is-ready");
  if (full && pauseBtn) {
    root.querySelectorAll<HTMLButtonElement>("[data-speed]").forEach((btn) => {
      btn.addEventListener("click", () => {
        speed = Number(btn.dataset.speed);
        root.querySelectorAll("[data-speed]").forEach((other) => {
          other.setAttribute("aria-pressed", other === btn ? "true" : "false");
        });
      });
    });
    pauseBtn.addEventListener("click", toggle);
    must<HTMLButtonElement>("step").addEventListener("click", step);
    must<HTMLButtonElement>("replay").addEventListener("click", () => reset(true));
  }
  if (keys) window.addEventListener("keydown", onKey);
  reset(false);
  raf = requestAnimationFrame(frame);

  return {
    get clock() { return clock; },
    get playing() { return playing; },
    set playing(value: boolean) {
      playing = value;
      last = performance.now();
      renderTransport();
    },
    admit,
    clear,
    silence,
    ask,
    releaseAnswer,
    holdLast,
    cue,
    answer,
    finishAnswer,
    setSpeechRate,
    dispose() {
      cancelAnimationFrame(raf);
      if (keys) window.removeEventListener("keydown", onKey);
    },
  };
}
