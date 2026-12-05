# PLC Tracer: design

Hackathon: Relate by Neo4j ("Context, connected"). Deadline Fri 11 Dec 2026, 6 PM PST.

## The problem

A conveyor stops. The HMI says "C1 stopped". The technician opens the PLC program and follows the
logic by hand: the run command needs the zone available, the zone needs the next one available, that
one has a latched jam fault, the jam came from a photo-eye blocked for 8 s. That takes 10 to 30
minutes with a laptop and the program open, and it needs someone who can read the code.

A dependency graph alone does not answer it: M1Run depends on 15 inputs, and 14 of them are fine.
The answer needs the values, at the right moments.

## Pieces

| Piece | What |
|---|---|
| `plctrace/st` | Lark LALR grammar and transformer: POUs, VAR sections, statements, expressions as tuples |
| `plctrace/program.py` | flattens instances (`Line.C3.Fault`), resolves names, turns every write into a `Write` with its full guard and its own branch condition |
| `plctrace/sim/engine.py` | scan engine: runs the resolved program, IEC timers, edges, latches, counters; event log |
| `plctrace/sim/beltline.py`, `run.py` | the conveyor model (totes, eyes, motors, safety circuit) and the scenarios |
| `plctrace/graph.py` | loads program, plant, notes and events into Relate in one transaction |
| `plctrace/why.py` | the tracer and the text renderer |
| `plctrace/server.py` | MCP server |
| `plctrace/web.py`, `web/` | export for the browser; the page on Relate WASM |

## Writes, guards and conditions

Each write gets an id: `inst@line[#n]` for an assignment, `{call}:{pin}` for an FB input,
`{call}:{FB}.{pin}` for a standard FB output, `{call}:=>{target}` for an FB output assignment.

- `guard`: everything that must hold for the write to run: its IF/ELSIF/CASE branch, the earlier
  branches being FALSE, and no RETURN before it.
- `cond`: the branch's own condition without the "earlier branches FALSE" part. The tracer explains a
  write from `cond` (why this branch ran) and its expression (why this value).

The engine records, for every write that runs, the values its expression and guard read. Inside an
IF or CASE it also records the values the conditions had when they were decided (`?tag`, plus `?@`,
the event sequence number at that moment), because the branch body may change them
(`IF NOT Done THEN Done := TRUE; ...`). For nested IFs the outer values win.

Events record every change of a BOOL or integer tag: time, a global sequence number `i`, old, new, the
write that made it (or `FIELD` for an input) and the values that write read.

## The tracer

`why(name)` resolves a tag, a device (its run output, contact, eye...) or a zone (its motor's run
output), then `explain(tag, at)`. `at` is `None` (now) or a moment `(t, i)`: the state just before
event `i`.

- **Input** (DI/AI or no writers): stop. Attach device, location, zone, active alarms, notes. A motor
  feedback that is FALSE continues to the motor's run output; a safety relay that is off continues to
  the devices in its `fed_by`.
- **Now, written this scan**: take the last write that ran. If its result only holds because it reads
  the tag itself (a seal-in: the result changes when the self term is flipped), explain the event
  that last changed the tag instead. Otherwise evaluate `cond` and the expression with the recorded
  reads and follow the deciding terms (below). A literal default (`X := FALSE;` with a later
  `IF c THEN X := TRUE`) is explained by the later writes' conditions.
- **Now, not written this scan**: the value is latched. Explain the event that set it, at that moment.
  Add the remedy: writes that would write another value and whose guard is FALSE now give their
  deciding guard terms; for a seal-in, the terms whose flip changes the result.
- **At a moment**: find the event that set the value before that moment and explain its write with
  the values it read.

**Deciding terms** (`decisive`): for an AND that is FALSE, the FALSE terms; for an OR that is TRUE,
the TRUE terms. These are "key" and followed. For an AND that is TRUE (or an OR that is FALSE) every
term is needed and none decides alone: follow the one that changed last. Among terms that changed
within 500 ms of each other prefer program logic over sensors, because a sensor there is usually the
normal consequence (a tote arriving at an eye). A term that equals the tag itself is dropped.

**Timers and edges** get their own wording: TON timing / done / IN FALSE; TOF following IN / off-delay
running / expired; TP pulse running / over (IN must fall and rise again); R_TRIG / F_TRIG edge.

**Causes**: the leaves of the key branches. A branch whose key children were all explained elsewhere
is a consequence, not a cause. Each leaf gets a rank from the tags met on the way: under a TRUE
`fault`-role tag 0 (FAULT), under an open safety device 1 (SAFETY), otherwise 2 (INTERLOCK), under a
TRUE `wait`-role tag 3 or 4 (WAIT; what the innermost wait waits for ranks first). A timer still
timing is a wait; a finished TP pulse is "stopped". Causes sort by rank, then longest chain.

**Remedies** are the leaves of the remedy branches. A fault input that is still there (a tote still at
the eye) goes first.

## Graph model

See the README. Expressions are stored as JSON (`expr`, `guard`, `cond`) and as readable ST
(`expr_st`, `guard_st`, `cond_st`). The browser export drops the JSON forms and the recorded reads.

## Limits

- No loops, arrays, pointers, methods or OOP extensions; EXIT is rejected.
- One call per FB instance per scan (a second call is rejected: the writes inside would collide).
- TIME and REAL values are not in the event history.
- The graph holds the last 10 minutes of events; a value held since before that says so.
- Values come from the built-in simulator. A live PLC (Modbus TCP or OPC UA snapshot into the same
  Tag values and events) is the obvious next step.

## Rules kept

- Public repo, MIT. No employer material: the demo program, plant and notes were written for this
  project. QNX-PLC logic reuse and AI use are disclosed in the README.
- The tracer needs no LLM and no API key.
