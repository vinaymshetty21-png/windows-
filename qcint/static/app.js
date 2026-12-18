"use strict";
/* QC Interface dashboard. All DOM is built with textContent-safe helpers (no innerHTML). */

const $ = (sel, root = document) => root.querySelector(sel);
const SVGNS = "http://www.w3.org/2000/svg";

function build(create, attrs, kids) {
  const el = create();
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") el.setAttribute("class", v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const h = (tag, attrs, ...kids) => build(() => document.createElement(tag), attrs, kids);
const s = (tag, attrs, ...kids) => build(() => document.createElementNS(SVGNS, tag), attrs, kids);

const state = { user: null, meta: null, timer: null, view: null };
const can = (perm) => !!state.user && state.user.permissions.includes(perm);

/* ---------------------------------------------------------------- helpers */
async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: { "X-Requested-With": "qcint", ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401 && path !== "/api/login") { showLogin(); throw new Error("Signed out"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function toast(msg, isErr = false) {
  const t = h("div", { class: "toast" + (isErr ? " err" : ""), role: isErr ? "alert" : "status" }, msg);
  $("#toasts").append(t);
  setTimeout(() => t.remove(), isErr ? 7000 : 3500);
}
const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };

const fmtTime = (iso) => iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
function ago(iso) {
  if (!iso) return "never";
  const sec = Math.max(0, (Date.now() - new Date(iso)) / 1000);
  if (sec < 90) return "just now";
  if (sec < 5400) return Math.round(sec / 60) + " min ago";
  if (sec < 129600) return Math.round(sec / 3600) + " h ago";
  return Math.round(sec / 86400) + " d ago";
}
const num = (v, d = 2) => (v == null ? "–" : Number(v).toFixed(d));
const zfmt = (z) => (z == null ? "–" : (z >= 0 ? "+" : "") + z.toFixed(2));
const SYMBOL = { accepted: "●", warning: "▲", rejected: "◆", unmatched: "○" };
const LABEL = { accepted: "In control", warning: "Warning", rejected: "Rejected", unmatched: "No target" };
const statusChip = (st, extra) => h("span", { class: "chip " + (st || "none") }, SYMBOL[st] || "–", " ", extra || LABEL[st] || "No data");

async function loadMeta() {
  const [instruments, analytes, lots, targets] = await Promise.all([
    api("GET", "/api/instruments"), api("GET", "/api/analytes"), api("GET", "/api/lots"), api("GET", "/api/targets"),
  ]);
  state.meta = { instruments, analytes, lots, targets };
}

function field(label, input) { return h("label", {}, label, input); }
function select(name, options, value) {
  const el = h("select", { name }, options.map(([v, t]) => h("option", { value: v }, t)));
  if (value != null) el.value = String(value);
  return el;
}
function table(columns, rows, opts = {}) {
  if (!rows.length) return h("div", { class: "empty" }, opts.empty || "Nothing to show yet.");
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, columns.map((c) => h("th", { class: c.num ? "num" : "" }, c.title)))),
    h("tbody", {}, rows.map((r) => h("tr", { class: opts.rowClass ? opts.rowClass(r) : "" },
      columns.map((c) => h("td", { class: c.num ? "num" : "" }, c.render ? c.render(r) : r[c.key])))))));
}

function ask(title, fields, confirmText = "Save") {
  return new Promise((resolve) => {
    const dlg = $("#dialog");
    const inputs = fields.map((f) => field(f.label, f.multiline
      ? h("textarea", { name: f.name, rows: 3, required: true, maxlength: 500 })
      : h("input", { name: f.name, type: f.type || "text", required: f.required !== false, autocomplete: "off", step: f.type === "number" ? "any" : false })));
    const form = h("form", { method: "dialog" }, h("h2", {}, title), inputs,
      h("div", { class: "dialog-actions" },
        h("button", { type: "button", onclick: () => { dlg.close(); resolve(null); } }, "Cancel"),
        h("button", { class: "primary", type: "submit" }, confirmText)));
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const out = Object.fromEntries(new FormData(form).entries());
      dlg.close(); resolve(out);
    });
    dlg.replaceChildren(form);
    dlg.addEventListener("cancel", () => resolve(null), { once: true });
    dlg.showModal();
    form.querySelector("input,textarea")?.focus();
  });
}

/* ------------------------------------------------------------------ shell */
function showLogin() {
  state.user = null;
  clearInterval(state.timer);
  $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden");
  $("#login-form").reset();
  $("#login-form input").focus();
}

const VIEWS = [
  { id: "overview", title: "Overview", render: viewOverview, live: true },
  { id: "charts", title: "Charts", render: viewCharts },
  { id: "results", title: "Results", render: viewResults },
  { id: "alerts", title: "Alerts", render: viewAlerts, live: true },
  { id: "setup", title: "Setup", render: viewSetup, perm: "configure_qc" },
  { id: "reports", title: "Reports", render: viewReports },
  { id: "admin", title: "Administration", render: viewAdmin, perm: "admin" },
];

async function enterApp(user) {
  state.user = user;
  $("#login").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#who-name").textContent = user.full_name || user.username;
  $("#who-role").textContent = user.role;
  await loadMeta();
  if (!location.hash) location.hash = "#/overview";
  await route();
  clearInterval(state.timer);
  state.timer = setInterval(() => {
    const v = VIEWS.find((x) => x.id === state.view);
    if (v && v.live && !document.hidden && !$("#dialog").open && !$("#main input:focus, #main textarea:focus")) route();
  }, 30000);
}

async function route() {
  const id = (location.hash.replace(/^#\/?/, "").split("?")[0]) || "overview";
  const view = VIEWS.find((v) => v.id === id && (!v.perm || can(v.perm))) || VIEWS[0];
  state.view = view.id;
  let openAlerts = 0;
  try { openAlerts = (await api("GET", "/api/alerts?open=1&limit=500")).length; } catch (e) { /* ignore */ }
  $("#nav").replaceChildren(...VIEWS.filter((v) => !v.perm || can(v.perm)).map((v) =>
    h("a", { href: "#/" + v.id, "aria-current": v.id === view.id ? "page" : false },
      v.title, v.id === "alerts" && openAlerts ? h("span", { class: "badge" }, openAlerts) : null)));
  const main = $("#main");
  try {
    const node = await view.render();
    main.replaceChildren(node);
  } catch (e) {
    if (e.message !== "Signed out") main.replaceChildren(h("div", { class: "panel error" }, "Could not load this page: " + e.message));
  }
}

/* --------------------------------------------------------------- overview */
async function viewOverview() {
  const [summary, instruments, alerts] = await Promise.all([
    api("GET", "/api/summary?days=7"), api("GET", "/api/instruments"), api("GET", "/api/alerts?open=1&limit=5"),
  ]);
  const targets = summary.targets;
  const withData = targets.filter((t) => t.last_status);
  const bad = withData.filter((t) => t.last_status === "rejected").length;
  const warn = withData.filter((t) => t.last_status === "warning").length;
  const stats = h("div", { class: "stats" },
    h("div", { class: "stat" }, h("div", { class: "muted" }, "Open alerts"), h("div", { class: "big" }, summary.open_alerts)),
    h("div", { class: "stat" }, h("div", { class: "muted" }, "Controls out of control"), h("div", { class: "big" }, bad)),
    h("div", { class: "stat" }, h("div", { class: "muted" }, "Controls with warnings"), h("div", { class: "big" }, warn)),
    h("div", { class: "stat" }, h("div", { class: "muted" }, "Controls monitored"), h("div", { class: "big" }, targets.length)));

  const sections = instruments.map((inst) => {
    const mine = targets.filter((t) => t.instrument_id === inst.id);
    const byAnalyte = new Map();
    for (const t of mine) { if (!byAnalyte.has(t.analyte_id)) byAnalyte.set(t.analyte_id, []); byAnalyte.get(t.analyte_id).push(t); }
    const cards = [...byAnalyte.values()].map((levels) => {
      const worst = levels.some((l) => l.last_status === "rejected") ? "bad" : levels.some((l) => l.last_status === "warning") ? "warn" : "good";
      return h("button", { class: "card " + worst, onclick: () => { location.hash = `#/charts?i=${inst.id}&a=${levels[0].analyte_id}`; } },
        h("div", { class: "an" }, levels[0].analyte, " ", h("span", { class: "muted" }, levels[0].unit)),
        h("div", { class: "levels" }, levels.map((l) => statusChip(l.last_status, `L${l.level} ${zfmt(l.last_z)}`))),
        h("div", { class: "muted" }, "Last: " + ago(levels.map((l) => l.last_at).filter(Boolean).sort().pop())));
    });
    return h("section", {},
      h("div", { class: "inst-head" }, h("h2", {}, inst.name),
        h("span", { class: "pill " + (inst.listening ? "on" : "off") }, inst.listening ? `listening ${inst.protocol} :${inst.port}` : inst.listen_error ? "port in use - see Setup" : inst.enabled ? "not listening" : "disabled"),
        h("span", { class: "muted" }, "last message " + ago(inst.last_message_at) + " · " + inst.results_24h + " QC results in 24 h")),
      cards.length ? h("div", { class: "cards" }, cards) : h("div", { class: "panel muted" }, "No control targets configured for this instrument."));
  });

  const alertPanel = alerts.length ? h("div", { class: "panel" }, h("h2", {}, "Newest open alerts"),
    table([{ title: "When", render: (a) => fmtTime(a.created_at) }, { title: "Alert", key: "message" }], alerts),
    h("p", {}, h("a", { href: "#/alerts" }, "Review all alerts →"))) : null;

  return h("div", {}, h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Overview"), h("span", { class: "muted" }, "Latest control status over the last 7 days · refreshes every 30 s"))),
    stats, alertPanel, sections.length ? sections : h("div", { class: "empty" }, "No instruments yet. An administrator can add them under Setup."));
}

/* ----------------------------------------------------------------- charts */
function levelStats(level) {
  const v = level.points.filter((p) => !p.excluded).map((p) => p.value);
  if (!v.length) return { n: 0 };
  const mean = v.reduce((a, b) => a + b, 0) / v.length;
  const sd = v.length > 1 ? Math.sqrt(v.reduce((a, b) => a + (b - mean) ** 2, 0) / (v.length - 1)) : null;
  return { n: v.length, mean, sd, cv: sd && mean ? (sd / mean) * 100 : null, bias: level.mean ? ((mean - level.mean) / level.mean) * 100 : null };
}

function levyJennings(level, days, decimals, onSelect, selectedId) {
  const W = 920, H = 270, m = { l: 62, r: 52, t: 14, b: 30 }, ZMAX = 4;
  const now = Date.now(), t0 = now - days * 864e5;
  const x = (t) => m.l + ((t - t0) / (now - t0)) * (W - m.l - m.r);
  const y = (z) => m.t + ((ZMAX - Math.max(-ZMAX, Math.min(ZMAX, z))) / (2 * ZMAX)) * (H - m.t - m.b);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Levey-Jennings chart, level ${level.level}` });
  for (let k = -3; k <= 3; k++) {
    const cls = k === 0 ? "g-mean" : Math.abs(k) === 3 ? "g-3" : Math.abs(k) === 2 ? "g-2" : "g-1";
    svg.append(s("line", { x1: m.l, x2: W - m.r, y1: y(k), y2: y(k), class: cls }));
    svg.append(s("text", { x: m.l - 6, y: y(k) + 4, "text-anchor": "end", class: "axis-text" }, (level.mean + k * level.sd).toFixed(decimals)));
    svg.append(s("text", { x: W - m.r + 6, y: y(k) + 4, "text-anchor": "start", class: "axis-text" }, k === 0 ? "mean" : (k > 0 ? "+" : "") + k + " SD"));
  }
  const ticks = Math.min(6, Math.max(2, Math.floor(days / 2)));
  for (let i = 0; i <= ticks; i++) {
    const t = t0 + ((now - t0) * i) / ticks;
    svg.append(s("text", { x: x(t), y: H - 8, "text-anchor": i === 0 ? "start" : i === ticks ? "end" : "middle", class: "axis-text" },
      new Date(t).toLocaleDateString([], { month: "short", day: "numeric" })));
  }
  const pts = level.points.map((p) => ({ ...p, zc: (p.value - level.mean) / level.sd, ts: new Date(p.t).getTime() }));
  svg.append(s("polyline", { class: "series", points: pts.filter((p) => !p.excluded).map((p) => `${x(p.ts).toFixed(1)},${y(p.zc).toFixed(1)}`).join(" ") }));
  for (const p of pts) {
    const cx = x(p.ts), cy = y(p.zc);
    const cls = "pt " + (p.excluded ? "excluded" : p.status) + (p.id === selectedId ? " selected" : "");
    let shape;
    if (p.status === "warning") shape = s("path", { d: `M${cx},${cy - 5} L${cx + 5},${cy + 4} L${cx - 5},${cy + 4} Z`, class: cls });
    else if (p.status === "rejected") shape = s("path", { d: `M${cx},${cy - 6} L${cx + 6},${cy} L${cx},${cy + 6} L${cx - 6},${cy} Z`, class: cls });
    else shape = s("circle", { cx, cy, r: 3.6, class: cls });
    shape.append(s("title", {}, `${fmtTime(p.t)}\n${p.value} (z ${zfmt(p.zc)})${p.rules ? "\n" + p.rules : ""}`));
    shape.addEventListener("click", () => onSelect(p, shape));
    svg.append(shape);
  }
  return svg;
}

async function viewCharts() {
  const q = new URLSearchParams(location.hash.split("?")[1] || "");
  const { instruments, analytes } = state.meta;
  if (!instruments.length || !analytes.length) return h("div", { class: "empty" }, "Add an instrument and analytes first (Setup).");
  const iSel = select("i", instruments.map((i) => [i.id, i.name]), q.get("i") || instruments[0].id);
  const aSel = select("a", analytes.map((a) => [a.id, `${a.code} – ${a.name}`]), q.get("a") || analytes[0].id);
  const dSel = select("d", [[7, "7 days"], [14, "14 days"], [30, "30 days"], [90, "90 days"]], q.get("d") || 30);
  const out = h("div", {});
  const load = guard(async (selected) => {
    const data = await api("GET", `/api/chart?instrument_id=${iSel.value}&analyte_id=${aSel.value}&days=${dSel.value}`);
    history.replaceState(null, "", `#/charts?i=${iSel.value}&a=${aSel.value}&d=${dSel.value}`);
    if (!data.levels.length) { out.replaceChildren(h("div", { class: "empty" }, "No control targets for this instrument and analyte. Add them under Setup → Targets.")); return; }
    const detail = h("div", {});
    const showDetail = (p, level, el) => {
      detail.replaceChildren(pointDetail(p, level, data.analyte, () => load(p.id)));
      for (const old of out.querySelectorAll(".pt.selected")) old.classList.remove("selected");
      if (el) el.classList.add("selected");
    };
    const blocks = data.levels.map((lv) => {
      const st = levelStats(lv);
      const box = h("div", { class: "panel chart-box" },
        h("div", { class: "chart-title" }, h("h2", {}, `Level ${lv.level} · lot ${lv.lot_number}`),
          h("span", { class: "muted mono" }, `target ${lv.mean} ± ${lv.sd} ${data.analyte.unit} · n=${st.n}` +
            (st.n > 1 ? ` · mean ${num(st.mean, data.analyte.decimals)} · SD ${num(st.sd, data.analyte.decimals)} · CV ${num(st.cv, 1)}% · bias ${num(st.bias, 1)}%` : ""))),
        levyJennings(lv, Number(dSel.value), data.analyte.decimals, (p, el) => showDetail(p, lv, el), selected));
      return box;
    });
    out.replaceChildren(
      h("div", { class: "legend" }, h("span", {}, "● in control"), h("span", {}, "▲ warning"), h("span", {}, "◆ rejected"), h("span", {}, "○ excluded"), h("span", {}, "Click a point for details")),
      ...blocks, detail);
    if (selected) for (const lv of data.levels) { const p = lv.points.find((x) => x.id === selected); if (p) showDetail(p, lv); }
  });
  [iSel, aSel, dSel].forEach((el) => el.addEventListener("change", () => load()));
  setTimeout(() => load(), 0);
  return h("div", {}, h("div", { class: "page-head" }, h("h1", {}, "Levey-Jennings charts"),
    h("div", { class: "toolbar" }, field("Instrument", iSel), field("Analyte", aSel), field("Period", dSel))), out);
}

function pointDetail(p, level, analyte, reload) {
  const z = (p.value - level.mean) / level.sd;
  const rows = [
    h("div", { class: "row" }, statusChip(p.excluded ? "unmatched" : p.status, p.excluded ? "Excluded" : null),
      h("strong", { class: "mono" }, `${p.value} ${analyte.unit}`), h("span", { class: "mono" }, "z " + zfmt(z)),
      h("span", {}, fmtTime(p.t)), p.rules ? h("span", { class: "mono" }, "Rules: " + p.rules.replaceAll(",", ", ")) : null),
    p.review_note ? h("div", {}, h("strong", {}, "Review note: "), p.review_note) : null,
  ];
  const actions = [];
  if (can("review")) actions.push(h("button", { onclick: guard(async () => {
    const r = await ask("Add review note", [{ name: "note", label: "Note", multiline: true }]);
    if (r) { await api("POST", `/api/results/${p.id}/review`, r); toast("Note saved"); reload(); }
  }) }, "Add review note"));
  if (can("exclude")) actions.push(p.excluded
    ? h("button", { onclick: guard(async () => { await api("POST", `/api/results/${p.id}/restore`, {}); toast("Result restored"); reload(); }) }, "Restore result")
    : h("button", { class: "danger", onclick: guard(async () => {
      const r = await ask("Exclude result from QC statistics", [{ name: "reason", label: "Reason (required, kept in audit log)", multiline: true }], "Exclude");
      if (r) { await api("POST", `/api/results/${p.id}/exclude`, r); toast("Result excluded"); reload(); }
    }) }, "Exclude result"));
  return h("div", { class: "panel detail" }, rows, h("div", { class: "toolbar" }, actions));
}

/* ---------------------------------------------------------------- results */
async function viewResults() {
  const { instruments, analytes } = state.meta;
  const filt = { instrument_id: "", analyte_id: "", status: "", from: "", to: "", offset: 0 };
  const box = h("div", {});
  const PAGE = 50;
  const qs = (extra = {}) => new URLSearchParams(Object.entries({ ...filt, ...extra }).filter(([, v]) => v !== "" && v != null));
  const inputs = {
    instrument_id: select("instrument_id", [["", "All"], ...instruments.map((i) => [i.id, i.name])]),
    analyte_id: select("analyte_id", [["", "All"], ...analytes.map((a) => [a.id, a.code])]),
    status: select("status", [["", "All"], ["accepted", "In control"], ["warning", "Warning"], ["rejected", "Rejected"], ["unmatched", "No target"]]),
    from: h("input", { type: "date", name: "from" }), to: h("input", { type: "date", name: "to" }),
  };
  const load = guard(async () => {
    const data = await api("GET", "/api/results?" + qs({ limit: PAGE, include_excluded: 1 }));
    const pager = h("div", { class: "toolbar" },
      h("button", { disabled: filt.offset === 0, onclick: () => { filt.offset = Math.max(0, filt.offset - PAGE); load(); } }, "← Newer"),
      h("span", { class: "muted" }, `${data.total ? filt.offset + 1 : 0}–${Math.min(filt.offset + PAGE, data.total)} of ${data.total}`),
      h("button", { disabled: filt.offset + PAGE >= data.total, onclick: () => { filt.offset += PAGE; load(); } }, "Older →"));
    box.replaceChildren(h("div", { class: "panel" }, table([
      { title: "Measured", render: (r) => fmtTime(r.measured_at) }, { title: "Instrument", key: "instrument" }, { title: "Analyte", key: "analyte" },
      { title: "Level", render: (r) => "L" + r.level }, { title: "Value", num: true, render: (r) => `${r.value} ${r.unit}` },
      { title: "z", num: true, render: (r) => zfmt(r.z_score) }, { title: "Status", render: (r) => statusChip(r.status) },
      { title: "Rules", render: (r) => (r.rules || "").replaceAll(",", ", ") }, { title: "Notes", render: (r) => r.excluded ? "Excluded: " + r.excluded_reason : r.review_note },
    ], data.results, { rowClass: (r) => (r.excluded ? "excluded" : ""), empty: "No results match these filters." }), pager));
  });
  const apply = () => { for (const [k, el] of Object.entries(inputs)) filt[k] = el.value; filt.offset = 0; load(); };
  Object.values(inputs).forEach((el) => el.addEventListener("change", apply));
  setTimeout(load, 0);

  const manual = can("manual_entry") ? h("button", { onclick: guard(async () => {
    const lots = state.meta.lots.filter((l) => l.active);
    if (!lots.length) return toast("No control lots configured", true);
    const dlg = $("#dialog");
    const sel = { i: select("instrument_id", instruments.map((i) => [i.id, i.name])), l: select("lot_id", lots.map((l) => [l.id, `${l.name} L${l.level} (${l.lot_number})`])),
      a: select("analyte_id", analytes.map((a) => [a.id, a.code])) };
    const val = h("input", { name: "value", type: "number", step: "any", required: true });
    const form = h("form", { method: "dialog" }, h("h2", {}, "Enter a QC result manually"),
      field("Instrument", sel.i), field("Control", sel.l), field("Analyte", sel.a), field("Value", val),
      h("p", { class: "muted" }, "Time defaults to now. Manual entries are marked in the audit log."),
      h("div", { class: "dialog-actions" }, h("button", { type: "button", onclick: () => dlg.close() }, "Cancel"), h("button", { class: "primary", type: "submit" }, "Submit")));
    form.addEventListener("submit", guard(async (e) => {
      e.preventDefault();
      const r = await api("POST", "/api/results/manual", { instrument_id: +sel.i.value, lot_id: +sel.l.value, analyte_id: +sel.a.value, value: +val.value });
      dlg.close(); toast(`Saved – ${LABEL[r.status].toLowerCase()}`); load();
    }));
    dlg.replaceChildren(form); dlg.showModal(); val.focus();
  }) }, "Enter result manually") : null;

  return h("div", {}, h("div", { class: "page-head" }, h("h1", {}, "QC results"),
    h("div", { class: "toolbar" }, manual, h("button", { onclick: () => { window.location = "/api/reports/results.csv?" + qs(); } }, "Download CSV"))),
    h("div", { class: "panel toolbar" }, field("Instrument", inputs.instrument_id), field("Analyte", inputs.analyte_id), field("Status", inputs.status), field("From", inputs.from), field("To", inputs.to)),
    box);
}

/* ----------------------------------------------------------------- alerts */
async function viewAlerts() {
  const alerts = await api("GET", "/api/alerts?limit=200");
  const open = alerts.filter((a) => !a.acknowledged_at);
  const ack = guard(async (a) => {
    const r = await ask("Acknowledge alert", [{ name: "note", label: "Corrective action taken", multiline: true }], "Acknowledge");
    if (r) { await api("POST", `/api/alerts/${a.id}/ack`, r); toast("Alert acknowledged"); route(); }
  });
  return h("div", {}, h("div", { class: "page-head" }, h("h1", {}, "Alerts"), h("span", { class: "muted" }, `${open.length} open`)),
    h("div", { class: "panel" }, table([
      { title: "When", render: (a) => fmtTime(a.created_at) }, { title: "Alert", key: "message" },
      { title: "Status", render: (a) => a.acknowledged_at ? h("span", {}, h("span", { class: "chip accepted" }, "Acknowledged"), " ", a.acknowledged_by, ": ", a.ack_note) : h("span", { class: "chip rejected" }, "Open") },
      { title: "", render: (a) => !a.acknowledged_at && can("ack") ? h("button", { class: "small primary", onclick: () => ack(a) }, "Acknowledge") : null },
    ], alerts, { empty: "No alerts. All controls are within limits." })));
}

/* ------------------------------------------------------------------ setup */
let setupTab = "instruments";
async function viewSetup() {
  await loadMeta();
  const body = h("div", {});
  const tabs = [["instruments", "Instruments"], ["analytes", "Analytes"], ["lots", "Control lots"], ["targets", "Targets"], ["rules", "Westgard rules"]];
  const nav = h("div", { class: "tabs", role: "tablist" });
  const show = async (id) => {
    setupTab = id;
    nav.replaceChildren(...tabs.map(([k, t]) => h("button", { role: "tab", "aria-selected": String(k === id), onclick: () => show(k) }, t)));
    body.replaceChildren(await ({ instruments: setupInstruments, analytes: setupAnalytes, lots: setupLots, targets: setupTargets, rules: setupRules }[id])(() => show(id)));
  };
  await show(setupTab === "instruments" && !can("admin") ? "analytes" : setupTab);
  return h("div", {}, h("div", { class: "page-head" }, h("h1", {}, "Setup")), nav, body);
}

function addForm(title, fields, submit) {
  const form = h("form", { class: "panel" }, h("h3", {}, title), h("div", { class: "form-grid" }, fields, h("button", { class: "primary", type: "submit" }, "Add")));
  form.addEventListener("submit", guard(async (e) => { e.preventDefault(); await submit(Object.fromEntries(new FormData(form).entries())); form.reset(); }));
  return form;
}
const inp = (name, type = "text", extra = {}) => h("input", { name, type, ...extra });

async function setupInstruments(refresh) {
  const list = await api("GET", "/api/instruments");
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const toggle = guard(async (i) => { const r = await api("PATCH", `/api/instruments/${i.id}`, { enabled: !i.enabled }); if (r.warning) toast(r.warning, true); await loadMeta(); refresh(); });
  return h("div", {}, h("div", { class: "panel" }, table([
    { title: "Code", key: "code" }, { title: "Name", key: "name" }, { title: "Protocol", key: "protocol" }, { title: "Port", key: "port", num: true },
    { title: "Allowed host", render: (i) => i.allowed_host || "any" }, { title: "Time zone", key: "timezone" },
    { title: "State", render: (i) => h("span", { class: "pill " + (i.listening ? "on" : "off"), title: i.listen_error || null }, i.listening ? "listening" : i.listen_error ? "port in use" : i.enabled ? "not listening" : "disabled") },
    { title: "", render: (i) => h("button", { class: "small", onclick: () => toggle(i) }, i.enabled ? "Disable" : "Enable") },
  ], list)),
  addForm("Add instrument", [field("Code", inp("code", "text", { required: true, maxlength: 32 })), field("Name", inp("name", "text", { required: true })),
    field("Protocol", select("protocol", [["ASTM", "ASTM E1381/E1394"], ["HL7", "HL7 v2 over MLLP"]])), field("TCP port", inp("port", "number", { required: true, min: 1024, max: 65535 })),
    field("Allowed host IP (optional)", inp("allowed_host")), field("Instrument time zone", inp("timezone", "text", { value: tz }))],
  async (v) => { v.port = +v.port; const r = await api("POST", "/api/instruments", v); if (r.warning) toast("Instrument saved, but " + r.warning, true); else toast("Instrument added"); await loadMeta(); refresh(); }));
}

async function setupAnalytes(refresh) {
  const list = await api("GET", "/api/analytes");
  const edit = guard(async (a) => {
    const r = await ask(`Edit ${a.code}`, [{ name: "name", label: "Name" }, { name: "unit", label: "Unit", required: false }]);
    if (r) { await api("PATCH", `/api/analytes/${a.id}`, r); await loadMeta(); refresh(); }
  });
  return h("div", {}, h("div", { class: "panel" }, table([{ title: "Code", key: "code" }, { title: "Name", key: "name" }, { title: "Unit", key: "unit" }, { title: "Decimals", key: "decimals", num: true },
    { title: "", render: (a) => h("button", { class: "small", onclick: () => edit(a) }, "Edit") }], list)),
  addForm("Add analyte", [field("Code (as sent by instrument)", inp("code", "text", { required: true })), field("Name", inp("name")), field("Unit", inp("unit")), field("Decimals", inp("decimals", "number", { min: 0, max: 6, value: 2 }))],
    async (v) => { v.decimals = +v.decimals; await api("POST", "/api/analytes", v); toast("Analyte added"); await loadMeta(); refresh(); }));
}

async function setupLots(refresh) {
  const list = await api("GET", "/api/lots");
  const toggle = guard(async (l) => { await api("PATCH", `/api/lots/${l.id}`, { active: !l.active }); await loadMeta(); refresh(); });
  return h("div", {}, h("p", { class: "muted" }, "The instrument's specimen/sample ID for a control must match the Sample ID below, otherwise results are treated as patient samples and ignored."),
    h("div", { class: "panel" }, table([{ title: "Material", key: "name" }, { title: "Level", key: "level", num: true }, { title: "Lot", key: "lot_number" }, { title: "Sample ID", key: "sample_id" }, { title: "Expires", render: (l) => l.expires_on || "–" },
      { title: "State", render: (l) => h("span", { class: "pill " + (l.active ? "on" : "off") }, l.active ? "active" : "inactive") },
      { title: "", render: (l) => h("button", { class: "small", onclick: () => toggle(l) }, l.active ? "Deactivate" : "Activate") }], list)),
    addForm("Add control lot", [field("Material name", inp("name", "text", { required: true })), field("Lot number", inp("lot_number", "text", { required: true })), field("Level", inp("level", "number", { required: true, min: 1, max: 9, value: 1 })),
      field("Sample ID sent by instrument", inp("sample_id", "text", { required: true })), field("Expiry date", inp("expires_on", "date"))],
    async (v) => { v.level = +v.level; await api("POST", "/api/lots", v); toast("Lot added"); await loadMeta(); refresh(); }));
}

async function setupTargets(refresh) {
  const { instruments, analytes, lots } = state.meta;
  const list = await api("GET", "/api/targets");
  const edit = guard(async (t) => {
    const r = await ask(`Edit target – ${t.analyte} L${t.level}`, [{ name: "mean", label: "Mean", type: "number" }, { name: "sd", label: "SD", type: "number" }]);
    if (r) { await api("PATCH", `/api/targets/${t.id}`, { mean: +r.mean, sd: +r.sd }); toast("Target updated (history keeps the z-scores it was judged by)"); refresh(); }
  });
  const toggle = guard(async (t) => { await api("PATCH", `/api/targets/${t.id}`, { active: !t.active }); refresh(); });
  const step = (el) => { el.setAttribute("step", "any"); return el; };
  return h("div", {}, h("div", { class: "panel" }, table([{ title: "Instrument", key: "instrument" }, { title: "Analyte", key: "analyte" }, { title: "Control", render: (t) => `${t.lot_name} L${t.level} (${t.lot_number})` },
    { title: "Mean", key: "mean", num: true }, { title: "SD", key: "sd", num: true }, { title: "State", render: (t) => h("span", { class: "pill " + (t.active ? "on" : "off") }, t.active ? "active" : "inactive") },
    { title: "", render: (t) => h("span", { class: "toolbar" }, h("button", { class: "small", onclick: () => edit(t) }, "Edit"), h("button", { class: "small", onclick: () => toggle(t) }, t.active ? "Deactivate" : "Activate")) }], list)),
  (!instruments.length || !analytes.length || !lots.length) ? h("p", { class: "muted" }, "Add an instrument, an analyte and a control lot before defining targets.") :
    addForm("Add target", [field("Instrument", select("instrument_id", instruments.map((i) => [i.id, i.name]))), field("Analyte", select("analyte_id", analytes.map((a) => [a.id, a.code]))),
      field("Control lot", select("lot_id", lots.filter((l) => l.active).map((l) => [l.id, `${l.name} L${l.level} (${l.lot_number})`]))), field("Mean", step(inp("mean", "number", { required: true }))), field("SD", step(inp("sd", "number", { required: true, min: 0 })))],
    async (v) => { for (const k of ["instrument_id", "analyte_id", "lot_id", "mean", "sd"]) v[k] = +v[k]; await api("POST", "/api/targets", v); toast("Target added"); refresh(); }));
}

async function setupRules(refresh) {
  const rules = await api("GET", "/api/rules");
  const sels = rules.map((r) => select(r.rule, [["reject", "Reject run"], ["warning", "Warning only"], ["off", "Off"]], r.mode));
  const save = guard(async () => {
    await api("PUT", "/api/rules", Object.fromEntries(rules.map((r, i) => [r.rule, sels[i].value])));
    toast("Rules saved – applies to new results"); refresh();
  });
  return h("div", { class: "panel" }, h("p", { class: "muted" }, "Rule changes apply to results received from now on; existing results keep the status they were judged with."),
    h("div", { class: "table-wrap" }, h("table", {}, h("tbody", {}, rules.map((r, i) => h("tr", {}, h("td", { class: "mono" }, r.rule.replace("_", "-")), h("td", {}, r.description), h("td", {}, sels[i])))))),
    h("p", {}, h("button", { class: "primary", onclick: save }, "Save rules")));
}

/* ---------------------------------------------------------------- reports */
async function viewReports() {
  const days = select("days", [[7, "Last 7 days"], [30, "Last 30 days"], [90, "Last 90 days"], [365, "Last year"]], 30);
  return h("div", {}, h("div", { class: "page-head" }, h("h1", {}, "Reports")),
    h("div", { class: "panel" }, h("h2", {}, "QC summary report"),
      h("p", { class: "muted" }, "Per-control performance (N, mean, SD, CV, bias) and rejected runs with their corrective actions. Opens a printable page; use Print → Save as PDF."),
      h("div", { class: "toolbar" }, field("Period", days), h("button", { class: "primary", onclick: () => window.open(`/reports/summary?days=${days.value}`, "_blank", "noopener") }, "Open report"))),
    h("div", { class: "panel" }, h("h2", {}, "Export raw results"), h("p", { class: "muted" }, "CSV of every QC result for the selected period, including exclusions and review notes."),
      h("div", { class: "toolbar" }, h("button", { onclick: () => { window.location = `/api/reports/results.csv?include_excluded=1&from=${new Date(Date.now() - days.value * 864e5).toISOString().slice(0, 10)}`; } }, "Download CSV"))));
}

/* ------------------------------------------------------------------ admin */
let adminTab = "users";
async function viewAdmin() {
  const body = h("div", {});
  const tabs = [["users", "Users"], ["audit", "Audit log"], ["raw", "Instrument messages"]];
  const nav = h("div", { class: "tabs", role: "tablist" });
  const show = async (id) => {
    adminTab = id;
    nav.replaceChildren(...tabs.map(([k, t]) => h("button", { role: "tab", "aria-selected": String(k === id), onclick: () => show(k) }, t)));
    body.replaceChildren(await ({ users: adminUsers, audit: adminAudit, raw: adminRaw }[id])(() => show(id)));
  };
  await show(adminTab);
  return h("div", {}, h("div", { class: "page-head" }, h("h1", {}, "Administration")), nav, body);
}

async function adminUsers(refresh) {
  const users = await api("GET", "/api/users");
  const roles = [["viewer", "Viewer"], ["technologist", "Technologist"], ["supervisor", "Supervisor"], ["admin", "Administrator"]];
  const changeRole = guard(async (u) => { const r = await ask(`Role for ${u.username}`, [{ name: "role", label: "viewer / technologist / supervisor / admin" }]); if (r) { await api("PATCH", `/api/users/${u.id}`, r); refresh(); } });
  const reset = guard(async (u) => { const r = await ask(`New password for ${u.username}`, [{ name: "password", label: "At least 10 characters", type: "password" }]); if (r) { await api("PATCH", `/api/users/${u.id}`, r); toast("Password reset; user signed out"); refresh(); } });
  const toggle = guard(async (u) => { await api("PATCH", `/api/users/${u.id}`, { active: !u.active }); refresh(); });
  return h("div", {}, h("div", { class: "panel" }, table([{ title: "User", key: "username" }, { title: "Name", key: "full_name" }, { title: "Role", key: "role" },
    { title: "State", render: (u) => h("span", { class: "pill " + (u.active ? "on" : "off") }, u.active ? "active" : "disabled") },
    { title: "", render: (u) => h("span", { class: "toolbar" }, h("button", { class: "small", onclick: () => changeRole(u) }, "Change role"), h("button", { class: "small", onclick: () => reset(u) }, "Reset password"), h("button", { class: "small", onclick: () => toggle(u) }, u.active ? "Disable" : "Enable")) }], users)),
  addForm("Add user", [field("Username", inp("username", "text", { required: true, maxlength: 64 })), field("Full name", inp("full_name")), field("Role", select("role", roles, "technologist")), field("Password (min 10)", inp("password", "password", { required: true, minlength: 10, autocomplete: "new-password" }))],
    async (v) => { await api("POST", "/api/users", v); toast("User created"); refresh(); }));
}

async function adminAudit() {
  const [rows, v] = await Promise.all([api("GET", "/api/audit?limit=300"), api("GET", "/api/audit/verify")]);
  return h("div", { class: "panel" }, h("p", {}, v.ok ? h("span", { class: "chip accepted" }, `Integrity verified – ${v.checked} entries`) : h("span", { class: "chip rejected" }, `Chain broken at entry ${v.broken_at}`)),
    table([{ title: "Time", render: (r) => fmtTime(r.ts) }, { title: "User", key: "actor" }, { title: "Action", key: "action" }, { title: "Record", render: (r) => `${r.entity} ${r.entity_id}` }, { title: "Detail", key: "detail" }], rows));
}

async function adminRaw() {
  const rows = await api("GET", "/api/raw-messages?limit=100");
  const view = guard(async (r) => { const m = await api("GET", `/api/raw-messages/${r.id}`); const dlg = $("#dialog");
    dlg.replaceChildren(h("h2", {}, `Message ${m.id}`), h("pre", { class: "raw" }, m.payload.replaceAll("\r", "\n").replace(/[\x00-\x08\x0b-\x1f]/g, "·")),
      h("div", { class: "dialog-actions" }, h("button", { onclick: () => dlg.close() }, "Close"))); dlg.showModal(); });
  return h("div", { class: "panel" }, table([{ title: "Received", render: (r) => fmtTime(r.received_at) }, { title: "Instrument", key: "instrument" }, { title: "From", key: "remote_addr" },
    { title: "Results", num: true, key: "results_found" }, { title: "QC stored", num: true, key: "qc_stored" }, { title: "Parse", render: (r) => r.parse_ok ? "ok" : h("span", { class: "chip rejected" }, "failed") }, { title: "Errors", key: "error" },
    { title: "", render: (r) => h("button", { class: "small", onclick: () => view(r) }, "View") }], rows, { empty: "No messages received yet." }));
}

/* ------------------------------------------------------------------- boot */
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#login-error").textContent = "";
  const f = new FormData(e.target);
  try {
    const { user } = await api("POST", "/api/login", { username: f.get("username"), password: f.get("password") });
    await enterApp(user);
  } catch (err) { $("#login-error").textContent = err.message; }
});
$("#btn-logout").addEventListener("click", async () => { try { await api("POST", "/api/logout", {}); } catch (e) { /* already signed out */ } showLogin(); });
$("#btn-password").addEventListener("click", guard(async () => {
  const r = await ask("Change password", [{ name: "current_password", label: "Current password", type: "password" }, { name: "new_password", label: "New password (min 10 characters)", type: "password" }]);
  if (r) { await api("POST", "/api/me/password", r); toast("Password changed – please sign in again"); showLogin(); }
}));
window.addEventListener("hashchange", () => { if (state.user) route(); });

(async () => {
  try { const { user } = await api("GET", "/api/me"); await enterApp(user); } catch (e) { showLogin(); }
})();
