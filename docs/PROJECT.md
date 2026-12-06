# PLC Tracer: the whole project

This file explains PLC Tracer from start to finish: the problem it solves, the idea behind it, what
each part does, how a question becomes an answer, and what it can and cannot do. It is written for
someone who has not seen the code. The [README](../README.md) is the short version with the commands,
and [DESIGN.md](DESIGN.md) has the tracer's exact rules.

---

## 1. In one paragraph

PLC Tracer answers the question every maintenance technician asks when a machine stops: **"why is this
output off?"** It reads a PLC program written in IEC 61131-3 Structured Text (ST), a description of
the plant (which sensor, motor or button is wired to which PLC input, where it is, which alarms
exist), the maintenance notes, and the recent history of every signal. It puts all of that into one
graph database ([Relate](https://relatedb.ai)). Then, for the output you ask about, it walks the
graph back through the logic, using the real values at each moment, and stops at the physical cause:
a photo-eye that is blocked, a motor that does not give feedback, an e-stop that is pressed. It says
where that device is, which alarm is active, what the maintenance note says, and what to do to get
the machine running again.

---

## 2. The problem

### What happens on the shop floor today

A conveyor line stops. The HMI (the operator screen) shows "C1 stopped" or just a grey motor symbol.
The operator calls maintenance. The technician then has to:

1. find a laptop with the PLC software and the right project version,
2. connect to the PLC and go online,
3. open the rung or ST line that drives the C1 motor,
4. see which condition is FALSE, jump to where that condition is written, and repeat,
5. go through function blocks, timers, latched faults and the safety circuit,
6. arrive at a sensor or a motor, and only then walk to it on the line.

On a long line this takes 10 to 30 minutes per stop, and it needs one of the few people on site who
can read the PLC code. Most stops have simple physical causes (a box stuck at a photo-eye, a guard
door left open, low air), but finding them through the code is slow.

### Why a plain "dependency graph" is not enough

The obvious idea is to build a graph of the program: which tags feed which. That graph exists in many
tools. But it answers the wrong question. Ask it "what does the C1 motor depend on?" and it says:
**15 physical inputs** (every eye, every motor feedback, the air switch, the palletiser, START,
STOP...). Fourteen of them are fine. The technician needs the **one** that is wrong now.

To get to that one you need:

- **the values**, at the right moment, not just the structure,
- **time**: a latched fault was set seconds or minutes ago by a condition that may be gone now,
- **the order inside a PLC scan**: things that happen in the same 20 ms scan still happen in order,
- **the plant**: e-stops often act through a safety relay's wiring, not through the program at all,
- **context**: where the device is, the alarm text, what the last technician wrote about it.

That is a graph problem with values and time on it, which is what PLC Tracer builds.

---

## 3. The idea

> Put the program, the plant, the alarms, the notes and the event history into **one graph**, and
> answer "why" by walking it with values, following only the conditions that **decide** the result.

Three ideas make it work:

1. **Follow only what decides.** If `Run := Available AND NOT Waiting` is FALSE because `Available`
   is FALSE, there is no point looking at `Waiting`. The tracer evaluates each expression with the
   recorded values and follows only the terms that make the result what it is.
2. **Explain a latched value at the moment it was set.** A fault bit that is TRUE now may have been
   set 7 seconds ago. The tracer finds the event that set it and evaluates the statement with the
   values it read at that moment. Then it also says what would clear it (the "remedy").
3. **Cross from the program into the plant.** When the trace reaches a PLC input, it continues
   through the plant description: an input is a device, a motor feedback that is missing points to
   the motor's run output, a safety relay that is off points to the e-stops and doors wired into it.

The result is a short, ranked answer: the cause, the kind of stop (fault, safety, interlock or a
normal wait), the alarm, the note, and the steps to clear it.

---

## 4. What you get: an example

The demo line has five belt conveyors (C1 to C5) feeding a palletiser. In the `jam_pe3` scenario a
tote gets stuck at the end of C3. Asking why the C1 motor is off:

```
$ plctrace why M1Run --scenario jam_pe3
Why is M1Run FALSE?

M1Run = C1.Run = FALSE  :=  C1.Available AND NOT C1.Waiting
└─ C1.Available = FALSE  :=  C1.LineRun AND C1.Permit AND C1.NextAvailable AND NOT C1.Fault
   └─ C1.NextAvailable = C2.Available = FALSE  :=  ...
      └─ C2.NextAvailable = C3.Available = FALSE  :=  ...
         └─ C3.Fault = TRUE  :=  TRUE   IF C3.JamTimer.Q   [held since 39.3 s (6.7 s ago)]
            ├─ C3.JamTimer.Q = TRUE   [TON: IN has been TRUE for 8.0 s]   (at 39.3 s)
            │  └─ C3.JamTimer.IN = TRUE   [became TRUE at 31.3 s]
            │     ├─ C3.EyeBlocked = PE3 = TRUE   [PE3 photo-eye: C3 discharge, inside the transfer guard; still TRUE]
            │     └─ C3.Running = TRUE
            └─ C3.Ack = StartEdge.Q = FALSE   TO CLEAR
               └─ StartEdge.CLK = StartPb = FALSE   [S1 START button]   TO CLEAR

FAULT     M1Run is FALSE (M1 contactor, C1 belt)
          A latched fault is in the way.
Cause     PE3 photo-eye blocked, since 31.3 s, still now   (PE3)
          C3 discharge, inside the transfer guard
Alarm     A302 C3 jam at PE3
To clear  1. PE3 photo-eye must be clear
          2. press S1 START button
Note      PE3 at the C3 transfer
```

Read from the top: C1 cannot run because C2 is not available, C2 because C3 is not available, C3
because it has a latched fault. The fault was set 6.7 s ago by the jam timer, which ran 8 s while the
eye PE3 was blocked and the belt was moving. PE3 is **still** blocked. To clear it: remove the tote
at PE3, then press START. The trace went from a motor at one end of the line to a sensor three
conveyors away, through two function block instances, a timer and a latch, in about half a second.

---

## 5. The parts

```
 demo/line/*.st ──► ST parser ──► program model ──► scan engine ◄── conveyor simulator
 plant.yaml                        (writes,          (runs the        (totes, eyes,
 notes/*.md                         guards)           program)         motors, safety)
                                       │                  │
                                       ▼                  ▼  event log
                                  ┌──────────────────────────────┐
                                  │   Relate graph (one store)   │
                                  └──────────────────────────────┘
                                     │          │            │
                                   CLI     MCP server    web export ──► browser (Relate WASM)
                                     └─────── tracer (why) ──┘
```

| Part | File(s) | What it does |
|---|---|---|
| ST parser | `plctrace/st/` | A Lark (LALR) grammar for a practical subset of Structured Text: PROGRAM, FUNCTION_BLOCK, VAR sections with `AT %IX` addresses, assignments, IF/ELSIF/ELSE, CASE, RETURN, FB calls, typed literals (`INT#5`, `WORD#16#FF`, `8#17`, `T#1m30s`). Turns source into a syntax tree, and reports errors with their file and line. |
| Program model | `plctrace/program.py` | Flattens instances into paths (`Line.C3.Fault`), resolves every name, and turns every write into a `Write` with its expression, its **guard** (everything that must be true for it to run) and its own branch **condition**. |
| Expressions | `plctrace/expr.py` | Evaluates BOOL, integer, REAL and TIME expressions with IEC rules (integer division truncates toward zero, MOD takes the dividend's sign, AND/OR/XOR on integers are bitwise), and finds the **deciding terms** of an expression. Division by zero and out-of-range conversions are errors, never a silent value. |
| Scan engine | `plctrace/sim/engine.py` | Runs the program scan by scan like a PLC, with IEC timers and function blocks (TON, TOF, TP, R_TRIG, F_TRIG, SR, RS, CTU, CTD). Logs every change of a BOOL or integer tag as an **event**, with the values the writing statement read. |
| Conveyor simulator | `plctrace/sim/beltline.py`, `run.py` | A physical model of the demo line: totes moving on belts, photo-eyes, motor contactors with feedback, the safety relay, air pressure, the palletiser. Scenarios inject faults (a jam, a broken motor, an e-stop...). |
| Graph loader | `plctrace/graph.py` | Writes the program, plant, alarms, notes and events into Relate in one transaction, with a unique key per node type and a full-text index on the notes. |
| Tracer | `plctrace/why.py` | Answers `why(tag)` by reading the graph with Cypher, and renders the answer as text (coloured in a terminal) or JSON. |
| CLI | `plctrace/cli.py` | `plctrace why / scenarios / load / cypher / web / mcp`. |
| MCP server | `plctrace/server.py` | Lets an AI assistant ask the line questions through tools. |
| Web export + page | `plctrace/web.py`, `web/` | Exports each scenario to JSON; a static page loads it into Relate WASM in the browser. |
| Demo | `demo/line/` | The ST program, `plant.yaml`, `scenarios.yaml` (twelve scenarios) and six maintenance notes. |
| Tests | `tests/` | 506 pytest tests (plus 23 known open defects kept as strict xfails), a Node smoke test of the browser data, and 8 Playwright browser tests. |

---

## 6. How it works, step by step

### Step 1: read the program

`line.st` holds one function block, `FB_Zone`, used five times (C1 to C5), and the `Line` program
that wires the zones together, handles START/STOP and the safety relay, and drives the motors and
lamps. The parser reads it; `program.py` then builds a list of every place a tag is written. For
example the statement `Fault := TRUE;` inside `IF FbTimer.Q THEN ... ELSIF JamTimer.Q THEN` in
instance C3 becomes a write to `Line.C3.Fault` with:

- **expression**: `TRUE`
- **condition** (why this branch): `C3.JamTimer.Q`
- **guard** (everything needed): `NOT C3.FbTimer.Q AND C3.JamTimer.Q`

Function block inputs and outputs (`C3(EyeBlocked := PE3, ...)`, `Running => ...`) and the outputs
of standard FBs (a timer's `Q`) are writes too, so the trace can pass through them.

### Step 2: run it

The scan engine runs the program every 20 ms against the simulator. The simulator moves totes, sets
the eyes, answers motor run commands with feedback, and opens or closes the safety relay. Each
scenario starts the line, runs it normally for 30 s, then injects its fault and runs a few seconds
more. Every change of a tag is logged as an event: time, a global **sequence number**, old and new
value, the statement that made it, and the values that statement read. Inside an IF, the engine also
records what the IF's condition was **when the branch was chosen**, because the branch body may change
it (`IF NOT Done THEN Done := TRUE; ...`).

A statement that fails at run time (a division by zero, a conversion out of range, a REAL overflow)
is handled the way a PLC does it: that statement is skipped and writes nothing, the rest of the scan
runs, and a **runtime error** is recorded with its file and line. The trace then shows the error and
gives the verdict ERROR, and the MCP `line_status` tool lists it.

### Step 3: build the graph

Everything goes into one Relate graph (about 830 nodes and 1,600 relationships):

```
(Instance)-[:OF_TYPE]->(Pou)            (Instance)-[:PART_OF]->(Instance)     (Tag)-[:OF]->(Instance)
(Stmt)-[:WRITES]->(Tag)                 (Tag)-[:READ_BY {role, neg}]->(Stmt)  (Tag)-[:FEEDS]->(Tag)
(Device)-[:WIRED_TO {role}]->(Tag)      (Device)-[:IN_ZONE]->(Zone)           (Zone)-[:FEEDS_INTO]->(Zone|Device)
(Device)-[:FED_BY]->(Device)            (Alarm)-[:ON]->(Tag)                  (Note)-[:ABOUT]->(Device|Zone|Alarm)
(Event)-[:CHANGED]->(Tag)               (Event)-[:BY]->(Stmt)
```

- A **Tag** is a variable (`Line.C3.Fault`), with its current value and I/O address if it has one.
- A **Stmt** is one write, with its source line, expression, guard and condition (as JSON and as
  readable ST).
- A **Device** is a physical thing (motor M3, eye PE3, e-stop ES2) wired to tags, in a zone, with a
  location ("C3 discharge, inside the transfer guard").
- **FED_BY** says which devices feed which: the safety relay K1 is fed by ES1, ES2 and the door GD1.
- **Alarm**, **Note** and **Event** carry the alarm texts, the maintenance notes and the history.

### Step 4: trace

`why("M1Run")`:

1. **Resolve the name.** A tag, a device (M1 → its run output) or a zone (C1 → its motor's output).
2. **Is it an input?** If nothing in the program writes it, it is physical: stop here and attach the
   device, location, alarms and notes. Two exceptions continue: a missing motor feedback goes on to
   the motor's run output, and a safety relay that is off goes on to the devices that feed it.
3. **Was it written this scan?** Take the last write that ran. Evaluate its condition and expression
   with the values it read, find the **deciding terms**, and explain each of them the same way.
4. **Not written this scan?** Then the value is **held** (latched). Find the event that last changed
   it and explain that write **at that moment**, with the values it read then. Then add the
   **remedy**: the writes that would set the other value, and which of their conditions are missing.
5. **Seal-in latches** (`Run := (Start OR Run) AND NOT Stop`) are detected by flipping the self term:
   if the result only holds because the tag reads itself, the trace explains the event that set it.

**Deciding terms:** for an AND that is FALSE, the FALSE terms; for an OR that is TRUE, the TRUE terms.
For an AND that is TRUE, no single term decides, so the tracer follows the term that **changed last**
(that is what made the result change). Among terms that changed within 500 ms of each other it
prefers program logic over sensors, because a sensor changing then is usually the normal consequence
(a tote arriving at an eye).

**Timers and edges** get their own wording: "TON: IN has been TRUE for 8.0 s", "TP pulse over: IN
must fall and rise again", "rising edge of CLK: no edge this scan".

### Step 5: decide what kind of stop it is

Each cause found at the leaves gets a rank from what the trace passed on the way:

| Rank | Verdict | Meaning | Example |
|---|---|---|---|
| 0 | FAULT | under a latched fault tag | jam at PE3, missing motor feedback |
| 1 | SAFETY | under an open safety device | e-stop pressed, guard door open |
| 2 | INTERLOCK | a permissive is missing | air pressure low |
| 3-4 | WAIT | under a "wait" tag: normal operation | palletiser changing a pallet |

Tag roles come from `plant.yaml` (`*.Fault: fault`, `*.Waiting: wait`). This is what lets the tracer
say "this is a normal wait, not a fault" instead of sending someone to fix a working machine.

### Step 6: answer

The renderer prints the tree and a verdict block: **verdict**, **cause** (with location and since
when), **alarm**, **to clear** (numbered steps), **note**. The same answer is available as JSON
(`--json`) for the MCP server and the web page.

---

## 7. The demo line and its scenarios

Five belt conveyors carry totes from an infeed (C1) to a palletiser (PAL1). Each zone has a motor
with contactor feedback (M1-M5) and a photo-eye at its end (PE1-PE5). A zone runs only while the zone
after it is available, so a problem downstream stops everything upstream. A zone with a tote at its
end eye waits (belt off, no fault) while the next zone is not running. The operator station has
START, STOP, an e-stop ES1, run and fault lamps. A second e-stop ES2 is at the palletiser gate, a
guard door GD1 at the C3 transfer, and an air pressure switch PS1 for the C3 pusher. Both e-stops and
the door go through safety relay K1.

| Scenario | Ask | What happens | What the tracer finds |
|---|---|---|---|
| `jam_pe3` | `M1Run` | a tote sticks at the end of C3 | FAULT: PE3 blocked, latched jam; clear PE3, press START |
| `broken_m4` | `M2Run` | contactor KM4 fails, M4 gets no feedback | FAULT: M4 feedback missing; fix M4, press START |
| `estop_es2` | `M3Run` | someone presses ES2 at the palletiser | SAFETY: ES2 pressed, through K1 |
| `door_open` | `LampRun` | the guard door at C3 is opened | SAFETY: GD1 open |
| `air_low` | `M1Run` | air pressure drops at the C3 pusher | INTERLOCK: PS1 low |
| `pallet_change` | `M4Run` | the palletiser changes a pallet | WAIT: normal, not a fault |
| `dirty_eye_pe2` | `M1Run` | PE2's lens is dirty: it reads blocked with no tote there | FAULT: PE2 blocked, latched jam; clean PE2, press START |
| `double_fault` | `M1Run` | contactor KM4 fails while a tote is stuck at C3 | FAULT: M4 feedback missing. C3 stopped first, so its jam never latched |
| `flutter_pe3` | `M1Run` | PE3 reads blocked, clear, blocked in three 20 ms scans | ON: the jam timer restarts each time, nothing latches |
| `jam_pe2_pe4` | `M1Run` | totes stick at PE2 and PE4 in the same scan | FAULT: both eyes, both alarms, both to clear before START |
| `load_cell_over_range` | `PalletLoad` | load cell LC1 reads 32767 (over range); `FB_Scale` multiplies it by 2 | ERROR: INT overflow at `line.st:68`, statement skipped, the line runs on |
| `stale_jam` | `M1Run` | a jam latched 15 minutes ago, older than the 10-minute history | FAULT: C3.Fault latched before the loaded history; A302 |

The `estop_es2` and `door_open` cases matter: ES2 and GD1 are **not** inputs of the program logic at
all. They act through the safety relay's wiring. A query over the program alone never finds them; the
plant graph does.

The program, plant and notes were written for this project and describe no real site. The zone logic
follows the author's own open-source [QNX-PLC](https://github.com/bartoszmilewski-engineeringsupport/qnx-plc)
conveyor program.

---

## 8. Three ways to use it

### Terminal (CLI)

```bash
plctrace scenarios                         # list the scenarios
plctrace why M1Run --scenario jam_pe3      # trace a tag
plctrace why C3 --scenario air_low         # a zone or device name works too
plctrace why M4 --scenario pallet_change --json
plctrace load --scenario broken_m4 --db store/broken_m4   # keep a graph on disk
plctrace cypher "MATCH (d:Device) RETURN d.name, d.location" --db store/broken_m4
```

### From an AI assistant, through MCP

`plctrace mcp` is an MCP server. Any MCP client (an AI assistant) can then answer questions such as
*"Line 2 has stopped. Why, and what do I do?"* or *"If I clear the tote at PE3 and press START, does
everything run again?"*

| Tool | What it does |
|---|---|
| `line_status` | zones in order, motors, eyes and devices, active alarms |
| `why` | the trace for a tag, device or zone, as text and as data |
| `what_if` | plays actions (clear a jam, release an e-stop, press START) on a **copy** of the simulated line, runs it, and reports what runs afterwards |
| `find` | tags, devices, alarms and notes, using Relate's full-text index |
| `note`, `writers`, `inputs_of` | a note's text; the ST lines writing a tag; every input a tag depends on |
| `load_scenario`, `list_scenarios` | switch scenarios |
| `schema`, `cypher` | the graph's shape; a **read-only** Cypher query |

`what_if` is what turns the answer into a plan: the agent can check that its proposed fix really
brings the line back before a person walks to the machine.

Safety of the `cypher` tool: queries with write clauses are refused (comments and strings are
stripped first, so they cannot hide a write), every query runs inside a transaction that is always
rolled back, queries time out after 10 s, and at most 200 rows come back. Relate connections are tied
to one thread, so every tool runs on a single owner thread that also closes them.

### In the browser

The [web view](https://bartoszmilewski-engineeringsupport.github.io/plc-tracer/) is a static page.
For each scenario it downloads a JSON export, creates the graph in Relate's WebAssembly build inside
the page, draws the line from Cypher queries, and shows the trace for whatever you click. Beside the
trace it runs the plain dependency query live, so you can see "15 inputs" next to "one cause". It
also has a Cypher console with example queries. Nothing runs on a server.

---

## 9. How it uses Relate

Relate is the only store; the tracer knows nothing that it does not read back through Cypher.

- **Embedded in Python** (`relate-db`): the whole graph is written in one transaction with UNWIND
  batches (about 60 ms), in memory for a scenario or as a directory store on disk.
- **The tracer's reads** are Cypher: the writers of a tag, the event before a given sequence number
  (`WHERE e.i < $i ORDER BY e.i DESC`), a device's wiring, zone, alarms and notes, the devices feeding
  a safety relay, a motor's run output.
- **Variable-length paths** (`[:FEEDS*1..40]`) for the static comparison and `inputs_of`.
- **Full-text search** over the maintenance notes in `find`.
- **Transactions and timeouts** keep the agent's `cypher` tool read-only and bounded.
- **WebAssembly** (`@relate/relate-wasm`): the same graph in the browser, about 130 ms to load.

---

## 10. Using it on your own program

A "demo folder" holds:

- the ST files,
- `plant.yaml`: zones, devices, which tags each device is wired to and with what role, locations,
  alarms, tag roles (`fault`, `wait`),
- `scenarios.yaml`: what the simulator should do in each scenario,
- `notes/*.md`: maintenance notes with front matter (`title`, `about: [PE3, A302]`).

`plctrace --demo path/to/folder why ...` uses it. The parser, scan engine, graph and tracer are
general; only the simulator's physical model (`beltline.py`) is specific to belt conveyors.

**Supported ST:** PROGRAM, FUNCTION_BLOCK, VAR sections (including VAR_IN_OUT, VAR_TEMP and
CONSTANT), `AT` addresses, assignments, IF/ELSIF/ELSE, CASE with ranges and lists, RETURN, FB calls
with `:=` and `=>`, BOOL/integer/REAL/TIME expressions, typed literals, the conversion functions
(`INT_TO_REAL`, `REAL_TO_INT`, `TRUNC` ...), SEL, MUX, LIMIT, MIN, MAX, ABS, and TON, TOF, TP, R_TRIG,
F_TRIG, SR, RS, CTU, CTD. This is a tested subset of IEC 61131-3, not a claim of full compliance.

---

## 11. Limits

- No loops, arrays, pointers, methods or OOP extensions; EXIT is rejected.
- A user FUNCTION can be declared but not called yet.
- A value stored to an integer variable that does not fit its type (`INT` 32767 + 1) is a runtime
  error, but the steps inside an expression are computed without limits, and REAL is computed as
  64-bit, like LREAL.
- One call per FB instance per scan.
- When two things stop a motor at once, the trace ranks them and shows the top one; the second one
  shows up once the first is fixed. In some cases the ranking blames a start or ready signal instead
  of the fault behind it.
- TIME and REAL values are not kept in the history (a timer's past elapsed time shows its current
  value).
- The graph holds the last 10 minutes of events; a value held since before that says so.
- The tracer follows a chain up to 240 levels deep and marks where it stops (`why` that tag to go
  on); the static dependency query (`inputs_of`, the page's list) follows 40 FEEDS hops.
- Values come from the built-in simulator, not yet from a real PLC.
- The tracer explains logic; it does not know about things the program does not see (a belt slipping
  on a running motor, for example).

---

## 12. What's next

- Read live values from a real PLC (Modbus TCP, or an OPC UA snapshot) into the same tags and events.
- Import from PLCopen XML, so programs from TwinCAT, CODESYS and others load directly.
- Loops and arrays in the parser and the engine.
- Keep the event history across restarts and show trends for a cause ("PE3 has jammed 12 times this
  week").

---

## 13. How it was built and tested

- Python 3.10+, Lark for the grammar, `relate-db` and `@relate/relate-wasm`, the MCP Python SDK.
- **506 pytest tests**: parser, program model, engine, all the scenarios end to end, tricky tracer
  cases (seal-ins, nested IFs, RETURN guards, counters, TOF/TP), the MCP server in-process and over
  stdio, the read-only guard, the CLI, packaging, and the web export. A Node smoke test loads every
  exported scenario into Relate WASM and runs the page's own queries; 8 Playwright tests drive the
  page in Chromium.
- **Robustness**: a fuzzer mutates the demo program (deleted, duplicated and swapped tokens, stray
  characters, cut-off files); 5,000 mutants gave only clean parse or program errors, or programs that
  ran. Syntax errors are pinned to their exact line and column. Graph integrity tests count every
  relationship type against the program and plant model, and `plant.yaml` wiring that loads but is
  probably wrong (a lamp nobody drives, a signal on two devices, an input no device feeds) is
  reported as a warning.
- **Scale**: a generated 50-zone line (the demo's `FB_Zone` 50 times in series, 1,214 tags, 159
  physical I/O, three air switches each shared by many zones, a seal-in latch). On a desktop PC 1,000
  scans take 1.2 s, loading the graph 0.7 s, and `why M1Run` with a jam in the last zone walks the
  whole line in about 40 ms. The tracer follows up to 240 levels (about 110 for this line) and says
  so where it stops; each node is explained once, so diamonds and seal-ins do not loop.
- **Arithmetic and the IEC subset**: integer division and MOD with every sign, large LINT values,
  REAL precision and overflow, Boolean and bitwise logic, operator precedence, comparisons, every
  conversion with values outside the destination range, invalid function arguments, division by
  zero, CASE, and the standard FBs against the bodies in the standard. Hypothesis checks properties
  such as `(a / b) * b + a MOD b = a` over the full 64-bit range, and generates random ST
  expressions that the engine must evaluate as an independent IEC reference does, printed both fully
  parenthesised and with the fewest parentheses precedence allows (10,000 checked).
- **An independent quality audit** (December 2026): every confirmed defect got a failing test first,
  then the fix. Defects that need a design decision (typed values, cause ranking, user FUNCTION
  calls) are kept as strict xfails, so the suite fails if one changes without notice.
- **Tooling**: Ruff and Mypy are clean, Bandit finds no issues, pip-audit finds no known
  vulnerabilities. Branch coverage is 93%. Mutation testing of `expr.py` with mutmut killed 363 of
  522 mutants with the arithmetic tests alone.
- **CI** (GitHub Actions) runs on every push: pytest with coverage on Python 3.10 to 3.14 and on
  Windows, lint and type checks, the security scans, a wheel installed in a clean venv, and the
  browser tests. A second workflow deploys the web view to GitHub Pages.
- The tracer itself uses no LLM and needs no API key.

Built for the **Relate by Neo4j hackathon** ("Context, connected"), December 2026. MIT licence.

---

## 14. Words used here

| Word | Meaning |
|---|---|
| PLC | Programmable logic controller: the industrial computer that runs a machine |
| Structured Text (ST) | A text programming language for PLCs, part of the IEC 61131-3 standard |
| Scan | One pass of the PLC program: read inputs, run the logic, write outputs (here every 20 ms) |
| Tag | A PLC variable |
| Function block (FB) | A reusable block with its own memory; `FB_Zone` is used once per conveyor |
| TON / TOF / TP | On-delay timer, off-delay timer, pulse timer |
| R_TRIG / F_TRIG | Rising / falling edge detection |
| Latch / seal-in | A value that stays set after its cause is gone, until something resets it |
| Interlock / permissive | A condition that must be true for something to run (air pressure OK) |
| Photo-eye | A light sensor that sees a tote at a point on the conveyor |
| Contactor feedback | A contact that confirms the motor contactor really closed |
| Safety relay | A certified relay that cuts power when an e-stop or guard opens |
| HMI | Human-machine interface: the operator screen |
| Tote | A plastic box carried on the conveyor |
| MCP | Model Context Protocol: how an AI assistant calls external tools |
