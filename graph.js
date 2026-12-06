// Graph side of the browser view: load an exported scenario into Relate WASM and query it.
// No DOM here, so tests/web_smoke.mjs can run the same code in Node.

const NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

export function query(db, q, params) {
  const r = JSON.parse(db.execute(q, params === undefined ? null : JSON.stringify(params)));
  if (r.error) throw new Error(`${r.error}\n${q}`);
  return Object.assign(r.rows, { columns: r.columns, stats: r.stats });
}

function safe(name) {
  if (!NAME.test(name)) throw new Error(`bad label or type in data: ${name}`);
  return name;
}

/** Create the scenario's nodes and relationships with UNWIND batches. */
export function loadGraph(db, g) {
  const t0 = performance.now();
  let nodes = 0, rels = 0;
  for (const [label, rows] of Object.entries(g.nodes)) {
    const l = safe(label);
    query(db, `CREATE INDEX ${l.toLowerCase()}_id IF NOT EXISTS FOR (n:${l}) ON (n._id)`);
    for (let i = 0; i < rows.length; i += 2000) {
      query(db, `UNWIND $rows AS r CREATE (n:${l}) SET n = r`, { rows: rows.slice(i, i + 2000) });
    }
    nodes += rows.length;
  }
  query(db, "CREATE INDEX tag_path IF NOT EXISTS FOR (t:Tag) ON (t.path)");
  for (const grp of g.rels) {
    const [t, a, b] = [safe(grp.type), safe(grp.from), safe(grp.to)];
    for (let i = 0; i < grp.rows.length; i += 2000) {
      query(db, `UNWIND $rows AS r MATCH (a:${a} {_id: r[0]}), (b:${b} {_id: r[1]}) ` +
                `CREATE (a)-[x:${t}]->(b) SET x = r[2]`, { rows: grp.rows.slice(i, i + 2000) });
    }
    rels += grp.rows.length;
  }
  return { nodes, rels, ms: Math.round(performance.now() - t0) };
}

/** Zones in order with their devices and signals, the devices outside zones, active alarms. */
export function lineStatus(db) {
  const line = query(db, "MATCH (l:Line) RETURN l.name AS name, l.t AS t, l.scenario AS scenario")[0];
  const zones = query(db, "MATCH (z:Zone) RETURN z.name AS name, z.description AS description ORDER BY z.ord")
    .map(z => ({ ...z, devices: {} }));
  const byZone = Object.fromEntries(zones.map(z => [z.name, z]));
  const other = {};
  const rows = query(db,
    "MATCH (d:Device) OPTIONAL MATCH (d)-[:IN_ZONE]->(z:Zone) OPTIONAL MATCH (d)-[w:WIRED_TO]->(t:Tag) " +
    "RETURN d.name AS name, d.kind AS kind, d.location AS location, z.name AS zone, w.role AS role, " +
    "t.value AS value, t.short AS tag ORDER BY d.name");
  for (const r of rows) {
    const home = r.zone ? byZone[r.zone].devices : other;
    const d = home[r.name] ??= { name: r.name, kind: r.kind, location: r.location, signals: {} };
    if (r.role) d.signals[r.role] = { value: r.value, tag: r.tag };
  }
  for (const z of zones) {
    const motors = Object.values(z.devices).filter(d => d.kind === "motor");
    z.running = motors.length > 0 && motors.every(m => (m.signals.feedback ?? m.signals.run)?.value === true);
  }
  const downstream = query(db, "MATCH (:Zone)-[:FEEDS_INTO]->(d:Device) RETURN d.name AS name")[0]?.name;
  const alarms = query(db, "MATCH (a:Alarm {active: true})-[:ON]->(t:Tag) " +
                           "RETURN a.code AS code, a.text AS text, t.short AS tag ORDER BY a.code");
  return { line, zones, devices: other, downstream, alarms };
}

/** Every physical input a tag depends on through the program: the plain graph answer. */
export function inputsOf(db, path) {
  return query(db,
    "MATCH (i:Tag)-[:FEEDS*1..40]->(:Tag {path: $p}) WHERE i.io IN ['DI', 'AI'] " +
    "WITH DISTINCT i OPTIONAL MATCH (d:Device)-[:WIRED_TO]->(i) " +
    "RETURN i.short AS tag, i.addr AS addr, i.value AS value, d.name AS device, d.kind AS kind " +
    "ORDER BY i.addr", { p: path });
}

// How the tracer's cause relates to the inputs a FEEDS query finds:
//   "input"   it is one of them;
//   "relay"   an e-stop or door: it reaches the program only through the safety relay's wiring;
//   "history" an internal value with no change in the loaded event history, which starts after
//             the line started: it was set before the history begins;
//   "other"   none of these.
export function causeRoute(db, cause, inputs) {
  if (inputs.some((i) => i.tag === cause)) return "input";
  const relay = query(db, "MATCH (:Tag {short: $c})<-[:WIRED_TO]-(:Device)<-[:FED_BY]-(:Device)-[:WIRED_TO]->(k:Tag) " +
                          "RETURN k.short AS k", { c: cause });
  if (relay.some((r) => inputs.some((i) => i.tag === r.k))) return "relay";
  const tag = query(db, "MATCH (t:Tag {short: $c}) MATCH (l:Line) OPTIONAL MATCH (e:Event)-[:CHANGED]->(t) " +
                        "RETURN t.io AS io, l.history_from AS hf, count(e) AS changes", { c: cause })[0];
  if (tag && !["DI", "AI"].includes(tag.io) && tag.hf > 0 && tag.changes === 0) return "history";
  return "other";
}

export const EXAMPLES = [
  ["Motors and their run outputs",
   "MATCH (d:Device {kind: 'motor'})-[w:WIRED_TO]->(t:Tag)\nRETURN d.name AS motor, w.role AS signal, t.short AS tag, t.value AS value\nORDER BY motor, signal"],
  ["Statements that write a fault latch",
   "MATCH (s:Stmt)-[:WRITES]->(t:Tag)\nWHERE t.short ENDS WITH '.Fault'\nRETURN t.short AS tag, s.line AS line, s.text AS st, s.guard_st AS runs_if\nORDER BY tag, line"],
  ["What changed in the last 10 s",
   "MATCH (l:Line) WITH l.t AS now\nMATCH (e:Event)-[:CHANGED]->(t:Tag) WHERE e.t > now - 10000 AND t.io <> 'PIN'\nRETURN e.t / 1000.0 AS t_s, t.short AS tag, e.old AS old, e.new AS new, e.by AS by\nORDER BY e.i DESC LIMIT 25"],
  ["Who feeds the safety relay",
   "MATCH (k:Device {kind: 'safety_relay'})-[:FED_BY]->(f:Device)-[:WIRED_TO]->(t:Tag)\nRETURN k.name AS relay, f.name AS device, f.kind AS kind, t.value AS ok"],
  ["Notes about a device or alarm",
   "MATCH (n:Note)-[:ABOUT]->(x)\nRETURN n.title AS note, collect(coalesce(x.name, x.code)) AS about"],
];
