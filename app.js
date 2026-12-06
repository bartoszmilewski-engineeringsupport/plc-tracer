// PLC Tracer browser view. Loads an exported scenario into Relate WASM, draws the line from
// graph queries, shows the tracer's answer for whatever is clicked, and runs Cypher live.
import init, { RelateDb } from "https://cdn.jsdelivr.net/npm/@relate/relate-wasm@1.5.0/relate.js";
import { EXAMPLES, causeRoute, inputsOf, lineStatus, loadGraph, query } from "./graph.js";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const fmt = (v) => (v === true ? "TRUE" : v === false ? "FALSE" : v ?? "");

const STATE = {
  photo_eye: [["blocked", "warn"], ["clear", "good"]],
  estop: [["released", "good"], ["pressed", "bad"]],
  guard_door: [["closed", "good"], ["open", "bad"]],
  safety_relay: [["on", "good"], ["off", "bad"]],
  pressure_switch: [["OK", "good"], ["low", "bad"]],
  start_button: [["pressed", "warn"], ["not pressed", ""]],
  stop_button: [["not pressed", ""], ["pressed", "warn"]],
  palletiser: [["ready", "good"], ["not ready", "warn"]],
  lamp: [["on", ""], ["off", ""]],
};

let db = null;
let index = null;
let data = null;
let selected = null;
let loading = 0;           // the newest scenario load; an older one that finishes late is dropped
let shown = null;          // the scenario on screen (its button stays pressed if another load fails)
let writeQuery = null;     // the last query that changed the graph: never re-run it on its own

function stateOf(dev) {
  const sig = Object.values(dev.signals);
  if (dev.kind === "motor") {
    const run = dev.signals.run?.value, fb = dev.signals.feedback?.value;
    if (run && fb) return ["running", "good"];
    if (run && !fb) return ["no feedback", "bad"];
    return ["off", ""];
  }
  const v = sig[0]?.value;
  const pair = STATE[dev.kind];
  return pair ? pair[v ? 0 : 1] : [fmt(v), ""];
}

function traceFor(name) {
  const path = data.names[String(name).toLowerCase()];
  return path ? [path, data.traces[path]] : [null, null];
}

function chip(dev, extra = "") {
  const [word, cls] = stateOf(dev);
  return `<button type="button" class="chip ${cls} ${extra}" data-ask="${esc(dev.name)}" ` +
         `title="${esc(dev.location || "")}"><b>${esc(dev.name)}</b> ${esc(word)}</button>`;
}

function drawLine() {
  const st = lineStatus(db);
  $("line-title").textContent = st.line.name;
  const parts = [];
  st.zones.forEach((z, i) => {
    const [, tr] = traceFor(z.name);
    const v = tr ? tr.verdict : (z.running ? "on" : "stopped");
    const devs = Object.values(z.devices);
    parts.push(
      `<div class="zone ${z.running ? "running" : ""}" role="button" tabindex="0" data-ask="${esc(z.name)}" data-v="${esc(v)}" data-zone="${esc(z.name)}">` +
      `<span class="verdict-tag">${esc(v === "on" ? "RUN" : v.toUpperCase())}</span>` +
      `<span class="name">${esc(z.name)}</span><span class="desc">${esc(z.description)}</span>` +
      `<span class="belt" aria-hidden="true"></span>` +
      `<span class="sig">${devs.map((d) => chip(d)).join("")}</span></div>`);
    if (i < st.zones.length - 1) parts.push('<span class="arrow" aria-hidden="true">→</span>');
  });
  if (st.downstream) {
    const pal = st.devices[st.downstream];
    const [, tr] = traceFor(st.downstream);
    parts.push('<span class="arrow" aria-hidden="true">→</span>');
    parts.push(`<div class="pal" role="button" tabindex="0" data-ask="${esc(pal.name)}" data-v="${esc(tr?.verdict || "")}">` +
               `<span class="name">${esc(pal.name)}</span><span class="desc">${esc(pal.location)}</span>` +
               `<span class="sig">${chip(pal)}</span></div>`);
  }
  $("line").innerHTML = parts.join("");
  $("panel").innerHTML = Object.values(st.devices).filter((d) => d.name !== st.downstream)
    .map((d) => chip(d)).join("");
  $("alarms").innerHTML = st.alarms.length
    ? st.alarms.map((a) => `<span class="alarm"><b>${esc(a.code)}</b> ${esc(a.text)}</span>`).join("")
    : '<span class="no-alarm">No active alarms</span>';
}

function devicesInTrace(node, out = new Set()) {
  if (node.device) out.add(node.device);
  for (const c of node.children || []) devicesInTrace(c, out);
  return out;
}

function select(name) {
  const [path, tr] = traceFor(name);
  if (!tr) return;
  selected = name;
  $("why-title").textContent = tr.question;
  $("trace").innerHTML = tr.html;
  // mark the chain on the line: zones named in the chain, devices met on the way, the cause
  const zones = new Set(tr.chain.map((s) => s.split(".")[0]));
  const devs = devicesInTrace(tr.tree);
  const causeDev = tr.causes[0]?.device?.name;
  document.querySelectorAll("[data-ask]").forEach((el) => {
    const n = el.dataset.ask;
    el.classList.toggle("selected", n.toLowerCase() === String(name).toLowerCase());
    el.classList.toggle("chain", (el.dataset.zone && zones.has(n)) || (!el.dataset.zone && devs.has(n) && n !== causeDev));
    el.classList.toggle("cause", n === causeDev);
  });
  showInputs(path, tr);
  history.replaceState(null, "", `#${data.scenario}/${name}`);
}

function showInputs(path, tr) {
  const short = tr.tree.short;
  $("inputs-query").textContent =
    `MATCH (i:Tag)-[:FEEDS*1..40]->(:Tag {path: '${path}'})\nWHERE i.io IN ['DI', 'AI'] RETURN DISTINCT i`;
  const t0 = performance.now();
  const rows = inputsOf(db, path);
  const ms = (performance.now() - t0).toFixed(1);
  const cause = tr.causes[0];
  const route = cause ? causeRoute(db, cause.tag, rows) : "";
  let msg;
  if (!rows.length) {
    msg = `${esc(short)} is a physical input itself: nothing in the program feeds it.`;
  } else if (!cause) {
    msg = `${esc(short)} depends on <b>${rows.length}</b> inputs (${ms} ms). It is ${esc(fmt(tr.tree.value))}, as the logic wants: no cause to find.`;
  } else if (route === "input") {
    msg = `${esc(short)} depends on <b>${rows.length}</b> inputs (${ms} ms). The query cannot say which one matters. ` +
          `The tracer evaluates the logic with the live values and finds one: <b>${esc(cause.tag)}</b>.`;
  } else if (route === "relay") {
    msg = `${esc(short)} depends on <b>${rows.length}</b> inputs (${ms} ms), and the cause, <b>${esc(cause.tag)}</b>, ` +
          `is not one of them: it acts through the safety relay's wiring, which the tracer follows and the program alone does not show.`;
  } else if (route === "history") {
    msg = `${esc(short)} depends on <b>${rows.length}</b> inputs (${ms} ms). The trace stops at <b>${esc(cause.tag)}</b>: ` +
          `it was latched before the loaded event history starts, so what set it is no longer known.`;
  } else {
    msg = `${esc(short)} depends on <b>${rows.length}</b> inputs (${ms} ms). The tracer's cause is <b>${esc(cause.tag)}</b>.`;
  }
  $("inputs-summary").innerHTML = msg;
  $("inputs").innerHTML = rows.length
    ? "<thead><tr><th>input</th><th>address</th><th>value</th><th>device</th></tr></thead><tbody>" +
      rows.map((r) => `<tr class="${r.tag === cause?.tag ? "hit" : ""}"><td>${esc(r.tag)}</td><td>${esc(r.addr)}</td>` +
                      `<td>${esc(fmt(r.value))}</td><td>${esc(r.device || "")}</td></tr>`).join("") + "</tbody>"
    : "";
}

function runQuery() {
  const q = $("query").value.trim();
  if (!q) return;
  const t0 = performance.now();
  try {
    const rows = query(db, q);
    const ms = (performance.now() - t0).toFixed(1);
    $("query-info").textContent = `${rows.length} row${rows.length === 1 ? "" : "s"} in ${ms} ms`;
    $("query-info").className = "muted";
    const cols = rows.columns || (rows.length ? Object.keys(rows[0]) : []);
    const cell = (v) => esc(typeof v === "object" && v !== null ? JSON.stringify(v) : fmt(v));
    if (rows.length > 500) $("query-info").textContent += " (first 500 shown)";
    if (rows.stats && Object.values(rows.stats).some((n) => typeof n === "number" && n > 0)) {
      writeQuery = q;
      $("query-info").textContent += ". The graph changed: pick the scenario again to reload it.";
    }
    $("result").innerHTML = cols.length
      ? `<thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>` +
        rows.slice(0, 500).map((r) => `<tr>${cols.map((c) => `<td>${cell(r[c])}</td>`).join("")}</tr>`).join("") + "</tbody>"
      : "";
  } catch (e) {
    $("query-info").textContent = e.message.split("\n")[0];
    $("query-info").className = "err";
    $("result").innerHTML = "";
  }
}

async function loadScenario(name, ask) {
  const entry = index.scenarios.find((s) => s.name === name) || index.scenarios[0];
  const me = ++loading;
  document.querySelectorAll("#scenarios button").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.name === entry.name)));
  $("db-info").textContent = `Loading ${entry.file}…`;
  $("db-info").className = "muted";
  let next, fresh;
  try {
    const res = await fetch(`data/${entry.file}`);
    if (!res.ok) throw new Error(`${entry.file}: HTTP ${res.status}`);
    next = await res.json();
    if (me !== loading) return;
    fresh = new RelateDb();
    var n = loadGraph(fresh, next.graph);
  } catch (e) {
    if (fresh) fresh.free();
    if (me !== loading) return;
    $("db-info").textContent = `Could not load ${entry.name}: ${e.message}`;
    $("db-info").className = "err";
    document.querySelectorAll("#scenarios button").forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.name === shown)));
    return;
  }
  if (db) db.free();
  db = fresh;
  data = next;
  shown = entry.name;
  $("db-info").textContent = `Relate WASM, in memory: ${n.nodes} nodes and ${n.rels} relationships loaded in ${n.ms} ms.`;
  $("scenario-text").textContent = entry.name === "normal" ? "Normal running" : entry.title;
  drawLine();
  select(ask && traceFor(ask)[1] ? ask : (data.ask || data.graph.nodes.Zone?.[0]?.name || "C1"));
  if ($("query").value.trim() === writeQuery) {     // a write would undo the reload the user asked for
    $("query-info").textContent = "Not run again: this query changes the graph. Press Run to run it on this scenario.";
    $("query-info").className = "muted";
    $("result").innerHTML = "";
  } else {
    runQuery();
  }
}

async function main() {
  index = await (await fetch("data/index.json")).json();
  $("scenarios").innerHTML = index.scenarios.map((s) =>
    `<button type="button" data-name="${esc(s.name)}" title="${esc(s.title)}">${esc(s.name.replaceAll("_", " "))}</button>`).join("");
  $("scenarios").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-name]");
    if (b) loadScenario(b.dataset.name);
  });
  const pick = (e) => {
    const el = e.target.closest("[data-ask]");
    if (el) { e.stopPropagation(); select(el.dataset.ask); }
  };
  $("line").addEventListener("click", pick);
  $("panel").addEventListener("click", pick);
  $("line").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(e); } });
  $("examples").innerHTML = EXAMPLES.map(([t], i) => `<option value="${i}">${esc(t)}</option>`).join("");
  $("examples").addEventListener("change", () => { $("query").value = EXAMPLES[$("examples").value][1]; runQuery(); });
  $("query").value = EXAMPLES[0][1];
  $("run").addEventListener("click", runQuery);
  $("query").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) runQuery(); });

  await init();
  const fromHash = () => {
    try { return decodeURIComponent(location.hash.slice(1)).split("/"); } catch { return []; }
  };
  window.addEventListener("hashchange", () => {        // a link such as #pallet_change/C4
    const [s, a] = fromHash();
    if (s && s !== data?.scenario) loadScenario(s, a);
    else if (a && data) select(a);
  });
  const [scen, ask] = fromHash();
  await loadScenario(scen || "jam_pe3", ask);
}

main().catch((e) => {
  $("db-info").textContent = `Could not start: ${e.message}`;
  $("db-info").className = "err";
  console.error(e);
});
