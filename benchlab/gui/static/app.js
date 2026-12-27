// benchlab GUI. Plain JS, no build step. The server (benchlab/gui/server.py) does the work;
// this file keeps the schedule board, drag-and-drop and the progress view.
"use strict";

const $ = (sel) => document.querySelector(sel);
const STEPS = ["test_init", "test_setup", "test_execute", "test_cleanup"];
const STEP_LABEL = { test_init: "init", test_setup: "setup", test_execute: "execute", test_cleanup: "cleanup" };
const FINISHED = new Set(["passed", "failed", "skipped"]);
const STORE = "benchlab.board.v1";
const DISMISSED = "benchlab.dismissed";
const HOST_COLORS = ["#6d8cff", "#3ccf8e", "#f2b84b", "#ff7ab6", "#4fd1e8", "#b48cff", "#ff9b5e", "#9be15d", "#ff6b6b", "#5ea8ff"];

const S = {
  hosts: [],          // inventory, from the server
  bench: {},          // name -> {name, suite, os, options}
  found: [],          // last scan
  online: {},         // hostname -> bool
  lanes: [],          // edit mode: [{host, items: [benchmark name]}]
  settings: { runs: 3, cooldown: 60, suite: false, skip: false },
  job: null,          // run view: see newRun()
  since: 0,
  polling: false,
};

// ------------------------------------------------------------ helpers
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false || (k === "hidden" && !v)) continue;
    if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") el.style.cssText = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  return el;
}

async function api(path, body) {
  const opts = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function toast(msg, kind = "") {
  const t = h("div", { class: `toast ${kind}` }, msg);
  $("#toasts").append(t);
  setTimeout(() => t.remove(), kind === "bad" ? 7000 : 3500);
}

function osBadge(os) {
  const label = { linux: "LNX", windows: "WIN", local: "LOC" }[os] || "?";
  return h("span", { class: `os-badge os-${os || "unknown"}`, title: os || "unknown" }, label);
}

function hostByName(name) { return S.hosts.find((x) => x.hostname === name); }
function supports(benchName, host) { const b = S.bench[benchName]; return !!(b && host && b.os.includes(host.os)); }
function hostColor(name) {
  const names = S.job ? Object.keys(S.job.hosts) : S.lanes.map((l) => l.host);
  const i = Math.max(0, names.indexOf(name));
  return HOST_COLORS[i % HOST_COLORS.length];
}
function fmtTime(sec) {
  sec = Math.max(0, Math.round(sec));
  const m = Math.floor(sec / 60), s = sec % 60, hh = Math.floor(m / 60);
  return hh ? `${hh}h ${m % 60}m` : m ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
}

function save() {
  localStorage.setItem(STORE, JSON.stringify({ lanes: S.lanes, settings: S.settings }));
}
function restore() {
  try {
    const d = JSON.parse(localStorage.getItem(STORE) || "{}");
    if (Array.isArray(d.lanes)) S.lanes = d.lanes.filter((l) => l && typeof l.host === "string" && Array.isArray(l.items));
    if (d.settings) Object.assign(S.settings, d.settings);
  } catch { /* fresh start */ }
}

function confirmDialog(title, body, okLabel = "OK") {
  const dlg = $("#confirm-dialog");
  $("#confirm-title").textContent = title;
  $("#confirm-body").replaceChildren(body);
  $("#confirm-ok").textContent = okLabel;
  dlg.returnValue = "";
  dlg.showModal();
  return new Promise((resolve) => dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok"), { once: true }));
}

// ------------------------------------------------------------ theme
const THEME = "benchlab.theme";
function setTheme(t) {
  if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme;
  try { t ? localStorage.setItem(THEME, t) : localStorage.removeItem(THEME); } catch { /* private mode */ }
}
$("#theme").value = document.documentElement.dataset.theme || "";
$("#theme").addEventListener("change", (e) => setTheme(e.target.value));

// ------------------------------------------------------------ data loading
async function loadState() {
  const st = await api("/api/state");
  S.hosts = st.hosts;
  S.bench = Object.fromEntries(st.benchmarks.map((b) => [b.name, b]));
  S.localEntries = st.local_entries || [];
  S.localFile = st.local_catalogue;
  S.shownProblems ??= new Set();                           // say each one once, not every reload
  for (const p of st.catalogue_problems || []) if (!S.shownProblems.has(p)) { S.shownProblems.add(p); toast(p, "bad"); }
  if (!$("#subnet").value) $("#subnet").value = st.subnet;
  S.lanes = S.lanes.filter((l) => hostByName(l.host));     // hosts removed elsewhere
  for (const l of S.lanes) l.items = l.items.filter((b) => S.bench[b]);
  renderHosts(); renderBench(); renderBoard();
  if (st.job) { await attachJob(); }
  refreshOnline();
  checkInterrupted();
}

async function refreshOnline() {
  try { S.online = await api("/api/hosts/status"); } catch { return; }
  renderHosts();
  if (!S.job) renderBoard();
}

// ------------------------------------------------------------ sidebar: network scan
$("#scan-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#scan-btn");
  btn.classList.add("loading"); btn.textContent = "Scanning";
  try {
    const r = await api("/api/scan", { subnet: $("#subnet").value.trim() });
    S.found = r.found;
    for (const c of r.changes) toast(`Inventory updated: ${c}`, "ok");
    if (r.changes.length) await reloadHosts();
    renderFound();
  } catch (err) { toast(err.message, "bad"); }
  finally { btn.classList.remove("loading"); btn.textContent = "Scan"; }
});

function renderFound() {
  const list = $("#found-list");
  $("#found-count").textContent = S.found.length ? `${S.found.length} found` : "";
  if (!S.found.length) {
    list.replaceChildren(h("p", { class: "hint" }, "No machines with SSH, WinRM, RDP or SMB open on this subnet."));
    return;
  }
  list.replaceChildren(...S.found.map((f) => {
    const card = h("div", { class: `card${f.known ? " known" : ""}`, draggable: "true", title: "Drag into Inventory to onboard" },
      osBadge(f.os_guess === "unknown" ? "" : f.os_guess),
      h("div", { class: "grow" },
        h("div", { class: "title" }, f.hostname),
        h("div", { class: "sub" }, `${f.ip}${f.mac ? " · " + f.mac : ""}`),
        f.known ? h("div", { class: "tag" }, "in inventory") : null),
      h("button", { class: "icon-btn", title: "Onboard", "aria-label": `Onboard ${f.hostname}`, onclick: () => openOnboard(f) }, "+"));
    dragSource(card, () => ({ type: "found", found: f }), "drag-found");
    return card;
  }));
}

// ------------------------------------------------------------ sidebar: inventory
async function reloadHosts() {
  const st = await api("/api/state");
  S.hosts = st.hosts;
  renderHosts();
  refreshOnline();
}

function renderHosts() {
  const list = $("#host-list");
  if (!S.hosts.length) {
    list.replaceChildren(h("p", { class: "hint" }, "No machines yet. Scan and drag one here, or add one by IP."));
    return;
  }
  const onBoard = new Set(S.lanes.map((l) => l.host));
  list.replaceChildren(...S.hosts.map((x) => {
    const up = S.online[x.hostname];
    const card = h("div", { class: "card", draggable: "true", title: "Drag onto the board", ondblclick: () => addLane(x.hostname) },
      h("span", { class: `dot ${up === true ? "up" : up === false ? "down" : ""}`, title: up === true ? "online" : up === false ? "offline" : "checking" }),
      osBadge(x.os),
      h("div", { class: "grow" },
        h("div", { class: "title" }, x.hostname),
        h("div", { class: "sub" }, `${x.ip} · ${x.display}`)),
      onBoard.has(x.hostname) ? null : h("button", { class: "icon-btn", title: "Add to board", "aria-label": `Add ${x.hostname} to board`, onclick: () => addLane(x.hostname) }, "+"),
      h("button", { class: "icon-btn del", title: "Remove from inventory", "aria-label": `Remove ${x.hostname}`, onclick: () => removeHost(x.hostname) }, "×"));
    dragSource(card, () => ({ type: "host", host: x.hostname }), "drag-host");
    return card;
  }));
}

async function removeHost(name) {
  const ok = await confirmDialog(`Remove ${name}?`, h("p", {}, "It is removed from the inventory (hosts.yaml). Its SSH key stays installed on the machine."), "Remove");
  if (!ok) return;
  try {
    await api("/api/hosts/remove", { hostname: name });
    S.lanes = S.lanes.filter((l) => l.host !== name); save();
    await reloadHosts(); renderBoard();
  } catch (err) { toast(err.message, "bad"); }
}

// ------------------------------------------------------------ onboarding dialog
const DISPLAYS = {
  linux: [["x11", "Desktop session (X11 autologin on :0)"], ["drm", "Headless (DRM/KMS, no desktop)"]],
  windows: [["desktop", "Logged-in desktop session (needs autologon)"], ["console", "SSH console session (no GUI)"]],
};
let onboarding = null;

function setOnboardOs(os) {
  document.querySelector(`#ob-os input[value="${os}"]`).checked = true;
  $("#ob-display").replaceChildren(...DISPLAYS[os].map(([v, l]) => h("option", { value: v }, l)));
  $("#ob-sudo-row").hidden = os !== "linux";
}
$("#ob-os").addEventListener("change", (e) => setOnboardOs(e.target.value));

function openOnboard(f = {}) {
  onboarding = f;
  $("#ob-ip").value = f.ip || "";
  $("#ob-ip").readOnly = !!f.ip;
  $("#ob-name").value = "";
  $("#ob-user").value = ""; $("#ob-pass").value = "";
  $("#onboard-sub").textContent = f.ip ? `${f.hostname} · ${f.ip}${f.mac ? " · " + f.mac : ""}` : "Add a machine that the scan didn't find.";
  $("#onboard-error").hidden = true;
  setOnboardOs(f.os_guess === "windows" ? "windows" : "linux");
  $("#onboard-dialog").showModal();
  (f.ip ? $("#ob-user") : $("#ob-ip")).focus();
}
$("#add-manual").addEventListener("click", () => openOnboard());

$("#onboard-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#onboard-submit");
  btn.classList.add("loading"); btn.disabled = true;
  $("#onboard-error").hidden = true;
  const os = document.querySelector("#ob-os input:checked").value;
  try {
    const r = await api("/api/hosts", {
      ip: $("#ob-ip").value.trim(), name: $("#ob-name").value.trim(), os,
      user: $("#ob-user").value.trim(), password: $("#ob-pass").value,
      display: $("#ob-display").value, sudoers: os === "linux" && $("#ob-sudo").checked,
      found_hostname: onboarding.hostname, mac: onboarding.mac,
    });
    $("#ob-pass").value = "";
    $("#onboard-dialog").close();
    toast(`${r.host.hostname} added. Drag it onto the board.`, "ok");
    const f = S.found.find((x) => x.ip === r.host.ip);
    if (f) f.known = true;
    renderFound();
    await reloadHosts();
  } catch (err) {
    $("#onboard-error").textContent = err.message;
    $("#onboard-error").hidden = false;
  } finally { btn.classList.remove("loading"); btn.disabled = false; }
});

// ------------------------------------------------------------ sidebar: benchmarks
$("#bench-filter").addEventListener("input", renderBench);

function renderBench() {
  const q = $("#bench-filter").value.trim().toLowerCase();
  const items = Object.values(S.bench).filter((b) => !q || b.name.toLowerCase().includes(q) || b.suite.toLowerCase().includes(q));
  $("#bench-list").replaceChildren(...items.map((b) => {
    const opts = Object.entries(b.options || {}).filter(([, v]) => v !== null && v !== false && !(Array.isArray(v) && !v.length));
    const tip = `suite: ${b.suite}\nruns on: ${b.os.join(", ")}${opts.length ? "\noptions: " + opts.map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ") : ""}`;
    const chip = h("span", { class: `chip${b.local ? " local" : ""}`, draggable: "true", title: tip + (b.local ? "\n(yours: inventory/benchmarks.yaml)" : "") },
      h("span", { class: "os-mini" }, ...b.os.map((o) => h("i", { class: o }))),
      b.name,
      b.local ? h("button", { class: "add-all", title: "Edit", "aria-label": `Edit ${b.name}`, onclick: () => openBenchForm(b.name) }, "✎") : null,
      h("button", { class: "add-all", title: "Add to every lane that can run it", onclick: () => addToAll(b.name) }, "+all"));
    dragSource(chip, () => ({ type: "bench", bench: b.name }), "drag-bench");
    return chip;
  }));
}

function addToAll(name) {
  if (S.job) return;
  if (!S.lanes.length) { toast("Add machines to the board first.", "bad"); return; }
  let n = 0;
  for (const l of S.lanes) {
    if (supports(name, hostByName(l.host)) && !l.items.includes(name)) { l.items.push(name); n++; }
  }
  save(); renderBoard();
  toast(n ? `${name} added to ${n} lane${n > 1 ? "s" : ""}.` : `No lane can take ${name} (OS or already there).`, n ? "" : "bad");
}

// ------------------------------------------------------------ drag and drop
let drag = null;

function dragSource(el, payload, bodyClass) {
  el.addEventListener("dragstart", (e) => {
    if (S.job && bodyClass !== "drag-found") { e.preventDefault(); return; }
    drag = payload();
    e.dataTransfer.effectAllowed = "copyMove";
    e.dataTransfer.setData("text/plain", drag.bench || drag.host || (drag.found && drag.found.ip) || "");
    document.body.classList.add(bodyClass);
    requestAnimationFrame(() => el.classList.add("dragging"));
  });
  el.addEventListener("dragend", () => {
    drag = null;
    el.classList.remove("dragging");
    document.body.classList.remove("drag-found", "drag-host", "drag-bench", "drag-item");
    clearMarks();
  });
}

function clearMarks() {
  document.querySelectorAll(".over").forEach((x) => x.classList.remove("over"));
  document.querySelectorAll(".insert-before, .insert-after").forEach((x) => x.classList.remove("insert-before", "insert-after"));
}

// Inventory accepts discovered machines (opens the onboarding dialog).
const invZone = $("#inventory-zone");
invZone.addEventListener("dragover", (e) => { if (drag && drag.type === "found") { e.preventDefault(); invZone.classList.add("over"); } });
invZone.addEventListener("dragleave", (e) => { if (!invZone.contains(e.relatedTarget)) invZone.classList.remove("over"); });
invZone.addEventListener("drop", (e) => {
  if (!drag || drag.type !== "found") return;
  e.preventDefault();
  const f = drag.found;
  clearMarks();
  openOnboard(f);
});

// Board: hosts make lanes; benchmarks and lane items go into a lane at the drop position.
const board = $("#board");

function insertIndex(lane, y) {
  const items = [...lane.querySelectorAll(".item")];
  const i = items.findIndex((it) => { const r = it.getBoundingClientRect(); return y < r.top + r.height / 2; });
  return { items, index: i === -1 ? items.length : i };
}

board.addEventListener("dragover", (e) => {
  if (!drag || S.job) return;
  const lane = e.target.closest(".lane");
  clearMarks();
  if ((drag.type === "bench" || drag.type === "item") && lane) {
    e.preventDefault();
    e.dataTransfer.dropEffect = drag.type === "item" ? "move" : "copy";
    lane.classList.add("over");
    const { items, index } = insertIndex(lane, e.clientY);
    if (items.length) index < items.length ? items[index].classList.add("insert-before") : items[items.length - 1].classList.add("insert-after");
  } else if (drag.type === "host") {
    e.preventDefault();
    board.classList.add("over");
  }
});
board.addEventListener("dragleave", (e) => { if (!board.contains(e.relatedTarget)) clearMarks(); });
board.addEventListener("drop", (e) => {
  if (!drag || S.job) return;
  e.preventDefault();
  const laneEl = e.target.closest(".lane");
  const d = drag;
  clearMarks();
  if (d.type === "host") { addLane(d.host); return; }
  if (!laneEl) return;
  const lane = S.lanes.find((l) => l.host === laneEl.dataset.host);
  const { index } = insertIndex(laneEl, e.clientY);
  if (d.type === "bench") dropBench(lane, laneEl, d.bench, index);
  if (d.type === "item") moveItem(d, lane, laneEl, index);
});

function reject(laneEl, msg) {
  laneEl.classList.remove("reject"); void laneEl.offsetWidth; laneEl.classList.add("reject");
  toast(msg, "bad");
}

function dropBench(lane, laneEl, name, index) {
  const host = hostByName(lane.host);
  if (!supports(name, host)) return reject(laneEl, `${name} doesn't run on ${host.os} (${lane.host}).`);
  if (lane.items.includes(name)) return reject(laneEl, `${name} is already scheduled on ${lane.host}.`);
  lane.items.splice(index, 0, name);
  save(); renderBoard();
}

function moveItem(d, lane, laneEl, index) {
  const from = S.lanes.find((l) => l.host === d.host);
  if (!from) return;
  if (from === lane) {
    const [x] = from.items.splice(d.index, 1);
    from.items.splice(index > d.index ? index - 1 : index, 0, x);
  } else {
    const host = hostByName(lane.host);
    if (!supports(d.bench, host)) return reject(laneEl, `${d.bench} doesn't run on ${host.os} (${lane.host}).`);
    if (lane.items.includes(d.bench)) return reject(laneEl, `${d.bench} is already scheduled on ${lane.host}.`);
    from.items.splice(d.index, 1);
    lane.items.splice(index, 0, d.bench);
  }
  save(); renderBoard();
}

function addLane(name) {
  if (S.job) return;
  if (S.lanes.some((l) => l.host === name)) { toast(`${name} is already on the board.`); return; }
  S.lanes.push({ host: name, items: [] });
  freshLanes.add(name);
  save(); renderBoard(); renderHosts();
}

$("#add-all-hosts").addEventListener("click", () => {
  const add = S.hosts.filter((x) => S.online[x.hostname] && !S.lanes.some((l) => l.host === x.hostname));
  if (!add.length) { toast("Every online machine is already on the board."); return; }
  add.forEach((x) => { S.lanes.push({ host: x.hostname, items: [] }); freshLanes.add(x.hostname); });
  save(); renderBoard(); renderHosts();
});
$("#clear-board").addEventListener("click", async () => {
  if (!S.lanes.length) return;
  if (!(await confirmDialog("Clear the board?", h("p", {}, "All lanes and their scheduled benchmarks are removed."), "Clear"))) return;
  S.lanes = []; save(); renderBoard(); renderHosts();
});

// ------------------------------------------------------------ board rendering
const freshLanes = new Set();        // lanes added since the last render get a short animation

function renderBoard() {
  const empty = $("#board-empty");
  const lanes = S.job ? Object.keys(S.job.hosts).map(runLane) : S.lanes.map(editLane);
  empty.hidden = lanes.length > 0;
  board.replaceChildren(empty, ...lanes);
  freshLanes.clear();
  updateTrigger();
}

function laneHead(name, extra) {
  const host = hostByName(name) || { os: "", ip: "?" };
  const up = S.online[name];
  return h("div", { class: "lane-head" },
    osBadge(host.os),
    h("div", { class: "grow" },
      h("div", { class: "title" }, h("span", { class: `dot ${up === true ? "up" : up === false ? "down" : ""}` }), name),
      h("div", { class: "sub" }, `${host.ip}${host.display ? " · " + host.display : ""}`)),
    extra);
}

function editLane(lane) {
  const body = h("div", { class: "lane-body" });
  if (!lane.items.length) body.append(h("div", { class: "lane-empty" }, "Drop benchmarks here"));
  lane.items.forEach((name, i) => {
    const b = S.bench[name] || { suite: "?" };
    const item = h("div", { class: "item", draggable: "true" },
      h("span", { class: "idx" }, i + 1),
      h("span", { class: "name" }, name),
      h("span", { class: "suite" }, b.suite),
      h("button", { class: "icon-btn del", title: "Remove", "aria-label": `Remove ${name}`, onclick: () => { lane.items.splice(i, 1); save(); renderBoard(); } }, "×"));
    dragSource(item, () => ({ type: "item", host: lane.host, index: i, bench: name }), "drag-item");
    body.append(item);
  });
  const n = lane.items.length;
  return h("div", { class: `lane${freshLanes.has(lane.host) ? " fresh" : ""}`, dataset: { host: lane.host } },
    laneHead(lane.host, h("button", { class: "icon-btn del", title: "Remove lane", "aria-label": `Remove lane ${lane.host}`, onclick: () => { S.lanes = S.lanes.filter((l) => l !== lane); save(); renderBoard(); renderHosts(); } }, "×")),
    body,
    h("div", { class: "lane-foot" }, h("div", { class: "now" }, n ? `${n} benchmark${n > 1 ? "s" : ""} · ${S.settings.runs} run${S.settings.runs > 1 ? "s" : ""} each` : "Nothing scheduled")));
}

function updateTrigger() {
  const ready = !S.job && S.lanes.some((l) => l.items.length);
  $("#trigger-btn").disabled = !ready;
  $("#trigger-btn").hidden = !!(S.job && S.job.running);
  $("#stop-btn").hidden = !(S.job && S.job.running);
}

// ------------------------------------------------------------ settings
function bindSettings() {
  const runs = $("#runs"), cool = $("#cooldown"), suite = $("#order-suite"), skip = $("#skip-reboot");
  runs.value = S.settings.runs; cool.value = S.settings.cooldown; suite.checked = S.settings.suite; skip.checked = S.settings.skip;
  const update = () => {
    S.settings = { runs: Math.min(100, Math.max(1, parseInt(runs.value, 10) || 1)), cooldown: Math.min(3600, Math.max(0, parseFloat(cool.value) || 0)), suite: suite.checked, skip: skip.checked };
    save(); if (!S.job) renderBoard();
  };
  [runs, cool, suite, skip].forEach((el) => el.addEventListener("change", update));
}

// ------------------------------------------------------------ trigger / stop
$("#trigger-btn").addEventListener("click", async () => {
  const lanes = S.lanes.filter((l) => l.items.length);
  if (!lanes.length) return;
  const offline = lanes.filter((l) => S.online[l.host] === false).map((l) => l.host);
  const total = lanes.reduce((n, l) => n + l.items.length, 0);
  const body = h("div", {},
    h("p", {}, `${lanes.length} machine${lanes.length > 1 ? "s" : ""} in parallel, ${total} benchmark${total > 1 ? "s" : ""}, ${S.settings.runs} run${S.settings.runs > 1 ? "s" : ""} each:`),
    h("ul", {}, ...lanes.map((l) => h("li", {}, h("b", {}, l.host), ": ", l.items.join(" → ")))),
    S.settings.skip ? h("p", {}, "Reboots are skipped (debug mode).") : h("p", {}, "Each benchmark reboots its machine once before it runs."),
    offline.length ? h("p", { class: "error" }, `Offline right now: ${offline.join(", ")}. Their steps will fail.`) : null);
  if (!(await confirmDialog("Start benchmarks?", body, "Trigger"))) return;
  try {
    await api("/api/run", {
      plan: Object.fromEntries(lanes.map((l) => [l.host, l.items])),
      runs: S.settings.runs, cooldown: S.settings.cooldown,
      order: S.settings.suite ? "suite" : "given", skip_reboot: S.settings.skip,
    });
    S.job = null; S.since = 0;
    $("#log").replaceChildren();
    await attachJob(true);
  } catch (err) { toast(err.message, "bad"); }
});

$("#stop-btn").addEventListener("click", async () => {
  const ok = await confirmDialog("Stop the run?", h("p", {}, "Every machine stops where it is. Cleanup doesn't run, so suites may stay installed; the next run reuses or replaces them."), "Stop");
  if (!ok) return;
  try { await api("/api/stop", {}); toast("Stopping…"); } catch (err) { toast(err.message, "bad"); }
});

// ------------------------------------------------------------ run model (from events)
function newRun(plan, runs, started) {
  const hosts = {};
  for (const [name, benches] of Object.entries(plan)) {
    hosts[name] = { cases: benches.map((b) => ({ id: `${name}-${b}`, bench: b, steps: {}, run: 0, why: "" })), now: "Waiting to start" };
  }
  return { plan, runs, hosts, started, running: true, done: null, exit: null, results: null };
}

function findCase(e) {
  const host = S.job.hosts[e.host];
  return host && host.cases.find((c) => c.id === e.case);
}

function applyEvent(e) {
  const job = S.job;
  if (e.kind === "session") {
    const keep = job.started;
    S.job = newRun(e.plan, e.runs, keep);
    S.job.results = e.results;
    return;
  }
  if (e.kind === "done") { job.done = e; return; }
  const host = job.hosts[e.host];
  const c = findCase(e);
  if (!host || !c) return;
  if (e.kind === "step") {
    const earlier = e.status === "skipped" && (e.message || "").startsWith("resume: ");
    c.steps[e.step] = e.status === "start" ? "running" : earlier ? "passed" : e.status;
    if (earlier && e.step === "test_init") logLine(e, `${c.bench}: ${e.message.slice(8)}`, "ok");
    if (e.status === "start") host.now = `${c.bench}: ${STEP_LABEL[e.step]}`;
    if (e.status === "failed") {
      c.why = c.why || e.message || "";
      logLine(e, `${c.bench} ${STEP_LABEL[e.step]} failed: ${e.message || ""}`, "bad");
    } else if (e.status === "skipped" && e.step === "test_init") {
      logLine(e, `${c.bench} skipped: ${e.message || ""}`);
    } else if (e.status === "passed" && e.step === "test_cleanup" && caseState(c) === "passed") {
      logLine(e, `${c.bench} finished`, "ok");
    }
  } else if (e.kind === "log") {
    if (e.run) c.run = e.run;
    host.now = `${c.bench}: ${e.message}`;
    logLine(e, e.message.replace(/^(\w+): /, "$1 · "));
  }
}

function caseState(c) {
  const st = STEPS.map((s) => c.steps[s]);
  if (st.includes("failed")) return "failed";
  if (st.every((s) => FINISHED.has(s))) return c.steps.test_execute === "skipped" ? "skipped" : "passed";
  if (st.some(Boolean)) return S.job.running ? "running" : "failed";   // stopped mid-way
  return "pending";
}

function caseUnits(c, runs) {
  let done = 0;
  for (const s of ["test_init", "test_setup", "test_cleanup"]) if (FINISHED.has(c.steps[s])) done++;
  const ex = c.steps.test_execute;
  if (FINISHED.has(ex)) done += runs;
  else if (ex === "running") done += Math.max(0, (c.run || 1) - 1);
  return [done, runs + 3];
}

function hostProgress(host) {
  let d = 0, t = 0;
  for (const c of host.cases) { const [a, b] = caseUnits(c, S.job.runs); d += a; t += b; }
  return t ? d / t : 0;
}

function hostState(host) {
  const states = host.cases.map(caseState);
  if (states.includes("running")) return "running";
  if (states.includes("failed")) return "failed";
  if (states.every((s) => s === "passed" || s === "skipped")) return "passed";
  return S.job.running ? "pending" : "failed";
}

// ------------------------------------------------------------ run view
async function attachJob(fresh = false) {
  const st = await api(`/api/job?since=0`);
  if (!st) return;
  // A finished run stays on screen until "New run" is clicked (remembered per browser).
  if (!fresh && !st.running && localStorage.getItem(DISMISSED) === String(st.started)) return;
  S.job = newRun(st.plan, st.runs, st.started);
  S.since = 0;
  ingest(st);
  if (st.running) poll(); else finish(st);
}

function ingest(st) {
  for (const e of st.events) applyEvent(e);
  S.since = st.next;
  S.job.running = st.running;
  document.body.classList.toggle("running", st.running);
  renderRun();
}

async function poll() {
  if (S.polling) return;
  S.polling = true;
  try {
    for (;;) {
      await sleep(800);
      const st = await api(`/api/job?since=${S.since}`);
      if (!st || !S.job) break;
      ingest(st);
      if (!st.running) { finish(st); break; }
    }
  } catch (err) {
    toast(`Lost contact with the server: ${err.message}`, "bad");
  } finally { S.polling = false; }
}

function finish(st) {
  S.job.running = false;
  S.job.exit = st;
  document.body.classList.remove("running");
  renderRun();
  renderResults(st);
  const failed = Object.values(S.job.hosts).some((x) => hostState(x) === "failed");
  toast(st.stopped ? "Run stopped." : failed ? "Run finished with failures." : "Run finished.", failed || st.stopped ? "bad" : "ok");
}

// "AssertionError: run 1 exited 3; see /long/path" -> "run 1 exited 3" (full text on hover)
function shortReason(why) {
  const first = why.split("\n")[0].replace(/^(\w+\.)*\w+(Error|Exception|Failed): /, "").split("; see ")[0];
  return first.length > 90 ? first.slice(0, 89) + "…" : first;
}

function runLane(name) {
  const host = S.job.hosts[name];
  const state = hostState(host);
  const pct = Math.round(hostProgress(host) * 100);
  const body = h("div", { class: "lane-body" }, ...host.cases.map((c, i) => {
    const cs = caseState(c);
    const ex = c.steps.test_execute;
    const runinfo = ex === "running" && c.run ? `run ${c.run}/${S.job.runs}` : ex === "passed" ? `${S.job.runs}/${S.job.runs}` : "";
    return h("div", { class: "item", title: c.why || "" },
      h("span", { class: `status ${cs}` }, cs === "passed" ? "✓" : cs === "failed" ? "!" : cs === "skipped" ? "–" : ""),
      h("span", { class: "name" }, c.bench, c.why ? h("span", { class: "why" }, shortReason(c.why)) : null),
      h("span", { class: "runinfo" }, runinfo),
      h("span", { class: "steps", "aria-label": "steps" }, ...STEPS.map((s) => h("i", { class: c.steps[s] || "", title: `${STEP_LABEL[s]}: ${c.steps[s] || "pending"}` }))));
  }));
  const barClass = state === "passed" ? "ok" : state === "failed" ? "bad" : state === "running" ? "live" : "";
  const nowText = state === "passed" ? "All done" : state === "failed" && !S.job.running ? "Finished with failures" : host.now;
  return h("div", { class: `lane state-${state}`, dataset: { host: name } },
    laneHead(name, h("span", { class: `pill ${state === "running" ? "running" : state === "passed" ? "ok" : state === "failed" ? "bad" : ""}` }, state)),
    body,
    h("div", { class: "lane-foot" },
      h("div", { class: "pct-row" }, h("span", { class: "now", title: nowText }, nowText), h("b", {}, `${pct}%`)),
      h("div", { class: `bar ${barClass}` }, h("div", { class: "bar-fill", style: `width:${pct}%` }))));
}

function renderRun() {
  renderBoard();
  const hosts = Object.values(S.job.hosts);
  let d = 0, t = 0;
  for (const x of hosts) for (const c of x.cases) { const [a, b] = caseUnits(c, S.job.runs); d += a; t += b; }
  const pct = t ? Math.round((d / t) * 100) : 0;
  const failed = hosts.some((x) => hostState(x) === "failed");
  $("#overall").hidden = false;
  $("#overall-pct").textContent = `${pct}%`;
  $("#overall-bar").style.width = `${pct}%`;
  $("#overall-bar").parentElement.className = `bar ${S.job.running ? "live" : failed ? "bad" : "ok"}`;
  const running = hosts.filter((x) => hostState(x) === "running").length;
  $("#overall-label").textContent = S.job.running ? `${running} of ${hosts.length} machine${hosts.length > 1 ? "s" : ""} busy` : failed ? "Finished with failures" : "Finished";
  const pill = $("#status-pill");
  pill.textContent = S.job.running ? "Running" : S.job.exit && S.job.exit.stopped ? "Stopped" : failed ? "Failed" : "Done";
  pill.className = `pill ${S.job.running ? "running" : failed || (S.job.exit && S.job.exit.stopped) ? "bad" : "ok"}`;
  tick();
  const sel = $("#log-filter");
  if (sel.options.length !== hosts.length + 1) {
    sel.replaceChildren(h("option", { value: "" }, "All hosts"), ...Object.keys(S.job.hosts).map((n) => h("option", { value: n }, n)));
  }
}

function tick() {
  if (!S.job) return;
  const end = S.job.running ? Date.now() / 1000 : (S.job.done ? S.job.done.t : Date.now() / 1000);
  $("#overall-time").textContent = S.job.started ? fmtTime(end - S.job.started) : "";
}
setInterval(() => { if (S.job && S.job.running) tick(); }, 1000);

function renderResults(st) {
  const box = $("#results");
  const done = S.job.done;
  const failures = [];
  for (const [name, host] of Object.entries(S.job.hosts)) {
    for (const c of host.cases) if (caseState(c) === "failed") failures.push([name, c]);
  }
  const head = h("div", { class: "results-head" },
    h("h3", {}, st.stopped ? "Run stopped" : failures.length ? "Run finished with failures" : "Run finished"),
    (done && done.results) || S.job.results ? h("code", { title: "Results folder" }, (done && done.results) || S.job.results) : null,
    (done && done.results) ? h("button", { class: "btn ghost small", onclick: () => navigator.clipboard.writeText(done.results).then(() => toast("Path copied.")) }, "Copy path") : null,
    h("span", { class: "spacer" }),
    h("button", { class: "btn primary", onclick: closeRun }, "New run"));
  const parts = [head];
  if (failures.length) {
    parts.push(h("ul", {}, ...failures.map(([n, c]) => h("li", {}, h("b", {}, n), ` · ${c.bench}: `, h("span", { class: "muted" }, (c.why || "failed").split("\n")[0])))));
  }
  const rows = st.summary || [];
  if (rows.length > 1) {
    const [hdr, ...data] = rows;
    parts.push(h("table", { class: "summary" },
      h("thead", {}, h("tr", {}, ...hdr.map((x, i) => h("th", { style: i > 1 ? "text-align:right" : "" }, i > 1 ? `${x} (avg)` : x)))),
      h("tbody", {}, ...data.map((r) => h("tr", {}, ...r.map((v, i) => h("td", { class: i > 1 ? "num" : "" }, v)))))));
  } else if (!done) {
    parts.push(h("p", { class: "muted" }, `pytest exited with code ${st.exitcode} before the run finished. Its output:`),
      h("pre", { class: "output" }, st.output_tail || "(no output)"));
  } else {
    parts.push(h("p", { class: "muted" }, "No results were produced."));
  }
  box.replaceChildren(...parts);
  box.hidden = false;
}

function closeRun() {
  if (S.job) localStorage.setItem(DISMISSED, String(S.job.started));
  S.job = null;
  $("#results").hidden = true;
  $("#overall").hidden = true;
  const pill = $("#status-pill"); pill.textContent = "Idle"; pill.className = "pill";
  $("#log").replaceChildren(h("p", { class: "hint" }, "Progress appears here when a run starts."));
  renderBoard(); renderHosts(); refreshOnline();
  checkInterrupted();
}

// ------------------------------------------------------------ views: plan & run / history
function showView(view) {
  for (const t of document.querySelectorAll(".tab")) {
    const on = t.dataset.view === view;
    t.classList.toggle("active", on); t.setAttribute("aria-selected", on);
  }
  $("#view-plan").hidden = view !== "plan";
  $("#view-history").hidden = view !== "history";
  $("#activity").hidden = view !== "plan";
  if (view === "history") loadSessions();
}
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showView(t.dataset.view)));
$("#refresh-sessions").addEventListener("click", () => loadSessions());

const STATUS = {
  complete: ["ok", "Complete"], incomplete: ["warn", "Missing results"], interrupted: ["bad", "Interrupted"],
  stopped: ["bad", "Stopped"], running: ["running", "Running"], unknown: ["", "Unknown"],
};
function statusPill(st) { const [cls, label] = STATUS[st] || STATUS.unknown; return h("span", { class: `pill ${cls}` }, label); }

const H = { sessions: [], open: null, detail: null, compare: null };

async function loadSessions() {
  try {
    const r = await api("/api/sessions");
    H.sessions = r.sessions;
    $("#sessions-root").textContent = r.root;
    renderSessions();
    if (!H.open && H.sessions.length) openSession(H.sessions[0].name);
    else if (H.open) openSession(H.open, true);
  } catch (err) { toast(err.message, "bad"); }
}

function renderSessions() {
  const list = $("#session-list");
  if (!H.sessions.length) { list.replaceChildren(h("p", { class: "hint" }, "No sessions yet. Results of every run appear here.")); return; }
  list.replaceChildren(...H.sessions.map((x) => h("button", {
    class: `card session${x.name === H.open ? " selected" : ""}`, onclick: () => openSession(x.name),
  },
    h("div", { class: "grow" },
      h("div", { class: "title" }, x.started || x.name),
      h("div", { class: "sub" }, `${x.hosts.length} machine${x.hosts.length === 1 ? "" : "s"} · ${x.results}/${x.planned} done`)),
    statusPill(x.status))));
}

async function openSession(name, keepCompare = false) {
  H.open = name;
  if (!keepCompare) H.compare = null;
  renderSessions();
  try {
    H.detail = await api(`/api/session?name=${encodeURIComponent(name)}`);
    if (H.compare) H.compare.detail = await api(`/api/session?name=${encodeURIComponent(H.compare.name)}`);
    renderSession();
  } catch (err) { toast(err.message, "bad"); }
}

const dl = (session, file) => `/api/download?session=${encodeURIComponent(session)}&file=${encodeURIComponent(file)}`;
const num = (v) => (v === "" || v == null ? null : Number(v));
const fmt = (v) => (v == null || Number.isNaN(v) ? "" : Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : String(+v.toFixed(2)));
// Metrics where a smaller number is better (time, latency, failures); everything else: bigger is better.
const lowerIsBetter = (metric) => /\b(time|ms|latency|frametime|seconds?|failures?|faults?)\b/i.test(metric);

function renderSession() {
  const d = H.detail;
  const box = $("#session-detail");
  const started = d.meta.started || H.sessions.find((x) => x.name === d.name)?.started || d.name;
  const others = H.sessions.filter((x) => x.name !== d.name && x.results);
  const compareSel = h("select", { "aria-label": "Compare with another session", onchange: async (e) => {
    const name = e.target.value;
    H.compare = name ? { name, detail: await api(`/api/session?name=${encodeURIComponent(name)}`) } : null;
    renderSession();
  } }, h("option", { value: "" }, "Compare with…"), ...others.map((x) => h("option", { value: x.name, selected: H.compare && H.compare.name === x.name }, x.started || x.name)));

  const head = h("div", { class: "results-head" },
    h("h3", {}, started), statusPill(d.status),
    h("code", { title: "Results folder" }, d.path),
    h("button", { class: "btn ghost small", onclick: () => navigator.clipboard.writeText(d.path).then(() => toast("Path copied.")) }, "Copy path"),
    h("span", { class: "spacer" }),
    d.resumable ? h("button", { class: "btn primary", onclick: () => resumeSession(d.name) }, "Resume") : null,
    d.files.includes("summary.csv") ? h("a", { class: "btn", href: dl(d.name, "summary.csv"), download: "" }, "Download summary.csv") : null,
    others.length ? compareSel : null);
  const parts = [head];
  const m = d.meta;
  if (m.runs) parts.push(h("p", { class: "muted small" }, `${m.runs} run${m.runs > 1 ? "s" : ""} per benchmark · cooldown ${m.cooldown}s${m.skip_reboot ? " · reboots skipped" : ""}${m.resumed ? ` · resumed ${m.resumed.length}×` : ""}`));
  const pend = Object.entries(d.pending || {});
  if (pend.length) {
    parts.push(h("div", { class: "notice" },
      h("b", {}, "No result yet: "),
      ...pend.map(([host, b], i) => h("span", {}, i ? " · " : "", h("b", {}, host), ` ${b.join(", ")}`)),
      d.resumable ? h("span", { class: "muted" }, ". Resume runs only these.") : null));
  }
  parts.push(H.compare ? compareTable(d, H.compare) : resultsTable(d));
  parts.push(deviceTable(d));
  const csvs = d.files.filter((f) => f !== "summary.csv");
  if (csvs.length) parts.push(h("p", { class: "small muted files" }, "Per machine (all runs + statistics): ",
    ...csvs.map((f, i) => h("span", {}, i ? " · " : "", h("a", { href: dl(d.name, f), download: "" }, f.split("/")[1])))));
  box.replaceChildren(h("div", { class: "session-card" }, ...parts));
}

function resultRows(d) {
  const rows = (d.summary || []).slice(1).filter((r) => r[0] !== "device");
  return { hosts: (d.summary[0] || []).slice(2), rows };
}

function resultsTable(d) {
  const { hosts, rows } = resultRows(d);
  if (!rows.length) return h("p", { class: "muted" }, "No results in this session.");
  return h("table", { class: "summary bars" },
    h("thead", {}, h("tr", {}, h("th", {}, "Benchmark"), h("th", {}, "Metric"), ...hosts.map((x) => h("th", { class: "num" }, x)))),
    h("tbody", {}, ...rows.map(([bench, metric, ...vals]) => {
      const nums = vals.map(num);
      const max = Math.max(...nums.filter((v) => v != null).map(Math.abs), 0);
      return h("tr", {}, h("td", {}, bench), h("td", {}, metric), ...hosts.map((host, i) => {
        const v = nums[i];
        if (v == null) return h("td", { class: "num muted" }, "–");
        const st = (d.stats[bench] && d.stats[bench][metric] && d.stats[bench][metric][host]) || {};
        const cv = num(st["CV%"]);
        const noisy = cv != null && cv > d.noisy_cv;
        const tip = `${host} · ${bench} · ${metric}\nruns: ${(st.runs || []).join(", ")}\nmin ${st.Min ?? ""} · max ${st.Max ?? ""} · std-dev ${st.StdDev || "–"} · CV ${cv == null ? "–" : cv + "%"}`;
        return h("td", { class: "num", title: tip },
          h("span", { class: "val" }, fmt(v),
            cv != null ? h("span", { class: `cv${noisy ? " noisy" : ""}`, title: noisy ? `Noisy: runs vary ±${cv}% (over ${d.noisy_cv}%)` : `Runs vary ±${cv}%` }, `${noisy ? "⚠ " : ""}±${cv}%`) : null),
          h("span", { class: "cellbar", "aria-hidden": "true" }, h("i", { style: `width:${max ? (Math.abs(v) / max) * 100 : 0}%` })));
      }));
    })));
}

function compareTable(d, cmp) {
  const a = resultRows(cmp.detail), b = resultRows(d);
  const old = {};
  for (const [bench, metric, ...vals] of a.rows) a.hosts.forEach((host, i) => { old[`${bench}\u0000${metric}\u0000${host}`] = num(vals[i]); });
  const rows = [];
  for (const [bench, metric, ...vals] of b.rows) {
    b.hosts.forEach((host, i) => {
      const was = old[`${bench}\u0000${metric}\u0000${host}`], now = num(vals[i]);
      if (was == null || now == null || was === 0) return;
      const delta = ((now - was) / Math.abs(was)) * 100;
      const cvs = [d, cmp.detail].map((x) => num(x.stats[bench]?.[metric]?.[host]?.["CV%"]) || 0);
      const noise = Math.max(...cvs);
      const better = lowerIsBetter(metric) ? delta < 0 : delta > 0;
      rows.push({ bench, metric, host, was, now, delta, noise, better, within: Math.abs(delta) <= noise });
    });
  }
  const label = H.sessions.find((x) => x.name === cmp.name)?.started || cmp.name;
  if (!rows.length) return h("p", { class: "muted" }, `Nothing in common with ${label}: no benchmark ran on the same machine in both.`);
  rows.sort((x, y) => (x.within - y.within) || (x.better - y.better) || Math.abs(y.delta) - Math.abs(x.delta));
  const span = Math.max(...rows.map((r) => Math.abs(r.delta)), 1);
  const worse = rows.filter((r) => !r.within && !r.better).length, improved = rows.filter((r) => !r.within && r.better).length;
  return h("div", {},
    h("p", { class: "small" }, `Compared with ${label}: `, h("b", { class: "bad-text" }, `${worse} worse`), " · ", h("b", { class: "ok-text" }, `${improved} better`), ` · ${rows.length - worse - improved} within run-to-run noise. Higher is better, except for times.`),
    h("table", { class: "summary compare" },
      h("thead", {}, h("tr", {}, ...["Machine", "Benchmark", "Metric"].map((x) => h("th", {}, x)), h("th", { class: "num" }, "Before"), h("th", { class: "num" }, "Now"), h("th", { class: "num" }, "Change"), h("th", {}, ""))),
      h("tbody", {}, ...rows.map((r) => {
        const kind = r.within ? "same" : r.better ? "better" : "worse";
        const sign = r.delta > 0 ? "+" : "";
        const tip = r.within ? `Within noise: the runs themselves vary up to ±${r.noise}%` : r.better ? "Better" : "Worse";
        return h("tr", { class: kind, title: tip },
          h("td", {}, r.host), h("td", {}, r.bench), h("td", {}, r.metric),
          h("td", { class: "num" }, fmt(r.was)), h("td", { class: "num" }, fmt(r.now)),
          h("td", { class: `num delta ${kind}` }, `${r.within ? "≈ " : r.better ? "▲ " : "▼ "}${sign}${r.delta.toFixed(1)}%`),
          h("td", { class: "divbar", "aria-hidden": "true" }, h("span", { class: "axis" }),
            h("i", { class: kind, style: `${r.delta < 0 ? "right:50%" : "left:50%"};width:${(Math.abs(r.delta) / span) * 50}%` })));
      }))));
}

function deviceTable(d) {
  const hosts = Object.keys(d.devices).filter((x) => Object.keys(d.devices[x]).length);
  if (!hosts.length) return h("span");
  const order = ((d.summary || [])[0] || []).slice(2);
  const used = (d.summary || []).filter((r) => r[0] === "device" && r[1].startsWith("GPU used by "));
  const facts = ["Model", "OS", "Kernel", "CPU", "GPU", "Driver", "RAM"].filter((f) => hosts.some((x) => d.devices[x][f]));
  return h("details", { class: "devices", open: true }, h("summary", {}, "Devices"),
    h("table", { class: "summary" },
      h("thead", {}, h("tr", {}, h("th", {}, ""), ...hosts.map((x) => h("th", {}, x)))),
      h("tbody", {}, ...facts.map((f) => h("tr", {}, h("td", { class: "muted" }, f), ...hosts.map((x) => h("td", { class: "wrap" }, d.devices[x][f] || "")))),
        // On a machine with two GPUs: which one each benchmark used.
        ...used.map(([, label, ...gpus]) => h("tr", {}, h("td", { class: "muted" }, label), ...hosts.map((x) => h("td", { class: "wrap" }, gpus[order.indexOf(x)] || "")))))));
}

async function resumeSession(name) {
  const d = H.detail && H.detail.name === name ? H.detail : await api(`/api/session?name=${encodeURIComponent(name)}`);
  const body = h("div", {},
    h("p", {}, "These benchmarks have no result yet and run again, into the same session folder:"),
    h("ul", {}, ...Object.entries(d.pending).map(([host, b]) => h("li", {}, h("b", {}, host), ": ", b.join(" → ")))),
    h("p", {}, "Benchmarks that already have a result are not measured again. The session's own settings are used."));
  if (!(await confirmDialog("Resume this session?", body, "Resume"))) return;
  try {
    await api("/api/resume", { session: name });
    showView("plan");
    S.job = null; S.since = 0;
    $("#log").replaceChildren();
    $("#resume-banner").hidden = true;
    await attachJob(true);
  } catch (err) { toast(err.message, "bad"); }
}

// After a power cut: offer to finish the last session.
async function checkInterrupted() {
  if (S.job) return;
  try {
    const r = await api("/api/sessions");
    H.sessions = r.sessions;
    const last = r.sessions[0];
    const banner = $("#resume-banner");
    if (!last || last.status !== "interrupted" || !last.resumable || localStorage.getItem("benchlab.banner") === last.name) { banner.hidden = true; return; }
    banner.replaceChildren(
      h("span", {}, h("b", {}, "The last session was interrupted"), ` (${last.started}): ${last.planned - last.results} of ${last.planned} benchmarks have no result.`),
      h("span", { class: "spacer" }),
      h("button", { class: "btn primary small", onclick: () => resumeSession(last.name) }, "Resume"),
      h("button", { class: "btn ghost small", onclick: () => { showView("history"); openSession(last.name); } }, "Show"),
      h("button", { class: "btn ghost small", onclick: () => { localStorage.setItem("benchlab.banner", last.name); banner.hidden = true; } }, "Dismiss"));
    banner.hidden = false;
  } catch { /* history is optional */ }
}

// ------------------------------------------------------------ your own benchmark (form)
let editing = null;          // name of the benchmark being edited, or null for a new one
const FORM_OPTIONS = new Set(["source", "package", "linux", "windows", "parser", "run_timeout"]);

function ruleRow(rule = {}) {
  const row = h("div", { class: "rule" },
    h("input", { class: "metric", placeholder: "Metric name, e.g. Score", spellcheck: "false", value: rule.metric || "" }),
    h("input", { class: "pattern", placeholder: "Score:\\s*(?P<v>[\\d.]+)", spellcheck: "false", value: rule.pattern || "" }),
    h("button", { class: "icon-btn del", type: "button", title: "Remove", onclick: () => { row.remove(); if (!$("#bf-rules").children.length) $("#bf-rules").append(ruleRow()); } }, "×"));
  return row;
}

function formParser() {
  const regex = [];
  for (const row of $("#bf-rules").children) {
    const metric = row.querySelector(".metric").value.trim(), pattern = row.querySelector(".pattern").value.trim();
    if (!metric && !pattern) continue;
    const groups = [...pattern.matchAll(/\(\?P<(\w+)>/g)].map((x) => x[1]);
    if (!groups.length) throw new Error(`"${pattern}": put the number in a named group, e.g. (?P<v>[\\d.]+)`);
    regex.push({ pattern, metrics: { [metric || groups[groups.length - 1]]: groups[groups.length - 1] } });
  }
  if (!regex.length) throw new Error("Add at least one number to read from the output.");
  return { regex };
}

function formEntry() {
  const name = $("#bf-name").value.trim();
  const options = { source: $("#bf-source").value.trim() };
  const pkg = $("#bf-package").value.trim();
  if (pkg) options.package = pkg;
  for (const box of document.querySelectorAll("#bench-form .osbox")) {
    if (!box.querySelector("[data-enable]").checked) continue;
    const cmds = {};
    for (const inp of box.querySelectorAll("[data-cmd]")) if (inp.value.trim()) cmds[inp.dataset.cmd] = inp.value.trim();
    options[box.dataset.os] = cmds;
  }
  options.parser = formParser();
  const t = parseInt($("#bf-timeout").value, 10);
  if (t && t !== 1800) options.run_timeout = t;
  return { name, suite: "custom", options };
}

function syncOsBoxes() {
  for (const box of document.querySelectorAll("#bench-form .osbox")) {
    const on = box.querySelector("[data-enable]").checked;
    box.classList.toggle("off", !on);
    box.querySelectorAll("[data-cmd]").forEach((i) => { i.disabled = !on; });
  }
}
document.querySelectorAll("#bench-form [data-enable]").forEach((c) => c.addEventListener("change", syncOsBoxes));

function openBenchForm(name = null) {
  editing = name;
  const entry = name ? S.localEntries.find((e) => e.name === name) : null;
  const o = (entry && entry.options) || {};
  const fits = !entry || (entry.suite === "custom" && Object.keys(o).every((k) => FORM_OPTIONS.has(k)) &&
    Object.keys(o.parser || {}).every((k) => k === "regex") && (o.parser.regex || []).every((r) => Object.keys(r.metrics || {}).length === 1));
  $("#bench-title").textContent = name ? `Edit ${name}` : "New benchmark";
  $("#bench-error").hidden = true;
  $("#bf-delete").hidden = !name;
  $("#bench-submit").disabled = !fits;
  if (!fits) { $("#bench-error").textContent = `${name} uses options this form can't show. Edit it in ${S.localFile} instead, or delete it here.`; $("#bench-error").hidden = false; }
  $("#bf-name").value = name || "";
  $("#bf-package").value = o.package || "";
  $("#bf-source").value = o.source || "";
  $("#bf-source-info").textContent = "";
  $("#bf-timeout").value = o.run_timeout || 1800;
  for (const box of document.querySelectorAll("#bench-form .osbox")) {
    const cmds = o[box.dataset.os];
    box.querySelector("[data-enable]").checked = entry ? !!(cmds && cmds.run) : true;
    box.querySelectorAll("[data-cmd]").forEach((i) => { i.value = (cmds && cmds[i.dataset.cmd]) || ""; });
  }
  syncOsBoxes();
  const rules = ((o.parser && o.parser.regex) || []).map((r) => { const [metric] = Object.keys(r.metrics || {}); return { metric, pattern: r.pattern }; });
  $("#bf-rules").replaceChildren(...(rules.length ? rules : [{}]).map(ruleRow));
  $("#bf-sample").value = ""; $("#bf-test-result").textContent = "";
  $("#bench-dialog").showModal();
  $("#bf-name").focus();
}
$("#new-bench").addEventListener("click", () => openBenchForm());
$("#bf-add-rule").addEventListener("click", () => $("#bf-rules").append(ruleRow()));

$("#bf-check").addEventListener("click", async () => {
  const info = $("#bf-source-info");
  try {
    const r = await api("/api/benchmarks/source", { path: $("#bf-source").value });
    info.className = `small ${r.exists ? "ok-text" : "bad-text"}`;
    info.textContent = !r.exists ? `Not found: ${r.path}` : r.is_dir
      ? `✓ Folder · ${r.files} file${r.files === 1 ? "" : "s"} · ${r.mb} MB: ${r.names.join(", ")}${r.files > r.names.length ? ", …" : ""}`
      : `✓ File · ${r.mb} MB`;
  } catch (err) { info.className = "small bad-text"; info.textContent = err.message; }
});

$("#bf-test").addEventListener("click", async () => {
  const out = $("#bf-test-result");
  try {
    const r = await api("/api/benchmarks/test", { parser: formParser(), sample: $("#bf-sample").value });
    const m = Object.entries(r.metrics);
    out.className = `small ${m.length ? "ok-text" : "bad-text"}`;
    out.textContent = m.length ? `✓ ${m.map(([k, v]) => `${k} = ${v}`).join(" · ")}` : "No number found: a pass with this output would fail.";
  } catch (err) { out.className = "small bad-text"; out.textContent = err.message; }
});

$("#bench-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = $("#bench-error");
  err.hidden = true;
  try {
    const entry = formEntry();
    const r = await api("/api/benchmarks", { entry, replace: editing });
    $("#bench-dialog").close();
    toast(`${r.saved} saved to ${r.file}. Drag it onto a lane.`, "ok");
    await reloadBench();
  } catch (x) { err.textContent = x.message; err.hidden = false; }
});

$("#bf-delete").addEventListener("click", async () => {
  if (!editing) return;
  if (!(await confirmDialog(`Delete ${editing}?`, h("p", {}, `It is removed from ${S.localFile}. Your files on this computer are not touched.`), "Delete"))) return;
  try {
    await api("/api/benchmarks/delete", { name: editing });
    $("#bench-dialog").close();
    toast(`${editing} deleted.`);
    await reloadBench();
  } catch (x) { toast(x.message, "bad"); }
});

async function reloadBench() {
  const st = await api("/api/state");
  S.bench = Object.fromEntries(st.benchmarks.map((b) => [b.name, b]));
  S.localEntries = st.local_entries || [];
  for (const l of S.lanes) l.items = l.items.filter((b) => S.bench[b]);
  save(); renderBench(); if (!S.job) renderBoard();
}

// ------------------------------------------------------------ activity log
function logLine(e, msg, kind = "") {
  const log = $("#log");
  const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  const t = new Date((e.t || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour12: false });
  const filter = $("#log-filter").value;
  const line = h("div", { class: `line ${kind}`, dataset: { host: e.host || "" }, hidden: !!filter && filter !== e.host },
    h("span", { class: "time" }, t),
    h("span", { class: "who", style: `color:${hostColor(e.host)}` }, e.host || ""),
    h("span", { class: "msg" }, msg));
  if (log.firstElementChild && log.firstElementChild.classList.contains("hint")) log.replaceChildren();
  log.append(line);
  while (log.childElementCount > 3000) log.firstElementChild.remove();
  if (stick) log.scrollTop = log.scrollHeight;
}
$("#log-filter").addEventListener("change", (e) => {
  const v = e.target.value;
  document.querySelectorAll("#log .line").forEach((l) => { l.hidden = !!v && l.dataset.host !== v; });
});
$("#toggle-log").addEventListener("click", (e) => {
  const a = $("#activity").classList.toggle("collapsed");
  e.target.textContent = a ? "Show" : "Hide";
});

// ------------------------------------------------------------ start
document.querySelectorAll("dialog [data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close("cancel")));
restore();
bindSettings();
loadState().catch((err) => toast(`Could not load: ${err.message}`, "bad"));
setInterval(() => { if (!S.job) refreshOnline(); }, 20000);
