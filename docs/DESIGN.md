# PLC Tracer: design

Hackathon: Relate by Neo4j ("Context, connected"). Deadline Fri 11 Dec 2026, 6 PM PST = Sat 12 Dec 02:00 UK.
Scoring: Relate use 30, works 25, useful 20, README/setup 15, creativity 10.

## The problem

A conveyor stops. The HMI says "C1 stopped". The technician opens the PLC program and follows the
logic by hand: the run command needs the zone enabled, the zone needs the next one running, that one
has a latched jam fault, the jam came from photo-eye PE5 blocked for 8 s. That takes 10-30 minutes
with a laptop and the program open, and it needs someone who can read the code.

PLC Tracer answers "why is C1 stopped?" in one step, walking the program's dependency graph with the
live values, down to the physical cause and the device to go and look at.

## Inputs

- **IEC 61131-3 Structured Text** (`.st`): PROGRAMs and FUNCTION_BLOCKs, VAR blocks with `AT %IX0.0`
  addresses and `(* comments *)`, assignments, IF/ELSIF/ELSE, CASE, boolean, compare and arithmetic
  expressions, standard FBs (TON, TOF, R_TRIG, F_TRIG, SR, RS, CTU). Parsed with a Lark grammar
  (subset; unknown statements are kept as opaque nodes, not dropped).
- **Plant file** (`plant.yaml`): zones, devices (motors, eyes, buttons, valves), which I/O address
  each device is wired to, zone order, location text.
- **Notes** (`notes/*.md`): maintenance notes per device ("PE5: lens gets dusty, clean and check the
  reflector"). Full-text indexed in Relate.
- **Values**: from the built-in simulator (default, no hardware), a JSON snapshot, or (stretch) live
  Modbus TCP from a real or soft PLC.

## Graph model (Relate)

```
(:Pou {name, kind})                         PROGRAM / FUNCTION_BLOCK / FUNCTION
(:Instance {path, type})-[:OF_TYPE]->(:Pou)  C3 : FB_Zone, flattened paths like "Line.C3"
(:Tag {path, type, addr, io, comment, value})   io = DI | DQ | AI | AQ | MEM | TIMER | LATCH
(:Stmt {id, pou, line, text, expr, kind})       one assignment / IF branch / FB call
(:Stmt)-[:WRITES {how}]->(:Tag)                 how = assign | set | reset | fbout
(:Tag)-[:READ_BY {neg, role}]->(:Stmt)          role = cond | value | reset | input
(:Tag)-[:FEEDS]->(:Tag)                         derived: direct dependency, for fast path queries
(:Device {name, kind, location})-[:WIRED_TO]->(:Tag)
(:Device)-[:IN_ZONE]->(:Zone)-[:NEXT]->(:Zone)
(:Alarm {code, text})-[:RAISED_BY]->(:Tag)
(:Note {text})-[:ABOUT]->(:Device)              full-text index on Note.text
(:Event {t, value})-[:CHANGED]->(:Tag)          transitions recorded by the simulator (first-out)
```

Program logic, wiring, plant layout, alarms and maintenance know-how live in one graph. The trace
crosses all of them: tag → statement → tag → ... → input → device → zone → note.

## The tracer: `why(tag)`

1. Read the tag's value and the statements that write it (Cypher, `WRITES`).
2. Evaluate each statement's expression with the live values and find the **blocking terms**:
   for `A AND B AND NOT C`, the terms that are false; for an OR, the blockers of every branch.
3. Recurse on each blocking tag. Stop at a physical input (→ its device, zone, notes), a latch
   (→ the event that set it and the condition at that time), or a timer (→ its input and elapsed).
4. Return a blame tree plus a short list of **root causes**, ranked, each with device, location,
   alarm text and the matching maintenance note.

Example output:

```
C1 motor (%QX0.0) is OFF
└─ Line.C1.RunCmd = Line.Running AND C2.Running AND NOT C1.Fault
   └─ C2.Running is FALSE ← C2.RunCmd needs C3.Running
      └─ C3.Running is FALSE ← C3.Fault latched at 14:02:11
         └─ set by C3.JamTimer.Q (PE5 blocked > 8 s while belt moving)
            └─ ROOT CAUSE: PE5 (%IX1.4) still blocked. Photo-eye at C3 discharge, aisle 2.
               Note: "PE5 lens gets dusty; clean, check reflector alignment"
               Fix: clear the tote at PE5, press START to acknowledge.
```

## Pieces

| Piece | What | Relate use |
|---|---|---|
| `plctrace/st` | ST parser → POUs, vars, statements, expressions | |
| `plctrace/sim` | scan-cycle interpreter for the ST subset, fault injection, event log | |
| `plctrace/graph` | loader (UNWIND batches) into a Relate store; JSON export for the web | embedded Python, transactions |
| `plctrace/why` | the tracer | Cypher traversals, full-text search |
| `plctrace/mcp` | MCP server: `why`, `find`, `inputs_of`, `what_if`, plus Relate's own `relate serve --mcp` for raw Cypher | MCP |
| `web/` | static page (GitHub Pages): line overview, pick a fault scenario, click a stopped device, see the trace as a graph | WebAssembly |
| `demo/` | 5-zone conveyor line in ST, plant.yaml, notes, 6 fault scenarios | |

## Demo line

Five belt zones C1→C5 into a palletiser (downstream ready). Each zone is an `FB_Zone` instance:
motor + feedback, end photo-eye, jam timer, motor-feedback timer, latched fault acknowledged by START.
Zones start downstream first and each runs only while the next one runs (the interlock chain that
makes traces deep). Line level: two e-stops in series into a safety relay, guard door switch, air
pressure switch for the transfer pusher at C3, start/stop buttons. Logic modelled on QNX-PLC's
conveyor program (own MIT code, disclosed).

Scenarios: jam at PE5, broken M4 (no feedback), e-stop ES2 pressed, guard door open, air pressure
low (pusher), downstream not ready (normal wait, not a fault: the trace must say so).

## Plan (evenings)

| Day | Work |
|---|---|
| Sat 6 | ST grammar + parser + demo program + parser tests |
| Sun 7 | simulator + fault injection + event log; graph loader |
| Mon 8 | tracer + CLI (`plctrace why C1.Motor`) + tests over all 6 scenarios |
| Tue 9 | MCP server, AI assistant demo, notes full-text |
| Wed 10 | web view on Relate WASM, GitHub Pages |
| Thu 11 | README, video (≤ 2 min), Devpost; buffer to Sat 02:00 UK |

## Rules to keep

- Public GitHub repo, topic `relate` (+ `relate-neo4j-hackathon`), MIT licence.
- No KNAPP / AMI / employer material anywhere. Demo program written fresh.
- Disclose reuse of QNX-PLC logic and AI use in the submission.
- Judges bring their own API keys: the tracer itself needs no LLM; only the agent demo does.
