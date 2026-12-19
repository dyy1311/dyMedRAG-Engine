function fillList(dl, rows) {
  dl.replaceChildren();
  rows.forEach(([name, value]) => {
    const dt = document.createElement("dt");
    dt.textContent = name;
    const dd = document.createElement("dd");
    dd.textContent = value || "空";
    dl.append(dt, dd);
  });
}

/** 一态正文加 session_dialog_id。 */
function fillTri(container, value) {
  const text = document.createElement("div");
  text.textContent = (value && value.text) || "空";
  const stamp = (value && value.session_dialog_id) || {};
  const mark = document.createElement("div");
  mark.className = "hint";
  mark.textContent = stamp.session_id
    ? stamp.session_id + " · 对话 " + stamp.dialog_id
    : "无戳";
  container.append(text, mark);
}

/** 画像三态的一格。previous 是按 dialog_id 排好的数组，last / current 是单态。 */
function triCell(value) {
  const cell = document.createElement("td");
  if (Array.isArray(value)) {
    if (!value.length) {
      cell.textContent = "空";
      return cell;
    }
    value.forEach((item) => {
      const block = document.createElement("div");
      fillTri(block, item);
      cell.append(block);
    });
    return cell;
  }
  if (value && typeof value === "object") {
    fillTri(cell, value);
    return cell;
  }
  cell.textContent = value || "空";
  return cell;
}

function renderBucket(node, rows) {
  node.replaceChildren();
  const list = rows || [];
  if (!list.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "召回桶是空的";
    node.append(empty);
    return;
  }
  list.forEach((row) => {
    const block = document.createElement("article");
    block.className = "hit";
    const where = document.createElement("p");
    where.className = "where";
    where.textContent = (row.book || "") + "  " + (row.text_id || "");
    const text = document.createElement("p");
    text.className = "text";
    text.textContent = row.content || "";
    block.append(where, text);
    node.append(block);
  });
}

function renderBooks(node, books) {
  node.replaceChildren();
  const entries = Object.entries(books || {});
  if (!entries.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "这一侧还没有召回";
    node.append(empty);
    return;
  }
  entries.forEach(([corpus, hits]) => {
    hits.forEach((hit) => {
      const block = document.createElement("article");
      block.className = "hit";
      const where = document.createElement("p");
      where.className = "where";
      where.textContent = corpus + "  " + (hit.title || "");
      const text = document.createElement("p");
      text.className = "text";
      text.textContent = hit.content || "";
      block.append(where, text);
      node.append(block);
    });
  });
}

function render(board) {
  document.getElementById("turn-flag").textContent = board.flag || "";
  if (!patientLocked) {
    fillList(document.getElementById("patient"), Object.entries(board.patient || {}));
  }
  fillList(document.getElementById("session-meta"), board.meta || []);

  const list = document.getElementById("steps");
  list.replaceChildren();
  (board.steps || []).forEach((row) => {
    const item = document.createElement("li");
    item.className = row.mark ? "step current" : "step";
    const needle = document.createElement("span");
    needle.className = "needle";
    const body = document.createElement("div");
    const label = document.createElement("div");
    label.className = "name";
    label.textContent = row.name;
    const text = document.createElement("p");
    text.className = "text";
    text.textContent = row.text || "空";
    body.append(label, text);
    item.append(needle, body);
    list.append(item);
  });

  document.getElementById("public-answer").textContent = board.projected || board.answer || "这一问还没有面向用户的收口";
  document.getElementById("internal").textContent = board.internal || "空";
  const tri = document.getElementById("tri-state");
  tri.replaceChildren();
  const triRows = board.tri_state || [];
  if (!triRows.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "还没有画像三态。";
    tri.append(empty);
  } else {
    const table = document.createElement("table");
    table.className = "tri";
    const head = document.createElement("tr");
    ["槽", "previous", "last", "current"].forEach((label) => {
      const cell = document.createElement("th");
      cell.textContent = label;
      head.append(cell);
    });
    table.append(head);
    triRows.forEach((row) => {
      const line = document.createElement("tr");
      line.append(
        triCell(row.name),
        triCell(row.previous),
        triCell(row.last),
        triCell(row.current),
      );
      table.append(line);
    });
    tri.append(table);
  }
  const intentNode = document.getElementById("portrait-intent");
  const intent = board.portrait_intent || "";
  intentNode.textContent = intent ? ("态度 " + intent) : "还没有跑画像链。";
  fillList(
    document.getElementById("portrait-followup"),
    Object.entries(board.followup || {})
  );
  const prev = document.getElementById("previous-echo");
  prev.replaceChildren();
  (board.previous_echo || []).forEach((block) => {
    const p = document.createElement("p");
    p.className = "hint";
    const text = block.text || block.query || "";
    const answer = block.answer ? ("\n回答：" + block.answer) : "";
    p.textContent = "dialog_id=" + (block.dialog_id || "") + " theme=" + (block.theme_id || "") + "  " + text + answer;
    prev.append(p);
  });
  if (!(board.previous_echo || []).length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "还没有用户动作。";
    prev.append(empty);
  }
  document.getElementById("session-log").textContent = board.log_record
    ? JSON.stringify(board.log_record, null, 2) : "";
  document.getElementById("model-raw").textContent = board.model_raw
    ? JSON.stringify(board.model_raw, null, 2) : "";
  const harness = board.harness;
  document.getElementById("host-parse").textContent = harness ? JSON.stringify({
    rewrite: harness.rewrite || [],
    self_review: harness.self_review || {},
    chain_ok: harness.ok === true,
    session_theme_id: board.session_theme_id,
    rethink_pre_review: board.rethink_pre_review,
    recall_bucket: board.recall_bucket,
  }, null, 2) : "";
  const pending = board.pending_replies || [];
  const pendingNode = document.getElementById("pending-note");
  if (pendingNode) {
    pendingNode.textContent = pending.length
      ? ("补充窗口：" + pending.map((text, index) => (index + 1) + ". " + text).join("  "))
      : "补充窗口是空的。";
  }
  renderBucket(document.getElementById("bucket"), board.recall_bucket);
  renderBooks(document.getElementById("opening"), board.opening_recall);
  renderBooks(document.getElementById("appended"), board.appended_recall);

  const sk = document.getElementById("skeleton");
  sk.replaceChildren();
  (board.steps_code || []).forEach((row) => {
    const p = document.createElement("p");
    const dot = document.createElement("span");
    dot.className = row.state === "filled" ? "dot filled" : "dot";
    p.append(dot, document.createTextNode(
      row.name + (row.state === "filled" ? " 已有函数体" : " 还是空的")
    ));
    sk.append(p);
  });
}

function setSelect(select, value) {
  if (!value) return;
  select.value = value;
}

function fillNames(select, names, blank) {
  select.replaceChildren();
  if (blank) {
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = blank;
    select.append(empty);
  }
  (names || []).forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.append(option);
  });
}

function syncStateField(form) {
  const chainOn = form.chain.value === "on";
  if (chainOn) {
    form.enable_thinking.value = "on";
    form.enable_thinking.disabled = true;
  } else {
    form.enable_thinking.disabled = false;
  }
  form.patient.required = false;
}

const form = document.getElementById("run-form");
const statusNode = document.getElementById("run-status");
const traceNode = document.getElementById("trace");
const thinkEmpty = document.getElementById("think-empty");
let currentThink = null;
let currentAction = null;
let patientLocked = false;
let lastDemoQuestion = "";
let stream = null;
let settled = false;

function showTrace() {
  thinkEmpty.hidden = true;
}

function resetTrace() {
  currentThink = null;
  currentAction = null;
  traceNode.replaceChildren();
  thinkEmpty.hidden = false;
}

function appendThink(text) {
  showTrace();
  if (!currentThink) {
    currentAction = null;
    const box = document.createElement("details");
    box.className = "think-turn";
    box.open = true;
    const summary = document.createElement("summary");
    summary.textContent = "思维";
    const pre = document.createElement("pre");
    box.append(summary, pre);
    traceNode.append(box);
    currentThink = pre;
  }
  currentThink.textContent += text;
}

function appendAction(text) {
  showTrace();
  currentThink = null;
  if (!currentAction) {
    const box = document.createElement("details");
    box.className = "action-turn";
    box.open = true;
    const summary = document.createElement("summary");
    summary.textContent = "动作";
    const pre = document.createElement("pre");
    box.append(summary, pre);
    traceNode.append(box);
    currentAction = pre;
  }
  currentAction.textContent += text;
}

function appendLine(text) {
  showTrace();
  currentThink = null;
  currentAction = null;
  const p = document.createElement("p");
  p.className = "trace-line";
  p.textContent = text.replace(/\n+$/, "");
  if (p.textContent) traceNode.append(p);
}

function closeStream() {
  if (stream) {
    stream.close();
    stream = null;
  }
}

function finishRun(ok, message) {
  if (settled) return;
  settled = true;
  closeStream();
  form.querySelectorAll("button").forEach((button) => {
    button.disabled = false;
  });
  statusNode.textContent = message;
  if (!ok) return;
  fetch("/api/board")
    .then((res) => res.json())
    .then((board) => {
      patientLocked = false;
      render(board);
      const picked = form.patient.value;
      if (picked) loadPatientPreview(picked, false);
    });
}

function watchStream() {
  closeStream();
  stream = new EventSource("/api/events");
  stream.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.kind === "thinking") {
      appendThink(msg.text || "");
      statusNode.textContent = "正在写思考。";
      return;
    }
    if (msg.kind === "content") {
      appendAction(msg.text || "");
      return;
    }
    if (msg.kind === "line") {
      appendLine(msg.text || "");
      return;
    }
    if (msg.kind === "done") {
      finishRun(true, "这一问已结束。");
      return;
    }
    if (msg.kind === "error") {
      finishRun(false, msg.text || "这一问失败");
      return;
    }
    if (msg.kind === "idle") {
      finishRun(false, "这一问没有过程通道。");
    }
  };
  stream.onerror = () => {
    if (settled || !stream) return;
    closeStream();
    fetch("/api/job")
      .then((res) => res.json())
      .then((job) => {
        if (job.state === "done") finishRun(true, "这一问已结束。");
        else if (job.state === "error") finishRun(false, job.error || "这一问失败");
        else finishRun(false, "思考过程连接中断。");
      })
      .catch((err) => finishRun(false, "思考过程连接中断：" + err.message));
  };
}

function loadPatientPreview(name, fillQuery) {
  const source = document.getElementById("patient-source");
  if (!name) {
    patientLocked = false;
    lastDemoQuestion = "";
    source.textContent = "未载入个体槽。无状态可以不选。";
    fillList(document.getElementById("patient"), []);
    return;
  }
  fetch("/api/patient?name=" + encodeURIComponent(name))
    .then(async (res) => {
      const payload = await res.json();
      if (!res.ok) throw new Error(payload.error || ("个体槽 " + res.status));
      patientLocked = true;
      source.textContent = "已预载 " + payload.name + "。思考链不能改这些槽。";
      fillList(document.getElementById("patient"), Object.entries(payload.slots || {}));
      const demoQ = payload.question || "";
      if (fillQuery && demoQ && (!form.query.value.trim() || form.query.value === lastDemoQuestion)) {
        form.query.value = demoQ;
      }
      lastDemoQuestion = demoQ;
    })
    .catch((err) => {
      source.textContent = err.message;
    });
}

function startAction(action) {
  syncStateField(form);
  const text = form.query.value.trim();
  if (action !== "confirm" && !text) {
    statusNode.textContent = "先在对话框里写这一句。";
    return;
  }
  const body = {
    action: action,
    query: text,
    intent: form.intent.value,
    chain: form.chain.value,
    state: form.patient.value ? "stateful" : "stateless",
    trace: form.trace.value,
    one_sentence_chain: form.one_sentence_chain.checked,
    fill_mode: form.fill_mode.value,
    reasoning_effort: form.reasoning_effort.value,
    enable_thinking: form.enable_thinking.value,
    answer_lang: form.answer_lang.value,
    patient: form.patient.value,
  };
  form.querySelectorAll("button").forEach((button) => {
    button.disabled = true;
  });
  settled = false;
  statusNode.textContent = action === "followup" ? "正在记入补充窗口。" : "正在提交。";
  if (action !== "followup") resetTrace();
  fetch("/api/run", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  })
    .then(async (res) => {
      const payload = await res.json();
      if (!res.ok) throw new Error(payload.error || ("提交失败 " + res.status));
      statusNode.textContent = action === "followup" ? "已记入补充窗口。" : "正在跑这一问。";
      watchStream();
    })
    .catch((err) => {
      form.querySelectorAll("button").forEach((button) => {
        button.disabled = false;
      });
      statusNode.textContent = err.message;
    });
}

form.addEventListener("submit", (event) => event.preventDefault());
form.querySelectorAll("button[data-action]").forEach((button) => {
  button.addEventListener("click", () => startAction(button.dataset.action));
});

form.chain.addEventListener("change", () => syncStateField(form));
form.intent.addEventListener("change", () => syncStateField(form));
form.patient.addEventListener("change", () => loadPatientPreview(form.patient.value, true));

Promise.all([
  fetch("/api/options").then((res) => {
    if (!res.ok) throw new Error("选项 " + res.status);
    return res.json();
  }),
  fetch("/api/board").then((res) => {
    if (!res.ok) throw new Error("画面 " + res.status);
    return res.json();
  }),
])
  .then(([options, board]) => {
    setSelect(form.chain, options.chain);
    setSelect(form.reasoning_effort, options.reasoning_effort);
    setSelect(form.enable_thinking, options.enable_thinking);
    setSelect(form.answer_lang, options.answer_lang);
    setSelect(form.trace, options.trace);
    fillNames(form.patient, options.patients, "不载入");
    syncStateField(form);
    render(board);
  })
  .catch((err) => {
    statusNode.textContent = "读调试数据失败：" + err.message;
  });
