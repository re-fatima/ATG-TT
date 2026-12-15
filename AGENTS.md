# ATG-TT — Auto Theft Gangsters test tooling

Repository of the **original-client behavior test harness** for the reconstructed
Auto Theft Gangsters v1.19 backend. The sibling project
`https://github.com/re-fatima/ATG-PS` is the canonical main project: it holds
the full server, the 60+ scenario files, the original `Assembly-CSharp.dll`,
and the latest copy of this sim_client tool. **Keep the tool source here and in
ATG-PS/tools/sim_client in sync** — they are the same tool.

## Layout

- `tools/sim_client/` — Mono harness that runs the ORIGINAL `Assembly-CSharp.dll`
  against a live server. Nothing client-side is reimplemented.
  - `run_sim_client.py` — boots the server (fresh DB, ephemeral port, default
    `ATG_START_LEVEL=80`), runs `SimClient.exe`, asserts the summary line.
    A scenario may set `{"env": {"ATG_*": "..."}}` to override server vars.
  - `src/ScenarioRunner.cs` — generic data-driven scenario runner (the main
    file to extend). Self-contained JSON parser; same file also runs under
    Unity batchmode (`unity/AtgUnityDriver.cs`).
  - `src/SimClient.cs` — harness entry, `Check()` PASS/FAIL counters, push
    logging (`pushObjs`/`pushLog`), `DumpFields`.
  - `build.sh`, `gen_unity_shim.py` — build the facade + SimClient.exe.
- `server/` — a subset copy of the ATG-PS backend (not the full one).
- `tests/` — pytest suite driving the harness (skipped without mono + built bin).

## Build & test

    # The original Managed assemblies are NOT in this repo; point MAN at the
    # ATG-PS checkout:
    MAN=/path/to/ATG-PS/research/extracted/assets/bin/Data/Managed \
        bash tools/sim_client/build.sh
    python3 -m pytest tests/ -q

Requires `mono-mcs`, `mono-runtime`, `mono-utils` (monodis), `mono-devel`.

## Scenario semantics (ScenarioRunner.cs)

Step types: `rpc` (+ optional `expect`/`save`), `rpc` with `mode:fb`
(fire-and-forget — no expect/save allowed), `pump:<sec>`, `drain:true`
(drop buffered pushes), `wait_pushes:<sec>` with `see` list (assert/save on
decoded pushes).

- `wait_pushes` uses a cursor: only pushes recorded since the previous
  `wait_pushes`/`drain` satisfy the step; each `see` entry matches its own
  push (repeat tags get distinct pushes).
- Variables: `$name` substitution, `$name+<int>`/`$name-<int>` offsets,
  `$now`. Unknown variable = loud FAIL.
- `expect` distinguishes missing field / null field / wrong value. Numeric
  equality works across numeric types and numeric-string fields (e.g.
  `mapInfoId` decodes as a string); a `[note]` line flags type mismatches.
- Decode exceptions count as FAILs; `FindType` tolerates assemblies whose
  types cannot fully load under the patched System 2.0.5.0 facade
  (ReflectionTypeLoadException). Avoid `HashSet<T>`/`ISet<T>` and
  `INotifyPropertyChanged` in harness code — the facade lacks them.