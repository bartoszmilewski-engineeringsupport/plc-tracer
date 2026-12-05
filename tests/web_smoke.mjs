// Load every exported scenario into Relate WASM (the same build the page uses) and run the
// page's queries. Run: npm run test:web  (after `plctrace web`).
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { initSync, RelateDb } from "@relate/relate-wasm";
import { loadGraph, lineStatus, inputsOf, query, EXAMPLES } from "../web/graph.js";

const require = createRequire(import.meta.url);
initSync({ module: readFileSync(require.resolve("@relate/relate-wasm/relate_bg.wasm")) });
const data = (f) => JSON.parse(readFileSync(new URL(`../web/data/${f}`, import.meta.url), "utf8"));
const check = (ok, msg) => { if (!ok) { console.error("FAIL", msg); process.exitCode = 1; } };

const expect = {
  normal: [true, true, true, true, true], jam_pe3: [false, false, false, true, true],
  estop_es2: [false, false, false, false, false], air_low: [false, false, false, true, true],
};
for (const s of data("index.json").scenarios) {
  const d = data(s.file);
  const db = new RelateDb();
  const n = loadGraph(db, d.graph);
  const want = Object.values(d.graph.nodes).reduce((a, r) => a + r.length, 0);
  check(n.nodes === want, `${s.name}: ${n.nodes} nodes, want ${want}`);
  const back = query(db, "MATCH ()-[r]->() RETURN count(r) AS c")[0].c;
  check(back === n.rels, `${s.name}: ${back} relationships, want ${n.rels}`);
  const st = lineStatus(db);
  if (expect[s.name]) check(JSON.stringify(st.zones.map(z => z.running)) === JSON.stringify(expect[s.name]),
                            `${s.name}: running ${st.zones.map(z => z.running)}`);
  for (const [title, q] of EXAMPLES) check(Array.isArray(query(db, q)), `${s.name}: example ${title}`);
  if (s.ask) {
    const path = d.names[s.ask.toLowerCase()];
    const ins = inputsOf(db, path);
    const cause = d.traces[path].causes[0].tag;
    // the cause is one of the inputs, or (e-stops, doors) reaches the program only through the
    // safety relay's wiring, which a query over the program alone cannot see
    const direct = ins.some(i => i.tag === cause);
    const viaRelay = query(db, "MATCH (:Tag {short: $c})<-[:WIRED_TO]-(:Device)<-[:FED_BY]-(:Device)-[:WIRED_TO]->(k:Tag) " +
                               "RETURN k.short AS k", { c: cause }).some(r => ins.some(i => i.tag === r.k));
    check(direct || viaRelay, `${s.name}: cause ${cause} not reachable from the ${ins.length} inputs`);
    console.log(`${s.name.padEnd(14)} ${String(n.ms).padStart(4)} ms load, ${st.alarms.length} alarm(s), ` +
                `${s.ask} depends on ${ins.length} inputs, the cause is ${cause}${direct ? "" : " (via the safety relay)"}`);
  }
  db.free();
}
if (!process.exitCode) console.log("web smoke test ok");
