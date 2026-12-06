# Test plan

`.github/workflows/tests.yml` runs on every push:

| Job | What |
|---|---|
| `test` | `pytest` with branch coverage on Python 3.10, 3.11, 3.12, 3.13 and 3.14 (Ubuntu), plus 3.12 on Windows |
| `lint` | `ruff check plctrace tests`, and `mypy plctrace` for Linux and for Windows |
| `security` | `bandit -r plctrace` and `pip-audit` on the installed dependencies |
| `wheel` | build the wheel, install it in a clean venv on Python 3.10, run `plctrace why` from an empty folder |
| `web` | the WASM smoke test (`npm run test:web`) and the Playwright tests in Chromium (`npm run test:e2e`) |

The tests cover the parser, the engine, the supported IEC subset (CASE, the standard FBs, the
arithmetic rules), all the scenarios end to end, the tracer's hard cases, the MCP server in-process
and over stdio, the read-only Cypher guard, the CLI as a subprocess, graph invariants, determinism,
Hypothesis properties of the expression evaluator (and random ST expressions against an
independent IEC reference), parser fuzzing, graph integrity and unique keys, the four bug-hunting
scenarios (`tests/test_bug_hunt_scenarios.py`), the QC plan v1.0 items (`tests/test_qc_plan.py`: MCP
answers equal the tracer's for every scenario), a generated 50-zone line with timing bounds
(`tests/test_scale.py`), and that `web/data` is fresh. Defects the audit
confirmed but has not fixed are strict xfails: they fail the run if they start passing unnoticed.

Mutation testing (mutmut) is run by hand on Linux, not in CI (mutmut does not run on Windows); the
last result is in docs/PROJECT.md, section 13.

The checks below are for manual and exploratory testing after a change. Each one names the layer it
exercises.

| # | Check | Layer | Expected |
|---|---|---|---|
| 1 | `plctrace why M1Run -s jam_pe3 > out.txt` | CLI | No ANSI codes in the file; exit 0 |
| 2 | The same in a terminal with `NO_COLOR=1` | CLI | Plain text, no ANSI |
| 3 | `why` for every device: S1, S2, K1, ES1, ES2, GD1, PS1, H1, H2, PAL1, M1-M5, PE1-PE5 | CLI / MCP | Each resolves and answers (also covered by `test_qc.py`) |
| 4 | `why C3.FaultCode`, `why AnyFault`, `why LineRun` | CLI | Coherent verdicts; A302 appears for FaultCode |
| 5 | Two `what_if` calls racing `load_scenario` | MCP | Serialised by the owner thread; no mixed answers |
| 6 | `cypher` returning 500 rows; a query running past 10 s | MCP | `truncated: true`; a clean timeout error; the connection still works afterwards |
| 7 | `what_if` with 50 actions (the maximum), and with `at` equal to `seconds` | MCP | Accepted; `at` greater than `seconds` is refused |
| 8 | Open `#pallet_change/C4` | Web | Scenario and trace render; the dependency query shows 15 inputs against one cause |
| 9 | The web console: the example queries, then a write query | Web | Examples run. A write changes only the page's own copy, and the info line says so; picking the scenario again reloads it |
| 10 | Press ES2 (hold), then release it and press START through `what_if` | MCP | The line runs again |
| 11 | Mutate `line.st` (delete one assignment, swap AND for OR, remove an ELSIF) and run all scenarios | Parser / tracer | A ProgramError or a coherent trace; never a hang or a traceback from `why` |
| 12 | Soak: `pallet_change` with `run_s: 300` | Simulator | No events trimmed (`engine.dropped` is False); held values are still explained |
| 13 | An empty or broken `--demo` folder, a note without front matter, a note `about` an unknown name | CLI / graph | Clean errors; dangling notes are caught by `test_qc.py` |
| 14 | Non-ASCII text in a note and a device location | Web | Renders correctly (the page is UTF-8) |
| 15 | `plctrace load -s jam_pe3 --db store/jam_pe3`, then `plctrace mcp --db store/jam_pe3` | MCP | `what_if` is refused ("no simulator"); the other tools work |

## Fuzzing, for later

- A property test (Hypothesis) that `evaluate` and `decisive` agree: flipping any deciding term
  must flip the result.
- Done: the ST mutation loop is `tests/test_parser_fuzz.py` (deleted, duplicated and swapped tokens,
  stray characters, cut-off files: a clean error, or a program that builds and runs).
