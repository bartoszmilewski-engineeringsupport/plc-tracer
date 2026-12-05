# PLC Tracer

**Ask a PLC program why an output is off.** PLC Tracer reads IEC 61131-3 Structured Text, puts the
program, the plant wiring, alarms and maintenance notes into one [Relate](https://relatedb.ai) graph,
and walks it with the live values down to the physical cause.

```
$ plctrace why M1Run --scenario jam_pe3
Why is M1Run FALSE?

M1Run = C1.Run = FALSE  :=  C1.Available AND NOT C1.Waiting
└─ C1.Available = FALSE  :=  C1.LineRun AND C1.Permit AND C1.NextAvailable AND NOT C1.Fault
   └─ C1.NextAvailable = C2.Available = FALSE  :=  ...
      └─ C2.NextAvailable = C3.Available = FALSE  :=  ...
         └─ C3.Fault = TRUE  :=  TRUE   IF C3.JamTimer.Q   [held since 39.3 s (6.7 s ago)]
            ├─ C3.JamTimer.Q = TRUE   [TON: IN has been TRUE for 8.0 s]   (at 39.3 s)
            │  └─ C3.JamTimer.IN = TRUE   [became TRUE at 31.3 s]   (at 39.3 s)
            │     ├─ C3.EyeBlocked = PE3 = TRUE   [PE3 photo-eye: C3 discharge, inside the transfer guard; now TRUE (still)]
            │     └─ C3.Running = TRUE   (holds, at 31.3 s)
            └─ C3.Ack = StartEdge.Q = FALSE   (TO CLEAR)
               └─ StartEdge.CLK = StartPb = FALSE   [S1 START button: Operator station OS1 at C1]   (TO CLEAR)

Verdict: FAULT
... Root cause: PE3 = TRUE ... Active alarms: A302 C3 jam at PE3.
To clear: PE3 must become FALSE (PE3); StartPb must become TRUE (S1).

Note: PE3 at the C3 transfer
Most C3 jams are totes with a loose or half-closed lid that catch on the guard-side rail ...
```

> Work in progress for the Relate by Neo4j hackathon. README, MCP server and browser view to follow.

## Quick start

```bash
python -m venv .venv
.venv/bin/pip install -e .          # Windows: .venv\Scripts\pip install -e .
plctrace scenarios                  # the demo line's fault scenarios
plctrace why M1Run --scenario jam_pe3
plctrace why C3 --scenario air_low --json
plctrace load --scenario broken_m4 --db store/broken_m4   # a Relate store on disk
plctrace why M2 --db store/broken_m4
```

No PLC, no LLM and no API key needed: the demo runs a simulated five-conveyor line.

## Licence

MIT. Relate is Apache-2.0 (Neo4j). The demo line's zone logic follows the author's own
[QNX-PLC](https://github.com/bartoszmilewski-engineeringsupport/qnx-plc) conveyor program (MIT).
