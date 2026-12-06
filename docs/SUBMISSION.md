# Devpost submission draft

## Tagline

Ask a PLC program why an output is off: Structured Text, wiring, alarms and notes in one Relate graph,
traced with the live values to the physical cause.

## Inspiration

On a conveyor line, "C1 stopped" on the HMI is where the work starts, not where it ends. Someone opens
the PLC program on a laptop and follows the logic by hand through interlocks, latched faults, timers
and the safety circuit until they reach a sensor or a motor. On a long line that is 10 to 30 minutes
per stop, and it needs one of the few people who can read the code. The answer is already in the
program and the I/O; it is just spread over many places.

## What it does

PLC Tracer reads IEC 61131-3 Structured Text and a small plant file, puts the program, the wiring,
the alarms, the maintenance notes and the recent events into one Relate graph, and answers "why is
M1Run off?" by walking that graph with the values at each moment. It follows only the terms that
decide the result, goes back in time to explain latched faults from the event that set them, crosses
from the program into the plant wiring (a motor's missing feedback, the e-stops behind a safety
relay), and says what kind of stop it is: a latched fault, an open safety circuit, a missing
permissive, or a normal wait. It ends with the device, its location, the alarm, the maintenance note
and what to do to clear it.

It runs as a CLI, as an MCP server for AI assistants (with `what_if` to try a fix on a copy of the line
first), and as a static web page that loads the graph into Relate WASM.

## How we built it

- Lark grammar for a practical subset of Structured Text; programs are flattened into instance
  paths and every write gets its full guard and its own branch condition.
- A scan engine with IEC timers, edges, latches and counters that logs every change with the values
  the writing statement read, and the values the IF saw when it chose the branch.
- A simulated five-conveyor line with twelve scenarios, so it runs without hardware.
- Relate embedded in Python as the only store: one transaction of UNWIND batches per load, unique
  keys on tags, statements, devices, alarms and zones, a full-text index over the notes,
  variable-length paths. The tracer reads everything through Cypher.
- An MCP server (Python SDK) with `why`, `line_status`, `what_if`, `find`, `writers`, `inputs_of`
  and a read-only `cypher`.
- A static page on `@relate/relate-wasm`: each scenario's graph is created in the browser and queried
  live, beside the tracer's answer.

## Letting an agent query the graph safely

The MCP server gives the agent a `cypher` tool, so the read-only guarantee is built in layers:

1. String literals and comments are stripped in one pass, so a quote inside a comment cannot hide
   anything.
2. Write clauses (CREATE, MERGE, SET, DELETE, REMOVE, DROP, FOREACH, LOAD...) are refused, and CALL
   is allowed only for read procedures such as the full-text search.
3. Whatever passes runs in a transaction that is always rolled back, so even a write the filter
   misses cannot stick.
4. Each query times out after 10 s, and at most 200 rows come back.
5. Every tool runs on one owner thread, because Relate connections are tied to their thread.

`what_if` never touches the loaded line: it plays the actions on a copy of the simulator, checks
each action (the device kind, a finite time inside the run) and closes its own connection on every
path.

## Challenges

- Order inside one PLC scan. A latch set and a sensor cleared in the same 20 ms looked simultaneous by
  time; events now carry a sequence number and the tracer reads "the state just before event i".
- Seal-in latches and IF bodies that change their own condition. Both made the naive trace explain the
  value by itself; the fixes came out of two code reviews and are covered by tests.
- Telling a fault from a wait. A conveyor queuing behind a palletiser changing pallets looks exactly
  like a stop. Tag roles in the plant file and a ranking of causes make the trace say "normal wait".
- E-stops are not program inputs. They act through the safety relay's wiring, so a query over the
  program alone never finds them; the plant graph does.

## Accomplishments

- All twelve scenarios give the right verdict and root cause, and the right steps to clear them,
  including a dirty photo-eye (a cause no line of the program names) and two faults at once.
- A plain dependency query says M1Run depends on 15 inputs. The tracer names one.
- The same graph serves a terminal, an AI agent and a browser.

## What we learned

The program alone is not enough context. The answer needs program logic, plant wiring, history and
maintenance notes together, which is what a graph is for.

## What's next

Read live values from a real PLC (Modbus TCP or an OPC UA snapshot) instead of the simulator, import
from PLCopen XML, and support loops and arrays.

## Built with

python, relate, relate-wasm, cypher, lark, mcp, webassembly, javascript, iec-61131-3

## Relate capabilities used

- Embedded in Python (`relate-db`): the graph of each scenario, in memory or as a directory store
  (`plctrace load --db`), written in one transaction.
- Cypher: UNWIND batch loads, variable-length paths (`[:FEEDS*1..40]`), EXISTS subqueries,
  unique constraints, and a rolled-back transaction for the agent's read-only `cypher` tool.
- Full-text search over the maintenance notes (`db.index.fulltext.queryNodes`).
- WebAssembly (`@relate/relate-wasm`): the browser view builds each scenario's graph in the page and
  runs the same queries live.
- MCP: the project's own MCP server exposes the Relate graph to AI assistants.

## Third-party tools

Lark (ST grammar), the MCP Python SDK, PyYAML; for testing pytest, Hypothesis, Playwright, Ruff,
Mypy, Bandit, pip-audit and mutmut. All are used under their own open-source licences.

## Earlier code reused

The demo line's zone logic follows the author's own conveyor program in
[QNX-PLC](https://github.com/bartoszmilewski-engineeringsupport/qnx-plc) (MIT). Everything else was
written for this contest, from 5 December 2026.

## AI tools used

This project was built as a collaboration with Claude Code (Anthropic), an AI coding assistant.
I brought the idea, the design and the domain knowledge: how conveyor lines stop, how a maintenance
engineer traces a fault through PLC logic, the scenarios worth testing, and what a useful answer looks
like on the shop floor. Claude Code wrote much of the code, the tests and the documentation from my
direction. I reviewed and ran every change, steered the fixes and the quality audit, and decided what
went in.

The demo video was made the same way: Claude Code recorded the screen shots and cut them with ffmpeg
to my script, and the voice-over is AI text-to-speech (Runway). The AI-assistant shot in the video is
Claude Code calling the project's MCP server.

The tracer itself uses no LLM at runtime and needs no API key.

---

# Video (2 minutes max): 1:52

| Time | Show | Say |
|---|---|---|
| 0:00 | Web view: the line running, then the jam scenario, C1 to C3 in fault | "Line 2 has stopped. Conveyor C1 is not running. Normally, someone opens the PLC program on a laptop and follows the logic by hand. On a long line, that's twenty minutes per stop." |
| 0:12 | Terminal: `plctrace why M1Run -s jam_pe3` | "PLC Tracer puts the Structured Text program, the plant wiring, the alarms and the maintenance notes into one Relate graph, and walks it with the live values. C1 waits for C2, C2 waits for C3, and C3 has a latched jam fault: photo-eye PE3 was blocked for eight seconds, and it still is. It ends with the alarm, the place, and how to clear it." |
| 0:37 | Web view: the plain dependency query, 15 inputs, PE3 highlighted | "A plain dependency query in Cypher says M1 depends on fifteen inputs. It can't say which one matters. The tracer names one: PE3." |
| 0:47 | Web view: e-stop scenario | "E-stops are not in the program at all. The tracer follows the safety relay's wiring in the graph, to e-stop ES2 on the palletiser fence." |
| 0:57 | Web view: pallet change scenario, WAIT | "And not every stop is a fault. Here the palletiser is changing a pallet: a normal wait, no action needed." |
| 1:04 | Terminal: Claude Code with only the PLC Tracer MCP server, calls `why` and `what_if` | "The same graph is an MCP server. An AI assistant asks why, then uses what-if to try the fix on a copy of the line, before anyone touches it. Clear PE3, press START twice, and the line runs." |
| 1:19 | Terminal: `ls relate-store/jam_pe3`, `plctrace why M1Run --db relate-store/jam_pe3` | "The graph can also live on disk, as a Relate store. This one is in the repo, so judges can open it and get the same answer." |
| 1:27 | Web view of the synthetic 50-zone line, jam in the last zone | "On a synthetic fifty-zone line, the trace follows every zone to the jam at the last photo-eye, in about forty milliseconds." |
| 1:35 | Web view: Cypher console, "What changed in the last 10 s" | "In the browser, the same graph runs on Relate WebAssembly, and you can query it live. Here: what changed in the last ten seconds." |
| 1:44 | Web view, repo URL | "PLC Tracer. Open source, and no PLC or API key needed." |
